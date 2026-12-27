<!-- .cursor/skills/phase-execution-deep/SKILL.md -->

---
name: phase-execution-deep
description: >-
  Tight, execution-first LOOP runner. One execution file at a time, one
  subphase at a time. Minimal reads, edit immediately, verify immediately,
  proceed. No broad exploration.
---

# Phase execution (deep / bounded)

Run a per-phase execution file from start to end. Goal: ship the phase, not understand the repo.

**Entry:** user attaches a plan folder or start execution file.

Discover order from the folder `README.md` execution table (then glob `*EXECUTION*.md`). Run start phase through last unless the user narrows.

Before coding, read the baseline docs **once**: `*_FINDINGS.md`, `*_DECISIONS.md` (or `DECISION_REGISTER.md`), `*_API_CONTRACT.md` if present, `*_GENERAL_PLAN.md`. These are standard for our programs and resolve most questions without exploration.

---

## Core rule: the plan is already researched — execute it

For every subphase:

> **Make the smallest change that satisfies the deliverable, then run the verify command.**

The plans in this workflow are produced by `create-findings`, `create-general-plan`, `create-execution-plan`, and peer review. They already contain the locked decisions, cited paths, API contract, and verification commands. **Do not re-investigate what the plan already decided.** Your job is implementation, not validation of the plan.

Read only the file you are about to edit or the exact symbol you need to reference.

---

## Bounded exploration rules

1. **Trust the plan.** If the execution file names a path, file, schema, or command, use it as-is unless it fails verification. Do not confirm it by reading surrounding code.
2. **Start from the execution file.** It tells you what to do. If it is unclear, treat that as a blocker and report it.
3. **Read only files named in the current subphase.** If a subphase says create `foo.py`, you may read `foo.py` neighbors only if you need an import pattern.
4. **Grep before read.** Use `Grep` to find a symbol, then read the range around it.
5. **No broad searches.** Do not grep across `backend/app` or `frontend/src` with open patterns.
6. **Never re-read** unless you just edited the file.
7. **Run targeted verification only.** The subphase's deliverable command is the gate. Do not run extra tests "for safety."
8. **Stop on blockers.** If a verify command fails twice, stop and report. Do not dig for root causes across ten files.

---

## Per-subphase flow

For each subphase in the execution file:

1. Read the subphase (already in context from the file read at phase start).
2. Identify:
   - The file(s) to create/edit.
   - The concrete deliverable.
   - The verify command.
3. If a question arises, first check the baseline docs (findings/decisions/contract/general plan) already in context. Do not explore the codebase to answer it unless the docs are silent.
4. If editing an existing file, read the relevant range only. Do not read the whole file "to understand the pattern."
5. Make the change. Use the exact names, paths, and shapes from the execution file and contract.
6. Run the verify command.
7. Green → next subphase immediately. Red → fix once, re-verify. Still red → report blocker.

---

## Migration subphase

Handwritten migration only. After creating the migration file:

```bash
cd backend && pipenv run alembic upgrade head
```

If it fails, fix the migration and re-run. Do not read unrelated models or run unrelated tests. Continue only when exit code is 0.

---

## LOOP ship gate

Follow the execution file's ship gate exactly.

- P0 → local commit, no push.
- P1 → first push (opens PR, Revy starts).
- Mid phases → local commits, no push.
- Last phase → batch push with Revy-first + self-review before push.

Do not improvise push cadence.

---

## P0.0 review-context

If the execution file has a JSON blob, write it. If not, derive `rule_packs` from scope and write a minimal program entry:

- `backend/**` → `platform`, `backend`
- `frontend/**` → `platform`, `frontend`
- both → all three
- neither → `[]`

Keep `rule_packs_catalog`.

---

## After the last file

Chat summary: SHAs, PR URL, `active_program` null if required.

---

## Anti-patterns

- Reading files before the subphase requires them.
- Re-investigating decisions or contracts already documented in the baseline docs.
- Running full test suites after a narrow change.
- Re-planning or re-architecting mid-phase.
- Fixing things outside the execution file's scope.
- Continuing past a failing verify command without reporting.
- Adding defensive abstractions, helpers, or refactors not in the execution file.
