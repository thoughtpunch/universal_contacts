# CODEX.md — notes for Codex

Read `AGENTS.md` first and follow it in full. It holds every project rule: scope,
invariants, real-data handling, OpenSpec, git, and the done checklist. This file adds
only what is specific to running Codex here.

## Sandbox limits

- **agent-mail is unreachable from `codex exec`.** Codex's sandbox can't connect to
  `http://127.0.0.1:8765/mcp/`, so you can't register, reserve files, or read mail.
  Instead:
  1. Work in a `git worktree` on your own branch, never in the main checkout.
  2. Commit there with small, path-scoped commits.
  3. Hand the work back as a git bundle at
     `/private/tmp/universal-contacts-delivery.<topic>.bundle`
     (`git bundle create <path> main..HEAD`). Include a short note listing the commits,
     the test result, and the commit you measured at. The orchestrating agent merges it
     and tells the others.
- **No network** inside the sandbox means `uv sync` can't fetch new packages. Use the
  existing `.venv`. Adding a dependency is a decision for the orchestrator and the
  owner (see "Prior art and adapters" in `AGENTS.md`).
- **Don't touch `~/.universal_contacts`.** The owner's real store is out of scope for
  Codex runs. Verify against synthetic data and `tmp_path` stores only.

## Expectations for a Codex change

- Keep the SQLite schema byte-for-byte unchanged unless the task explicitly says
  otherwise. Real stores and `scripts/import_roselyn.py` depend on it.
- Write a failing test first for a bug, and a determinism test for any resolution
  change.
- Finish with the "Before you say done" commands from `AGENTS.md`, and quote the
  pass/fail counts and the commit.
