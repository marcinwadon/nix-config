---
name: remediate-recurring-failures
description: Diagnose a recurring engineering or automation failure when a workaround, manual triage, or a one-off exception has been proposed. Use for root-cause fixes and regressions that should be caught by an existing check or shared workflow.
---

# Remediate recurring failures

1. Trace the latest failing run through the automation that already owns it. Compare it with a known-good run and isolate the smallest change that reproduces the failure. Keep suspected causes provisional until the comparison or a repro distinguishes them from other plausible causes.
2. Fix the earliest owned layer that has enough information to enforce the intended behavior. Inspect how comparable callers handle it and reuse their mechanism where the contract matches. For a wrong decision, verify that the inputs express the intended rule before adding another gate. For an automated update failure, isolate the incompatible change and keep the updater handling compatible changes.
3. Use the existing test or CI entry point to exercise the mechanism. Show that the regression fails with the old behavior and passes with the fix, and check a nearby case that should still work. For a check that should reject an event, force that event and verify the check itself exits unsuccessfully.
4. Report the evidenced mechanism, the shared change, its verification, and the intervention someone may still need to make. Keep temporary containment explicit about when it can be removed. Propose recurring manual work only if you can identify the decision automation cannot handle and explain the ongoing cost.
