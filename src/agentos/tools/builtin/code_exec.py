"""Code execution tool — sandboxed Python execution via subprocess."""

from __future__ import annotations

import ast
import asyncio
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import structlog

from agentos.sandbox.integration import (
    escalate_backend_denial,
    gate_action,
    get_runtime,
    run_under_backend,
)
from agentos.sandbox.procio import INCOMPLETE_NOTE, collect, truncation_marker
from agentos.sandbox.types import DenialResult, SandboxRequest
from agentos.tools.registry import tool
from agentos.tools.types import ToolError, current_tool_context

log = structlog.get_logger(__name__)

# Destructive Python patterns that must go through the same approval flow as
# shell warnlist hits. Catches the "agent pivots from `rm` to `os.remove()`"
# bypass. We scan using shallow regex (fast-path) plus AST analysis to catch
# dynamic evasion (getattr, __import__, importlib, exec/eval, and wildcard imports).
# A wrapper may take flags with values (``sudo -u root``, ``-ExecutionPolicy
# Bypass``, ``-o pipefail``) before the command it runs. The value must not
# itself look like a flag: without that guard every ``-x`` token can be read
# two ways and a long run of flags with no delete command behind it
# backtracks exponentially.
_FLAG_VALUE: str = r"(?:\s+(?!-)\S+)?"

# powershell.exe / pwsh parameters, lower-cased, mapped to whether the next
# argv token is their value. ``-Command`` is deliberately False: its value is
# the command we want to inspect. PowerShell resolves a flag by documented
# alias first and then by unique prefix (``-exec`` -> ``-ExecutionPolicy``),
# so the lookup below does the same.
_POWERSHELL_PARAMS: dict[str, bool] = {
    "command": False,
    "commandwithargs": False,
    "configurationfile": True,
    "configurationname": True,
    "custompipename": True,
    "encodedarguments": True,
    "encodedcommand": True,
    "executionpolicy": True,
    "file": False,
    "help": False,
    "inputformat": True,
    "interactive": False,
    "login": False,
    "mta": False,
    "noexit": False,
    "nologo": False,
    "noninteractive": False,
    "noprofile": False,
    "noprofileloadtime": False,
    "outputformat": True,
    "psconsolefile": True,
    "settingsfile": True,
    "sshservermode": False,
    "sta": False,
    "version": True,
    "windowstyle": True,
    "workingdirectory": True,
}
_POWERSHELL_PARAM_ALIASES: dict[str, str] = {
    "c": "command",
    "cwa": "commandwithargs",
    "config": "configurationname",
    "e": "encodedcommand",
    "ec": "encodedcommand",
    "ea": "encodedarguments",
    "encodeda": "encodedarguments",
    "ep": "executionpolicy",
    "ex": "executionpolicy",
    "f": "file",
    "i": "interactive",
    "if": "inputformat",
    "inp": "inputformat",
    "l": "login",
    "noe": "noexit",
    "nol": "nologo",
    "noni": "noninteractive",
    "nop": "noprofile",
    "o": "outputformat",
    "of": "outputformat",
    "settings": "settingsfile",
    "sshs": "sshservermode",
    "v": "version",
    "w": "windowstyle",
    "wd": "workingdirectory",
}


def _powershell_flag_takes_value(flag: str) -> bool:
    """True when a ``powershell``/``pwsh`` flag consumes the next argv token."""
    name = flag.lstrip("-/").lower()
    if not name:
        return False
    resolved = _POWERSHELL_PARAM_ALIASES.get(name)
    if resolved is None:
        candidates = [param for param in _POWERSHELL_PARAMS if param.startswith(name)]
        if len(candidates) != 1:
            return False
        resolved = candidates[0]
    return _POWERSHELL_PARAMS[resolved]


def _flag_group(value_flags: set[str], flag_re: str) -> str:
    """Regex for one wrapper flag, giving a value only to *value_flags*.

    A flag outside *value_flags* gets no value: ``bash -c 'git rm x'`` must not
    read ``git`` as the value of ``-c`` and ``rm`` as the command it runs.
    """
    # The patterns using this are case-insensitive, so ``-o`` and ``-O`` must
    # collapse to one branch: two branches matching the same token double the
    # backtracking on every repeated flag.
    unique = sorted({flag.lower() for flag in value_flags}, key=len, reverse=True)
    names = "|".join(re.escape(flag) for flag in unique)
    value_flag = r"(?:" + names + r")(?![\w-])"
    return r"(?:\s+(?:" + value_flag + _FLAG_VALUE + r"|(?!" + value_flag + r")" + flag_re + r"))"


# Every spelling PowerShell resolves to a value-taking parameter: its aliases
# plus each unique prefix, the same resolution `_powershell_flag_takes_value`
# applies to argv.
_POWERSHELL_VALUE_FLAGS: set[str] = {
    "-" + spelling
    for param in _POWERSHELL_PARAMS
    for spelling in (*_POWERSHELL_PARAM_ALIASES, *(param[:n] for n in range(1, len(param) + 1)))
    if _powershell_flag_takes_value(spelling)
}
_SHELL_OPTION_FLAGS_WITH_ARG: frozenset[str] = frozenset({"-o", "-O", "--rcfile", "--init-file"})

