---
name: verify-current-state
description: Verify mutable facts before reporting current status or recommending action. Use for pull request queues and follow-up checks, on-call schedules, and claims about which capabilities exist or are available.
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

## Schedules and capabilities

- Read the current rotation and overrides from the scheduling service for the
  requested slot and timezone. A chat digest records a past observation. When
  official access is unavailable, state the gap and date any fallback.
- Verify implementation against current source, official documentation, or a
  direct repro for the relevant version. Verify availability separately against
  the session's tool inventory, permissions, and configuration. If all you can
  observe is a missing tool, report that scope.
