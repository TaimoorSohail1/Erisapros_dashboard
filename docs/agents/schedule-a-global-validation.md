# Schedule A automation and selected-client validation

## Acceptance criteria

- Retest all current filings belonging to the same 50 client groups captured in `selected-scope.json`; record any additions or removals explicitly.
- Preserve source packages, reviewer edits, Keep Current selections, verified receipts, account routing and authorization restrictions.
- During validation, send no FT Williams mutations, approve no filings and dispatch no Bring Forward jobs.
- Scope each independently completed Schedule A within an upload separately, including repeated contract numbers with different coverage. A conflict in one must not stop an independent sibling.
- Compare canonical scalar values, skip unchanged values, and recover clear source values without accepting contradictory source evidence.
- Classify explicit commission as Commission. Classify confirmed other broker compensation as Fees and sum its components for the verified recipient within that Schedule A. Preserve printed source categories separately from the configured outbound categories.
- Verify complete broker lists and reconciled payments automatically. Keep genuinely incomplete, conflicting or ambiguous evidence reviewable.
- Display readiness from the full workflow decision, including broker and destination prerequisites.
- Leave Question 11 unchanged for the later release.
- Verify every selected filing/group in the live browser and produce searchable HTML and CSV results: Passed, Genuine Review, Missing Prerequisite, or Fix Required. Repeat corrections and regression checks for remaining unnecessary holds.

## Durable validation-only reservation

Administrator routes under `/api/automation-validation-runs` create a frozen run, retrieve it, and reevaluate a member filing. Run creation reserves existing automation leases and rejects claimed browser jobs. A PREPARING run suppresses writes before filing bindings are saved; a partial failure therefore retains its hold. Retrying the same run is idempotent and cannot change its filing scope.

Suppression is enforced at filing approval, automatic dispatch, local-agent enqueue/claim/preflight/dispatch, server browser operations, and FTW XML transport/retries. Guard reads use the Mongo primary. The run captures source-document identity and both FTW and external plan/year identities. Reads and comparison refreshes remain available. Completed receipts are preserved.

The UI displays Validation only and disables sending for bound filings. COMPLETE records results, but does **not** release suppression. There is deliberately no automatic expiry or release endpoint. The validation guard remains active at handoff; restoring sending requires a separately authorized release action.

## Release and evidence

Ship the guard before live reevaluation. Keep production dependency versions and settings unchanged. Record the tested commit, image digest, deployed task definitions and frontend assets. Capture the run's frozen scope, source bindings, before/after decisions, protected-data checks and no-write evidence. A passing unit suite alone does not prove the 50-client live acceptance criteria.