# `cmd /c`, `powershell -c` and `bash -c` hand their payload over as one
# command string, and that string is commonly quoted (`pwsh -NoProfile
# -Command "del C:\x"`, `sh -c 'rm -rf /x'`), so a single opening quote may
# follow them -- as shell_policy's `_WIN_CMD_PREFIX` allows. In raw source the
# quote is often escaped (`\"`).
_SHELL_WRAPPER_PATTERN: str = (
    r"(?:cmd(?:\.exe)?\s+/[ck]"
    r"|(?:powershell|pwsh)(?:\.exe)?"
    + _flag_group(_POWERSHELL_VALUE_FLAGS, r"-[a-zA-Z0-9]+")
    + r"*"
    r"|(?:\S*[/\\])?(?:ba|z|da|k|fi|c|tc)?sh(?:\.exe)?"
    + _flag_group(set(_SHELL_OPTION_FLAGS_WITH_ARG), r"--?[a-zA-Z0-9][a-zA-Z0-9-]*")
    + r"*)"
)
# A wrapper is just as effective spelled with its absolute path, which is how
# shebangs and CI scripts write it (`/usr/bin/env`, `/bin/nice`). The shell
# branch of `_SHELL_WRAPPER_PATTERN` already allows that with its own
# `(?:\S*[/\\])?`; the prefix commands below did not, so `/usr/bin/env rm -rf
# /data` reached `execute_code` without an approval prompt while `env rm -rf
# /data` was caught.
_PATH_QUALIFIER: str = r"(?:\S*[/\\])?"

# ``exec``, ``command`` and ``builtin`` are shell builtins rather than
# executables, so they never carry a path and take no flags worth modelling
# here -- they simply hand the rest of the line to the command that follows.
_PREFIX_CMD_PATTERN: str = (
    r"(?:" + _PATH_QUALIFIER + r"(?:"
    r"sudo(?:\s+-[a-zA-Z0-9]+" + _FLAG_VALUE + r")*"
    r"|doas(?:\s+-[a-zA-Z0-9]+" + _FLAG_VALUE + r")*"
    r"|env(?:\s+-[a-zA-Z0-9]+)*(?:\s+[a-zA-Z_][a-zA-Z0-9_]*=\S*)*"
    r"|nice(?:\s+-[a-zA-Z0-9]+" + _FLAG_VALUE + r")*"
    r"|ionice(?:\s+-[a-zA-Z0-9]+" + _FLAG_VALUE + r")*"
    r"|stdbuf(?:\s+-[a-zA-Z0-9]+" + _FLAG_VALUE + r")*"
    r"|setsid(?:\s+-[a-zA-Z0-9]+)*"
    r"|chroot(?:\s+-[a-zA-Z0-9]+" + _FLAG_VALUE + r")*\s+\S+"
    r"|time(?:\s+-[a-zA-Z0-9]+)*"
    r"|timeout(?:\s+-[a-zA-Z0-9]+)*(?:\s+\d+[a-zA-Z]?)?"
    r"|xargs(?:\s+-[a-zA-Z0-9]+" + _FLAG_VALUE + r")*"
    r"|busybox"
    r"|nohup"
    r")"
    r"|exec|command|builtin"
    r")"
)
_IN_QUOTE_CMD_PREFIX: str = (
    r"(?:" + _SHELL_WRAPPER_PATTERN + r"\s+\\?[\"']?|" + _PREFIX_CMD_PATTERN + r"\s+)*"
)

# Every shell spelling of "delete", in one place. shell_policy's Windows
# denylist blocks each of these as a command (`rm` and `ri` being PowerShell's
# other built-in Remove-Item aliases); the patterns below, the argv check and
# `_SHELL_DELETE_RE` are all built from this tuple so they cannot drift apart
# again -- `ri` was missing from all four copies of the alternation.
_SHELL_DELETE_NAMES: tuple[str, ...] = ("rm", "rmdir", "del", "erase", "rd", "Remove-Item", "ri")
_SHELL_DELETE_ALT: str = r"(?:" + "|".join(_SHELL_DELETE_NAMES) + r")\b"
# A newline separates commands the way ``;`` does; ``bash -c`` scripts are
# usually written that way.
_COMMAND_PREFIX: str = r"(?:^|[;&|\n])\s*" + _IN_QUOTE_CMD_PREFIX

_DESTRUCTIVE_PY_PATTERNS: list[tuple[str, str]] = [
    (r"\bos\.remove\s*\(", "os.remove()"),
    (r"\bos\.unlink\s*\(", "os.unlink()"),
    (r"\bos\.rmdir\s*\(", "os.rmdir()"),
    (r"\bos\.removedirs\s*\(", "os.removedirs()"),
    (r"\bshutil\.rmtree\s*\(", "shutil.rmtree()"),
    (r"\.unlink\s*\(", "Path.unlink()"),
    (r"\.rmdir\s*\(", "Path.rmdir()"),
    (
        r"(?i)\bos\.system\s*\(\s*['\"]" + _IN_QUOTE_CMD_PREFIX + _SHELL_DELETE_ALT,
        "os.system with delete command",
    ),
    (
        r"(?i)\bos\.popen\s*\(\s*['\"]" + _IN_QUOTE_CMD_PREFIX + _SHELL_DELETE_ALT,
        "os.popen with delete command",
    ),
    (
        r"(?i)\bsubprocess\.(?:run|call|Popen|check_output|check_call)\s*\(\s*(?:[\[\(]\s*['\"]|['\"])"
        + _IN_QUOTE_CMD_PREFIX
        + _SHELL_DELETE_ALT,
        "subprocess invoking delete command",
    ),
]

