Investigate Jira ticket $ARGUMENTS and prepare for implementation.

Use Jira in read-only mode for this investigation. Return findings and proposed
next steps in the current conversation. Creating follow-up tickets, posting
comments, editing the ticket, and changing its status require their own explicit
instruction. An `In Review` status carries no publication approval.

Before publishing a recommendation, decision, or commitment on the user's
behalf, use the exact wording and destination the user supplied or approved.
If either needs approval, show the full draft and destination in the current
conversation. Keep proposed owners, recurring work, and other unapproved
commitments in the conversation.

## Instructions

1. Fetch ticket details from Jira:
   - Get the ticket summary, description, acceptance criteria, and status
   - If it's a subtask, also fetch the parent ticket for full context
   - Check for linked tickets or blockers

2. Check live ownership using the read-only evidence steps in
   `ticket-ownership-preflight`. Report the assignee, current claims, linked
   and independently found PRs, and any source you could not verify. If there
   is an owner or overlapping PR, focus on assessing that work and its next
   action. Run the preflight again if implementation or assignment follows.

3. Search the codebase for existing work:
   - Look for branches referencing the ticket ID: `git branch -a | grep -i $ARGUMENTS`
   - Search git log for commits: `git log --all --oneline --grep="$ARGUMENTS"`
   - Search for the ticket ID in code comments or TODOs

4. Analyze what already exists:
   - If there's a related branch, check what's been implemented
   - Search for feature flags associated with this ticket
   - Identify relevant components, services, or modules in the codebase

5. Summarize findings:
   - **Ticket**: title and key requirements
   - **Status**: what's already done vs what's remaining
   - **Relevant code**: key files and components involved
   - **Dependencies**: other tickets, libraries, or teams involved
   - **Feature flags**: any flags that gate this feature

6. Propose next steps and enter plan mode if implementation is needed

## Important
- Use Atlassian MCP tools for Jira access
- Read actual code before making assumptions about what exists
- If the ticket references Figma designs, note the links
