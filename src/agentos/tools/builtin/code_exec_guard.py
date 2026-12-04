"""Run-time check of the protected floor inside ``execute_code``'s interpreter.

``execute_code`` scans the source text for AgentOS's own protected files (the
*floor* of ``agentos.sandbox.sensitive_paths``) before it runs the code. A scan
of the text cannot see a path the code builds while it runs
(``os.path.join(home, ".agentos", "wallets")``, a decoded string), and under
Bypass nothing else asks. So the tool starts the interpreter with a one-line
loader (:data:`LOADER`) that runs this file's source, handed over as an
argument with the floor and the model's code
(``python -c <loader> <this file> <floor JSON> <code>``; on Windows, where a
command line is short, ``python <path of this file> <floor JSON> <code>``). An
audit hook (``sys.addaudithook``, PEP 578) is installed first, then the code
runs as ``__main__``. The hook raises :class:`PermissionError` when a file
operation the interpreter reports targets a floor path, or deletes, moves or
copies a directory that contains one.

A path is compared three ways: as written, with symbolic links resolved, and
by the identity of the file it names (device and inode of the path and of each
directory above it). The last is what catches another spelling of the same
file: different letter case on a file system that ignores case, a second mount
point or macOS firmlink (``/System/Volumes/Data/Users/...``), a hard link to a
protected file.

The floor itself is not listed here, and neither are the programs whose
command lines are read (``sudo``, ``tar``, ``mv`` ...). The tool computes both
in the gateway process (``sensitive_paths.floor_runtime_spec``) and hands them
over as JSON; the shell scan in ``sensitive_paths`` reads a command line with
the functions defined below (:func:`unwrap_command`, :func:`command_operands`),
so the two checks use one list and one reading.

A Python program the code starts is checked as well: this process puts a
directory holding a ``sitecustomize`` module first on ``PYTHONPATH`` in its own
environment, and that module installs the same hook when a child interpreter
starts (``subprocess.run([sys.executable, ...])``, ``multiprocessing`` with the
``spawn`` or ``forkserver`` start method).

This is a second line behind the text scan, not a sandbox. It sees only what
CPython reports to audit hooks. It does not see:

* ``ctypes`` or a compiled extension calling the C library;
* a path opened relative to a directory descriptor (``os.open(name,
  dir_fd=...)``), ``os.stat`` and other metadata calls;
* a child interpreter started without the inherited environment or without
  ``site`` (``python -S``, ``-I`` or ``-E``, ``env={...}`` without
  ``PYTHONPATH``, a Python older than 3.8), and any program that is not
  Python: those are judged by their command line alone, in which a shell glob
  or a variable set inside the script is not expanded;
* a hard link to a file inside the vault that existed before the code ran
  (the vault directory and the protected files themselves are compared by
  identity; a file inside the vault under another name is not).

Code that sets out to defeat it can (the hook's data lives in the same process).

Only the standard library is used, and nothing newer than Python 3.8: under
the sandbox the interpreter is the system one, without AgentOS installed.
"""

from __future__ import annotations

import os
import sys
import time

#: The ``-c`` program ``execute_code`` starts: it runs this file's source,
#: which arrives as the first argument, under a name of its own. The compiled
#: code stays in ``_guard_code`` (for :func:`guard_children`).
LOADER = (
    "import sys;_guard_code=compile(sys.argv[1],'<agentos-floor-guard>','exec');exec(_guard_code)"
)

#: The name the model's code is compiled under (``python -c`` says ``<string>``,
#: which Python 3.13 resolves to the text of the ``-c`` program: the loader).
CODE_FILENAME = "<execute_code>"

_OPERATOR_CHARS = frozenset(";|&()<>\n")
_WORD_EDGE = " \t\r\n'\"`,;"

# ── reading a command line ───────────────────────────────────────────────────
#
# Shared with ``agentos.sandbox.sensitive_paths`` (the shell scan), which owns
# the tables these functions read. Pure functions of their arguments.

_MAX_WRAPPER_DEPTH = 8
_MAX_READINGS = 8
_MAX_SCRIPT_DEPTH = 4


def shell_words(text):
    """*text* split the way a POSIX shell would, operators as words of their own."""
    import shlex

    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        return list(lexer)
    except ValueError:
        return text.split()


def program_name(word):
    """The program a command word names: its last path component, lower-cased."""
    return word.replace("\\", "/").rpartition("/")[2].lower()


def is_assignment(word):
    """Whether *word* is a shell ``NAME=value``."""
    name, equals, _value = word.partition("=")
    return bool(equals) and name.isidentifier() and name.isascii()


def is_operator(word):
    return bool(word) and all(ch in _OPERATOR_CHARS for ch in word)


def split_commands(words):
    """The simple commands in *words*: the runs between shell operators."""
    commands = []
    current = []
    for word in words:
        if is_operator(word):
            if current:
                commands.append(current)
            current = []
        else:
            current.append(word)
    if current:
        commands.append(current)
    return commands