_OS_DESTRUCTIVE_ATTRS: frozenset[str] = frozenset({"remove", "unlink", "rmdir", "removedirs"})
_SHUTIL_DESTRUCTIVE_ATTRS: frozenset[str] = frozenset({"rmtree", "rmdir"})
_PATH_DESTRUCTIVE_ATTRS: frozenset[str] = frozenset({"unlink", "rmdir"})
_ALL_DESTRUCTIVE_NAMES: frozenset[str] = frozenset(
    {"remove", "unlink", "rmdir", "removedirs", "rmtree"}
)
_SUBPROCESS_CALL_NAMES: frozenset[str] = frozenset(
    {"run", "call", "Popen", "check_output", "check_call"}
)
_SHELL_DELETE_CMDS: frozenset[str] = frozenset(name.lower() for name in _SHELL_DELETE_NAMES)
_PREFIX_COMMANDS: frozenset[str] = frozenset(
    {
        "sudo",
        "doas",
        "env",
        "nohup",
        "time",
        "nice",
        "xargs",
        "timeout",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "bash",
        "bash.exe",
        "sh",
        "sh.exe",
        "zsh",
        "dash",
        "ksh",
        "fish",
        "csh",
        "tcsh",
    }
)
_PREFIX_FLAGS_WITH_ARG: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        {
            "-u",
            "-g",
            "-p",
            "-h",
            "-C",
            "-D",
            "-r",
            "-t",
            "-T",
            "-U",
            "--user",
            "--group",
            "--host",
        }
    ),
    "doas": frozenset(
        {
            "-u",
            "-g",
            "-p",
            "-h",
            "-C",
            "-D",
            "-r",
            "-t",
            "-T",
            "-U",
            "--user",
        }
    ),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-k", "-s", "--kill-after", "--signal"}),
    "xargs": frozenset({"-I", "-n", "-L", "-P", "-s", "-d", "-a", "-E"}),
    "bash": _SHELL_OPTION_FLAGS_WITH_ARG,
    "bash.exe": _SHELL_OPTION_FLAGS_WITH_ARG,
    "sh": _SHELL_OPTION_FLAGS_WITH_ARG,
    "sh.exe": _SHELL_OPTION_FLAGS_WITH_ARG,
    "zsh": _SHELL_OPTION_FLAGS_WITH_ARG,
    "dash": _SHELL_OPTION_FLAGS_WITH_ARG,
    "ksh": _SHELL_OPTION_FLAGS_WITH_ARG,
    "fish": _SHELL_OPTION_FLAGS_WITH_ARG,
    "csh": _SHELL_OPTION_FLAGS_WITH_ARG,
    "tcsh": _SHELL_OPTION_FLAGS_WITH_ARG,
}
_SHELL_DELETE_RE: re.Pattern[str] = re.compile(_COMMAND_PREFIX + _SHELL_DELETE_ALT, re.IGNORECASE)
_POWERSHELL_COMMANDS: frozenset[str] = frozenset(
    {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}
)


def _eval_const_str(node: ast.AST, compile_aliases: frozenset[str] | None = None) -> str | None:
    """Evaluate a statically resolvable string expression (literals, concat, f-strings).

    ``compile(...)`` calls resolve to their source argument: ``compile`` is a
    code *carrier*, so ``exec(compile("os.remove('/etc')", "", "exec"))`` must
    hand the same inner source to the destructive scan that
    ``exec("os.remove('/etc')")`` does. *compile_aliases* carries any local name
    bound to the builtin (``c = compile``) and always includes ``compile``.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.FormattedValue):
        return _eval_const_str(node.value, compile_aliases)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_const_str(node.left, compile_aliases)
        right = _eval_const_str(node.right, compile_aliases)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for val in node.values:
            part = _eval_const_str(val, compile_aliases)
            if part is None:
                return None
            parts.append(part)
        return "".join(parts)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        names = compile_aliases if compile_aliases is not None else frozenset({"compile"})
        if node.func.id in names:
            if node.args:
                return _eval_const_str(node.args[0], compile_aliases)
            for keyword in node.keywords:
                if keyword.arg == "source":
                    return _eval_const_str(keyword.value, compile_aliases)
    return None


def _resolve_module_from_node(node: ast.AST, aliases: dict[str, str]) -> str | None:
    """Return the canonical module name ('os', 'shutil', etc.) if node resolves to one."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Call):
        # __import__("os")
        if isinstance(node.func, ast.Name) and node.func.id == "__import__" and node.args:
            mod = _eval_const_str(node.args[0])
            if mod:
                return aliases.get(mod, mod)
        if isinstance(node.func, ast.Attribute):
            # importlib.import_module("os")
            if node.func.attr == "import_module":
                mod_val = _resolve_module_from_node(node.func.value, aliases)
                if mod_val == "importlib" and node.args:
                    mod = _eval_const_str(node.args[0])
                    if mod:
                        return aliases.get(mod, mod)
            # builtins.__import__("os") — same import, spelled through the module.
            if node.func.attr == "__import__" and node.args:
                mod = _eval_const_str(node.args[0])
                if mod:
                    return aliases.get(mod, mod)
        # getattr(builtins, "__import__")("os") — the importer itself fetched
        # dynamically, so the callee is a Call rather than a Name/Attribute.
        if isinstance(node.func, ast.Call) and node.args:
            _target_mod, target_attr = _resolve_getattr_target(node.func, aliases)
            if target_attr == "__import__":
                mod = _eval_const_str(node.args[0])
                if mod:
                    return aliases.get(mod, mod)
    return None


def _resolve_getattr_target(
    node: ast.AST, aliases: dict[str, str]
) -> tuple[str | None, str | None]:
    """Return ``(module, attr)`` when *node* is a ``getattr(<module>, "attr")`` call.

    Both halves are resolved statically, so ``getattr(__import__("os"), "sys" +
    "tem")`` reports ``("os", "system")``. ``(None, None)`` means *node* is not a
    statically resolvable ``getattr`` call.
    """
    if not isinstance(node, ast.Call):
        return None, None
    if not (isinstance(node.func, ast.Name) and node.func.id == "getattr"):
        return None, None
    if len(node.args) < 2:
        return None, None
    return _resolve_module_from_node(node.args[0], aliases), _eval_const_str(node.args[1])


