# Bugbot — review pipeline contract

**Active program:** edge-case-judge — Reviewer marks low-probability findings with `potential_edge_case`; flagged findings enter the judge regardless of severity; judge gets the capped file patch plus reviewer retrieval chunk.

When reviewing **backend** changes for this program, treat these as authoritative:

- [EDGE_CASE_JUDGE_P0_EXECUTION.md](../docs/review-pipeline/edge-case-judge/EDGE_CASE_JUDGE_P0_EXECUTION.md) — P0 execution (flag, gate, migration `0037`)
- [EDGE_CASE_JUDGE_FINDINGS.md](../docs/review-pipeline/edge-case-judge/EDGE_CASE_JUDGE_FINDINGS.md) — findings, ED-Q1–Q10 decisions registry
- [EDGE_CASE_JUDGE_GENERAL_PLAN.md](../docs/review-pipeline/edge-case-judge/EDGE_CASE_JUDGE_GENERAL_PLAN.md) — P0–P3 goals and deliverables

**Agent workflow:**

- [agents/prompts/](../docs/review-pipeline/agents/prompts/) — VERB + OUTPUT_FORMAT
- [CURSOR_AGENT_WORKFLOW.md](../docs/utils/CURSOR_AGENT_WORKFLOW.md) — roles + verbs quick ref
- [agents/prompts/ROLES.md](../docs/review-pipeline/agents/prompts/ROLES.md) — master/reviewer boundaries