def _wrapper_readings(words, entry):
    """Where the command a wrapper runs may start: ``(index, directories, prefix, script)``.

    One reading when every option is known. An option the table does not list
    may or may not take the next word, so both readings are returned and the
    caller checks each: a floor path must not hide behind an unknown flag.
    ``None`` stands for "this is not a wrapper here" (``bash script.sh``).
    """
    values = entry.get("values", ())
    flags = entry.get("flags", ())
    lookup = entry.get("lookup", ())
    chdir = entry.get("chdir", ())
    split = entry.get("split", ())
    script_options = entry.get("script", ())
    readings = []
    pending = [(1, [], [], False)]
    while pending and len(readings) < _MAX_READINGS:
        index, directories, prefix, scripted = pending.pop()
        directories = list(directories)
        prefix = list(prefix)
        runs = True
        while runs and index < len(words):
            word = words[index]
            if word == "--":
                index += 1
                break
            if word == "-" or is_assignment(word):  # ``env - NAME=value command``
                index += 1
                continue
            if not word.startswith("-"):
                break
            index += 1
            long_option = word.startswith("--")
            if long_option:
                name, has_value, value = word.partition("=")
                options = [name]
            else:
                has_value, value = "", ""
                options = ["-" + ch for ch in word[1:]]
            for position, option in enumerate(options):
                if option in lookup:
                    # ``command -v rg``, ``sudo -l``: looks something up, runs nothing.
                    runs = False
                    break
                if option in script_options:
                    scripted = True
                    continue
                if option in values:
                    if not has_value:
                        attached = "" if long_option else word[position + 2 :]
                        if attached:
                            value = attached
                        elif index < len(words):
                            value = words[index]
                            index += 1
                    if value and option in chdir:
                        directories.append(value)
                    if value and option in split:
                        prefix.extend(shell_words(value))
                    break
                if option in flags or option[1:].isdigit() or has_value:
                    continue
                if position == len(options) - 1 and index < len(words):
                    pending.append((index + 1, list(directories), list(prefix), scripted))
        if not runs:
            continue
        if script_options and not scripted:
            readings.append(None)
            continue
        index += int(entry.get("positionals", 0))  # ``timeout DURATION command``
        if scripted:
            script = "word"
        elif entry.get("shell"):
            script = "rest"
        else:
            script = ""
        readings.append((index, directories, prefix, script))
    return readings


def unwrap_command(words, wrappers, _depth=0):
    """What *words* (one simple command) may run once wrapper programs are peeled off.

    ``sudo -u root rm -rf X`` runs ``rm -rf X``; so do ``nice -n 10``,
    ``timeout 10``, ``xargs`` and ``env NAME=value`` before it. *wrappers* maps
    a program to its options: ``values`` take the next word, ``flags`` do not,
    ``lookup`` mean nothing is run, ``chdir`` name a directory the command
    runs in, ``split`` hold a command line of their own (``env -S``),
    ``positionals`` are words the wrapper keeps (``timeout``'s duration),
    ``script`` options make the next word a shell script (``bash -c``) and
    ``shell`` says the rest is one (``watch``).

    Returns ``(command words, directories, script)`` triples: more than one
    when an option is ambiguous, none when nothing runs (``command -v rg``,
    bare ``env``). *script* is shell text to read as commands; the words are
    then empty.
    """
    if not words:
        return []
    entry = wrappers.get(program_name(words[0]))
    if entry is None or _depth >= _MAX_WRAPPER_DEPTH:
        return [(list(words), [], None)]
    out = []
    for reading in _wrapper_readings(words, entry):
        if reading is None:
            out.append((list(words), [], None))
            continue
        start, directories, prefix, script = reading
        rest = prefix + list(words[start:])
        while rest and is_assignment(rest[0]):
            del rest[0]
        if not rest:
            continue
        if script:
            out.append(([], directories, rest[0] if script == "word" else " ".join(rest)))
            continue
        for inner_words, inner_directories, inner_script in unwrap_command(
            rest, wrappers, _depth + 1
        ):
            out.append((inner_words, directories + inner_directories, inner_script))
        if len(out) >= _MAX_READINGS:
            break
    return out


def is_recursive(name, arguments, tables):
    """Whether program *name* with *arguments* walks or takes a directory tree."""
    if name in tables["always_recursive"] or name in tables["move"]:
        return True
    lower_r = name in tables["lower_r_recursive"]
    for word in arguments:
        if not word.startswith("-") or word in ("-", "--"):
            continue
        if word in tables["recursion_flags"]:
            return True
        if word.startswith("--"):
            continue
        cluster = word[1:]
        if "R" in cluster or (lower_r and "r" in cluster):
            return True
    return False