class _DestructiveCodeVisitor(ast.NodeVisitor):
    """AST visitor detecting obfuscated and dynamic destructive operations."""

    def __init__(self) -> None:
        self.warning: str | None = None
        self.module_aliases: dict[str, str] = {
            "os": "os",
            "shutil": "shutil",
            "pathlib": "pathlib",
            "subprocess": "subprocess",
            "importlib": "importlib",
        }
        self.destructive_funcs: dict[str, str] = {}
        #: Local names bound to the ``compile`` builtin (``c = compile``), so a
        #: renamed carrier resolves the same as the builtin spelling.
        self.compile_aliases: set[str] = {"compile"}

    def visit_Assign(self, node: ast.Assign) -> None:
        if isinstance(node.value, ast.Name) and node.value.id in self.compile_aliases:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.compile_aliases.add(target.id)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            target = alias.asname or alias.name
            if alias.name in ("os", "shutil", "pathlib", "subprocess", "importlib"):
                self.module_aliases[target] = alias.name
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        canonical = self.module_aliases.get(mod, mod)
        if canonical == "os":
            for alias in node.names:
                name = alias.name
                target = alias.asname or name
                if name == "*":
                    for fn in _OS_DESTRUCTIVE_ATTRS:
                        self.destructive_funcs[fn] = f"os.{fn}()"
                elif name in _OS_DESTRUCTIVE_ATTRS:
                    self.destructive_funcs[target] = f"os.{name}()"
        elif canonical == "shutil":
            for alias in node.names:
                name = alias.name
                target = alias.asname or name
                if name == "*":
                    for fn in _SHUTIL_DESTRUCTIVE_ATTRS:
                        self.destructive_funcs[fn] = f"shutil.{fn}()"
                elif name in _SHUTIL_DESTRUCTIVE_ATTRS:
                    self.destructive_funcs[target] = f"shutil.{name}()"
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if self.warning is not None:
            return

        # 1. Direct function call: remove(), r(), etc.
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
            if func_name in self.destructive_funcs:
                self.warning = (
                    f"destructive Python operation detected: {self.destructive_funcs[func_name]}"
                )
                return

            # 2. Dynamic getattr: getattr(os, "rem"+"ove"), getattr(Path, "unlink"), etc.
            if func_name == "getattr" and len(node.args) >= 2:
                attr_name = _eval_const_str(node.args[1], frozenset(self.compile_aliases))
                if attr_name in _ALL_DESTRUCTIVE_NAMES:
                    mod = _resolve_module_from_node(node.args[0], self.module_aliases)
                    if mod == "os" and attr_name in _OS_DESTRUCTIVE_ATTRS:
                        self.warning = (
                            f"destructive Python operation detected: os.{attr_name}() via getattr"
                        )
                        return
                    if mod == "shutil" and attr_name in _SHUTIL_DESTRUCTIVE_ATTRS:
                        self.warning = (
                            f"destructive Python operation detected: "
                            f"shutil.{attr_name}() via getattr"
                        )
                        return
                    if attr_name in _PATH_DESTRUCTIVE_ATTRS:
                        self.warning = (
                            f"destructive Python operation detected: Path.{attr_name}() via getattr"
                        )
                        return
                    self.warning = (
                        f"destructive Python operation detected: {attr_name}() via getattr"
                    )
                    return

            # 3. eval() or exec() with embedded destructive code. `compile(...)`
            #    resolves to its source argument, so a compiled carrier is scanned
            #    exactly like a string literal.
            if func_name in ("eval", "exec") and node.args:
                inner_code = _eval_const_str(node.args[0], frozenset(self.compile_aliases))
                if inner_code:
                    inner_warning = _check_code_destructive(inner_code)
                    if inner_warning:
                        self.warning = (
                            f"destructive Python operation detected: "
                            f"{func_name}() with {inner_warning}"
                        )
                        return

        # 4. Shell-exec and destructive attrs reached through getattr:
        #    `getattr(os, "sys"+"tem")("rm -rf /")`. The callee is a Call, so the
        #    ast.Attribute branch below never sees it.
        target_mod, target_attr = _resolve_getattr_target(node.func, self.module_aliases)
        if target_attr is not None:
            reason = self._indirect_call_reason(target_mod, target_attr, node)
            if reason is not None:
                self.warning = reason
                return

        # 5. Method call on an attribute: obj.method()
        if isinstance(node.func, ast.Attribute):
            attr_name = node.func.attr
            mod = _resolve_module_from_node(node.func.value, self.module_aliases)

            if mod == "os" and attr_name in _OS_DESTRUCTIVE_ATTRS:
                self.warning = f"destructive Python operation detected: os.{attr_name}()"
                return
            if mod == "shutil" and attr_name in _SHUTIL_DESTRUCTIVE_ATTRS:
                self.warning = f"destructive Python operation detected: shutil.{attr_name}()"
                return
            if attr_name in _PATH_DESTRUCTIVE_ATTRS:
                self.warning = f"destructive Python operation detected: Path.{attr_name}()"
                return

            if mod == "os" and attr_name in ("system", "popen") and node.args:
                cmd_str = _eval_const_str(node.args[0], frozenset(self.compile_aliases))
                if cmd_str and _SHELL_DELETE_RE.search(cmd_str):
                    self.warning = (
                        f"destructive Python operation detected: os.{attr_name} with delete command"
                    )
                    return

            if mod == "subprocess" and attr_name in _SUBPROCESS_CALL_NAMES and node.args:
                if self._subprocess_argv_removes(node.args[0]):
                    self.warning = (
                        "destructive Python operation detected: subprocess invoking delete command"
                    )
                    return

        self.generic_visit(node)

    def _indirect_call_reason(self, module: str | None, attr: str, node: ast.Call) -> str | None:
        """Reason when a ``getattr``-resolved callee is a destructive operation."""
        if module == "os" and attr in _OS_DESTRUCTIVE_ATTRS:
            return f"destructive Python operation detected: os.{attr}() via getattr"
        if module == "shutil" and attr in _SHUTIL_DESTRUCTIVE_ATTRS:
            return f"destructive Python operation detected: shutil.{attr}() via getattr"
        if module == "os" and attr in ("system", "popen") and node.args:
            cmd_str = _eval_const_str(node.args[0], frozenset(self.compile_aliases))
            if cmd_str and _SHELL_DELETE_RE.search(cmd_str):
                return (
                    f"destructive Python operation detected: os.{attr} "
                    "with delete command via getattr"
                )
        if module == "subprocess" and attr in _SUBPROCESS_CALL_NAMES and node.args:
            if self._subprocess_argv_removes(node.args[0]):
                return (
                    "destructive Python operation detected: "
                    "subprocess invoking delete command via getattr"
                )
        return None

    def _subprocess_argv_removes(self, first_arg: ast.expr) -> bool:
        """True when a subprocess argv (list, tuple, or string form) invokes delete commands."""
        aliases = frozenset(self.compile_aliases)
        if isinstance(first_arg, (ast.List, ast.Tuple)):
            parts = [_eval_const_str(elt, aliases) for elt in first_arg.elts]
            evaluated = [p for p in parts if p is not None]
            if not evaluated:
                return False
            idx = 0
            while idx < len(evaluated):
                token = evaluated[idx].strip()
                base_cmd = os.path.basename(token).lower()
                if base_cmd in _PREFIX_COMMANDS:
                    idx += 1
                    flags_with_arg = _PREFIX_FLAGS_WITH_ARG.get(base_cmd, frozenset())
                    while idx < len(evaluated):
                        arg = evaluated[idx].strip()
                        if arg == "--":
                            idx += 1
                            break
                        takes_value = arg in flags_with_arg or (
                            base_cmd in _POWERSHELL_COMMANDS
                            and arg.startswith(("-", "/"))
                            and _powershell_flag_takes_value(arg)
                        )
                        if takes_value:
                            idx += 2 if idx + 1 < len(evaluated) else 1
                            continue
                        if arg.startswith("-") or arg.startswith("/"):
                            idx += 1
                            continue
                        if base_cmd == "env" and "=" in arg and not arg.startswith("="):
                            idx += 1
                            continue
                        break
                    if base_cmd == "timeout" and idx < len(evaluated):
                        idx += 1
                    continue
                break

            if idx < len(evaluated) and evaluated[idx].strip() == "--":
                idx += 1

            if idx < len(evaluated):
                target = evaluated[idx].lower().strip()
                if target in _SHELL_DELETE_CMDS or _SHELL_DELETE_RE.search(evaluated[idx]):
                    return True
            return False
        cmd_str = _eval_const_str(first_arg, aliases)
        return bool(cmd_str and _SHELL_DELETE_RE.search(cmd_str))


