## Match the change to the requested outcome

Before choosing an implementation, check the current code path and the closest
analogous fix or workflow for a solution you can reuse. Choose the smallest
change that satisfies the requested acceptance criteria and preserves existing
ownership and layout where they already work.

Before adding a runtime, dependency, service, credential, or data format,
identify the specific requirement the current stack, source, or authorized
access cannot meet. Check existing permissions before proposing new access.
When reviewing the diff, drop unrelated cleanup or consolidation and handle
it separately if it has an agreed purpose.