def command_operands(name, arguments, tables):
    """``(recursive, trees, directories)`` for program *name* run with *arguments*.

    *trees* are the operands a recursive program reads or takes whole (``.``
    when it names none: it then walks the directory it runs in);
    *directories* the values of an option that names the directory it works in
    (``tar -C DIR``), which relative operands are relative to. What a move
    leaves behind is not a tree it takes: the destination of ``mv`` (its last
    operand, or the value of ``-t``/``--target-directory``) is left out. A
    copy's destination stays in: a recursive copy into a directory writes
    every file under it.
    """
    recursive = is_recursive(name, arguments, tables)
    directory_options = tables["directory_options"] if name in tables["directory_programs"] else ()
    target_options = tables["target_options"] if name in tables["target_programs"] else ()
    moves = name in tables["move"]
    trees = []
    directories = []
    target = None
    options = True
    index = 0
    while index < len(arguments):
        word = arguments[index]
        index += 1
        if not options or not word.startswith("-") or word == "-":
            trees.append(word)
            continue
        if word == "--":
            options = False
            continue
        option, equals, value = word.partition("=")
        kind = None
        if word.startswith("--"):
            if option in directory_options:
                kind = "directory"
            elif option in target_options:
                kind = "target"
        else:
            equals = ""
            # ``-C DIR``, ``-CDIR``, and a cluster ending in the option (``-vt DIR``).
            for position in range(1, len(word)):
                short = "-" + word[position]
                if short in directory_options:
                    kind = "directory"
                elif short in target_options:
                    kind = "target"
                else:
                    continue
                value = word[position + 1 :]
                equals = "=" if value else ""
                break
        if kind is None:
            continue
        if not equals:
            if index >= len(arguments):
                continue
            value = arguments[index]
            index += 1
        if kind == "directory":
            directories.append(value)
        else:
            target = value
    if moves:
        if target is None and trees:
            trees.pop()  # ``mv notes.txt ~``: the last operand is where it goes
    elif target is not None:
        trees.append(target)
    elif not trees or (len(trees) == 1 and name in tables["pattern_first"]):
        # No path operand (``find``, ``rg TODO``): it walks the directory it runs in.
        trees.append(".")
    return recursive, trees, directories


# ── paths ────────────────────────────────────────────────────────────────────


def _fd_path(fd):
    """The directory an open descriptor names, or ``None`` when it cannot be told."""
    try:
        if sys.platform.startswith("linux"):
            return os.readlink(f"/proc/self/fd/{fd}")
        if sys.platform == "darwin":
            import fcntl

            raw = fcntl.fcntl(fd, getattr(fcntl, "F_GETPATH", 50), b"\0" * 1024)
            return os.fsdecode(raw.split(b"\0", 1)[0]) or None
    except Exception:
        return None
    return None


def _text(path):
    """*path* (``str``, ``bytes``, path-like or a descriptor) as text, or ``None``."""
    if isinstance(path, bool) or path is None:
        return None
    if isinstance(path, int):
        return _fd_path(path)
    try:
        value = os.fspath(path)
    except TypeError:
        return None
    if isinstance(value, bytes):
        value = os.fsdecode(value)
    return value or None


def _identity(path):
    """``(device, inode)`` of the file *path* names, or ``None`` when there is none."""
    try:
        status = os.stat(path)
    except (OSError, ValueError):
        return None
    return (status.st_dev, status.st_ino) if status.st_ino else None


def _is_config_copy(leaf, name):
    return leaf.startswith(name + ".backup.") or (
        leaf.startswith("." + name + ".") and leaf.endswith(".tmp")
    )


#: How long the identities of the floor's files are trusted before they are
#: read again (a config file is replaced, not rewritten, when it is saved).
_REFRESH_SECONDS = 1.0
_MAX_DEPTH = 64

_EMPTY_TABLES: dict = {
    "wrappers": {},
    "always_recursive": (),
    "lower_r_recursive": (),
    "move": (),
    "recursion_flags": (),
    "pattern_first": (),
    "directory_options": (),
    "directory_programs": (),
    "target_options": (),
    "target_programs": (),
    "change_directory": (),
}