def _check_code_destructive(code: str) -> str | None:
    """Return a human-readable warning if *code* triggers a destructive pattern, else None."""
    for pattern, label in _DESTRUCTIVE_PY_PATTERNS:
        if re.search(pattern, code):
            return f"destructive Python operation detected: {label}"

    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None

    visitor = _DestructiveCodeVisitor()
    visitor.visit(tree)
    return visitor.warning


_CODE_SENSITIVE_READ_TOKENS = (
    "open(",
    ".open(",
    ".read_text(",
    ".read_bytes(",
    "listdir(",
    "scandir(",
    "walk(",
    ".glob(",
    ".rglob(",
    "copyfile(",
    "copy2(",
    "copy(",
    "subprocess.",
    "os.system(",
    "os.popen(",
)
#: Tokens that mean the code walks a directory tree, so naming a directory
#: that is an ancestor of a protected one reads every protected file under it
#: (WAL-01), the ``execute_code`` twin of a shell ``cp -r``/``tar``.
_CODE_RECURSIVE_READ_TOKENS = (
    "walk(",
    ".rglob(",
    "copytree(",
    "make_archive(",
    "iterdir(",
    "scandir(",
)
_CODE_NETWORK_TOKENS = (
    "httpx.",
    "requests.",
    "urllib.request",
    "http.client",
    "socket.",
    ".post(",
    ".put(",
    ".patch(",
)


def _iter_code_string_literals(code: str) -> list[str]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return re.findall(r"""["']([^"']{1,500})["']""", code)

    values: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            values.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    parts.append(value.value)
            if parts:
                values.append("".join(parts))
    return values


def _check_code_sensitive_access(code: str) -> tuple[str, str] | None:
    """Return (reason, marker) if Python code is trying to touch sensitive data."""
    lowered = code.lower()
    has_read_or_shell = any(token in lowered for token in _CODE_SENSITIVE_READ_TOKENS)

    ctx = current_tool_context.get()
    workspace = ctx.workspace_dir if ctx is not None else None

    from agentos.sandbox.sensitive_paths import (
        recursive_read_ancestor_marker,
        sensitive_path_in_text,
        sensitive_path_marker,
    )

    has_recursive_read = any(token in lowered for token in _CODE_RECURSIVE_READ_TOKENS)

    for literal in _iter_code_string_literals(code):
        marker = sensitive_path_marker(literal, workspace=workspace) or sensitive_path_in_text(
            literal,
            workspace=workspace,
        )
        path_like_literal = literal.strip().startswith(("/", "~", "."))
        if marker is not None and (has_read_or_shell or path_like_literal):
            return "sensitive_path", marker
        # A recursive read whose argument is the parent of a protected dir
        # (``copytree('~/.agentos', …)``) descends into the vault/keystores.
        if has_recursive_read:
            ancestor = recursive_read_ancestor_marker(literal)
            if ancestor is not None:
                return "sensitive_path", ancestor

    from agentos.tools.builtin.web import _sensitive_body_marker, _sensitive_url_marker

    has_network = any(token in lowered for token in _CODE_NETWORK_TOKENS)
    if has_network:
        for literal in _iter_code_string_literals(code):
            marker = _sensitive_url_marker(literal)
            if marker is not None:
                return "sensitive_payload", marker
        marker = _sensitive_body_marker(code)
        if marker is not None:
            return "sensitive_payload", marker

    return None


_MAX_TIMEOUT = 120
_DEFAULT_TIMEOUT = 30
_MAX_OUTPUT_CHARS = 50_000
# Bytes read per pipe while the code runs; the rest is counted, not held. Room
# for _MAX_OUTPUT_CHARS of 4-byte characters plus a margin, so the redaction
# below still sees a credential that straddles the character cap whole.
_MAX_OUTPUT_BYTES = _MAX_OUTPUT_CHARS * 4 + 4096
_SANDBOX_PYTHON_CANDIDATES: tuple[Path, ...] = (
    Path("/usr/bin/python3"),
    Path("/bin/python3"),
    Path("/usr/bin/python"),
    Path("/bin/python"),
)

