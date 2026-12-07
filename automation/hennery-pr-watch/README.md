# PR follow-ups

A deterministic watcher discovers the configured author's current and future
open PRs, classifies whose next action is needed, and launches one scoped
Hennery worker for a new author-action event. Unchanged polls do not use an LLM.
An initial bounded triage reconciles old feedback with the current head; stale
review prose is not proof that a fix remains outstanding.

New/edited external conversation or unresolved review comments, active reviews,
failed exact-head checks and confirmed merge conflicts are inputs. Waiting for
review, human QA or a maintainer's workflow authorization is an external wait.
Other assignees are often reviewers/testers and do not alone hold a work lock.
Drafts and genuine `in-progress`/manual holds are left alone. Successful CI
polling, the worker's own replies and its own pushed head do not loop into jobs.

The operator must explicitly approve fixes, tests, fork pushes and review
replies. This program never merges, enables auto-merge, enters merge queues or
changes upstream labels/assignees. It uses a personal follow-up workflow, not
the repository's auto-review/pipeline/merge skills. Workers must respect actual
active claims and project instructions, assess feedback, test appropriate
changes, preserve intervening commits and stop for an operator decision.
Coordination stays private: no public reservation, start, progress, claim/release
comments or unsolicited work summaries. Public replies answer an existing
question, request or review point naturally in the operator's voice, with the
verified fix/validation when relevant. A push alone does not require a comment.
Progress and waiting status go to the private Assistant.

## Separation

The GitHub credential stays in the source identity. `source.py` verifies that
identity with `gh api user`, fetches complete comment/review/check pages and
returns a scoped snapshot. A dedicated restricted SSH key can expose only this
command, with a private static source config. It also prepares isolated detached
worktrees for canonical own PR heads. Cleanup removes only its own marked,
clean worktrees whose head is published on that PR; unfinished work is retained.
No main checkout switch, stash, forced cleanup or GitHub mutation occurs there.

Read-only GitHub requests retry HTTP 502, 503 and 504 up to three attempts
within a single request budget. Authentication, repository access and rate-limit
failures get distinct status categories. When a refresh fails, the last verified
snapshot remains available with its age in `last_success_age_seconds`. The
controller waits for a successful read before dispatching or settling work that
depends on GitHub.

Discovery skips authored PRs outside the configured fork while preserving
authentication and read errors. A PR changed before worker admission is retired
for a fresh poll. Prepared jobs recheck current worker policy before dispatch.
The approval and enabled flags must be actual JSON booleans.

The watcher runs in the Assistant identity with its existing operator grant.
That credential is never copied into the GitHub identity. It checks worker
host/hat/cwd/runtime before sending the brief. Workers run in their own hat and
model account, explicitly requesting configured `agent_config` (default:
`{"mode":"auto"}`) and confirming the effective mode before sending work.
An operator can select `{"mode":"bypassPermissions"}`. Already admitted jobs
retain their original config; new defaults never rewrite their commands.
Other runtime defaults remain with the hat.
Permission requests remain in Hennery's operator UI.

The first brief is durable before worker creation. Exact commands and keys are
durable before HTTP admission. Lost responses use
the same intent/key; a permission wait or uncertain delivery never launches a
replacement job. Completion requires the canonical turn's bounded structured
report, matched to the current PR head. Reports remain agent-authored claims;
test results are not independently attested by this watcher. GitHub gates still
apply, and green-looking metadata alone is never called approval to merge.

## Deployment

Build with `nix build` here, retaining sibling `hennery-assistant` in the same
source tree. Its published transport helpers are reused directly. Root the
closure on both execution identities. The build smoke-checks both installed CLI entry points. Tests:
`nix develop -c python3 test_watch.py -v`.

Keep private configs and state mode 0600 in owned mode-0700 directories.
Example source config (the executable is `hennery-pr-source CONFIG`):

```json
{
  "repo": "example/project",
  "fork": "operator/project",
  "author": "operator",
  "gh": "/home/source/.nix-profile/bin/gh",
  "git": "/home/source/.nix-profile/bin/git",
  "checkout": "/home/source/Projects/project",
  "worktree_root": "/home/source/Projects/pr-followup"
}
```

Its standard input is one bounded JSON request, `{"action":"snapshot"}` or
an internal prepare/cleanup request. Put a wrapper with the fixed config into
the dedicated SSH key's forced command; disable PTY, forwarding and agent access,
restrict source address, and use an already trusted pinned host key.

Example controller config (`hennery-pr-watch --config CONFIG tick|status`):

```json
{
  "enabled": false,
  "repo": "example/project",
  "fork": "operator/project",
  "author": "operator",
  "origin": "https://hennery.example",
  "host_id": "host-worker",
  "hat_id": "hat-worker",
  "agent": "claude",
  "operator_approved_push_and_replies": true,
  "allow_merge": false,
  "poll_seconds": 300,
  "max_job_seconds": 5400,
  "state_dir": "/home/assistant/.local/state/pr-watch",
  "assistant_config": "/home/assistant/.config/hennery-assistant/config.json",
  "public_status_file": "/home/assistant/Projects/assistant/pr-status.json",
  "snapshot_command": ["/usr/bin/ssh", "-F", "/dev/null", "-T", "source-alias", "source"]
}
```

Use the deployment's real restricted SSH options. Run a dry snapshot and verify
the account, repository, PR heads and pagination before enabling the controller.
A separate lingering user timer may tick once a minute; GitHub polling is
bounded by `poll_seconds`, while accepted workers are observed between polls.
Only one PR worker is active. The watcher writes a concise private status index
and reports changed state/results into the Assistant's existing inbox. The
Assistant conversation is not used as the polling loop or full PR history.

On a business decision, the worker reports `needs_operator` and that PR pauses.
After the operator answers, queue a fresh explicit decision with a stable key:

```sh
hennery-pr-watch --config CONFIG resume --pr 42 \
  --reason 'Operator decision and scope' --request-key decision-unique-key
```

This cannot duplicate an unsettled worker. A missing/invalid report, identity
change or uncertain operation requires inspection of the original worker and
receipts; deleting the ledger to retry is unsafe. Disabling the watcher prevents
new advances and leaves already accepted Hennery work intact. Stop/cancel such
work explicitly in Hennery when intended. After a successful cycle the worker
session is closed with its canonical history retained; a session adopted for
another active turn is left alone. Preserve retained worktrees when recovering.

Closure rechecks identity, policy, last turn and every visible queue immediately
before the request. Missing current-work evidence leaves the session and worktree
untouched. The external close API has no atomic expected-turn guard.
Notifications use durable retry keys when the Assistant inbox is full, so a
completed job can finish while its result waits for inbox capacity.

After fixing a failed provider login, explicit recovery is available with the
same `--pr`, `--reason` and `--request-key` arguments, using `recover` instead
of `resume`. It requires the original prompt's failed terminal receipt and an
idle worker with no queued/adopted turns. Recovery closes that exact worker,
preserves the failed job and worktree for inspection, and queues one new
follow-up. For a terminal resume failure before the first turn, inspect and
close the empty worker in Hennery before invoking `recover`. The watcher
verifies closure and the absence of current, previous or queued work. Reuse
the same recovery key if closing is pending or its response was lost. This is
never an automatic retry loop for authentication failures.

The private state/receipt ledger has a separate bounded 64 MiB read budget.
Accumulating PR evidence can exceed the shared 1 MiB JSON response limit;
this does not relax network, configuration or credential file limits, and
never resets or discards an oversized ledger.
Writes enforce the same byte budget before replacing the ledger. A size-limit
failure preserves the last readable checkpoint for inspection and recovery.