class FloorGuard:
    """The floor, and the questions the audit hook asks of it.

    *spec* is what ``sensitive_paths.floor_runtime_spec`` returns: ``prefixes``
    (``[absolute path, marker]`` pairs: the path itself and everything under
    it), ``suffixes`` (file-name tails such as ``/unlock.key``), ``config_copies``
    (``[directory, name]`` of a protected config file, whose backup and staging
    copies count as the file), ``casefold`` (compare case-insensitively) and
    ``commands`` (the tables :func:`unwrap_command` and
    :func:`command_operands` read).
    """

    def __init__(self, spec):
        self._fold = bool(spec.get("casefold"))
        self._raw_prefixes = tuple((str(path), str(marker)) for path, marker in spec["prefixes"])
        self._prefixes = tuple((self._norm(path), marker) for path, marker in self._raw_prefixes)
        self._suffixes = tuple(self._norm(str(s)) for s in spec.get("suffixes", ()))
        self._raw_copies = tuple(
            (str(directory), str(name)) for directory, name in spec.get("config_copies", ())
        )
        self._copies = tuple(
            (self._norm(directory), self._norm(name)) for directory, name in self._raw_copies
        )
        tables = dict(_EMPTY_TABLES)
        tables.update(spec.get("commands") or {})
        self._tables = tables
        # Identities, read again every ``_REFRESH_SECONDS`` (``_refresh``).
        self._fresh_until = 0.0
        self._root_ids = {}  # a floor path -> marker
        self._above_ids = {}  # a directory above a floor path that exists -> marker
        self._child_names = {}  # parent directory -> {folded name of a floor path: marker}
        self._copy_dirs = {}  # a protected config's directory -> [(folded name, marker)]
        self._known = {}  # directory text -> (identity, marker), since the last refresh

    def _norm(self, text):
        text = text.replace("\\", "/")
        if len(text) > 1:
            text = text.rstrip("/") or "/"
        return text.casefold() if self._fold else text

    # -- by name -------------------------------------------------------------

    def _inside(self, candidate):
        for prefix, marker in self._prefixes:
            if candidate == prefix or candidate.startswith(prefix + "/"):
                return marker
        for suffix in self._suffixes:
            if candidate.endswith(suffix):
                return suffix
        if self._copies:
            parent, _, leaf = candidate.rpartition("/")
            for directory, name in self._copies:
                if parent == directory and _is_config_copy(leaf, name):
                    return directory + "/" + name
        return None

    def _contains(self, candidate):
        """Marker when *candidate* is a directory above a floor path that exists."""
        base = "" if candidate == "/" else candidate
        for (prefix, marker), (raw, _marker) in zip(self._prefixes, self._raw_prefixes):
            if prefix.startswith(base + "/") and os.path.lexists(raw):
                return marker
        return None

    # -- by identity ---------------------------------------------------------

    def _refresh(self):
        now = time.monotonic()
        if now < self._fresh_until:
            return
        seen = {}

        def identity(path):
            if path not in seen:
                seen[path] = _identity(path)
            return seen[path]

        roots, above, children, copies = {}, {}, {}, {}
        for raw, marker in self._raw_prefixes:
            parent, leaf = os.path.split(raw.rstrip("/\\") or raw)
            parent_id = identity(parent) if leaf else None
            if parent_id is not None:
                children.setdefault(parent_id, {}).setdefault(leaf.casefold(), marker)
            own = identity(raw)
            if own is None:
                continue
            roots.setdefault(own, marker)
            for _ in range(_MAX_DEPTH):
                found = identity(parent)
                if found is not None:
                    above.setdefault(found, marker)
                higher = os.path.dirname(parent)
                if higher == parent:
                    break
                parent = higher
        for directory, name in self._raw_copies:
            found = identity(directory)
            if found is not None:
                copies.setdefault(found, []).append((name.casefold(), directory + "/" + name))
        self._root_ids, self._above_ids = roots, above
        self._child_names, self._copy_dirs = children, copies
        self._known = {}
        self._fresh_until = now + _REFRESH_SECONDS

    def _directory_marker(self, directory, depth=0):
        """``(identity, marker)`` of a directory: the floor path it is or lies under.

        Remembered until the next refresh, so a file operation costs one
        ``stat`` of its own path and a lookup of its directory.
        """
        known = self._known.get(directory)
        if known is not None:
            return known
        own = _identity(directory)
        hit = self._root_ids.get(own) if own is not None else None
        if hit is None and depth < _MAX_DEPTH:
            parent, leaf = os.path.split(directory)
            if leaf and parent != directory:
                parent_id, hit = self._directory_marker(parent, depth + 1)
                if hit is None and parent_id is not None:
                    names = self._child_names.get(parent_id)
                    if names is not None:
                        hit = names.get(leaf.casefold())
        if own is not None:
            self._known[directory] = (own, hit)
        return own, hit

    def _identity_marker(self, path, tree):
        """The floor path *path* is, or lies under, whatever it is called.

        *path* has its symbolic links resolved. It and each directory above it
        are compared with the floor's files by device and inode, and a name in
        a directory that holds a floor path is compared without regard to case
        (which also covers a floor path that does not exist yet).
        """
        self._refresh()
        own = _identity(path)
        if own is not None:
            hit = self._root_ids.get(own)
            if hit is None and tree:
                hit = self._above_ids.get(own)
            if hit is not None:
                return hit
        parent, leaf = os.path.split(path)
        if not leaf or parent == path:
            return None
        parent_id, hit = self._directory_marker(parent)
        if hit is not None or parent_id is None:
            return hit
        names = self._child_names.get(parent_id)
        if names is not None:
            hit = names.get(leaf.casefold())
            if hit is not None:
                return hit
        copies = self._copy_dirs.get(parent_id)
        if copies is not None:
            folded = leaf.casefold()
            for name, marker in copies:
                if _is_config_copy(folded, name):
                    return marker
        return None

    def marker(self, path, tree=False, base=None):
        """The floor marker *path* hits, or ``None``.

        The path is taken as written, with symbolic links resolved, and by the
        identity of the file it names. *base* is the directory a relative path
        is relative to (default: the current one). With *tree* the operation
        takes a whole directory, so a directory that contains a floor path
        counts too.
        """
        text = _text(path)
        if text is None:
            return None
        if base is not None and not os.path.isabs(text):
            base_text = _text(base)
            if base_text is None:
                return None
            text = os.path.join(base_text, text)
        try:
            resolved = os.path.realpath(text)
            written = os.path.abspath(text)
        except (OSError, ValueError):
            return None
        for raw in (resolved, written) if written != resolved else (resolved,):
            candidate = self._norm(raw)
            hit = self._inside(candidate)
            if hit is None and tree:
                hit = self._contains(candidate)
            if hit is not None:
                return hit
        return self._identity_marker(resolved, tree)

    # -- command lines ------------------------------------------------------

    def _text_marker(self, text):
        """A floor path spelled out anywhere in *text* (a command line)."""
        haystack = text.replace("\\", "/")
        if self._fold:
            haystack = haystack.casefold()
        needles = [(prefix, marker, True) for prefix, marker in self._prefixes]
        needles.extend((suffix, suffix, False) for suffix in self._suffixes)
        for needle, marker, whole in needles:
            start = haystack.find(needle)
            while start != -1:
                end = start + len(needle)
                before = haystack[start - 1] if start else " "
                after = haystack[end] if end < len(haystack) else " "
                # ``/a/b`` inside ``/x/a/b`` or ``/a/bc`` is another path.
                if not (after.isalnum() or after == "_") and not (
                    whole and (before.isalnum() or before in "._-/~")
                ):
                    return marker
                start = haystack.find(needle, start + 1)
        return None

    def command_marker(self, parts, cwd=None):
        """The floor marker a command line names, or ``None``.

        *parts* are its arguments (or one shell string). Every word that could
        be a path is resolved against *cwd* like a file operation's; the
        operands of a program that walks or takes a directory tree (``rm -r``,
        ``cp -r``, ``tar``, ``find``, ``mv`` ...) are checked as trees, behind
        whatever wrappers start it (``sudo -u root``, ``timeout 10``).
        """
        strings = [p for p in (_text(part) for part in parts) if p]
        hit = self._text_marker(" ".join(strings))
        if hit is not None:
            return hit
        # An argument list is one command; an argument that is itself a script
        # (``bash -c "cd ~ && tar ..."``) is read as the commands inside it too.
        words = []
        scripts = []
        for string in strings:
            if len(strings) == 1:
                scripts.append(string)
                continue
            words.append(string)
            if any(ch.isspace() or ch in _OPERATOR_CHARS for ch in string):
                scripts.append(string)
        for script in scripts:
            words.append(";")
            words.extend(shell_words(script))
        return self._words_marker(words, cwd, 0)

    def _words_marker(self, words, cwd, depth):
        tables = self._tables
        for command in split_commands(words):
            if program_name(command[0]) in tables["change_directory"]:
                if len(command) > 1 and not command[1].startswith("-"):
                    target = _expand(command[1])
                    hit = self.marker(target, base=cwd)
                    if hit is not None:
                        return hit
                    # ``cd ~ && tar -cf a.tar .``: later words are relative to it.
                    cwd = os.path.join(_text(cwd) or os.getcwd(), target)
                continue
            for candidate, directories, script in unwrap_command(command, tables["wrappers"]):
                if script is None:
                    hit = self._simple_command_marker(candidate, directories, cwd)
                elif depth < _MAX_SCRIPT_DEPTH:
                    # ``bash -c '…'``, ``watch '…'``: a command line of its own.
                    base = cwd
                    for directory in directories:
                        base = os.path.join(_text(base) or os.getcwd(), _expand(directory))
                    hit = self._words_marker(shell_words(script), base, depth + 1)
                else:
                    hit = None
                if hit is not None:
                    return hit
        return None

    def _simple_command_marker(self, words, directories, cwd):
        tables = self._tables
        recursive, trees, option_directories = command_operands(
            program_name(words[0]), words[1:], tables
        )
        bases = [cwd]
        for directory in [*directories, *option_directories]:
            expanded = _expand(directory)
            if expanded:
                bases.append(os.path.join(_text(cwd) or os.getcwd(), expanded))
        checks = []
        for word in words:
            # The program's own word stays in: a bare path a shell would run is
            # a path too. ``--file=PATH`` names one after the ``=``.
            if word.startswith("-"):
                _option, equals, word = word.partition("=")
                if not equals:
                    continue
            checks.append((word, False))
        if recursive:
            checks.extend((tree, True) for tree in trees)
        for word, tree in checks:
            expanded = _expand(word)
            if not expanded:
                continue
            for base in bases if not os.path.isabs(expanded) else bases[:1]:
                hit = self.marker(expanded, tree=tree, base=base)
                if hit is not None:
                    return hit
        return None