# Only these env vars are forwarded to the sandbox subprocess.
# Secrets (API keys, tokens) are explicitly excluded.
_SAFE_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "USER",
        "SHELL",
        "TERM",
        "PYTHONPATH",
    }
)


def _build_safe_env() -> dict[str, str]:
    """Return the sandbox environment: the safe base plus skill declarations.

    The allowlist above is what any code can see. A skill that declares
    ``metadata.requires.env`` adds its own names on top for the session that
    loaded it — that is the supported way for a skill to reach a third-party
    API from sandboxed code, and it is why the guard on the way out no longer
    has to guess whether a payload is a credential. A skill AgentOS did not
    ship is refused AgentOS's own credentials at registration, so this cannot
    widen past them.
    """
    from agentos.tools.env_passthrough import is_env_passthrough

    return {
        key: value
        for key, value in os.environ.items()
        if key in _SAFE_ENV_KEYS or is_env_passthrough(key)
    }


def _cap_output(text: str, dropped: int) -> str:
    """Cut *text* to ``_MAX_OUTPUT_CHARS``, marker included, if anything is missing.

    ``dropped`` is what the reader already discarded past ``_MAX_OUTPUT_BYTES``.
    """
    if len(text) <= _MAX_OUTPUT_CHARS and not dropped:
        return text
    kept = text[: _MAX_OUTPUT_CHARS - 100]
    more = len(text[len(kept) :].encode("utf-8")) + dropped
    return kept + truncation_marker(len(kept.encode("utf-8")), more)


def _execution_result_json(
    *,
    returncode: int,
    stdout: str,
    stderr: str,
    timed_out: bool,
    elapsed_ms: int,
    stdout_dropped: int = 0,
    stderr_dropped: int = 0,
) -> str:
    # Redact secrets from captured output before it reaches the model.
    # shell.py does this on every output surface; execute_code must match the
    # same egress policy (see redact.redact_terminal_output). A script that
    # prints os.environ / a credential file would otherwise leak it raw.
    #
    # Redact BEFORE truncating: a credential straddling the output cap would
    # otherwise be cut in half first, and the surviving prefix no longer
    # matches the shape pattern, leaking a partial key.
    #
    # code_file=False is a deliberate divergence from redact_terminal_output,
    # which passes code_file=not assignments (assignment pass only for env
    # dumps / credential-file reads). execute_code output is arbitrary script
    # output that routinely prints os.environ and credential files, so the
    # assignment pass must run unconditionally here. The cost is that
    # `api_key=*** in printed source becomes `api_key=*** — acceptable
    # for a code-execution surface where real secrets are the norm.
    from agentos.redact import redact_sensitive_text

    redacted_stdout = redact_sensitive_text(stdout, force=True, code_file=False)
    redacted_stderr = redact_sensitive_text(stderr, force=True, code_file=False)
    return json.dumps(
        {
            "exit_code": returncode,
            "stdout": _cap_output(
                redacted_stdout if redacted_stdout is not None else stdout, stdout_dropped
            ),
            "stderr": _cap_output(
                redacted_stderr if redacted_stderr is not None else stderr, stderr_dropped
            ),
            "timed_out": timed_out,
            "elapsed_ms": elapsed_ms,
        },
        ensure_ascii=False,
    )


def _append_code_exec_sandbox_network_hint(*, stdout: str, stderr: str) -> str:
    from agentos.tools.builtin.shell import (
        _SANDBOX_NETWORK_HINT,
        _append_sandbox_network_hint,
        _looks_like_sandbox_network_failure,
    )

    if not _looks_like_sandbox_network_failure(stdout + "\n" + stderr):
        return stderr
    if stderr:
        return _append_sandbox_network_hint(stderr, force=True)
    return _SANDBOX_NETWORK_HINT


@functools.lru_cache(maxsize=1)
def _floor_guard_source() -> str | None:
    """The run-time floor guard's source (``code_exec_guard``), or ``None`` if unreadable."""
    try:
        from importlib import resources

        return (
            resources.files("agentos.tools.builtin")
            .joinpath("code_exec_guard.py")
            .read_text(encoding="utf-8")
        )
    except (OSError, ModuleNotFoundError, UnicodeDecodeError):
        log.warning("code_exec.floor_guard_source_unreadable", exc_info=True)
        return None


def _floor_guard_path() -> str | None:
    """Where the guard's source is on disk, when it is a plain file."""
    from agentos.tools.builtin import code_exec_guard

    path = getattr(code_exec_guard, "__file__", None)
    return path if path and path.endswith(".py") and os.path.isfile(path) else None


def _interpreter_argv(python_bin: str, code: str) -> tuple[str, ...]:
    """The command line that runs *code*: under the run-time floor guard when it applies.

    The source scan (:func:`_check_code_sensitive_access`) cannot see a path
    the code builds while it runs. So the interpreter is started with a
    one-line loader as its ``-c`` program and the guard's source, the floor
    and the code as arguments; the guard installs an audit hook and then runs
    the code as ``__main__`` (see ``code_exec_guard``: it is a second line,
    not a sandbox). It has its own source as an argument so that it can hand
    it to the Python programs the code starts. The floor is this process's
    own, read now (``sensitive_paths.floor_runtime_spec``), in every
    permission mode. With ``AGENTOS_SENSITIVE_PATHS_DISABLED`` the code runs
    as it always did.
    """
    from agentos.sandbox.sensitive_paths import floor_runtime_spec
    from agentos.tools.builtin.code_exec_guard import LOADER

    spec = floor_runtime_spec()
    if spec is None:
        return (python_bin, "-c", code)
    if os.name == "nt":
        # A Windows command line holds about 32k characters: the guard's source
        # would take half of it from the code, so it is started by path there.
        guard_path = _floor_guard_path()
        if guard_path is not None:
            return (python_bin, guard_path, json.dumps(spec), code)
    guard = _floor_guard_source()
    if guard is None:
        return (python_bin, "-c", code)
    return (python_bin, "-c", LOADER, guard, json.dumps(spec), code)


