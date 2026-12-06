# GEMINI.md — notes for agy (Antigravity CLI)

agy loads both `AGENTS.md` and this file. `AGENTS.md` holds every project rule:
scope, invariants, real-data handling, OpenSpec, git, and the done checklist. Follow
it in full. This file adds only what is specific to running agy here.

## Running agy

- **On the Mac, headless agy refuses every shell command.** It returns "SUCCESS" with
  an empty response, so a run can look finished when nothing happened. Treat an
  empty response as a failure, not a result.
- **The working setup** is to run agy inside the Hermes VM (`hermes-dan`) on an
  exported copy of the repo:
  1. On the Mac: `git archive --format=tar HEAD | <stream into the VM>` and unpack it
     into `/opt/data/workspace/universal_contacts`.
  2. Run agy there.
  3. Bring the result back as a patch: `git diff --binary > change.patch` in the VM,
     then `git apply change.patch` in a worktree on the Mac.
  Never bind-mount the Mac repo or the home directory into the VM.
- **No real data in the VM copy.** `git archive` contains only tracked files, and the
  owner's store at `~/.universal_contacts` is never copied in.

## Typical agy work here

agy has mostly written OpenSpec specs. When the task is specs only:

- Edit only under `openspec/`. Leave code for a code-writing agent.
- Start every proposal with a prior-art section: what is reused and what is built.
  Check GitHub stars with `gh api repos/<owner>/<repo>` (prefer 500+).
- Validate with `openspec validate --all --strict` before handing back. A MODIFIED
  requirement must keep every existing scenario name.
- agy can't use agent-mail from the VM. Report back through the orchestrating agent
  with the patch, a list of the files changed, and the validation result.