def _expand(word):
    return os.path.expandvars(os.path.expanduser(word.strip(_WORD_EDGE)))


def _relative(args, path_index, fd_index):
    """``(path, base)`` for an event whose path may be relative to a ``dir_fd``."""
    fd = args[fd_index] if len(args) > fd_index else None
    # No ``dir_fd`` arrives as a negative number (``AT_FDCWD``), not as ``None``.
    given = isinstance(fd, int) and not isinstance(fd, bool) and fd >= 0
    return args[path_index], (fd if given else None)


def _sqlite_target(database):
    text = _text(database)
    if text is None or text == ":memory:" or text == "":
        return None
    if text.startswith("file:"):
        text = text[len("file:") :].split("?", 1)[0]
        while text.startswith("//"):
            text = text[1:]
    return text or None


def _file_targets(event, args):
    """``(path, tree, base)`` for each path a file event touches."""
    if event == "open":
        return [(args[0], False, None)]
    if event in ("os.scandir", "os.listdir"):
        return [(args[0] if args and args[0] is not None else ".", False, None)]
    if event in ("os.remove", "os.mkdir", "os.chmod", "os.chown", "os.utime"):
        path, base = _relative(args, 0, len(args) - 1)
        return [(path, False, base)]
    if event in ("os.rmdir", "shutil.rmtree"):
        path, base = _relative(args, 0, 1)
        return [(path, True, base)]
    if event in (
        "os.truncate", "os.chflags", "os.getxattr", "os.setxattr", "os.removexattr",
        "os.listxattr",
    ):  # fmt: skip
        return [(args[0], False, None)]
    if event == "os.rename":
        source, source_base = _relative(args, 0, 2)
        target, target_base = _relative(args, 1, 3)
        return [(source, True, source_base), (target, False, target_base)]
    if event == "os.link":
        source, source_base = _relative(args, 0, 2)
        target, target_base = _relative(args, 1, 3)
        return [(source, False, source_base), (target, False, target_base)]
    if event == "os.symlink":
        link, base = _relative(args, 1, 2)
        link_text = _text(link)
        # A relative target is relative to the directory the link lives in.
        where = os.path.dirname(link_text) if link_text and base is None else None
        return [(args[0], False, where or None), (link, False, base)]
    if event in ("shutil.copytree", "shutil.move"):
        return [(args[0], True, None), (args[1], False, None)]
    if event in ("shutil.copyfile", "shutil.copymode", "shutil.copystat"):
        return [(args[0], False, None), (args[1], False, None)]
    if event == "shutil.make_archive":
        root = args[2] if len(args) > 2 and args[2] is not None else "."
        return [(args[0], False, None), (root, True, None)]
    if event == "shutil.unpack_archive":
        return [(args[0], False, None), (args[1] if args[1] is not None else ".", False, None)]
    if event == "sqlite3.connect":
        return [(_sqlite_target(args[0]), False, None)]
    return []


