# Pull request review

Read the linked issue and diff before reviewing.

- Require a linked issue (`Fixes #`, `Closes #`, or `Refs #`). If missing, request one before proceeding.
- Verify the diff fully solves the issue and stays within its scope; flag incomplete fixes, unrelated changes, and unrequested features.
- Check repo conventions and quality requirements, including registries, CLI docs, and third-party notices where relevant.
- Check for leaked secrets or weakened input handling, sandbox, safety, or approval gates. Report suspected vulnerabilities through `SECURITY.md`, not in the public PR.
- Look for dead code, duplicated logic, and overlapping PRs; search the codebase before accepting new code.
- Require public, offline regression tests for behavior changes and bug fixes.
