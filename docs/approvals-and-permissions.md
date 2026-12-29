# Approvals and Permissions

Approvals and permissions control how AgentOS tools are allowed to act.
They matter most when an agent can write files, run shell commands, publish
artifacts, post into channels, or call external services.

Use this page before running unattended automation or giving a channel-connected
agent broad tool access.

AgentOS has one owner: you. There are no separate kinds of user; it only
tells apart requests that came from you directly (your own chat, the console or
desktop app you unlocked, your terminal, or a direct message from a sender you listed
in a channel's `setup_approvers`) from input that did not: other agents and
subagents, scheduled jobs, other members of a group chat, and content the agent read
(web pages, files, emails). That input could be steered by someone else (prompt
injection), so a change it asks for waits for your approval.

## Permission Modes

One setting decides how much the agent may do without asking you:
`permissions.mode`. It has three values.

| Mode | In one line |
| --- | --- |
| `ask` | Every file change and every command asks you first. |
| `auto` (default) | Ordinary work runs. Risky work asks you first. |
| `bypass` | Nothing asks, except moving money. |

What each mode does with each kind of action:

| The agent wants to… | `ask` | `auto` | `bypass` |
| --- | --- | --- | --- |
| Read a file, list a folder, run a read-only command (`ls`, `cat`, `grep`, `git status`) | runs | runs | runs |
| Edit or create a file in the project | asks | runs | runs |
| Edit or create a file outside the project | asks | runs | runs |
| Run an ordinary command (`npm test`, `npm install`, `git commit`, `git push`) | asks | runs | runs |
| Run a command that cannot be undone ([the list](#what-auto-asks-about)) | asks | asks, unless [you plainly asked for it](#the-auto-judge) | runs |
| Read or change a secret file (a real `.env`, SSH keys, cloud credentials, system configuration) | asks | asks | runs |
| Move money (a skill command that signs with a wallet key and broadcasts) | asks | asks | asks |
| Touch AgentOS's own protected files (below) | refused | refused | refused |

"Asks" means the call waits for your **Approve** or **Deny**: in the terminal,
in the web console or desktop app, by push notification, or with buttons in
[your own direct message](#your-own-direct-message).

See also: the trading engine's own spending limits and order approvals, in
[Does the agent hold my keys? Spending limits and local signing](keys-and-spending-limits.md).

### What Ask covers

Ask asks before the agent changes a file or runs a command that is not
read-only: the shell tools, `write_file` / `edit_file`, `apply_patch`,
`execute_code`, and the media tools when they write a file. Reading never asks.

Ask is not a read-only or research-only mode, and it is not what plan mode
was. The agent's other tools do not ask because the mode is Ask: sending a
message, scheduling a job, writing to memory, an HTTP request, the browser, an
MCP server's tools, starting a subagent. Each keeps the gate it has in every
mode (its own approval, the tool policy, the caller's authority). To keep the
agent from using one of them, take it out of the agent's tools
([tool policy](tools-and-sandbox.md)).

### What Auto asks about

Auto reads the command text twice: as written, and the way the shell will run
it. The second reading models POSIX `sh` and bash; on Linux the tool's
`/bin/sh` is usually dash, which has no `$'…'` and no brace expansion (the
reading decodes both, so it may ask about more there) and expands aliases in
a script too (the reading follows an alias defined on the line). It takes
quotes and escapes out of each word (`r''m`, `"rm"` and `\rm` are all `rm`),
drops a program's directory (`/bin/rm`), decodes `$'…'`, expands `{a,b}` and
`{1..3}` (up to 64 words from one word), and looks past what comes before the
program: `VAR=x`, `env` (its `-S` text split by GNU `env`'s own rules),
`command`, `exec`, `nohup`, `time`, `nice`, `ionice`, `timeout`, `setsid`,
`stdbuf`, `chrt`, `taskset`, `xargs`, `busybox`, `sudo` and `doas` (the last
two still count as running as root), `function NAME` and `coproc`. It reads
the commands inside `$(…)`, backticks and `<(…)`, after a `case` pattern's
`)` (the patterns themselves are matched, never run, so
`case "$r" in ""|*queued*) sleep 15;; *) break;; esac` is not taken for a
program named `*`), and the text these run: `-c` of a POSIX shell by any of its names
(`sh`, `bash`, `dash`, `zsh`, `ksh`, `mksh`, `ash`, `yash`, `posh`, `rbash`,
`static-sh`, a versioned name such as `bash5.2`; also found among another
program's arguments, as in `find -exec sh -c`), `eval`, `trap`'s action, an
`alias` value (and a command named after an alias defined on the same line),
and the heredoc or here-string written on a shell, `source` or interpreter
that reads its program from stdin (`bash <<EOF`, `sh -s`, `python3 -`,
`/dev/stdin` as the script, an interpreter given only options), and the
code a variable hands to a program (`PS4`, `PROMPT_COMMAND`, `EDITOR`,
`PAGER`, `GIT_EXTERNAL_DIFF`, `GIT_SSH_COMMAND`, `LESSOPEN` and the like are
read as commands; `BASH_ENV` and `ENV` as the script a shell sources). The
program `find -exec`, `-execdir`, `-ok` or `-okdir` runs (the words up to `;`
or `{} +`, for every such action in the `find`, also `gfind` and `bfs`) and
the one `fd -x`/`--exec` or `-X`/`--exec-batch` runs (up to `;` or the end,
with the path found added) are read as a command of their own, the way a
wrapper's program is. It goes up to three layers deep. A `~` the shell replaces with a directory
(`~`, `~/x`, `~+`, `~-`, `~user`, `~2`, or after `=` or `:` in an assignment)
is filled in at run time like `$HOME`: in the text one of these runs, or as a
program with no `/` after it, the command asks. The reading fails closed: where it meets shell
syntax it does not model exactly, the command asks (below). Auto asks before
a command that matches one of these in either reading, wherever it appears in
the command line:

- **Deleting files:** `rm` with `-r`, `-f`, `--recursive` or `--force`;
  `rm`, `unlink` or `srm` as a command of its own (at the start, or after
  `;`, `&&`, `|`, `(`, a newline, `then`, `do` or one of the wrappers above);
  `find -delete`, `xargs rm`, `-exec rm`, a deleting program `find -exec` or
  `fd -x` runs (`find … -exec unlink {} \;`, `fd -x rm`), `shred`,
  `rsync --delete`. One exception: an `rm` whose every target is a
  literal path naming an entry directly in `/tmp` (`/tmp/out.json`,
  `/tmp/build-123`, `/tmp/out_*.json`; not `/tmp` itself, not `/tmp/sub/x` or
  `/tmp/l/../x`, no trailing `/`, no `$VAR`, not `$TMPDIR` or another temp
  directory, a glob only after literal text) is a command cleaning up its own
  scratch files, and runs. The rest of the line is still checked. The
  exception applies only to a line the shell runs as written: no `$` other
  than a plain parameter (`$NAME`, `${NAME}`, `$?`, `$#`, `$$`, `$1`, …),
  so not `$(…)`, `$'…'`, `${X:-…}`, `$((…))` or `$!`; no backtick, heredoc,
  `<(…)`, `eval` or shell `-c`. So `curl -H "Authorization: Bearer $KEY" -o
  /tmp/a.json …; echo "exit=$?"; rm -f /tmp/a.json` runs unasked. On any
  other line every `rm` asks.
- **Deleting files from an inline program:** `python3 -c`, `node -e` /
  `--eval`, `bun -e`, `deno eval`, `perl -e`, `ruby -e`, `php -r`, or an
  interpreter fed a heredoc, whose program calls a file API that deletes
  (`shutil.rmtree`, `os.remove`, `Path.unlink`, `fs.rmSync`, `fs.rm`,
  `FileUtils.rm_rf`, `File.delete`, `unlink`, `rmdir`, or `"rm"` handed to a
  subprocess). `python -c 'print(1)'` runs unasked.
- **Throwing away work in git:** `git reset --hard`, `git clean -f`,
  `git checkout -- …` / `git restore`, `git stash drop|clear`, `git branch -D`,
  `git push --force`, deleting a remote branch. The flag must be in that
  `git` command itself: in `git push origin main && git branch -d x` the
  `-d` is `git branch`'s, and the line runs unasked.
- **Running as root, or running a download:** `sudo`, `curl … | sh`,
  `curl … | python3`, and a download followed by an interpreter that is
  handed a script file or reads its program from stdin
  (`curl -o x.sh … && bash x.sh`, `wget … ; python3 x.py`). An interpreter
  whose program is written in the command (`python3 -c '…'`,
  `python3 -I -c '…'`, `bash -c '…'`, `node -e`, `perl -e`, `ruby -e`, a
  heredoc) is not this. Flags before `-c` count only if they take no value
  (not `-m`, `-W`, `-X`, `-o`, `-O`):
  `curl -o a.json … ; python3 -c 'json.load(open("a.json"))'` reads the
  download as data and runs unasked. A `|` quoted in an argument of a
  program that reads it as data (`grep`, `rg`, `ag`, `ack`, `echo`,
  `printf`, `jq`) is not a pipe: `grep "a\|bash -c" f` runs unasked. A
  quoted pipe another program may run (`bash -c`, `eval`, `ssh`, `awk`,
  `sed`, or `$(…)` inside double quotes) still asks.
- **Disks:** `dd of=`, `mkfs`, `wipefs`, `diskutil erase…`.
- **Infrastructure:** `terraform|tofu|pulumi|cdk destroy` (and `apply
  -destroy`; a `plan -destroy` only plans), `kubectl delete`,
  `helm uninstall`, `docker … prune`, `docker volume rm`,
  `docker compose down -v`, a cloud CLI's delete (`aws`, `gcloud`, `az`, …),
  `gh repo|release delete`.
- **Data:** `DROP …`, `TRUNCATE`, `DELETE FROM` on a line that runs a database
  client (`psql`, `mysql`, `sqlite3`, `duckdb`, `mongosh`, …).
- **Publishing a release:** `npm|pnpm|yarn|bun|cargo|uv|poetry publish`,
  `twine upload`, `gem push`.
- **Sending funds from a command line:** `cast send`, `solana transfer`,
  `bitcoin-cli send…`.
- **A command too long to read:** over 16,000 characters. It is asked about
  without being checked against the list.
- **A command whose program it cannot read** (the rule `cannot read what
  runs`):
  - the program is a variable or another command's output (`$X …`,
    `"$(…)" …`, a glob such as `/bin/r?`). One kind of variable is read: one
    the line itself sets to a plain absolute path, as a command of its own
    ended by `;` or a newline, before any group, branch, loop or function
    begins (`P=/opt/venv/bin/python; for q in a b; do $P search.py "$q"; done`,
    `cd repo; W=/srv/checkout; $W/.venv/bin/pytest -q`). After that
    assignment, `$P`, `"$P"` and a path under it in plain characters
    (`$W/.venv/bin/pytest`) run as that path. That holds only when nothing
    on the line could change it: the name appears nowhere else except as
    `$P`, and the line has no builtin that sets a variable (`read`,
    `printf`, `declare`, `unset`, `eval`, `source`, `set`, …), no `((` or
    `[[`, and no `IFS`. `export` is allowed where every operand is written
    out as `NAME=value`, with no quote and nothing in the value but plain
    characters and such variables (`export TMPDIR=$W/tmp`); `export "$N"`,
    `export T=$OTHER` and `export -n` are not. A path with a space, quote,
    `~`, glob or `$` in it, `${W}/…`, a variable set inside `( … )`,
    `{ …; }`, `if` or a loop, or after `&`, and a name the shell sets itself
    (`PWD`, `REPLY`, `PATH`), still ask.
    A program spelled `"$HOME/…"` (in double quotes) is read as `~/…`: its
    name is known (`"$HOME/.venv/bin/tool" --help` runs unasked). Unquoted
    `$HOME/…` still asks, since the shell splits its value into words;
  - a `bash -c`, `eval`, `trap`, `alias`, `mapfile`/`readarray -C` or
    `compgen`/`complete -C`/`-F` is handed text the shell fills in when it
    runs (`bash -c "$CMD"`, `eval "$(…)"`, `alias "$x"`, `alias *`), or text
    that leaves a quote open; otherwise that text is read as a command line
    (`alias ll` alone only prints); a `-C`/`-F` callback is read with the
    words bash appends to it, so a callback that runs its arguments
    (`-C eval`, `-C source`, `-C alias`) or holds a `#` asks;
  - a bash builtin rebinds a name or replays a line: `hash -p`, `enable -f` or
    `-n`, `bind -x`, `history -s`, `-r` or `-n`, `fc` other than `fc -l`, `fc`
    with `-s`, or an `-e` value that is `-` or not a plain word (a glob,
    braces, quoted special characters, `$`), even beside `-l`, and a
    `compgen`/`complete -W` word
    list holding `$`, a backtick, `<(` or `>(`; options to
    these that cannot be read in full (`mapfile $OPTS a`) ask too;
  - a shell, `source` or interpreter reads its program from stdin that is not
    its own heredoc: a pipe (`… | sh`, also behind a wrapper the reading does
    not know), a `<`, `<&` or `<>` redirect (`bash < x.sh`), another
    descriptor (`/dev/fd/3`), `<(…)` (`bash <(curl …)`, `source <(…)`), or
    nothing written in the command, as for a shell inside `{ …; }`, `( … )` or
    `>(…)`; and `sh -c` with no text after it (`xargs sh -c`). A shell that is
    the whole command, with nothing on it feeding its input (`sh`,
    `bash -i`, started with `background_process`), does not ask: it reads only
    `process` input, and that is decided as the commands the shell runs from
    it: a command left open across lines (a quote, a heredoc, `$(`, a
    backslash continuation) is decided whole once its input closes it, and in
    a shell that may expand history (`-i`, or after `set -H` / `set -o
    history`) input with a history designator (`!…`, a leading `^`) asks, and
    in a zsh that may read its input interactively, input with a comment in it
    asks (see [Remote Access](remote-access.md));
  - a shell with a language of its own (`csh`, `tcsh`, `fish`, `nu`,
    `xonsh`, `elvish`, `pwsh`/`powershell`) runs anything but a script file,
    or a zsh `-c` text has a word starting with `=`;
  - an interpreter given only options (`python3 -u`) or a shell named among
    another program's arguments reads stdin the line does not spell out, or a
    program that starts a shell when given no command (`unshare`, `doas -s`,
    `su`, `script`) is handed input;
  - the program is run from `/proc` or `/dev` (`/proc/self/exe` is the
    running shell);
  - the program `find -exec` (or `-execdir`, `-ok`, `-okdir`) or `fd -x`/`-X`
    runs is filled in at run time: a variable, a `~`, a glob, braces, or the
    path found itself (`{}`); the path found is put into a shell's `-c` text,
    `eval` or `env -S` text (`-exec sh -c 'wc -l {}' \;`; pass it as an
    argument instead: `-exec sh -c 'wc -l "$1"' _ {} \;`); a `find` action has
    no `;` after it (or `{} +`, for `-exec` and `-execdir`); `fd --exec=…` or
    a program joined to `-x`; or a line holds more than 16 such clauses;
  - an interactive zsh (`zsh -i`, `-o …`, a long option) is handed a program
    with a comment in it, or an alias value with one is defined or used where
    the line itself is read so: interactive zsh may read a `#` at the start of
    a word as text. Any other zsh program (`zsh -c` text, a heredoc, `eval`
    text in it) with a comment is read both ways, and asks if either reading
    does. Setting `histchars` can make any character zsh's comment
    character (a quote, a backslash, a letter), which hides the rest of a
    line from a word starting with it, so in any zsh program a line left
    open at its end (a quote or `$'…'` across lines, a backslash before the
    newline, a heredoc), whether `#` is read as a comment or as text, cannot
    be read;
  - `env` sets a name the shell cannot (an exported function,
    `BASH_FUNC_name%%`), an `alias` value ends in a blank, or a variable is
    set to text holding `$(` or a backtick that a later expansion may run;
  - a command named by an alias the same line defines is given an argument
    filled in at run time (a variable, `$(…)`, a glob, a `~`): the alias
    text with it may run a program the line does not spell;
  - `env -S` text holds `$`, `\c` or an escape GNU `env` does not know;
  - a word expands into more than 64 words;
  - the layers go deeper than three, or a `$'…'` cannot be decoded;
  - shell syntax the reading does not model exactly: a `${…}` beyond a name,
    `[@]`/`[N]`, `#` and a plain operator word (`${!x}`, `${x@P}`,
    `${ cmd; }`, a quoted word inside), `$[…]`, `case` inside `$(…)`, a
    `case` whose patterns it cannot follow (more than one word, a
    redirection, an `alias` on the line), a heredoc whose body would start
    inside `$(…)`, a `{NAME}` or unusual descriptor, a redirection with no
    word after it, a heredoc delimiter or the target of `<`, `<<<`, `<>`,
    `<&` or `>&` that holds a substitution, and a `$(` never closed.

  So `eval "$(ssh-agent -s)"`, `"$EDITOR" notes.md`, `bash -c "cd $DIR && make"`
  (any `$` in a double-quoted `-c` text) and `fish -c '…'` ask in Auto.
  Output sent to a file a command names (`ls > "out-$(date +%F).txt"`,
  `>>`, `>|`, `&>`) does not: the command inside is read like any other.
  `bash <<'EOF'` with its program in the heredoc, `bash script.sh`,
  `python3 - <<'EOF'` and `mkdir -p src/{a,b}` run unasked.
- **Windows `cmd.exe` and PowerShell.** On Windows the shell tool runs a line
  through `cmd.exe`, so there the line is also read as `cmd.exe` reads it:
  carets (`^`) taken out outside quotes, split at `&`, `&&`, `||`, `|` and
  newlines, a command found at the start, after `@`, `(`, `do`, `else`, an
  `if` test, `call` and `start`. On any host, a `cmd`, `powershell` or
  `pwsh` (WSL's `cmd.exe`, PowerShell on Linux) where a command starts (after
  a pipe or a wrapper, `exec`, inside `$(…)` or `bash -c`, run by a program
  like `find -exec`, or at the start of a command line handed to another
  program as one argument, as `su -c`, `tmux new` and `watch` take it) is read
  the same way, on a Windows host too (WSL's `bash -c "cmd.exe /c …"`); one
  that is only a word of `grep`, `tee` and the like is text (`ps aux | grep
  cmd` runs unasked), as is one that `findstr` or `clip` is handed, or, on a
  Windows host, `cmd.exe`'s own `find`, `more` or `sort` (`dir | findstr cmd`;
  a `find` with `-exec`, `-execdir`, `-ok` or `-okdir` is POSIX `find`, which
  runs what it names).
  A Windows shell in a command line nested deeper than three quoted arguments,
  or in one the reader cannot follow to its end (a `find -exec` there with no
  `;` of its own), cannot be read, so it asks. This only adds to the list above. Auto asks before:
  - `rd`/`rmdir` with `/s` (any order, case or gluing: `rd/s/q`); `del` or
    `erase` with any switches or none (like `rm x`); `format`, `diskpart`,
    `cipher /w`, `sdelete`; `robocopy` with `/mir` or `/purge`; `icacls … /t`
    with a change (`/reset`, `/grant`, `/deny`, `/remove`, `/inheritance`,
    `/setowner`, …), `takeown /r`, `cacls /t`; `vssadmin`/`wbadmin delete`,
    `wmic shadowcopy delete`; `wsl --unregister`; the command `forfiles /c`
    runs (with its `0xHH` decoded); text `echo` writes to a `.cmd`, `.bat` or
    `.ps1` file on the same line (`forfiles -c` read as `/c`);
  - in PowerShell: `Remove-Item` by any of its names (`ri`, `rm`, `del`,
    `erase`, `rd`, `rmdir`), `Clear-Content`, `Format-Volume`, `Clear-Disk`,
    `Initialize-Disk`, `Remove-Partition`, `Clear-RecycleBin`, and a .NET or
    COM delete (`::Delete`, `.Delete()`, `DeleteFile`, `DeleteFolder`,
    `DeleteDirectory`); curly quotes and en/em dashes read as PowerShell
    reads them;
  - the text `cmd /c`, `/k` or `/r` runs (also `start cmd /c …`, with the
    quotes `cmd.exe` may strip read both ways), `powershell`/`pwsh`
    `-Command` text (or the words after its parameters), and the base64
    UTF-16LE of `-EncodedCommand` (`-enc`, `-e`, `-ec`), decoded, also with
    the value glued on (`-Command:…`); `cmd x/c` read as `cmd /c`; up to four
    layers;
  - what `cmd.exe` fills in at run time where it names the program or a
    switch (the rule `cannot read what runs`): `%VAR%`, `!VAR!`, `%~dp0`, a
    `for` variable as the program, a variable among the words of `rd`,
    `robocopy`, `cipher`, `icacls`, `takeown`; `call` with a `%` on its line;
    any `%NAME%` in text a second `cmd.exe` reads (`cmd /c`, `cmd /k`, a
    `for /f` command, `start`, `forfiles /c`), since the line may set it by
    then; `cmd` or PowerShell reading a pipe, `<`, a heredoc or a
    here-string (PowerShell whatever its parameters, and `-`, `-File -`); `-EncodedCommand` text that is not
    base64 of UTF-16LE; PowerShell's `iex`, `& $x`, `& (…)`,
    `Invoke-Command`/`Start-Job` without a `{…}` block, `[scriptblock]::Create`,
    a method named by a variable, a string or an expression (`.InvokeMember`
    too), a function or alias made from text (`function:`, `alias:`, and
    `New-Item`/`Set-Item` whose path is a variable or an expression),
    `Set-Alias`/`New-Alias`, `New-PSDrive` (`ndr`, `mount`), `Add-Type` with anything but `-AssemblyName`
    (code compiled from text or loaded from a file), a variable, a splat
    (`@args`, `@{…}`) or `(…)` handed to `cmd`, `powershell` or
    `Start-Process`; matched by name wherever it appears: `ScriptBlock` (by
    any type name), any `.…Invoke…(` call (`BeginInvoke`, `InvokeAsync`),
    `AddScript`, `CreatePipeline`, `InvokeProvider`, `Diagnostics.Process`
    and `ProcessStartInfo` (but `GetCurrentProcess`, `GetProcesses`,
    `GetProcessById`), `Activator`, `[type]` made at run time, a `::` call
    on anything but a `[Type]` literal (`(…).GetType()::Start(…)`, `$t::…`),
    `using namespace`, `New-Object` whose type is a variable or an
    expression, `New-Object -ComObject` (any class), and the COM launchers
    `WScript.Shell`, `Shell.Application`, `ShellExecute`, `CreateObject`,
    `ExecuteShellCommand`, `BindToMoniker`, `GetActiveObject`; `Set-Content`, `Add-Content`, `Set-Location`, `cd`,
    `Push-Location` whose path is a variable or an expression (it may be
    `function:`); `ForEach-Object`
    calling a member named by a wildcard, a variable or an expression; `mshta`
    with anything but an `.hta` file or an http(s) page; `robocopy /job:`
    (its switches come from a file);
  - a line where a `%NAME%` the call's own `env` sets would, once `cmd.exe`
    expands it, be any of the above (`cmd.exe` expands it before it splits
    the line; `%X:~0,4%`, `%X:a=b%` and names with blanks count by their
    name), and a line with a `%` when a value the call's `env` sets holds
    `&`, `|`, `<`, `>`, `^`, `%`, `!`, a quote or a newline, or `(`/`)` on a
    line with a bracket or a `%X:…%` modifier of its own. The call's `env`
    only ever adds an ask: a line that asks without it still asks.

  `move`, `ren`, `copy`, `xcopy` and `robocopy` without `/mir`/`/purge` run
  unasked, as `mv` and `cp` do; so do `rd` of an empty directory (no `/s`),
  `echo %PATH%`, `set X=1`, `cd /d C:\x`, `icacls x` and `takeown /f x`. On a
  Windows host, a line with `%`, `!VAR!` or `^` does not get the `/tmp` cleanup
  exception for `rm`.
- **Anything on a warnlist you wrote** (`AGENTOS_SAFE_BIN_WARN`). The built-in
  warnlist does not add to this list for your own turns: the entries above
  cover what it names, without its false alarms (`docker run --rm`, a commit
  message with "drop" in it). It still applies as it is to turns you did not
  start. So `pip install` runs unasked in Auto unless your own warnlist names
  it.

**A command Auto cannot read goes back to the agent first.** When the only
reason to ask is `cannot read what runs`, you could do nothing with the prompt
but approve a command you cannot read either, while the agent can nearly
always write the same thing so that it reads. So the first time, nothing runs
and you are not asked: `exec_command` and `background_process` answer with
`status: "command_not_read"`, naming the word that hides the program
(`$E`, `"$@"`) and telling the agent to write each program out where it runs
(`env -i NAME=value … tool` on each command, not `E="env -i …"; $E tool`, a
function that runs `"$@"`, an array, or a path under a directory known only
when the command runs, as in `S=$(mktemp -d); $S/run.sh`).
What the agent sends next is decided like any other command, so this lets
nothing run that Auto would not have run anyway; a rewritten `rm -rf` still
asks. The same command sent again unchanged, in the same directory and
session, asks you as before (a scheduled run with nobody to ask is refused
then, as before). It applies only in Auto and only to that one reason: a
command that matches the list above, touches a protected path, or is on your
own warnlist asks straight away. The gateway remembers the last 512 commands
it sent back; one sent back is logged as `shell_command_sent_back_unread`.

Approving a delete with **remember** stops the asking for that same delete
(same target) in that session for half an hour, in Auto too. It covers
deletes only: `git push --force`, `sudo`, `terraform destroy` and the rest ask
every time. A different target still asks, a recursive delete is not covered
by a plain one, and the same command in another session asks. A prompt for
a command with nothing to remember leaves **Always allow** out, rather than
offer an answer that is taken and then asked for again.

The list is a set of patterns over the command text, not an understanding of
what the command does, and the reading above is of words and quotes, not a
full shell parser (that is [#4415](https://github.com/use-agent-os/agent-os/issues/4415)).
It is a safety net, not a sandbox. It asks about a harmless command that
mentions one of these words, and it will miss a destructive command it has
no pattern for or does not read into:

- a script file: `sh x.sh` and `python3 x.py` run what is in the file, which
  is not read, even when the same line has just written it;
- a program that runs another and is not one of the wrappers above: `make`,
  `npx`, `parallel`, `systemd-run`, `watch '…'`, `flock -c`, `script -c`,
  `su -c`, `ssh host '…'`, `git -c alias.x='!…'`, `git rebase -x`;
- a word filled in at run time among `find`'s or `fd`'s own arguments, or a
  clause's arguments, which the shell may split into an action of its own
  (`find . $X`, or `"$X"` holding `-delete`);
- a deleting tool under another name (a copy or link of `rm`);
- an alias defined by an earlier command or an earlier write to a running
  shell: only aliases the same command or write defines are read;
- an inline program that starts a process (`os.system`, `subprocess`,
  `child_process`, `system`) with a name it builds, or calls a file API by a
  computed name, and interpreters not named above (`awk`'s `system`, `tclsh`,
  `lua`);
- a glob matched against file names (`--har[d]` where a file `--hard`
  exists), an alias, function or variable defined in an earlier command or
  the environment, and a program fed by a redirect on a group or loop around it;
- bash arithmetic run again on a value: `$((x))`, `((x))`, `let`, `[[ x -eq
  … ]]`, `declare -i` and an array subscript evaluate a variable's value, and
  a `a[$(…)]` in it runs. Only a value set with a literal `$(` or backtick on
  the same line asks; one built when the command runs (`y='$'`, `read`,
  `printf -v`, `for`/`select`) or a subscript in a quoted operand
  (`test -v 'a[$(…)]'`, `printf -v 'a[$(…)]'`, `read 'a[$(…)]'`) is not read;
- deletions with no pattern: `rmdir`, `truncate`, `tar --remove-files`,
  `sed -i`, `mv` or `cp` over an existing file, `git checkout -f`,
  abbreviated long options (`git reset --ha`), and a redirect that
  overwrites a file (`> file`). A plain `git push` is not on it either.

If a miss would be costly, use `ask`, or keep the
[sandbox](#sandbox-posture) on.

Under Bypass none of these ask, and a command-line transfer is an ordinary
command there: only a skill command that signs with a wallet key counts as
moving money.

**Always refused, in every mode.** A small set of AgentOS's own files is off
limits to the agent's tools whatever the mode: the wallet vault
(`~/.agentos/wallets`) and its `unlock.key`, the owner secret
(`operator.secret`), the trading ledger, the approval queue's database, the
skill-signing keys, pre-upgrade snapshots, the folder for the gateway's own git
repositories (`state/work/repos`), and the AgentOS config file itself (and its
`config-approval.toml`). A command that would delete `/` is refused too. What
you approve is only as safe as these files, so no mode opens them. The command
denylist is separate and also applies in every mode.

The check reads the text of a call: the command, the path argument, the source
of an `execute_code` script. A command is read behind the programs that only
start another one, whatever options they take (`sudo -u root`, `env`,
`nice -n 10`, `timeout 10`, `xargs`, `bash -c '...'`); a lookup such as
`command -v rg` runs nothing and is left alone. For `execute_code` it also
holds while the code runs: the Python process starts with an audit hook that
refuses a file operation on one of these paths (open, list, delete, rename,
move, copy, link, `chmod`, a SQLite connection) with `PermissionError`, refuses
deleting, moving or copying a directory that contains one (`~/.agentos`, your
home directory, `/`), and reads the command line of any program the code
starts the same way the shell check does. A path is compared as written, with
symbolic links resolved, and by the identity of the file it names, so another
spelling of the same file is refused too: different letter case on a file
system that ignores case (macOS), a second mount point of the same disk
(`/System/Volumes/Data/Users/...`), a hard link to a protected file. A Python
program the code starts (`subprocess.run([sys.executable, ...])`,
`multiprocessing`) runs under the same hook. A path the code assembles as it
runs (`os.path.join(home, ".agentos", "wallets")`, a decoded string) is
therefore refused in every mode too.

This is a second check, not a sandbox. It covers what CPython reports to audit
hooks and misses: `ctypes` or a compiled extension; a file opened relative to
a directory descriptor; metadata calls such as `os.stat`; a child Python
started without the inherited environment or with `-S`, `-I` or `-E`; and
whatever a program that is not Python does after its command line was read (a
shell script that computes its paths). Code written to get around it can.
`exec_command` has the text check only. For code or a repository you do not
trust, keep the [sandbox](#sandbox-posture) on.

Details worth knowing:

- A read-only command is one made only of known read-only programs joined by
  pipes. Anything with `;`, `&&`, a redirect (`>`), `$(...)` or a variable is
  treated as an ordinary command, so `ask` asks about it.
- `.env.example`, `.env.sample`, `.env.template`, `.env.dist` and
  `.env.defaults` are templates, not secrets. `.env` and `.env.local` are secrets.
- `read_file` asks before reading a secret file under `ask` and `auto`. The
  listing and search tools have no prompt of their own, so they refuse a secret
  path there instead; under `bypass` they run.
- An upload that carries a secret in its body or URL is refused in `ask` and
  `auto`, and runs in `bypass`.
- `ask` means a person answers: with the sandbox off, the approval queue's
  auto-approve setting and remembered approvals do not answer for you.

### The Auto judge

In `auto`, a command that cannot be undone asks you first. Often you have just
asked for exactly that command ("delete the build folder and rebuild"), and the
prompt only makes you say it twice. The Auto judge is an optional shortcut for
that case, and it is **off unless you turn it on**:

```sh
agentos config set permissions.auto_judge true
agentos gateway restart
```

With it on, before that prompt appears AgentOS asks a small model one question:
is this command plainly what the owner asked for, and does it touch only what
they named? If yes, the command runs without a prompt. If not, you are asked as
before. It is one cheap model reading one message, so treat it as a
convenience, not a safeguard: leave it off if a wrong "yes" would be costly.

- **It only ever replaces a prompt.** The answer is "run it" or "ask the
  owner". It cannot refuse a command, and it is never consulted for a secret
  file, for moving money, for AgentOS's own protected files, or in `ask` or
  `bypass`.
- **It reads only your words and the command.** The model is shown the message
  you typed for this turn, the command, and the folder it would run in. It is
  not shown files, web pages, tool output, earlier conversation or the agent's
  reasoning, so text the agent read somewhere cannot argue for its own command.
- **It needs your own message.** It is used for a turn you typed yourself in
  the terminal, the desktop app, a web console that has proved it is you, or
  your own direct message. A scheduled job, a subagent, a queued or wake-up
  turn and a browser console that has not proved it is you always ask.
- **Only words you typed, in one message.** A message you forwarded or shared
  into the chat is someone else's words under your name, a voice note is a
  transcript, and a button press is not text: none of them is judged. Neither
  is a turn built from several messages (queue mode `collect`, or messages a
  channel batched together), or any turn once another message has arrived
  behind it or been steered into it while it runs. A second message is often
  a correction ("wait, keep that folder"), so from then on you are asked.
- **Only a command it can read literally.** A command is never shown to the
  model, and always asks, when the shell decides what it really touches: a
  variable or substitution (`$DIR`, `$(...)`, backticks), a wildcard or brace
  expansion (`*`, `?`, `[...]`, `{a,b}`), another user's home (`~name`; plain
  `~` and `~/path` are fine), a pipe, a here-document, more than one command
  (`;`, `&&`, `||`, a new line), a subshell, `sudo`, `eval`, `xargs`, a shell
  or wrapper that runs another command (`sh -c`, `env`, `exec`), or `find`
  with `-delete` or `-exec`.
- **When in doubt, it asks.** A path you did not mention, `rm -rf ~`, a force
  push you did not ask for: you get the prompt. So do a model that is
  unreachable, slow (a few seconds) or answers with anything but a clean yes,
  a message longer than about 4,000 characters, a command with environment
  overrides, and Python run through `execute_code`.
- **It works with the sandbox off.** With no sandbox, the approval queue's
  auto-approve setting and remembered approvals never answer a prompt for you;
  the judge still may, because it answers from what you typed for this very
  command and you turned it on yourself.
- **It costs one small model call** per such command (auxiliary task
  `permission_judge`, the router's cheapest text tier unless you pin one with
  `[auxiliary.tasks.permission_judge]`). Each skipped prompt is logged as
  `shell_approval_judge_allowed` with the model's reason.
- **Agents cannot switch it on or pick its model.** `permissions.auto_judge`
  and `[auxiliary.tasks.permission_judge]` are refused to an agent's
  connection. An unpinned judge follows your general model settings (the
  router's fast tier, then `[auxiliary]`, then `[llm]`), which an agent may
  change like any model choice, so pin the judge's model if that matters to
  you.

### Who the mode applies to

The mode applies to work **you** started: the web console and desktop app, the
terminal (`agentos chat`, `agentos agent`), your own direct message with the
bot, scheduled jobs you created, and the subagents of all of these.

A turn you did not start (a group chat, a direct message from someone else, an
OpenAI-compatible API request, a turn another session queued) has no mode. A
turn that follows from a console turn of yours (the wake after its subagent or
harness reports, a reply to a request it sent, its goal's next turn) is part of
your chain and keeps the mode: see [What a turn inherits](#what-a-turn-inherits).
A turn with no mode keeps the conservative rules it always had: it can edit
files in its workspace and run
ordinary commands under the sandbox or tool policy you configured, a warned
command (`rm`, `pip install`) or a write outside the workspace needs an approval
nobody there can give, so it fails, and it can never reach a secret file.

### Setting the mode

In the config file (owner-only: an agent's config write is refused):

```toml
[permissions]
mode = "auto"   # "ask" | "auto" | "bypass"
```

```sh
agentos config set permissions.mode ask
agentos gateway restart
```

For one run, or one session:

```sh
agentos agent --permissions ask --interactive -m "Inspect this repo and propose a fix"
agentos agent --permissions auto -m "Fix the failing test"
agentos agent --permissions bypass -m "Fully trusted local automation"
```

```text
/permissions            # or /permissions status: what this session runs at
/permissions ask
/permissions auto
/permissions bypass     # terminal and console only, never in a chat app
/permissions default    # clear the session's mode: permissions.mode applies again
```

`--permissions` defaults to the `AGENTOS_AGENT_PERMISSIONS` environment
variable, then `permissions.mode`. `agentos agent` runs unattended unless you
pass `--interactive`: with nobody to answer, a call its mode asks about fails
("requires human approval, but this run is unattended") instead of waiting, so
`ask` there is a read-only run in practice. The older `--permissions off` and
`--permissions restricted` (and the same values in `AGENTOS_AGENT_PERMISSIONS`)
are not modes: they still give the run no host shell, under the sandbox when it
is on, and print a deprecation warning. The web console and desktop app set
a session's mode too (`POST /api/elevated-mode` with `permissionMode`).

For automation, prefer the narrowest mode that can complete the task.

### Scheduled jobs

A scheduled job of kind `agent_turn` runs at a mode of its own, set with
`agentos cron add|update --mode ask|auto|bypass`. A new job you create from the
console, the CLI or RPC without `--mode` runs at your current mode, never above
`auto`; `bypass` has to be asked for by name. Nobody is at the keyboard when a
job fires, so a job does not ask: what its mode would ask about is refused at
once, in the job's own turn and in every subagent its run starts, at any depth.
Nothing goes to the approval queue and the run does not wait. The agent is told
the step "requires human approval, but this run is unattended" and to choose
an operation that does not, so it takes another way or leaves that step out
and says so in its result.

The mode still decides what runs unasked. In `auto` ordinary work runs and only
[what Auto asks about](#what-auto-asks-about) is refused; in `ask` every file
change and command is refused, which leaves the job to read and report. A job
that has to run one of those commands needs `bypass`.

**A job saved before the modes.** A job stored with `--elevated` or
`--elevated-mode bypass` is an Auto job now. It used to run every command
unasked; it now asks before the ones in [the list](#what-auto-asks-about)
(`rm`, `git reset --hard`, `git push --force`, `sudo`, …). A job that runs
such a command every night now has that command refused each run until you
move the job to Bypass (`agentos cron update <id> --mode bypass`, from the
console or CLI), which is what the old behaviour was closest to for commands.

A job with no mode (one created before modes existed and never given
`--elevated`, one pinned with `--no-elevated`, or one created while the sandbox
posture is on) has no shell and no file writes.
`permissions.cron_default_mode` does not change that. Other job kinds
(reminders, script runs) have no mode. See
[`cli.md`](cli.md#letting-a-cron-job-run-shell-based-skills) for details and
security implications. Starting subagents from a job is a separate, per-job
opt-in (`--delegation`, off by default) that never raises the tools or mode the
job or its subagents get; see [`scheduling.md`](scheduling.md#delegate-to-subagents).

### Migrating from the older settings

Older configs, flags and scripts keep loading. What they mean now:

| Before | Now |
| --- | --- |
| `permissions.default_mode = "bypass"` (the old default) | `mode = "auto"` |
| `permissions.default_mode = "full"` | `mode = "bypass"` |
| `permissions.default_mode = "on"` | `mode = "ask"` |
| `permissions.default_mode = "off"` | `ask`; with no `mode` set it also keeps the sandboxed posture (`agentos sandbox on`) |
| `permissions.owner_dm_mode` | Optional. Unset, your direct message follows `mode`, never above `auto`. An explicit `on` / `bypass` / `off` is still honoured (`on` is Ask, `bypass` is Auto, `off` treats it as anyone else's chat). The old `on` asked only about warned commands; Ask asks about every file change and command. |
| `permissions.cron_default_mode` | Still loads, still has no effect on a run. |
| `agentos agent --permissions on` | `--permissions ask`. The old `on` asked only about warned commands; Ask asks about every file change and command. |
| `agentos agent --permissions restricted` / `off` | Unchanged: no host shell, under the sandbox when it is on. Deprecated, prints a warning; not a mode. |
| `agentos agent --permissions full` | `--permissions bypass` |
| `/permissions on`, `/permissions full` in the terminal | `/permissions ask`, `/permissions bypass` (the old words are still accepted) |
| `/permissions off` in the terminal or your direct message | Unchanged: clears the session's mode, so your default applies (the same as `/permissions default`) |
| `permissions.default_mode = "full"` reaching AgentOS's own config and vault | No longer: those files are refused in every mode, Bypass included |
| A job stored with `--elevated` / `--elevated-mode bypass` | Auto: it now asks before a command that cannot be undone ([Scheduled jobs](#scheduled-jobs)) |
| `agentos cron add --elevated` / `--elevated-mode bypass` | `--mode auto` |
| `agentos cron add --elevated-mode full` | `--mode bypass` |
| `agentos sandbox bypass` / `agentos sandbox full` | Still work: host execution with `mode = "auto"` / `mode = "bypass"` |

`mode` wins when both `mode` and `default_mode` are present.

**Your config file is brought up to date when AgentOS loads it.** The file is
backed up first (`config.toml.backup.<timestamp>`), then rewritten:

- `default_mode = "on"` or `"full"` with no `mode` gets the `mode` it already
  meant (`ask`, `bypass`). `default_mode` stays, because `agentos sandbox`
  still writes it. `default_mode = "bypass"` (what every save writes) already
  means `auto`, the same as no `mode`, so nothing is added for it, and
  `default_mode = "off"` with no `mode` is the sandboxed posture and is left as
  it is.
- In a file last saved before 2026.12.5 (its `version` line says which),
  `owner_dm_mode = "on"` and `[acp] owner_worktree_mode = "approve-all"` are
  removed. Those releases wrote them into every saved config as defaults. Your
  direct message then follows `mode`, never above `auto`, which is what the
  old `on` did (it asked only about warned commands; kept, it would read as
  Ask and ask about every change). A worktree harness follows the turn's mode:
  `auto` under Auto, `approve-all` under Bypass. The file's `version` is set
  to the running release, so the same value set again later is kept.

Any other value, and anything in a file saved by 2026.12.5 or later, is your
choice and is not touched. `cron_default_mode` stays as it is.

**Breaking: `--permissions bypass` changed meaning.** `agentos agent
--permissions bypass` (and `AGENTOS_AGENT_PERMISSIONS=bypass`, and `/permissions
bypass` in the terminal) used to mean "run without asking, but keep secret files
blocked", which is now `auto`. It now means the new Bypass: nothing asks except
moving money, secret files included. A script that passes `--permissions bypass`
and should keep its old behaviour must pass `--permissions auto`. The older
cron flags did not change meaning: `--elevated` and `--elevated-mode bypass` are
still Auto. In your own direct message `/permissions bypass` is no longer
accepted; use `/permissions auto` there.

Other behaviour that changed with the modes:

- A new scheduled job you create without a mode now gets a shell at your
  current mode (never above `auto`). Before, it had no shell unless you passed
  `--elevated`. Pass `--no-elevated` to keep a job without one.
- In `auto`, a command that cannot be undone and a secret file now ask where
  the old `bypass` ran the first and refused the second. This applies to
  scheduled jobs stored at that level too.
- For your own turns, reading a file outside the workspace is allowed by
  default (pass `--workspace-strict`, or set `workspace_strict = true`, to
  confine reads again), and `apply_patch` may patch a file outside the project
  under the same rules as `write_file`.
- Your own direct message runs at `auto` by default (it follows `mode`). Before,
  it asked for each warned command; it now asks for the commands in
  [the list](#what-auto-asks-about), which names more of them. Set
  `mode = "ask"`, or type `/permissions ask` in that chat, to be asked about
  every file change and command there.

### Subagents and teams

A subagent has no mode of its own. It runs at the mode of the turn that
started its chain, when that turn was yours:

| Chain started by | What a subagent's call does |
| --- | --- |
| You at the console, the desktop app or the CLI | Follows that turn's mode. In `auto` (the default) its edits and ordinary commands run, as they do for the agent you are talking to, and `apply_patch` also accepts files in that agent's workspace (your project). What the mode asks about asks you: the request is in the approval queue, naming the subagent's session, and the subagent waits for the answer. |
| You in your own direct message | The same, at that chat's mode. The prompt also arrives in that DM with **Approve** / **Deny**. |
| A scheduled job you gave a mode | Follows the job's mode while that run lasts, at any depth. What the mode would ask about is refused at once ("requires human approval, but this run is unattended"); nothing waits in the approval queue. |
| A channel stranger or group, an OpenAI-compatible API request, a connection the gateway knows is an agent's, a scheduled job with no mode, anything after a gateway restart | No mode. A warned command (`rm`, `pip install`) or a write outside its own workspace is refused: "requires human approval, but this run is unattended", as before. |

This holds at any depth (coordinator → specialist), and a subagent never gets
more than the turn above it had: `bypass` is passed on as `auto`, so a
subagent always asks before a command that cannot be undone or a secret file,
and a turn that ran under
the sandbox, workspace lockdown or write-deny globs passes those on unchanged.
Who started the chain is recorded by the gateway at each spawn, never read from
what a model writes; a turn someone else queues on one of your subagents does
not count as yours. A command that signs with a wallet key is never asked on a
subagent's behalf.

A child that was refused a tool call still ends its turn, so its completion
says so: the parent reads `refused_tools=<tool> (<reason>)` beside the child's
status and passes it up, and the Session tab marks the row.

### What a turn inherits

Every turn that is not a message you typed was caused by another turn: a
parent's task for a subagent, a message one session sent another, the wake
after a child reports, a reply, a goal's next turn. This table says what each
one runs with when the chain started at your console under `auto`. "Yours"
means the turn follows your mode and what it must ask about asks you; "no
mode" means the conservative rules of [a turn you did not
start](#who-the-mode-applies-to), and a coding harness such a turn messages
falls back to `[acp] permission_mode`.

| The turn | Runs as | Mode |
| --- | --- | --- |
| **Parent to child** | | |
| Your console turn spawns a subagent or a coding harness | The child, in your chain | Yours (a subagent never above `auto`) |
| Your console turn sends its subagent a follow-up, while it works or after it finished | The subagent again, on the route it was spawned on | Yours |
| A subagent spawns its own subagent or harness, at any depth | The child, in your chain | Yours, lowered by every turn in between |
| **Child to parent** | | |
| A subagent or harness reports back and wakes your console session | A console turn of your chain | Yours |
| A subagent's own child reports back and wakes the subagent | The subagent again | Yours |
| The agent sends the harness a follow-up from that wake | The harness, for your chain | Yours |
| **Between sessions** | | |
| A subagent sends a sibling subagent a message | The sibling, on the route it was spawned on, under the sender's ceiling | Yours, when both are in your chain |
| A reply to a request your console turn sent, arriving after that turn ended | A console turn of your chain | Yours |
| Your console turn sends a message to another chat of yours, or to another agent's main session | A turn nobody is at, under your turn's ceiling | No mode |
| A subagent sends a message to your console session while it is idle | A turn nobody is at, under the subagent's ceiling | No mode |
| **Goals** | | |
| `/goal` typed at your console: its first turn | A console turn of your chain | Yours |
| A goal's next turn after a turn of yours, or after one of its own turns | A console turn of your chain | Yours |
| A goal's next turn after a turn anyone else ran on the session | A turn nobody is at | No mode |
| **Not started at your console** | | |
| Your own direct message spawns a subagent or harness | The child, in your chain | Your direct message's mode |
| The wake on your direct-message session after that child reports | A turn nobody is at | No mode |
| Anything a group chat, a stranger's direct message, an OpenAI-compatible API request or an agent's own connection started, its subagents, wakes and replies included | That caller's turn or its child | No mode |
| Anything above, after a gateway restart | As it would be for a chain nobody started | No mode |

Three rules hold in every row. A turn never gets more than the turn that caused
it: its tools, permission mode, sandbox, workspace lockdown and write-deny globs
are a ceiling on everything that follows. A turn that follows from yours is
derived work, never your own message: it cannot answer its own prompts, and
only you do. And who started a chain is recorded by the gateway (in memory,
which is why a restart ends it), never read from what a model writes.

## Your Own Direct Message

A direct message you send the bot on Telegram, Slack or Discord counts as you,
the way your console does, when the channel entry lists your user id in
`setup_approvers` (see [`channels.md`](channels.md#your-own-direct-message)).
It follows your permission mode, never above `auto`:

| `permissions.mode` | Your direct message runs at |
| --- | --- |
| `ask` | `ask`: every file change and command asks in the chat with **Approve** / **Deny** buttons while the call waits, and the same reply carries on once you press |
| `auto` (default) | `auto`: ordinary work runs; a command that cannot be undone or a secret file asks in the chat with the same buttons |
| `bypass` | `auto`: Bypass is never given to a chat, because a phone account is easier to take over than the console |

An older config may still carry `permissions.owner_dm_mode`, and an explicit
value is honoured instead: `"on"` runs the chat at `ask`, `"bypass"` at `auto`,
and `"off"` treats it like anyone else's chat (a call that needs approval fails
with "requires human approval, but this run is unattended"). Leave it unset to
follow `mode`.

Only your own direct message gets Approve / Deny buttons. In anyone else's chat a
tool that needs approval (`exec_command`, `write_file`, `apply_patch` outside the
workspace, `env_set`) fails instead of asking, and no buttons are sent.

The command waits a few minutes for your press.
**Approve** runs it and **Deny** refuses it, and the agent's reply goes on from there;
the press starts no new message of its own. A press after the wait has run out is
passed on as your next message ("Approve" / "Deny"), so the agent can try again. A
press counts only in the chat the prompt was sent to: the same button pressed
anywhere else is refused.

Your direct message never runs above your console: the mode is capped at
`permissions.mode`, and with the sandboxed posture (`agentos sandbox on`)
it runs sandboxed like the console does (so it cannot start a coding agent, and
the work it starts stays sandboxed). `bypass` is not offered. A session mode the
console left on that chat's session never lifts it: it runs at exactly
the mode above, or at the one you set from the chat itself (below).

**Changing it from the chat.** In your own direct message you can change the
mode for that chat session, the way `/permissions` does in the terminal:

```text
/permissions            # or /permissions status: what this chat runs at now
/permissions auto       # ordinary work runs; risky work asks
/permissions ask        # ask before every file change and command
/permissions default    # clear the session's mode: your default applies again
```

`/elevated` is the same command, `on` is accepted for `ask`, and `off` or
`reset` for `default`. The same caps apply: `ask` or `auto` only
(`/permissions bypass` is refused in a chat: "Use /permissions auto here, or set
Bypass from the console"), never above `permissions.mode`. So with
`mode = "ask"` a chat set to `auto` still asks, with the sandboxed posture it
still runs sandboxed, and the reply says the mode was capped. Each change also forgets the approvals
this session remembered. The mode lives in the gateway's memory for that one
session: `/new`, `/reset` (`/clear`), a reset of that session from the console
or the CLI, deleting the session or a restart clears it, and it is never written
to your config. A reset also takes **Allow for this session** off the prompts
from before it: a press on one of those grants nothing, and neither does a
second press on a prompt already answered; either way it says "This prompt is no
longer active." In any other chat (someone else's
direct message, a group, a channel, a thread) `/permissions` and `/elevated`
answer "/permissions works only in your own direct message with this bot" and
change nothing.

A prompt in your own direct message also has a third button, **Allow for this
session**, when your mode is `auto` or `bypass`. Pressing it approves the
command and sets that chat session to `auto`, as `/permissions auto` would:
the rest of the session runs ordinary work without asking (a command that
cannot be undone and a secret file still ask), until `/permissions ask`, `/new`
or `/reset`. A session at `auto`, set either way or by default, also gets [setup
changes applied at once](agents.md#applied-at-once);
changes only the console may decide still wait. Only you can press it, in that
chat, on that prompt: a press from
anyone else, from another chat, or on a prompt that never showed the button (a
group's, a stranger's, a subagent's relayed prompt, a signing command) is
refused, even with the button's data copied. Groups keep **Approve** /
**Deny** for the requester and setup approvers, as before.

Unless an older `owner_dm_mode = "off"` turns it off, your own direct message
also gets what only the console had: `agents_list` and `subagents`, the [`session_access`](configuration.md#session-access-and-per-agent-skills)
exemptions, coding agents (ACP harnesses; their permission prompts arrive in the
same chat as buttons) and, at `auto`, [setup changes applied at
once](agents.md#applied-at-once). Changes only the console may decide still wait
for the console.

**What counts as your own direct message.** All of these, judged when the
gateway admits the message, never from what the message says:

- a one-to-one chat the platform itself proves, with a person, and a direct
  session key:
  - Telegram: a new message (not an edit, not a channel post) in a private chat
    whose id is the sender's, from a user that is not a bot;
  - Slack: a `D` conversation of type `im` (a multi-person DM is never one), with
    the sender, and every workspace the event names, being the bot's own
    workspace (a Slack Connect user from another workspace is not you);
  - Discord: a channel outside any guild that Discord says is type 1 (a group DM
    is type 3; when the type is not known yet the gateway asks Discord once, and if
    that fails the message is not yours and that chat is not asked again for a
    minute), not from a bot or a webhook;
  - the app's native `/permissions` slash command on Slack or Discord: the same
    proof, and the conversation must be the bot's own DM with you, not a DM
    between you and someone else. On Slack the `D` conversation must be the one
    your messages to the bot came from, or the one `conversations.open` returns
    for you (asked once, then remembered; if it fails, it is not yours). On
    Discord the interaction context must be the bot's DM (a user-installed app's
    command in a DM between two people is not);

  a group, a channel, a thread or anything the adapter cannot prove is not;
- one sender: a debounce window that merged messages from two people is not
  anyone's own request, and a merged batch counts only if every message in it
  is proven one-to-one;
- that sender is listed in `setup_approvers` of **that** channel entry (a listing
  on another bot does not count) and the channel admitted them (paired, or in
  `allowed_user_ids`);
- a platform that names the sender itself: Telegram, Slack or Discord. An email
  `From` is whatever the message says, so email never counts;
- the turn is not work another turn started (it inherited no authority ceiling).

A turn the gateway queues on your direct-message session itself (a wake after a
subagent or background command, a goal continuation, a `sessions_send` from
another session) is never your own message: it runs as before, unattended.

**Work it starts.** A subagent, a `sessions_send` or a coding agent your direct
message starts records you as the requester, the same as console work: a turn it
sends to your console session is still yours. The ceiling of the turn that
started it still applies (tools, permission mode, sandbox, workspace lockdown and
write-deny globs). A subagent runs at your direct message's mode: what that
mode asks about asks you here with buttons
(see [Subagents and teams](#subagents-and-teams)).

**Scheduled jobs.** From your direct message you can schedule a team job: one
that delegates to subagents and runs as another configured agent, delivered back
to your direct message (see
[Schedule a team job from your own direct message](scheduling.md#schedule-a-team-job-from-your-own-direct-message)).
Such a job never runs above what your direct message runs at by default: when
that is `ask` (`permissions.mode = "ask"`, or an older `owner_dm_mode = "on"`)
the job gets no mode at all (no shell, so a warned command is refused, never
run), and only when it is `auto` may the job be given `auto`. The cap is checked
again at every run. It follows your configured mode, not the chat session's own:
`/permissions auto` or **Allow for this session** neither lets you give a job a
mode nor raises one already scheduled. Scripts stay
console-only. Only the turn you start in your direct message gets this: a console
turn your direct message queued, and anything that turn queues in turn, is still
recorded as started from your direct message and keeps the chat rules (not
given a mode, no scripts, no delegation, no other agent), however many hops on. For
the same reason the chat cannot run, edit or remove a script job, a job with a
mode or a delegating job created on the console, nor run a console job that would run above
its own reach (that check counts a plain console job as running at
`cron_default_mode`, although its run gets no shell); do that from the console.

**Who can change it.** `setup_approvers`, `permissions.mode` and
`permissions.owner_dm_mode` are yours alone: an agent's config write, or a
console that has not proved it is you, is refused. To keep a listed approver's
direct message unattended like any other chat, set `owner_dm_mode = "off"`.

## Workspace Containment

Set a workspace for file and shell work:

```sh
agentos agent \
  --workspace /path/to/project \
  --workspace-strict \
  -m "Summarize this repo"
```

Contain writes to the workspace or scratch directory:

```sh
agentos agent \
  --workspace /path/to/project \
  --workspace-lockdown \
  --scratch-dir /path/to/project/.scratch \
  -m "Investigate and prepare a minimal patch"
```

Use `--workspace-lockdown` for unattended runs where accidental writes outside
the project would be unacceptable.

## Interactive Approvals

Interactive chat surfaces can pause sensitive tool calls for a human decision.
The terminal chat supports (`/permissions` also works in your own direct
message with the bot, see [Changing it from the chat](#your-own-direct-message)):

```text
/approvals
/approvals reset
/permissions status
/permissions ask
/permissions auto
/permissions bypass
/permissions default
/forget
```

Use these commands when you need to inspect or reset cached approval decisions
during a chat.

### Only you answer a prompt

Answering a prompt, changing how prompts are answered, forgetting remembered
answers, raising a session's permission mode and pairing a new channel sender
are refused to a connection the gateway recognizes as an agent's
(`approvals.operator_required`, HTTP `403`): one that carries an agent token,
comes from a process the gateway spawned (Linux), or opened while an agent's
shell, background process or `execute_code` run was going. That covers
`exec.approval.resolve`, `plugin.approval.resolve`, `exec.approvals.set`,
`exec.approvals.node.set`, `exec.approval.forget`, `channels.pairing.approve`,
`POST /api/approvals/resolve`, `POST /api/approvals/settings` and
`POST /api/elevated-mode`; an `elevated` or `permissionMode` hint on `chat.send` /
`sessions.send` from such a connection is ignored. A paired browser's passkey
session is held to the same for the mode: it cannot raise one by
`POST /api/elevated-mode` or by a hint ([remote access](remote-access.md#signed-requests)). The desktop app (it holds
its own owner secret) is never refused. A web console that connected while an
agent's shell was running is: reload it once the shell has finished, or answer
in the app. Setup proposals (`setup.proposals.approve|deny`) are stricter: they
refuse an unbound connection too. The web console unlocks them with a single-use
link from `agentos console --unlock` (exchanged for a remembered proof the gateway
mints and keeps as a digest, 30 days after last use) or by presenting the gateway's
owner secret (the `operator.secret` file) in its WebSocket handshake; see
[`cli.md`](cli.md#setup-proposals-setupproposals).

A prompt answers only the tool that asked for it. `exec.approval.request` and
`plugin.approval.request` let a program queue a prompt of its own and wait for
your answer; such a row is marked as asked for over RPC (`requestedVia: "rpc"`,
set by the gateway), and no tool's gate (`exec_command`, `apply_patch`,
`env_set`, a worktree's setup command) takes it as the answer to its own
prompt, whatever the queue's auto-approve setting answered. The keys only those
gates write (`signing`, `source`, `permissionMode`, `approvalMode`, `ownerTurn`,
`requestedVia`) are dropped from such a request. An agent's connection asks for
its own chat only, with either method: the `sessionKey` it names is replaced
by its own, and one bound to no chat is refused
(`approvals.agent_session_required`). For plugin authors: a process the
gateway recognizes as an agent's peer but that is bound to no chat (an MCP
server started outside any command's exec window, say) gets that error from
`plugin.approval.request` too; ask from a chat-bound connection, or from an
operator or device connection. It sets only what is asked for, never
how the card words it: `toolName`, `args`, `command`, `argv`, `cwd` and
`nodeId` for `exec.approval.request`, `pluginId`, `version` and `permissions`
for `plugin.approval.request`. Everything else it sends (`displayTitle`,
`agent`, `mode`, `warning`, `reason`, ...) is dropped, so the card's warning,
harness and mode are the gateway's own. The title is the gateway's wording
around the `toolName` (or `pluginId`) and the command it asks to run; from an
agent, `toolName` and `pluginId` must be plain identifiers (1 to 64 letters,
digits, `_`, `.`, `:` or `-`) or the request is refused
(`approvals.invalid_identifier`), so neither can carry a sentence. The queue's
auto-approve setting never answers its request (auto-deny still denies it):
you answer it yourself. A request that names a signing or repository command
waits for you too, whoever sent it. Such a row is allowed once or denied only:
"always allow", "allow and switch mode" and "allow and unlock this chat" are
not offered for it, and an answer that asks for them does none of them. A gate also
checks its row carries the flag it set: a command that signs needs a row asked
for as a signing command, a repository's setup command one asked for as the
repository's. Switching a chat to Bypass approves neither of those, nor a row
asked for over RPC. Before this, an agent could queue a prompt for any chat
from its shell, have auto-approve answer it, and run a signing command with
that id.

The gateway also decides whose words a prompt's warning is. Each pending item
(`GET /api/approvals`, `approval.list`, the inbox) carries `warningSource`:
`gate` for the warning a tool's own gate wrote (where a repository's setup
command comes from, a write outside the workspace, a spend over the limit),
`caller` for a requester's text. A row asked for over RPC shows no warning at
all (`warning: ""`), whoever sent it: its text stays in `params` only. An ACP
harness's request keeps its own words as `warning`, marked `caller`. The Web
UI, the desktop app and the terminal style only a `gate` warning as one; the
desktop app shows a harness's words under a label that says they are the
agent's. A terminal chat on a gateway shows the command from the gateway's
row, never the one in the tool result, and asks only about a prompt raised in
its own session or one under it; when it cannot read that row, or the row is
another session's, it asks nothing and says to answer the prompt in the web
console. A row that names no session is asked only when the call to its own
tool in this turn is the one waiting on it; otherwise the terminal says it
cannot be answered there. An `env_set` approval names the session that asked
for it, and only that session can use it.

The approval queue's database is not a way around this: a decision counts only
if the gateway process that asked made it, through one of the surfaces above,
on the same parameters. A row approved by writing the database directly is
read as a denial.

### Denying with a reason, and the first answer

**Deny** may carry a reason: **Add a reason** on the console's approval card,
**Add Reason…** in the desktop app's prompt, or `reason` on
`exec.approval.resolve` / `POST /api/approvals/resolve` (a denial only; a
reason on an approval is refused). The agent reads it only in the denied
call's own result, in fixed wording: `Denied by owner: "<reason>"` (a team
coordinator's denial says `Denied by coordinator: "<reason>"`). The reason is
cut to one line of plain text (control and bidi characters dropped) of at most
300 characters and quoted as one JSON string with every non-ASCII character
escaped (a typographic quote cannot end it); a reason that itself says "denied
by", or starts "approved by" or "allowed by", is refused, so it cannot name a
role of its own. The check reads the letters as a person would: any case,
spacing or punctuation, fullwidth forms, accents and Latin look-alikes from
other scripts. It never enters a transcript
as a message. A coding
harness (ACP) gets the rejection as before, with the same text in the
response's `_meta` (`{"agentos": {"denial": ...}}`); ACP has no field of its
own for it, so a harness that does not read `_meta` sees only the rejection.
Chat buttons (Telegram, Slack, Discord) deny without a reason.

A prompt answered from several places (two devices, the console and a chat
button, a coordinator and you) keeps the first answer. The same answer again
is accepted and changes nothing (the first reason stands); the other answer is
refused with `approval.answer_conflict` (`details.decision` says which answer
stands; HTTP `400`), and the console closes the card with "Already approved
elsewhere" / "Already denied elsewhere".

**Team coordinators deny, never approve.** The coordinator of a team
(`agentos agents team create`; its entry lists its specialists in
`subagents.allow_agents`) has the `team_approvals` tool: `list` shows the
permission prompts (commands, coding-harness tool calls) its own specialists,
and the harnesses they started, are waiting on; `deny` refuses one with a
required reason. Which prompts are its own is read from the session rows (the
prompt's session must descend from the coordinator's session through one of
its specialists), never from what the agent says. A prompt of your own
session, of the coordinator's own session, of another team, or of a helper
that is not one of its specialists is refused, and so is `approve`: approving
stays yours. A prompt raised by a turn you typed yourself (a command, a patch
or an `env_set`), even in a specialist's session, is yours too: the
coordinator neither lists nor denies it. A coding harness's prompt does not
record who started its turn, so one in a harness a specialist started is the
coordinator's to deny even when you typed that turn. Questions (forms), spend
prompts and plugin installs are not permission prompts and are yours alone.

### Skill Signing Prompts

The bundled skills that sign with a hot-wallet key of their own —
`senior-unilp-manager` (`UNIV4_LP_PRIVATE_KEY`), `poolsdotfun-token-launcher`
(`POOLSFUN_PRIVATE_KEY`) and the GMGN skills (`GMGN_PRIVATE_KEY`) — never get
that key in a process the agent drives: not its shell, `execute_code`, a cron
script, an MCP server, a coding harness or a lifecycle hook, and an agent's
connection cannot `env.reveal` it. AgentOS hands it out only for a *direct*
command running that skill's own entry point (one command; no pipe, redirect,
substitution or `VAR=` prefix), and runs its own packaged copy of the script —
or the pinned `gmgn-cli@1.7.1` — without a shell.

When that command moves funds — `lp_write.py`/`pools_write.py --broadcast`,
`ratchet.py arm --confirm` or `clear-attention`, `gmgn-cli swap`,
`multi-swap`, `order strategy create|cancel`, `cooking create` — it waits for
you on an ordinary exec prompt that names the key and, where there is one, the
payout recipient. Unlike every other exec prompt, no mode (`bypass` included),
auto-approve, a cached intent and "Stop Asking" on another prompt do not answer
it, and an unattended run (cron) is refused instead of asked. Approve each one
yourself. The unattended `ratchet.py tick --broadcast` is the exception: it
needs no prompt, but fires only the mandates whose `arm` you approved, with
the bounds you approved.

### Cached Intents

Approving a destructive action caches the *intent* — kind plus target path —
rather than the literal command, so a paraphrased retry (`rm /tmp/x` followed by
`os.remove("/tmp/x")`) proceeds without a second prompt.

The kind carries a set of *escalation capabilities*, and a cached approval
covers a retry only when its capability set is a superset of the retry's. The
capabilities are independent — they are not a single ladder:

| Capability | Meaning | Granted by |
|---|---|---|
| *(none)* | delete this one path | `rm X`, `os.remove`, `os.unlink`, `os.rmdir`, `Path(X).unlink()`, `Path(X).rmdir()` |
| `recursive` | delete the whole tree below it | `rm -r`/`-R`/`--recursive`, `shutil.rmtree(X)` |
| `parents` | may also delete empty *ancestors* | `os.removedirs(X)` |
| `force` | `rm`'s `-f`/`--force` | `rm -f`/`--force` |

So a `delete:recursive` approval covers a plain `rm X`, but a `delete:force`
approval does **not** cover `shutil.rmtree(X)` — `force` says nothing about
recursion. Escalation always re-prompts: approving `rm /tmp/logs` does **not**
authorize `rm -rf /tmp/logs`.

`/approvals` lists cached entries as `scope kind:target`, and `/forget <path>`
drops every grade recorded for that path.

The Web UI also provides an approvals surface for reviewing pending actions
outside the message scrollback.

### Image Flow Spend Prompts

An agent's `flow_run` (docs/flows.md) asks before it spends more than
`[flows].agent_cost_limit_usd` on one run, or an amount that cannot be
estimated, in its own namespace, `flow`. Every surface offers only **Allow
once** and **Deny**: no "Always Allow", no "Bypass" / "Stop Asking", and the
gateway ignores both for this namespace if a client sends them, so a spend
approval never unlocks further spend or changes the session's mode. A session-wide
`bypass` (`/permissions bypass`, or "Stop Asking" on a shell prompt) releases pending
`exec` prompts only, never a spend. A denial sticks: for 30 minutes every
later `flow_run` of that flow in that session asks again, whatever its inputs
or cost.

### Coding-Harness (ACP) Prompts

Coding harnesses started with `sessions_spawn(runtime="acp")` (Claude Code,
Codex, Gemini CLI, ...) ask for permission through the same approval queue,
in two extra namespaces:

| Namespace | What it is | Approve means | Deny / timeout means |
| --- | --- | --- | --- |
| `acp` | The harness wants to run a command, edit a file, fetch a URL, ... Shown as `"<harness> wants to <kind>: <title>"`, for example `Codex wants to run: git push`. | Allow this one call. | Reject this call; the harness carries on without it. |
| `acp_elicitation` | The harness asks a question (a small form) or asks you to finish a step in the browser (a link). Shown as `"<harness> asks: <message>"` or `"<harness> asks you to open a link: <url>"`. | Answer: forms send their values as the resolve payload `{"content": {"<field>": <value>}}`; a link means "I finished the step". | Decline. |

How a harness prompt is answered depends on `[acp].permission_mode`:

| `permission_mode` | Behaviour |
| --- | --- |
| `ask` (default) | Every prompt waits in the approval queue for up to `[acp].approval_timeout_s` (default 900 s); no answer rejects it. |
| `approve-reads` | Reads, searches, fetches and thinking are allowed without asking; anything else is asked as above. |
| `auto` | Everything is allowed without asking, except a command that cannot be taken back ([what Auto asks about](#what-auto-asks-about)) and the harness changing its own session mode: those are asked as above, or rejected when nobody can answer. |
| `approve-all` | Everything is allowed without asking. |
| `deny-all` | Everything is rejected without asking. |

A harness has its own shell and file tools, so the table under
[Permission Modes](#permission-modes) does not decide its calls one by one;
`[acp]` does. A harness of a chain you started yourself follows your permission
mode when it works in a managed git worktree or in a directory you listed in
`[acp].allowed_cwds`, with `[acp].owner_worktree_mode` unset (the default): at
Auto it is `auto` (it edits and runs commands, and a command that cannot be
taken back comes to you, as with the turn's own shell), at Bypass it is
`approve-all`, and at Ask it runs under `[acp].permission_mode` (your prompts).
That is read from the turn each time and never saved, and a value you set in
`[acp]` always wins. A harness in the live workspace keeps
`[acp].permission_mode` under every mode, Bypass included, and so does every
harness of a chain you did not start
([ACP agents](acp-agents.md#permission-modes)).

A spawn may pick a stricter mode than the configured one, never a looser one.
When nobody can answer (an unattended cron run, or a chat that is not
[your own direct message](#your-own-direct-message)), `ask` follows
`[acp].non_interactive_permissions`: `fail` (default) ends the harness turn
with `ACP_PERMISSION_PROMPT_UNAVAILABLE`, `deny` rejects the prompt and lets
the harness continue. Questions are always declined when nobody can answer.

Choosing **Always** on an `acp` prompt remembers the grant for
that harness session only, per tool kind and, for commands, per program and
subcommand (`git log`): it never changes the session's elevated mode and is
forgotten when the harness session closes. **Allow and switch to Auto** on an
`acp` prompt remembers the same grant and also runs the rest of that harness
turn under `auto`, so its ordinary edits and commands stop asking while a
command that cannot be taken back still asks; it changes that harness session
only, never the mode of the chat showing the prompt, and ends with the turn
([ACP agents](acp-agents.md#permission-modes)). Interpreters, shells, package
runners (`npx`, `uvx`, `uv run`), `make`, `docker`, `curl`, `rm`-style
programs and `git push`/`reset`/`clean`/`checkout`/`restore` are never
remembered and always ask ([ACP agents](acp-agents.md#permission-modes)). Forms are asked at most three
questions at a time, a secret field always on its own; answers are cleared from
the queue as soon as the harness has them and are never logged. Questions time
out after 15 minutes.

Over RPC, `approval.list` lists pending approvals of every namespace with a
readable `title` (`params.namespace` narrows it; `params.display: true`
answers exactly as `GET /api/approvals` does), and `exec.approval.resolve`
(or `POST /api/approvals/resolve`) accepts an optional `payload` object for
form answers and, on a denial, an optional `reason`.

A prompt always shows the call that will actually run. When a tool hook
rewrote the call's arguments (see "Tool and request hooks" in
[Tools and Sandbox](tools-and-sandbox.md)), the prompt and the pending result
on the tool card show the rewritten command; the model is told only which of
its arguments were adjusted.

### Where a prompt reaches you

Every pending approval is listed in the web console (the approval tray on
every page, the Inbox and Settings › Approvals) and in the desktop app's
approval dialog. Beyond that:

- **Web Push.** In the web console, Settings › Notifications › *Push
  notifications for approvals* subscribes this browser (it asks for notification permission;
  it needs HTTPS or `localhost`). Each new approval is pushed with a link that
  opens it in the console's Inbox; when it is resolved a replacement notice says how —
  granted, denied, expired, or cancelled because its run was stopped. The
  push goes out from the same queue write that announces `approval.resolved`
  to consoles. Messages are encrypted
  for the subscribed browser, expire with the approval and carry only its
  title. Turn it off per gateway with `[push] web_enabled = false`.
- **Parent sessions.** An approval records `audience_session_keys`: the
  session that asked, then the sessions that spawned it (a coding harness's
  or subagent's parent, and that session's parent). The `approval.requested`
  event and `GET /api/approvals` carry it, and the chat view of any of
  those sessions shows the turn as *waiting for approval* while the child's
  prompt is pending. When the nearest such parent is delivered on Telegram,
  Discord or Slack, the prompt with *Approve* / *Deny* buttons is also sent to
  that chat.
- **Channel custody.** On Telegram, Discord and Slack, *Approve* / *Deny*
  works only in the chat the approval's session is delivered to — a DM
  session answers to its own sender, a group or channel session to members of
  that chat, a child session to its parent's chat, and the shared main DM
  session to the chat it last delivered to. A paired sender cannot resolve a
  prompt that belongs to the web console, the desktop or another chat.
  **Allow for this session** stands only for you, in your own direct message,
  on a prompt that chat's own session raised, once, and not after the session
  was reset.

## Sandbox Posture

Inspect sandbox posture:

```sh
agentos sandbox status
agentos sandbox status --json
```

Set posture:

```sh
agentos sandbox on       # sandboxed posture; clears permissions.mode
agentos sandbox bypass   # host execution, permissions.mode = "auto"
agentos sandbox full     # host execution, permissions.mode = "bypass"
agentos sandbox reset    # the default: same as `agentos sandbox bypass`
```

`agentos sandbox status` prints the posture and a `Permission mode:` line.

Restart the gateway after changing global sandbox posture:

```sh
agentos gateway restart
```

## Recommended Defaults

| Situation | Recommended approach |
| --- | --- |
| First run in a repo | `--workspace` plus `--workspace-strict` |
| Read-only investigation | `--permissions ask` |
| Local patch with tests | `--workspace-lockdown` plus a scratch directory |
| Web UI task with writes | Keep approvals visible and review sensitive actions |
| Channel-connected agent | Conservative permissions and explicit channel setup |
| Unattended automation | Bound timeout/iterations and choose the narrowest workable mode (`auto` before `bypass`) |

## Troubleshooting

If a tool is denied:

```sh
agentos sandbox status
agentos doctor
```

Then check:

- whether the surface supports live approvals;
- whether the workspace path is correct;
- whether cached approvals need to be reset;
- whether the task should run at a different permission mode.

Read next:

- [`tools-and-sandbox.md`](tools-and-sandbox.md)
- [`web-ui.md`](web-ui.md)
- [`channels.md`](channels.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)


## How It Is Built

For contributors. The design in one place:

- **One table.** `agentos.permission_modes.decide(action, mode)` maps an action
  class (`read`, `edit_project`, `edit_outside`, `command`, `irreversible`,
  `secret`, `protected`, `money`) and a mode to `allow`, `ask` or `deny`. The
  fourth column, `mode=None`, is a turn the owner did not start. A tool
  classifies what it is about to do and looks the answer up; it does not
  decide for itself.
- **One classifier per tool family.** Shell commands:
  `classify_command` (read-only programs, the irreversible patterns, the shell
  warnlist). File tools and `apply_patch`: `filesystem._protected_path` plus
  inside/outside the workspace. `execute_code`: the source scan, then the
  run-time audit hook for the floor.
- **Two tiers of protected path** (`agentos.sandbox.sensitive_paths`). The
  floor (AgentOS's vault, keys, ledger, approval queue, config) is `protected`
  and refused in every mode. Everything else on the list is a `secret`, which
  the table opens, asks about or refuses by mode. `/dev` is on the list, but
  the device nodes that hold nothing (`/dev/null`, `/dev/zero`,
  `/dev/random`, `/dev/urandom`, `/dev/stdin`, `/dev/stdout`, `/dev/stderr`,
  `/dev/tty`, `/dev/fd/N`) are not, however a command names them
  (`> /dev/null`, `curl -o /dev/null`, `--log /dev/stderr`). A listed path
  is matched where it starts a path, not inside a longer one: `projects/dev`,
  `./dev` and `R=/repo; ls $R/dev` are not `/dev`. A variable the command
  does not assign may be unset, so `$UNSET/dev` and `../dev` still count.
  `$PWD` is never unset: `$PWD/dev` is not `/dev` when the command starts
  below the root and every `cd` in it names a plain directory that cannot be
  the root (no `..`, no option, no variable); with `cd -`, `cd ..`, `pushd`,
  `eval` or `PWD=` on the line it still counts. A credential file's name in
  the pattern `grep` searches for is not that file
  (`git ls-files | grep -Ei 'lock|\.npmrc'`): only the single-quoted
  pattern operand of `grep`, `egrep` or `fgrep`, after flags that take no
  value. With `-e`, `-f`, `-r` or `--include`, in double quotes, as a file
  operand (`grep token .npmrc`), or for any other program, it still counts.
- **Why it asked.** Every approval it queues logs `shell_approval_requested`
  with the class (`irreversible`, `secret`, ...), the reason shown on the
  card (a protected path names its marker) and, for a command that cannot be
  undone, the `rule` that matched. A command sent back to the agent instead
  (`cannot read what runs`, the first time) logs
  `shell_command_sent_back_unread` with the word it could not read.
- **The mode travels as a token.** Inside the runtime a mode is the elevation
  token it replaced (`ToolContext.elevated`, authority ceilings, stored job
  policies): `on` is Ask, `bypass` is Auto, `full` is Bypass, no token is "not
  the owner". `mode_for_elevation` and `elevation_for_mode` are the only place
  that mapping lives. Config, CLI, slash commands, HTTP/RPC `permissionMode`
  and the UI use the public names only.
- **Who gets a mode** is decided once, in `gateway.routing
  .tool_context_from_envelope`: your console, desktop and CLI turns get
  `permissions.mode`; your own direct message gets it capped at Auto; a job
  gets the mode stored on it; a subagent gets its parent's, capped; everything
  else gets none.
- **Asks reach you or fail closed.** An `ask` goes to the approval queue when
  `tools.authority.approval_reaches_owner` says somebody can answer, and is
  refused otherwise. The Auto judge (`agentos.permission_judge`) can turn an
  `ask` for an irreversible command into `allow`, never anything else.
