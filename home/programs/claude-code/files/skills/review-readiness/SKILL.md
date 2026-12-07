---
name: review-readiness
description: Decide whether to open or mark a pull request ready for review, or close a completed Jira spike. Use when publishing a PR, assessing an existing draft, or handing off finished investigation findings.
---

# Review readiness

## Pull requests

- Open a ready-for-review PR when the proposed change and its rationale are
  complete enough for a reviewer to assess. With `gh pr create`, omit `--draft`
  in this case. Mark an existing draft ready once its review blocker clears.
- Keep a draft when the user or repository requires it, the change is still
  incomplete, or missing evidence prevents meaningful review. Record the
  specific reason, who owns the next step, and what will make the PR reviewable.
  Recheck that condition before reporting the PR's status.
- If a check fails, compare with the target branch under equivalent conditions
  before calling it a baseline failure. Pending CI, a verified baseline failure,
  a merge dependency, or evidence that only exists after rollout can coexist
  with a reviewable diff. Document the evidence and tag the outstanding item
  with the stage it gates, such as merge or rollout. Honor any repository rule
  that requires it before review, and investigate unexplained failures.
- Read back the PR's draft state after publishing or changing it. When merge
  is authorized, continue to the merge after required checks and approvals are
  satisfied. Follow the repository's merge policy and verify the outcome.

## Jira spikes

Check the spike's acceptance criteria and Jira's available transitions. Once
the findings, recommendation, and follow-up tickets satisfy the criteria,
use Done if authorized and available. Use In Review when a specific acceptance
decision remains or the project workflow requires that transition. Link later
implementation or rollout work so it has its own owner and status. Re-read the
spike after transitioning it. If Jira blocks Done, report the actual unmet
requirement or permission.
