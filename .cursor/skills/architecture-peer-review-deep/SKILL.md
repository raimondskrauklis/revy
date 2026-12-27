<!-- .cursor/skills/architecture-peer-review-deep/SKILL.md -->

---
name: architecture-peer-review-deep
description: >-
  Tight, output-first peer review of findings + general plan. Focus on locked
  decisions, phase goals, and whether cited paths exist. Minimal exploration.
---

# Architecture peer review (deep / bounded)

Read-only review of one baseline doc set (findings + general plan). Goal: catch decision/planning blockers before execution planning starts.

**Forbidden:** edit findings, general plan, execution files; fix gaps; run commands; create commits.

**Allowed:** create/update files under `<plan-folder>/reviews/architecture-peer-review/` only.

---

## Core rule: decisions and cited paths, not deep archaeology

Answer one question:

> **Are the locked decisions internally consistent, and do the cited paths look real?**

You are not auditing the whole codebase. You are checking whether the plan is grounded enough to execute.

---

## Entry

User attaches plan folder or docs.

1. Read `*_FINDINGS.md`.
2. Read `*_DECISIONS.md` (or `DECISION_REGISTER.md`) if present.
3. Read `*_API_CONTRACT.md` if present.
4. Read `*_GENERAL_PLAN.md`.
5. For each phase block (`## P0`, `## P1`, …), verify only the paths or claims it explicitly cites.

---

## Bounded exploration rules

1. **Verify existence, not contents.** Use `Glob` or single `Grep` to confirm a cited path exists. Do not read the file to "understand it."
2. **One lookup per cited path.** If a phase block cites `backend/app/services/foo.py`, run one `Glob`/`Grep`. Done.
3. **No precedent-wave safaris.** If the plan references a precedent (e.g. "same shape as `price/`"), confirm that directory exists with one `Glob`. Do not read its contents unless a locked decision depends on it.
4. **Read ranges, not files.** If you must read a decision register or contract, read only the relevant section.
5. **Never re-read** in the same session.
6. **Stop at the first blocker.** Write the finding and move on.

---

## Review artifact

```
<plan-folder>/
  reviews/
    architecture-peer-review/
      README.md
      pass-01-YYYY-MM-DD.md
```

---

## Per-section review flow

For each general-plan phase block in order:

1. Does it state a goal and scope?
2. Does it cite paths that exist or are plausibly named new files?
3. Does it contradict findings or decisions locked decisions?
4. Does it match the API contract if one exists?
5. Does it leak scope from later phases without marking deferred?
5. Is the deliverable/test gate named concretely?

Write findings before the next section.

If clean: one line `**Pn — no gaps found.**`

---

## Severity

| Severity | When |
|:---|:---|
| **critical** | Locked decision contradicts another; cited core path missing with no replacement; goal is unimplementable as stated. |
| **high** | Scope leak or omission likely to cause rework; missing verification gate; cited path stale/wrong. |
| **medium** | Vague phase boundary; missing out-of-scope note; unclear deliverable. |
| **low** | Wording. |

---

## Output per section

```markdown
## Pn — (phase title)

| Severity | Area | Finding |
|:---|:---|:---|
| high | scope | ... |

**Verified OK:**
- `path` exists.

**Assumptions:**
- Did not verify `X`.
```

Max 2 assumptions per section.

---

## Chat response

1. One sentence: pass number, scope, BLOCK yes/no.
2. Link to pass file.
3. Link to review README.
4. Critical/high titles only.
5. If BLOCK: one-line first fix.

---

## Anti-patterns

- Reading execution files (use `execution-peer-review-deep`).
- Grepping the whole repo to "validate approach."
- Reading precedent packages deeply.
- Writing long architectural recommendations.
