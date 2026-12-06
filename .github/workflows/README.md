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

Two things would end the copying, and they are both a decision rather than a change of code:

- make `gouldjames/github-actions` public — the two workflows hold no secrets, and this repository already
  publishes the same content in these files, so nothing new would become readable; or
- make this repository private.

Either way these two files become five lines each, like the others.

## Until then

`security.yml` and `claude-code-review.yml` here must be kept in step by hand with
`security-review.yml` and `code-review.yml` in that repository. They are byte-identical to those apart from
the trigger block, the concurrency group, the job names and this explanation. Its
`.github/workflows/README.md` holds the notes on how the reviews behave and the traps in them, with run IDs.

What is this repository's own either way:

- `.github/security-review/scan-instructions.txt`
- `.github/code-review/review-instructions.txt`
