# Working rules for this repo

## Keep context and status in sync with reality

This project has real infrastructure behind it (5 live nodes — see
`SENSITIVE_NOTES.md`, gitignored, for access). `PROJECT_CONTEXT.md` and
`STATUS_BREAKDOWN.md` are meant to reflect the *actual current state*, not just
intent from when they were written.

Whenever the codebase changes (a fix, a new feature, a threshold change) or the
project's goal/scope changes:

1. Re-read `PROJECT_CONTEXT.md` and the relevant code before assuming anything is
   still accurate — it may describe a past state.
2. If there's live infrastructure to check, verify against it rather than the repo
   alone (SSH in using `SENSITIVE_NOTES.md` credentials; check running processes,
   logs, and whether deployed code matches the repo — don't assume they're in sync).
3. Update `PROJECT_CONTEXT.md` so it describes what's true now.
4. Update `STATUS_BREAKDOWN.md` with a fresh done-vs-left breakdown — don't just
   append; revise it so it reflects the current picture, and call out anything that
   was previously believed true but turned out wrong (e.g. a misdiagnosed bug).

The goal is that anyone (human or agent) picking this repo up cold can trust these
two files over stale memory or assumptions baked into old notes.