def _resolve_python_bin(*, sandbox_enabled: bool) -> str:
    """Resolve a Python executable that is visible from the execution mode."""
    if sandbox_enabled:
        # The bubblewrap backend exposes host /usr and /bin inside the sandbox,
        # but not the caller's project venv. `uv run` commonly puts
        # .venv/bin/python3 first on PATH, which is invisible after isolation.
        for candidate in _SANDBOX_PYTHON_CANDIDATES:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    else:
        current_python = Path(sys.executable)
        if current_python.is_file():
            return str(current_python)

    python_bin = shutil.which("python3") or shutil.which("python")
    if python_bin is None:
        raise ToolError("Python interpreter not found on PATH")
    return python_bin


async def _run_host_python(
    python_bin: str,
    code: str,
    workdir: Path,
    env: dict[str, str],
    timeout: float,
    start_ns: int,
) -> str:
    """Run *code* on the host and return the execution-result JSON.

    The interpreter leads a session of its own (a process group on Windows),
    so a timeout or a cancelled call stops it and everything it started: the
    same tree kill ``exec_command`` uses. The pipes are read in tasks of their
    own and abandoned shortly after the kill, so a grandchild that inherited
    them and outlived the group (it called ``setsid``) cannot hold the
    return until it exits.
    """
    from agentos.tools.builtin.shell import _terminate_exec_process_tree

    kwargs: dict[str, Any] = {}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if creationflags:
            kwargs["creationflags"] = creationflags
    try:
        proc = await asyncio.create_subprocess_exec(
            *_interpreter_argv(python_bin, code),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(workdir),
            env=env,
            **kwargs,
        )
        collected = await collect(
            proc,
            timeout=timeout,
            terminate=_terminate_exec_process_tree,
            cap=_MAX_OUTPUT_BYTES,
        )
    except Exception as exc:
        return _execution_result_json(
            returncode=-1,
            stdout="",
            stderr=f"Execution error: {exc}",
            timed_out=False,
            elapsed_ms=0,
        )
    elapsed_ms = (time.monotonic_ns() - start_ns) // 1_000_000
    stdout = collected.stdout.text()
    stderr = collected.stderr.text()
    if collected.incomplete:
        # Finished on its own; a process it started kept the pipes open.
        stderr = f"{stderr}\n{INCOMPLETE_NOTE}" if stderr else INCOMPLETE_NOTE
    if collected.timed_out:
        notice = f"Execution timed out after {timeout}s"
        return _execution_result_json(
            returncode=-1,
            stdout=stdout,
            stderr=f"{stderr}\n{notice}" if stderr else notice,
            timed_out=True,
            elapsed_ms=elapsed_ms,
            stdout_dropped=collected.stdout.dropped,
            stderr_dropped=collected.stderr.dropped,
        )
    return _execution_result_json(
        returncode=proc.returncode if proc.returncode is not None else -1,
        stdout=stdout,
        stderr=stderr,
        timed_out=False,
        elapsed_ms=elapsed_ms,
        stdout_dropped=collected.stdout.dropped,
        stderr_dropped=collected.stderr.dropped,
    )


