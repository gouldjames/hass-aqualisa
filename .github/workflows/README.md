# The review workflows in this repository

Claude's code review and security review. Elsewhere these are one shared reusable workflow each, in
[gouldjames/github-actions](https://github.com/gouldjames/github-actions), and every other repository calls
them. This repository holds copies instead, and the reason is the only interesting thing on this page.

## Why the copies are still here

GitHub decides reusable-workflow access by the **caller's** visibility:

| Caller | May call a workflow in |
| --- | --- |
| private | private and public repositories |
| public | public repositories only |

This repository is public; `gouldjames/github-actions` is private. So the callers that every other repository
now uses would not resolve here, and the private repository's Actions access setting does not change that.

Two things would end the copying, and both are a decision rather than a change of code:

- make `gouldjames/github-actions` public — the two workflows hold no secrets, and this repository already
  publishes the same content in these very files, so nothing new would become readable; or
- make this repository private.

Either would turn these two files into thin callers like everywhere else.

**Both were put to James on 06/12/2026 and declined: this repository stays public, the shared repository stays
private, and these files stay as copies.** That is the settled answer, so don't raise it again unless
something about it has changed. Do keep the copies in step.

## Keeping them in step

`security.yml` and `claude-code-review.yml` here have to be updated by hand whenever `security-review.yml` or
`code-review.yml` changes in `gouldjames/github-actions`. From `claude_args` onwards they match those files
line for line, except the three lines of each gate's error text, which here rightly name this file as the one
validation compares against rather than a shared workflow elsewhere. Above `claude_args` they differ in the
trigger block, the concurrency group, the job names and the explanation at the top.

That repository's `.github/workflows/README.md` holds the notes on how the reviews behave and the traps in
them, with run IDs. Read it before changing either file here.

What is this repository's own either way:

- `.github/security-review/scan-instructions.txt`
- `.github/code-review/review-instructions.txt`
