---
name: verify-current-state
description: Verify mutable facts before reporting current status or recommending action. Use for pull request queues, who has the next action, whether a contribution landed through another PR, on-call schedules, and service capabilities.
---

Use historical notes, previous reports, and notifications to find candidates.
Read the authoritative source again before making a present-tense claim. Give
the source and observation time or read window, with a timezone. If the read
fails or excludes part of the scope, say which facts remain unverified.

## Pull requests

For a known list, run the bundled read-only helper from this skill directory
using the GitHub identity authorized for that scope. Supply each
`owner/repo#number` or GitHub.com pull request URL as a separate argument.

```sh
python3 scripts/github_snapshot.py 'example/project#12' 'example/project#34'
```

Use the reported observation window and coverage. A partial result exits 1 and
still emits JSON. Only put rows with fresh `OPEN` state in the open queue. Check
`currentHead` on individual reviews and use GitHub's aggregate review decision
for the PR. Follow comment links and inspect relevant thread replies before
assigning a next action. A null rollup, omitted history, or unknown mergeability
cannot establish readiness. For a merge recommendation, also verify required
checks, applicable rules, and queue state. Refresh an affected row after a new
commit, review, notification, or status correction. A refresh of a known list
does not discover newly opened PRs.

### Next action on an open PR

- Identify each active blocker and who can move it. Read current-head review
  feedback and thread replies for a concrete author action such as a change,
  question, failed required test, or confirmed conflict. Review requests identify
  outstanding reviewers. An assignee may be a reviewer or QA owner.
- Check individual CI contexts and whether they are required. If the rollup
  is incomplete, a check failed to start, or the PR is from a fork and CI is
  blocked, inspect Actions runs for the current head. An explicit approval hold
  can appear there even when the rollup only says failure. A startup failure alone
  leaves the cause unknown. Assign a confirmed fork approval hold to a
  maintainer. A review or QA wait and a pending run each have their own next
  actor or event.
  Use the base repository and `headRefOid` from the snapshot with
  `gh api --paginate "repos/OWNER/REPO/actions/runs?head_sha=HEAD_SHA&per_page=100"`.
  Verify the run's source and link it when it explains the wait.
- Check whether a bot's review is reporting an external gate or asking for a
  code change. Report concrete author actions alongside any external waits.
  Missing or truncated signals stay unverified. Report waits privately without
  posting reminders or reservation comments.

### Work taken forward in another PR

- Read the original PR and candidates from its timeline (including cross-links
  and closing comments). Search open and merged PRs by ticket and symptom.
  Check the candidate's diff, target branch, and merge state. A takeover of
  review or a link in conversation is insufficient evidence of code reuse.
- Verify what landed using the merged commit and history of the intended target
  branch. For an original commit with a stable SHA, check ancestry against the
  successor's merge commit and confirm the successor introduced it. When a
  squash, rebase or cherry-pick rewrites the SHA, compare the actual change and
  check author or co-author credit on the landed commit. The snapshot shows
  authors of the merge commit only. For a merge that retains separate commits,
  inspect those landed commits directly. PR author and commit author may differ.
- Report the original PR's outcome, then link the successor PR and the landed
  commit when verified. Distinguish an open successor, landed code with credit,
  an equivalent change from independently authored earlier work, and unresolved
  provenance. A closed original or similar diff alone does not establish credit.

## Schedules and capabilities

- Read the current rotation and overrides from the scheduling service for the
  requested slot and timezone. A chat digest records a past observation. When
  official access is unavailable, state the gap and date any fallback.
- Verify implementation against current source, official documentation, or a
  direct repro for the relevant version. Verify availability separately against
  the session's tool inventory, permissions, and configuration. If all you can
  observe is a missing tool, report that scope.
