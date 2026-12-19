---
name: code-review
description: "Review a code change for real defects and report them with evidence: the uncommitted work, a branch against where it forked, a commit range, or named files. Use when the user asks to review code, a diff, a branch, a pull request or their changes, to check a change before merging, or to find bugs in something just written. NOT for: explaining what code does (read it and answer), style-only cleanups, or fixing the code (review first, then fix only if asked)."
always: false
triggers:
  - code review
  - review code
  - review my changes
  - review this diff
  - review this pr
  - review the branch
  - find bugs
  - rà soát code
  - kiểm tra code
provenance:
  origin: agentos-original
  license: MIT
metadata:
  agentos:
    requires_tools:
      - read_file
      - grep_search
---

# Code Review

A review is useful when every finding is a real defect the author can act on.
Ten confident guesses cost the author more than they save; two verified bugs
with the line and the failing input are worth the whole pass. Work in the four
steps below, in order, and do not edit any file while reviewing.

## 1. Fix the scope

Decide what is under review before reading anything, and say it in one line.

| The user said | The change set |
| --- | --- |
| "my changes", "what I just did", nothing specific | `git_diff()` — uncommitted work against HEAD |
| a branch, a pull request, "before I merge" | `git_diff(base="main")` (or the branch it targets) — everything since the fork point, committed or not |
| specific files or a directory | those files as they are now; there is no diff, review the code itself |

For anything but a small change, call `git_diff(..., stat=true)` first to see
the files and their size, then read the diff one path at a time with `path`.
If the diff is empty, say so and stop; do not review unrelated code instead.

If the repository has contributor rules (`AGENTS.md`, `CLAUDE.md`,
`CONTRIBUTING.md`), read them: a broken project rule is a finding, and they
tell you what the project considers correct.

## 2. Read the change in its context

A diff shows what changed, not what the change broke. For each hunk:

- `read_file` the surrounding function or class, not only the changed lines.
- `grep_search` for callers of every function whose signature, return value,
  exceptions or side effects changed, and for other users of a renamed or
  removed name, config key, or field.
- Find the tests that cover it, and note behavior the change adds that no test
  exercises.

Independent files can be read in one batch of tool calls.

## 3. Hunt for defects

Go through the change once per question. Ask each of the code, not of the
author's intent:

1. **Does it do the wrong thing?** Inverted or off-by-one conditions, the wrong
   variable, a missing `await`, a swallowed return value, an early return that
   skips cleanup, state updated in one place and not the other.
2. **What input breaks it?** Empty, `None`/null, zero, negative, very large,
   duplicate, unicode, concurrent, the second call, the retry after a failure.
3. **Did a contract with callers change?** A new required argument, a different
   return type or error, a changed default, a removed field, an ordering or
   idempotency guarantee that no longer holds, a persisted format old data does
   not match.
4. **What happens when something fails?** Errors caught and ignored, partial
   writes, a resource (file, lock, connection, task) not released, a timeout
   that never fires.
5. **Is it safe?** Unvalidated input reaching a shell, query, path, template or
   deserializer; a missing permission check; a secret logged or returned.
6. **Is it tested?** New behavior or a fixed bug with no test that would fail
   without the change.

Leave out naming, formatting and personal taste unless the project's own rules
are broken. Leave out problems that were already there before the change,
unless the change makes one of them worse; mention those separately if at all.

## 4. Verify, then report

Before a finding goes in the report, try to prove it wrong: re-read the exact
lines, follow the call that you think fails, check whether a guard elsewhere
already handles the case. Keep it only if you can state a concrete input or
sequence of events and the wrong result it produces. If the project's tests can
be run and a quick one settles the question, run it. Drop everything else — a
finding you cannot substantiate is noise.

Report in this shape, most severe first:

```
Reviewed: <scope, e.g. "branch feat/x against main, 6 files">

1. <path>:<line> — <one-line statement of the defect>
   Trigger: <the input or sequence that hits it> → <what goes wrong>
   Fix: <the smallest change that corrects it>

2. ...

Not verified: <anything you could not check, and why>
```

- Severity is about consequence: data loss, security and wrong results first;
  crashes on unusual input next; missing tests last.
- If nothing survived verification, say "No defects found" and what you
  checked. Do not pad the report to look thorough.
- Offer to apply the fixes; change code only after the user says so.