@tool(
    name="execute_code",
    description=(
        "Execute Python code in an isolated subprocess and return stdout/stderr. "
        "When an active workspace is configured, code runs with that workspace "
        "as cwd; otherwise each invocation runs in a fresh temporary directory. "
        "Use for calculations, data processing, and validation."
    ),
    params={
        "code": {
            "type": "string",
            "description": "Python code to execute.",
        },
        "timeout": {
            "type": "number",
            "description": (
                f"Execution timeout in seconds (1-{_MAX_TIMEOUT}, default {_DEFAULT_TIMEOUT})."
            ),
        },
        "approval_id": {
            "type": "string",
            "description": "Approval record to consume for destructive Python operations.",
        },
    },
    required=["code"],
)
async def execute_code(
    code: str,
    timeout: float = _DEFAULT_TIMEOUT,
    approval_id: str | None = None,
) -> str:
    if not code.strip():
        raise ToolError("Code must not be empty")

    from agentos.tools.authority import sandbox_requirement_unmet

    unmet = sandbox_requirement_unmet(current_tool_context.get())
    if unmet is not None:
        return json.dumps(
            {
                "status": "blocked",
                "reason": "sandbox_required",
                "tool": "execute_code",
                "message": f"execute_code blocked: {unmet}",
            },
            ensure_ascii=False,
        )

    from agentos.permission_modes import ActionClass, Verdict, decide
    from agentos.tools.builtin.shell import ASK_MODE_WARNING, _permission_mode

    # One lookup in the permission table (``agentos.permission_modes``):
    # code that names a protected path is ``secret``, destructive code is
    # ``irreversible``, anything else is an ordinary ``command``.
    mode = _permission_mode()
    action = ActionClass.COMMAND
    warning: str | None = None
    from agentos.sandbox.sensitive_paths import floor_only

    # AgentOS's own vault, operator proof and config first: refused in every mode.
    with floor_only():
        floor_access = _check_code_sensitive_access(code)
    on_floor = floor_access is not None and floor_access[0] != "sensitive_payload"
    sensitive_access = floor_access if on_floor else _check_code_sensitive_access(code)
    secret_verdict = decide(ActionClass.PROTECTED if on_floor else ActionClass.SECRET, mode)
    if sensitive_access is not None and secret_verdict is not Verdict.ALLOW:
        reason, marker = sensitive_access
        if reason == "sensitive_payload":
            from agentos.tools.builtin.web import _sensitive_body_block

            return _sensitive_body_block("execute_code", marker)

        if secret_verdict is Verdict.DENY:
            from agentos.sandbox.sensitive_paths import build_block_envelope

            return json.dumps(
                build_block_envelope(
                    "execute_code <python>",
                    marker,
                    tool_name="execute_code",
                ),
                ensure_ascii=False,
            )
        action = ActionClass.SECRET
        warning = f"touches a protected path: {marker}"

    # Destructive-Python gate — mirrors the shell warnlist approval flow.
    destructive = _check_code_destructive(code)
    if destructive is not None and action is not ActionClass.SECRET:
        action = ActionClass.IRREVERSIBLE
        warning = destructive
    if decide(action, mode) is not Verdict.ALLOW:
        if warning is None:
            warning = ASK_MODE_WARNING
        from agentos.tools.builtin.shell import (
            _approval_elevation_state,
            _check_exec_approval,
            _restore_approval_elevation,
        )

        prior_elevation = _approval_elevation_state()
        approval_response: dict[str, object] | None = None
        approval_granted = False
        try:
            approval_response = await _check_exec_approval(
                tool_name="execute_code",
                # The full script, not a prefix: the approval record stored
                # and rendered to the human is params["command"], and a
                # truncated payload showed a reviewer only the (often
                # harmless-looking) first 200 characters — imports, a
                # docstring — never the destructive statement further down
                # that actually triggered the prompt. Approval exists for
                # informed consent, which a truncated payload cannot give.
                command=code,
                workdir=None,
                warning=warning,
                approval_id=approval_id,
                background=False,
                action=action,
            )
            approval_granted = approval_response is None and _approval_elevation_state()
        finally:
            if not approval_granted:
                _restore_approval_elevation(prior_elevation)
        if approval_response is not None:
            return json.dumps(approval_response)

    timeout = max(1.0, min(float(timeout), _MAX_TIMEOUT))

    ctx = current_tool_context.get()
    runtime = get_runtime()
    sandbox_enabled = bool(runtime is not None and runtime.effective.sandbox_enabled)
    python_bin = _resolve_python_bin(sandbox_enabled=sandbox_enabled)
    workspace = (
        Path(ctx.workspace_dir).expanduser().resolve() if ctx and ctx.workspace_dir else None
    )
    cleanup_dir: str | None = None
    if workspace is not None:
        workspace.mkdir(parents=True, exist_ok=True)
        workdir_path = workspace
    elif runtime is not None and runtime.effective.sandbox_enabled:
        workdir_path = runtime.workspace.expanduser().resolve()
        workdir_path.mkdir(parents=True, exist_ok=True)
    else:
        workdir = tempfile.mkdtemp(prefix="agentos_exec_")
        workdir_path = Path(workdir)
        cleanup_dir = workdir
    # Every exit from here on has to drop the ephemeral workdir. The
    # sandbox branch below returns early on denial, backend failure,
    # escalation denial, timeout and error, and each of those used to skip
    # the cleanup that only guarded the non-sandbox path.
    #
    # The interpreter is the agent's code, like an exec_command shell: while
    # it runs, a new gateway connection that cannot prove more is the agent's
    # and the on-disk operator file proves nothing (gateway.agent_surface).
    from agentos.gateway.agent_surface import get_agent_surface

    window = get_agent_surface().begin_window(ctx.session_key if ctx is not None else None)
    try:
        start_ns = time.monotonic_ns()

        safe_env = _build_safe_env()
        if ctx is not None:
            # As ``exec_command`` does: the window says only that some agent
            # command runs, so the code (and the CLI it may start) presents a
            # token this gateway minted, which names this session.
            from agentos.gateway.agent_surface import AGENT_TOKEN_ENV
            from agentos.tools.authority import api_ceiling

            safe_env[AGENT_TOKEN_ENV] = get_agent_surface().mint_token(
                ctx.session_key, ctx.agent_id, api_ceiling=api_ceiling(ctx)
            )

        from agentos.tools.builtin.shell import _elevated_mode

        elevated_bypass = _elevated_mode() in ("on", "bypass", "full")
        if runtime is None or (runtime.effective.sandbox_enabled and not elevated_bypass):
            decision, _policy, request = await gate_action(
                action_kind="code.exec",
                argv=(python_bin, "-c", code),
                cwd=workdir_path,
                env=safe_env,
                # Chosen above, never by the model: it is the mount root.
                workspace_root=workdir_path,
            )
            if isinstance(decision, DenialResult):
                return json.dumps(decision.to_dict())
            backend_request = SandboxRequest(
                # What was judged above is the code; what runs adds the guard.
                argv=_interpreter_argv(python_bin, code),
                cwd=request.cwd,
                action_kind=request.action_kind,
                policy=request.policy,
                env=safe_env,
            )
            try:
                sandbox_result = await run_under_backend(backend_request, runtime=runtime)
            except Exception as exc:
                return _execution_result_json(
                    returncode=-1,
                    stdout="",
                    stderr=f"Execution error: {exc}",
                    timed_out=False,
                    elapsed_ms=0,
                )
            if sandbox_result.backend_notes:
                escalation = await escalate_backend_denial(
                    sandbox_result, request, _policy, runtime=runtime
                )
                if isinstance(escalation, DenialResult):
                    return json.dumps(escalation.to_dict())
                return await _run_host_python(
                    python_bin, code, workdir_path, safe_env, timeout, start_ns
                )
            elapsed_ms = (time.monotonic_ns() - start_ns) // 1_000_000
            stdout = sandbox_result.stdout
            stderr = sandbox_result.stderr
            stderr = _append_code_exec_sandbox_network_hint(stdout=stdout, stderr=stderr)
            return _execution_result_json(
                returncode=sandbox_result.returncode,
                stdout=stdout,
                stderr=stderr,
                timed_out=sandbox_result.timed_out,
                elapsed_ms=elapsed_ms,
            )

        return await _run_host_python(python_bin, code, workdir_path, safe_env, timeout, start_ns)
    finally:
        get_agent_surface().end_window(window)
        if cleanup_dir:
            shutil.rmtree(cleanup_dir, ignore_errors=True)
