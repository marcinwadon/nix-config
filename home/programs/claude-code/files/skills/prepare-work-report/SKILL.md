---
name: prepare-work-report
description: >
  Prepare an on-call or triage report, a team action agenda, or a personal
  daily or standup recap. Use for full reports, change updates, handovers,
  and questions about what someone worked on during a specific period.
---

# Prepare a work report

## Set the scope before collecting evidence

- Establish the person or team, workstreams, time window and timezone from the
  request and current context. Resolve relative dates before querying. Use the
  requested day for a historical recap and distinguish work during that day
  from later status. State material assumptions and coverage gaps in the result.
- Choose the requested view. Full means a self-contained snapshot. For a full
  on-call report, query the entire open in-scope backlog regardless of age,
  plus relevant closed items and handoffs in the reporting window. A change
  report starts from a known checkpoint and revisits unresolved actions. A
  team action agenda includes only actions currently owed by that team.
- Use the team's applicable workflow and policy sources. Check project or
  team queues, relevant ticket and discussion histories, and code-review
  sources as needed. Follow pagination and thread replies. Treat a prior
  summary as a lead. If a source is inaccessible, name the gap and qualify
  affected claims, including totals and any claim of completeness.

## Confirm who owes the next action and when

- Check the current owning team, assignee, most recent confirmed transfer,
  requested review and explicit commitments. Track the next action separately
  from item ownership. A repository, component, mention, code owner or offer to
  investigate may establish involvement. Use an explicit assignment, review
  request, policy or confirmed commitment to put an action on the team's agenda.
  After a transfer, show the item as a handoff in a full report when relevant.
  Include it in the original team's agenda only for a documented remaining
  action that the original team owes. If ownership is unclear, record the gap.
- Report priority and impact as evidenced. For a deadline, cite an applicable
  current policy or a recorded explicit due date. For a policy clock, verify
  the exact item class, start or readiness condition, and clock state. When
  a general guideline is ambiguous for the specific intake type, report the
  ambiguity and leave the due time unset. Keep reminder thresholds and suggested
  dates separate from obligations. Identify inactive clocks and historical
  breaches as such.
- Check the latest substantive human response and any later unanswered
  questions, promises or review requests. Record the actor and next action
  where evidenced. Track the presence of a human response independently of an
  automated update, a workflow status or a clock ending.

## Check coverage before delivering

- For a full report, reconcile report items and counts against the inspected
  queues. Include unchanged open items, waiting items and outstanding promises.
  State any presentation limits and link an available complete inventory when
  the audience needs one. Carry only the team's own outstanding actions into
  its agenda.
- For a personal recap, search activity for the person across the requested
  workstreams. Check issue history, merged and open PRs, and relevant reviews,
  threads, investigations and verification notes. Prefer event dates to the
  current item status. A completed review or verification can be a contribution
  without a PR. State the actual stage of any investigation or spike.
- Link evidence near ownership, deadlines and material action or activity
  claims. Keep the report read-only unless the user separately authorized an
  external action. A scheduled or delegated brief retains its narrower limits
  and required output format.

## Review checklist with synthetic examples

| Evidence found | Expected treatment |
| --- | --- |
| A ticket moved from Web to Identity. Web's shared package appears in the discussion and a Web engineer offered help. | Identity owns it. A full snapshot can mention the handoff. Web's agenda includes only an evidenced follow-up that Web still owes. |
| A review request asks Web to review an Identity-owned change. | Include the Web review action. Identity remains the change owner. |
| A support request has blocker impact and no reply. A 24-hour policy is scoped to incident tickets. | Report blocker impact and the missing reply. Leave the support deadline unset. |
| A proposal is still in draft. Its review period starts when it is marked ready. | Report draft status and any evidenced remaining work. Leave the review due time unset. |
| An open ticket predates the week and has an unanswered follow-up. Its acknowledgement clock stopped and its last comment came from a bot. | Include it in the full snapshot and retain the owed follow-up. Report the stopped clock and check separately for a human reply. |
| On the requested Friday the person verified a dashboard, investigated a test split and merged a separate fix. Only the fix appears in authored PR search. | Include all three activities at their evidenced stage. Use Friday's evidence across issue, discussion and PR sources. |
