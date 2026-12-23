---
name: babysit-revy-pr
description: >-
  Poll Revy PR check until idle (120s), fetch revybot comments, fix valid
  findings, gate, commit and push, loop until solved. Use
  when user says babysit revy, fix revy on pr, revy poll loop, or /babysit-revy-pr.
---

# Babysit Revy PR

Post-push loop for **Revy** on our PRs (`integrations.revy: true`). Gates on the **Revy** GitHub check and `revybot` comments.

**Command:** `.cursor/commands/babysit-revy-pr.md` · **Ship gate:** [ship-changes](../ship-changes/SKILL.md) · **Orchestration:** [ORCHESTRATION.md](../../docs/review-pipeline/agents/ORCHESTRATION.md)

**Config:** `.agent/manifest.json` → `test_commands`, `integrations`, program `scope` (SSOT: `.revy/review-context.json`).

**Not:** merge, CI triage, or push while Revy is running. Greptile is off — do not invoke `babysit-pr`. **Not** local Bugbot — retired, skip it.

---

## Prerequisite

- **Revy product repos** (`integrations.revy: true`): invoke when user asks; no manifest flag required.

If no Revy check row on the PR (app suspended), poll step is a no-op — still fetch comments and fix actionable items.

---

## When

- **In LOOP:** dedicated Revy execution phase in a batch-push program (`phase-execution` runs the `WHILE` from that file — primary path).
- **Ad hoc:** user says *babysit revy*, *fix revy on pr*, *revy poll loop*, `/babysit-revy-pr`, or gives a PR number/URL with Revy follow-up.

**Not** a substitute for the self review (`code-self-review`) before the program's last push. **Not** part of default one-shot `ship-changes` unless user asks.

---

## Outer loop (until solved)

Repeat until **no unresolved actionable Revy findings** remain **and** Revy check is idle (`pass` / `fail` / `skipping` / `neutral`):

```text
1. Resolve PR + branch (checkout head if needed)
2. Poll Revy idle (120s interval) — see below
3. Fetch Revy comments — see below
4. Triage → fix valid findings only
5. Lint + tests per manifest test_commands and program scope
6. Commit + push (feature branch only; Revy idle first)
7. Go to step 2 (Revy re-runs after push)
```

**Solved:** no open `revybot` inline threads/comments requiring code changes, Revy idle on the current head sha.

**Stop early (report):** Revy suspended (no check row), no Revy result within 20 minutes of a push, a Revy 429 or DNS error (do not push again), user says stop, or only non-actionable INFO with explicit skip rationale.

---

## Step 2 — Poll Revy idle (120s)

**Poll interval:** `120` seconds between status checks.

```bash
PR=$(gh pr view --json number -q .number)
gh pr checks "$PR" 2>&1 | grep -iE '^Revy[[:space:]]'
```

| Revy status | Action |
|-------------|--------|
| `pending` / `in_progress` / `queued` | Sleep 120s, poll again |
| `pass` / `fail` / `skipping` / `neutral` | **Idle** only if the `Revy` check run is for the **current head sha** and `completed` — fetch comments |
| No `Revy` row | Idle (app suspended) — fetch comments anyway |

Use `sleep 120` (Shell) between polls. Do not push during `pending` / `in_progress` / `queued`.

---

## Step 3 — Fetch Revy comments

**Prefer GraphQL** (thread resolved/outdated):

```bash
OWNER=$(gh repo view --json owner -q .owner.login)
NAME=$(gh repo view --json name -q .name)
PR=$(gh pr view --json number -q .number)

gh api graphql -f query='
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100) {
        nodes {
          isResolved
          isOutdated
          comments(first: 20) {
            nodes { author { login } body path line originalLine }
          }
        }
      }
    }
  }
}' -f owner="$OWNER" -f name="$NAME" -F number="$PR"
```

**REST fallback** (inline review comments):

```bash
gh api "repos/$OWNER/$NAME/pulls/$PR/comments" \
  --jq '.[] | select(.user.login|test("revy";"i")) | {path, line, body}'
```

**Issue comments** (check summary / narrative):

```bash
gh pr view "$PR" --comments
gh api "repos/$OWNER/$NAME/issues/$PR/comments" \
  --jq '.[] | select(.user.login|test("revy";"i")) | {body}'
```

Filter: `author.login` matches `revy`, `revybot`, `revybot[bot]`; skip `isResolved` / outdated threads unless user asks to reopen.

**Count check:** open findings = check-run summary "Still open on PR" (`gh api repos/$OWNER/$NAME/commits/<head_sha>/check-runs --jq '.check_runs[] | select(.name=="Revy") | .output.summary'`) plus unresolved threads. Confirm raised = resolved + still open. A reply alone does not close a thread; it closes only when resolved (or dismissed by the owner).

---

## Step 4–7 — Fix, gate, ship

| Step | Rule |
|------|------|
| Triage | Fix valid bugs and pack anti-patterns on **touched files** (even unchanged lines). Skip file-wide restyle / ~150-line nits (state why). Prefer minimal diff. |
| Lint | Per manifest `test_commands` — e.g. `pipenv run ruff check --fix .` then `pipenv run ruff check .` |
| Tests | Targeted pytest / Vitest for touched modules; `backend_test` / `frontend_test` for broad regressions per scope |
| Commit | Plain message — no `--trailer`, no `Co-authored-by: Cursor` — e.g. `fix: address Revy findings on PR #<n>` |
| Push | Feature branch only; **never** while Revy `pending` / `in_progress` / `queued` — see [ship-changes Revy gate](../ship-changes/SKILL.md#revy-gate-before-push) |

After push, **always** re-enter poll loop (step 2) before declaring done.

---

## Output

Per iteration, short table:

| Severity | Location | Finding | Action |
|----------|----------|---------|--------|
| … | `path:line` | one line | fixed / skipped / pending Revy |

Final line: PR URL, last commit sha, Revy check status, open thread count.

---

## Do not

- Push while Revy is running.
- Commit on `main` / `master` / default prod branch.
- Empty commit unless re-triggering Revy after idle with no code changes (rare — see ship-changes).