_FILE_EVENTS = frozenset(
    {
        "open", "os.scandir", "os.listdir", "os.remove", "os.mkdir", "os.chmod", "os.chown",
        "os.utime", "os.chflags", "os.rmdir", "shutil.rmtree", "os.truncate", "os.getxattr",
        "os.setxattr", "os.removexattr", "os.listxattr", "os.rename", "os.link", "os.symlink",
        "shutil.copytree", "shutil.move", "shutil.copyfile", "shutil.copymode",
        "shutil.copystat", "shutil.make_archive", "shutil.unpack_archive", "sqlite3.connect",
    }
)  # fmt: skip


def _command_parts(event, args):
    """``(parts, cwd)`` of the command line a process event starts, or ``None``."""
    if event == "subprocess.Popen":
        executable, argv, cwd = args[0], args[1], args[2]
    elif event == "os.system":
        executable, argv, cwd = None, args[0], None
    elif event in ("os.exec", "os.posix_spawn"):
        executable, argv, cwd = args[0], args[1], None
    elif event == "os.spawn":
        executable, argv, cwd = args[1], args[2], None
    elif event == "os.startfile":
        executable, argv, cwd = args[0], (), None
    elif event == "pty.spawn":
        executable, argv, cwd = None, args[0], None
    else:
        return None
    if isinstance(argv, (str, bytes)) or hasattr(argv, "__fspath__"):
        parts = [argv]
    else:
        try:
            parts = list(argv or ())
        except TypeError:
            parts = []
    if executable is not None:
        parts.insert(0, executable)
    return parts, cwd


_COMMAND_EVENTS = frozenset(
    {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile",
     "pty.spawn"}
)  # fmt: skip


