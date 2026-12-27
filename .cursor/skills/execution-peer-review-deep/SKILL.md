<!-- .cursor/skills/execution-peer-review-deep/SKILL.md -->

---
name: execution-peer-review-deep
description: >-
  Tight, output-first peer review of per-phase execution files. One file at a
  time, minimal reads, act-don't-explore. Writes findings to
  plan-folder/reviews/execution-peer-review/.
---

# Execution peer review (deep / bounded)

Read-only review of per-phase execution files before `phase-execution`. Goal: find blockers fast, not catalogue everything.

**Forbidden:** edit execution files, general plan, findings; fix gaps; run `phase-execution`; create commits.

**Allowed:** create/update files under `<plan-folder>/reviews/execution-peer-review/` only.

---

## Core rule: read to act, not to understand

You are not here to learn the codebase. You are here to answer one question per execution file:

> **If I implement exactly what this file says, will it work and stay in scope?**

Stop reading the moment you can answer that. Stop verifying the moment you have evidence.

---

## Entry

User attaches plan folder or README or single execution file.

1. Read the folder `README.md` execution table to get file order.
2. Read baseline docs **once**: `*_FINDINGS.md`, `*_DECISIONS.md` (or `DECISION_REGISTER.md`), `*_API_CONTRACT.md` if present, `*_GENERAL_PLAN.md`. These are standard for our programs; read them all if they exist in the plan folder.
3. Then open **one** execution file, review it, append findings, then open the next.

Announce in chat: plan folder, phase count, file list, pass number, and **this review's mode**.

---

## Bounded exploration rules

1. **Grep before read.** Use `Grep` or `Glob` to locate symbols/files. Never read a whole file just to find one function or table.
2. **Read ranges, not files.** If a file is >200 lines, use `offset`/`limit` to read the relevant block only.
3. **One file per claim.** Verify each execution-file claim with at most one tool call. If you need more, mark it `assumption` and move on.
4. **No broad searches.** Do not grep across `backend/app` or `frontend/src` with open patterns. Search the exact symbol/path named in the file.
5. **No directory listing for context.** `ls`, `find`, `Glob` only to confirm a specific path exists.
6. **Never re-read** a file already in this session unless it changed.
7. **Stop when actionable.** As soon as you find a critical/high gap, write it. Do not keep digging to prove more.

---

## Review artifact

Same layout as `execution-peer-review`:

```
<plan-folder>/
  reviews/
    execution-peer-review/
      README.md
      pass-01-YYYY-MM-DD.md
```

Update `README.md` every pass.

---

## Per-file review flow

For each `*_Pn_EXECUTION.md` in order:

1. Read the file.
2. Identify the **phase goal**, **locked decisions**, **out of scope**, and **subphases**.
3. For each subphase:
   - Check that `What`, `Files`, `Deliverable` are present and concrete.
   - If the subphase names existing paths, verify they exist with **one** `Glob` or `Grep`.
   - If the subphase names new files, note them as planned.
   - Check the deliverable has a verify command or concrete green condition.
4. Cross-check against:
   - General plan matching `## Pn`
   - Findings locked decisions
   - Decisions/contract files (`*_DECISIONS.md`, `*_API_CONTRACT.md`) for locked choices and API shape
   - Prior phases **only as referenced in this file**
5. Write findings for this file before opening the next.

If the file is clean: one line `**Pn — no gaps found.**`

---

## Severity (use strictly)

| Severity | When |
|:---|:---|
| **critical** | Would break the build, require rework, or violate a locked decision. Implementation would fail. |
| **high** | Contradicts findings/general plan, vague deliverable that invites scope creep, missing gate, or API/schema mismatch. |
| **medium** | Unclear but probably fixable during execution; missing verify detail; naming inconsistency. |
| **low** | Wording, formatting, optional clarity. |

Do not inflate severity to justify more reading. One critical is enough to block.

---

## Output per file

```markdown
## Pn — `<path>`

| Severity | Area | Finding |
|:---|:---|:---|
| critical | schema | ... |

**Verified OK:**
- `path` exists (lines N–M).

**Assumptions:**
- Did not verify `X` because not named in this file.
```

Max 3 assumptions per file. If you need more, you are over-reading.

---

## Chat response

1. One sentence: pass number, scope, BLOCK yes/no.
2. Link to pass file.
3. Link to review README.
4. Critical/high titles only.
5. If BLOCK: one-line what must be fixed first.

---

## Anti-patterns

- Reading all execution files first.
- Reading files not named in the current execution file.
- Running commands, tests, migrations, or linters.
- Writing a dissertation. Findings file is the SSOT; chat is short.
- Repeating searches already done.
