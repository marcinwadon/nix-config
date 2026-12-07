Review and address comments on PR #$ARGUMENTS.

## Instructions

1. Fetch all review comments and conversations:
   - `gh pr view $ARGUMENTS --json reviews,comments`
   - `gh api repos/{owner}/{repo}/pulls/$ARGUMENTS/comments`
   - `gh pr view $ARGUMENTS --comments`

2. Checkout the PR branch if not already on it:
   - `gh pr checkout $ARGUMENTS`

3. For each unresolved comment/suggestion:
   - Read the relevant file and surrounding context
   - Assess if the feedback is valid and actionable
   - Categorize: **address** (implement the fix) or **skip** (explain why)

4. Implement fixes for all "address" items

5. Lead with the outcome of the review follow-up and link the PR. Summarize
   the local changes and explain why any feedback was left as-is. Say which
   feedback still needs action and who acts next.
   If you need a decision, explain the concrete choice, your recommendation,
   and what that choice changes.
6. If reporting a merge blocker, check the current PR head and the evidence
   for that blocker, such as the review decision, required checks, conflicts,
   or unresolved threads. You can inspect the first three with
   `gh pr view $ARGUMENTS --json headRefOid,mergeStateStatus,mergeable,reviewDecision`
   and `gh pr checks $ARGUMENTS --required`. Explain the specific condition in
   plain language (for example, "a required approval is missing"). If the
   evidence only shows `BLOCKED`, say that the cause could not be verified and
   what still needs checking.

## Important
- Do NOT commit automatically — let me review the changes first
- Do NOT post replies to GitHub comments
- If a comment suggests an approach that conflicts with project conventions (CLAUDE.md), flag it
- When an ambiguous comment requires my decision, explain the choice as above
  and continue handling independent comments.