def blocked_message(event, marker):
    return (
        f"AgentOS protected path: {marker} is off limits to execute_code in every permission "
        f"mode (refused: {event}). The wallet vault, operator secret, trading ledger, approval "
        "queue and AgentOS config are never readable or writable from code the agent runs; "
        "use the AgentOS tools for wallets and trading instead."
    )


def make_hook(guard):
    """The audit hook for *guard*: fast for every event that names no file."""
    file_events = _FILE_EVENTS
    command_events = _COMMAND_EVENTS

    def hook(event, args):
        if event in file_events:
            hit = None
            try:
                for path, tree, base in _file_targets(event, args):
                    hit = guard.marker(path, tree=tree, base=base)
                    if hit is not None:
                        break
            except Exception:
                # A shape this check does not know must not break the code that
                # runs: the text scan and the tool's other gates still apply.
                return
            if hit is not None:
                raise PermissionError(blocked_message(event, hit))
        elif event in command_events:
            hit = None
            try:
                command = _command_parts(event, args)
                if command is not None:
                    hit = guard.command_marker(command[0], cwd=command[1])
            except Exception:
                return
            if hit is not None:
                raise PermissionError(blocked_message(event, hit))

    return hook


def install(spec):
    """Install the floor hook for *spec* in this interpreter. It cannot be removed."""
    sys.addaudithook(make_hook(FloorGuard(spec)))


# ── Python programs the code starts ──────────────────────────────────────────

_CHILD_GUARD = "_agentos_floor_guard"
_CHILD_SPEC = "_agentos_floor_spec"
_CHILD_PARENT = "agentos-floor"
_STALE_SECONDS = 24 * 3600.0

#: Imported by ``site`` when a child interpreter starts (it is first on
#: ``PYTHONPATH``): installs the hook, then runs the ``sitecustomize`` this one
#: shadows, if the installation has one.
_SITECUSTOMIZE = '''\
"""Installed by AgentOS ``execute_code``: a Python program the code starts
checks AgentOS's protected files too. See ``agentos.tools.builtin.code_exec_guard``."""
import os as _os
import sys as _sys

try:
    import _agentos_floor_guard as _guard
    import _agentos_floor_spec as _spec

    _guard.install(_spec.SPEC)
except Exception:
    pass


def _chain():
    here = _os.path.dirname(_os.path.realpath(__file__))
    rest = [p for p in _sys.path if _os.path.realpath(p or ".") != here]
    from importlib.machinery import PathFinder

    found = PathFinder.find_spec(__name__, rest)
    if found is None or found.loader is None:
        return
    if found.origin and _os.path.realpath(found.origin) == _os.path.realpath(__file__):
        return
    from importlib.util import module_from_spec

    module = module_from_spec(found)
    _sys.modules[__name__] = module
    found.loader.exec_module(module)


try:
    _chain()
except Exception:
    pass
'''


def _temp_root():
    for name in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(name)
        if value and os.path.isdir(value):
            return value
    return "/tmp" if os.name == "posix" else None


def _remove_tree(path):
    """Delete a directory this module made (two levels at most), quietly."""
    try:
        for entry in os.listdir(path):
            inner = os.path.join(path, entry)
            if os.path.isdir(inner) and not os.path.islink(inner):
                for leaf in os.listdir(inner):
                    os.remove(os.path.join(inner, leaf))
                os.rmdir(inner)
            else:
                os.remove(inner)
        os.rmdir(path)
    except OSError:
        pass


def _sweep(parent, keep):
    """Remove what a run that was killed left under *parent*."""
    now = time.time()
    for entry in os.listdir(parent):
        path = os.path.join(parent, entry)
        if path == keep:
            continue
        pid = entry.split("-", 1)[0]
        gone = False
        if os.name == "posix" and pid.isdigit():
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                gone = True
            except OSError:
                pass
        try:
            gone = gone or now - os.lstat(path).st_mtime > _STALE_SECONDS
        except OSError:
            continue
        if gone:
            _remove_tree(path)


def _write_bytecode(path, code):
    """Leave *code* (this file, compiled) where the import of *path* looks for it.

    A child interpreter then loads the guard instead of compiling it: a few
    milliseconds at each start. Without it the child compiles the source.
    """
    import marshal

    external = sys.modules.get("_frozen_importlib_external")
    if external is None:
        return
    status = os.stat(path)
    header = external.MAGIC_NUMBER + b"\0\0\0\0"
    header += (int(status.st_mtime) & 0xFFFFFFFF).to_bytes(4, "little")
    header += (status.st_size & 0xFFFFFFFF).to_bytes(4, "little")
    cached = external.cache_from_source(path)
    if os.path.dirname(os.path.dirname(cached)) != os.path.dirname(path):
        return  # ``sys.pycache_prefix``: not a directory of ours
    os.mkdir(os.path.dirname(cached), 0o700)
    with open(cached, "wb") as handle:
        handle.write(header + marshal.dumps(code))


def guard_children(source, spec, code=None):
    """Make a Python program this process starts install the same hook.

    Writes a directory of its own (``sitecustomize``, this file's *source*,
    its compiled *code* when given, and *spec*) and puts it first on
    ``PYTHONPATH`` in this process's environment, which its children inherit.
    Best effort: where no directory can be made (a read-only sandbox) the
    children run unchecked, as before. Returns the directory, or ``None``.
    """
    root = _temp_root()
    if root is None:
        return None
    uid = os.getuid() if hasattr(os, "getuid") else 0
    parent = os.path.join(root, f"{_CHILD_PARENT}-{uid}")
    try:
        try:
            os.mkdir(parent, 0o700)
        except FileExistsError:
            pass
        status = os.lstat(parent)
        if not os.path.isdir(parent) or os.path.islink(parent):
            return None
        if os.name == "posix" and (status.st_uid != uid or status.st_mode & 0o022):
            return None  # someone else's directory: nothing of ours goes on the path
        owner = os.getpid()
        directory = os.path.join(parent, f"{owner}-{os.urandom(8).hex()}")
        os.mkdir(directory, 0o700)
        files = (
            ("sitecustomize.py", _SITECUSTOMIZE),
            (_CHILD_GUARD + ".py", source),
            (_CHILD_SPEC + ".py", f"SPEC = {spec!r}\n"),
        )
        for name, text in files:
            with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
                handle.write(text)
    except OSError:
        return None
    if code is not None:
        try:
            _write_bytecode(os.path.join(directory, _CHILD_GUARD + ".py"), code)
        except Exception:
            pass
    existing = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = directory + (os.pathsep + existing if existing else "")

    def cleanup():
        if os.getpid() == owner:  # not a fork of this process that exits first
            _remove_tree(directory)

    import atexit

    atexit.register(cleanup)
    try:
        _sweep(parent, directory)
    except OSError:
        pass
    return directory


def _run_main():
    """Install the hook, then run the model's code as ``__main__``.

    Started as ``python -c LOADER <this file> <floor> <code>`` or as
    ``python <path of this file> <floor> <code>``.
    """
    import json
    import types

    own = None
    if sys.argv[0] == "-c":
        own, raw, source = sys.argv[1], sys.argv[2], sys.argv[3]
        del sys.argv[1:4]
    else:
        raw, source = sys.argv[1], sys.argv[2]
        try:
            with open(sys.argv[0], encoding="utf-8") as handle:
                own = handle.read()
        except OSError:
            pass
        # What the code sees is what ``python -c <code>`` gives it, also when
        # this file was started by path (Windows, where a command line is short).
        del sys.argv[1:3]
        here = os.path.dirname(os.path.realpath(sys.argv[0]))
        if sys.path and os.path.realpath(sys.path[0] or os.getcwd()) == here:
            sys.path[0] = ""
        sys.argv[0] = "-c"
    spec = json.loads(raw)
    if own is not None:
        try:
            guard_children(own, spec, globals().get("_guard_code"))
        except Exception:
            pass
    install(spec)
    # The code gets a ``__main__`` of its own, as ``python -c`` gives it; this
    # module's names stay out of its globals.
    main = types.ModuleType("__main__")
    guard_module = sys.modules.get("__main__")
    if guard_module is not None:
        # Kept alive under another name: the hook's functions live in it.
        sys.modules["_agentos_exec_guard"] = guard_module
    sys.modules["__main__"] = main
    try:
        _register_source(source)
    except Exception:
        pass
    try:
        # ``dont_inherit``: this file's ``from __future__ import annotations``
        # must not turn the code's annotations into strings.
        code = compile(source, CODE_FILENAME, "exec", flags=0, dont_inherit=True)
        exec(code, main.__dict__)
    except SystemExit:
        raise
    except BaseException as exc:
        # Report it as ``python -c`` would: without this file's own frame.
        traceback = exc.__traceback__.tb_next if exc.__traceback__ is not None else None
        if isinstance(exc, KeyboardInterrupt):
            raise
        _report(exc.with_traceback(traceback))
        sys.exit(1)


def _register_source(source):
    """Let a traceback show the lines of the model's code (it is no file)."""
    import linecache

    lines = source.splitlines(True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    linecache.cache[CODE_FILENAME] = (len(source), None, lines, CODE_FILENAME)


def _report(exc):
    """Print an uncaught exception as the interpreter would at exit."""
    if sys.excepthook is not sys.__excepthook__:
        sys.excepthook(type(exc), exc, exc.__traceback__)
        return
    try:
        # Before Python 3.13 the interpreter's own printer reads source lines
        # from files only; ``traceback`` reads them from ``linecache``.
        import traceback

        traceback.print_exception(type(exc), exc, exc.__traceback__)
    except Exception:
        sys.__excepthook__(type(exc), exc, exc.__traceback__)


if __name__ == "__main__":
    _run_main()
