# Global review and import fixes

Approved behavior: Question 11 always proposes No and never requires a field
decision; saves acknowledge a durable command before vendor work; harmless
address formatting compares equal with source-supported ZIP recovery; identical
Schedule A bytes within the same workspace/client/filing year have one active
filing regardless of ShareFile IDs. Existing duplicates are consolidated with
history, decisions and vendor receipts preserved. Explicit rescan remains usable.

## Delivery slices and acceptance

- [ ] Question 11: canonical No/FTW 2, original reading retained, matching No
  skipped, blank/Yes updated automatically; revise deferred policy/tests.
- [ ] Durable asynchronous decisions: opt-in 202 with operation/revision/status,
  authenticated status polling, idempotent requests, restart-safe outbox/worker
  lane, fresh Keep Current validation and pre-send checks, unrelated rows usable.
- [ ] Address comparison: shared existing normalizer on all relevant paths,
  punctuation/spacing/case equivalence; ZIP, unit and street-number differences
  preserved; source-supported recovery without guessing missing digits.
- [ ] Imports: unique database content ownership, aliases and reusable failed
  jobs, changed document/version and worksheet refresh handling, deleted-owner
  release, explicit in-place rescan, child Schedule A isolation.
- [ ] Existing duplicates: reviewed dry run and backup; canonical receipt first,
  then reviewer-owned record, then oldest; validate bindings and retain genuine
  conflicts/unknown outcomes; supersede redundant rows without replaying writes.
- [ ] Integrated regressions, concurrency/retry/restart tests, code review and
  browser QA, merge/release with additive schema and rollback-ready images.
- [ ] Live Orange Bank validation, remaining client cohort coverage, before/after
  save timings, duplicate import repeats, preservation checks and final report.

## Measures and constraints

Target save acknowledgement: p95 under one second on a normal connection;
vendor verification remains visibly pending until successful. No false saved
state, no lost manual choices, no duplicate provider/vendor submissions.
Question 11 is the specifically approved exception to ordinary conflict review.
All other destination/access/readback and provenance protections remain.
The first-50 historical scope now excludes explicitly deleted clients unless
the user has deliberately reimported them. Report actual current coverage.

## Current evidence

At 2026-12-08 09:23 UTC, Orange Bank has 16 active root filings for 8 distinct
Schedule A hashes. Every hash occurs under two different ShareFile item IDs;
each pair includes an original item and a newly uploaded copy. Current import
matching uses source IDs/path package keys rather than atomic content ownership.
Keep Current calls a fresh vendor comparison and both decision paths await
automation before replying. Address punctuation normalization already exists;
the reported example additionally differs in ZIP digits (1094 versus 10940).

## Implementation evidence (local; release not yet verified)

- Question 11 policy and durable decision commands are implemented in commits
  cbce1ec and 734628c. Source Yes is retained; outgoing No is FTW indicator 2.
- Import integration tests now exercise actual ShareFile scans with different
  source IDs, concurrent scans, interrupted creation, deletion/reimport,
  worksheet changes, explicit rescans and failed-job checkpoint retention.
  The same tests run against MemoryRepository and an isolated localhost MongoDB.
- Identical content owns stable filing/job IDs; a durable outbox survives HTTP
  or worker interruption. A filing-wide extraction lease prevents overlapping
  provider submissions. Rescans retain field IDs and applicable reviewer choices.
  Prior receipt/field/review snapshots are retained before extraction resets the
  current verification state; an old receipt does not verify a new comparison.
- Address tests follow worksheet parsing through real review and outgoing XML.
  Equivalent formatting produces no address write; different ZIPs/units remain
  conflicts. Numeric token boundaries are retained so 12 3 is not house 123.
- Read-only source verification on 2026-12-08 confirmed that Orange Bank's
  original DOCX itself says `212 DOLSON AVENUE MIDDLETOWN NY 1094` (SHA-256
  `20bcb7cbd6a1b2597359df1a36b71d5d8ffd1a23fec7c82c550971c22f1695db`).
  The extractor reproduced it faithfully. Do not invent the missing zero or
  suppress its real disagreement with FTW ZIP 10940.

Still required before completion: full regressions and independent boundary
review; existing duplicate dry run/consolidation and identity backfill; browser
QA/timings; PR merge/release and actual live cohort validation/report. Content
deduplication remains disabled until the backfill and release sequence is ready.

Rollback must disable new async acceptance/intake, drain accepted decision and
import outboxes using the compatible worker, then restore the previous images.
Never delete accepted commands or restore an entire old database over decisions.

Validation on 2026-12-08: full backend run reported 3,815 passing tests, three
skips and 330 passing subtests; its one failure was an outdated index fixture
that omitted the new collections. After updating that fixture, all 13 repository
resilience tests passed. The frontend production build and `test:review-ui`
contracts passed. These checks do not substitute for browser/live validation.

Further boundary checks: identical client display names in different physical
client folders remain separate. Stable client-folder IDs survive full/partial
scan path prefixes. Compressed immutable history lives in file storage with
SHA-256 references in MongoDB, avoiding large repeated database snapshots.
Canonical selection preserves verified receipts, then reviewer choices, then
the oldest record; active/uncertain writes, different destinations and choices
that need rebinding block consolidation until reconciled.

Controlled local browser QA used the native UI/API/worker with a synthetic FTW
boundary. Keep Current acknowledged durable choices with HTTP 202 in 31.22,
3.87, 18.63 and 13.88 ms (server timings; not a production latency claim).
The UI showed Choice received/Verifying choice while unrelated rows remained
usable; two choices completed without losing either. Reload during verification
rediscovered the pending command. A forced fresh-query failure showed Choice was
not applied, retained the original proposal and conflict, and restored controls.
Q11 appeared only as automatic No in Will Update, with no choice controls; a
comma/case/spacing-equivalent sponsor address showed No change in All Fields.

PR #214 targets the actual production branch `codex/automated-ftw-workflow`
(baseline 812fe35), matching prior production PRs. `main` is an older branch and
must not be used as this release's baseline.

Additional release checks on 2026-12-08: 66 targeted integration tests passed,
including native MongoDB decisions/imports and existing source-group workflows.
Two further restart tests passed after simulating a connection loss immediately
after the first child view was updated. Changed worksheets now refresh only
shared Form 5500 fields through a compressed, immutable resume journal; unchanged
Schedule A pages, view IDs and reviewer choices remain independent. Webhook
intake resolves actual ancestor folder IDs even when a display path is supplied.

The first candidate container build (6f74b63) failed because upload tests wrote
into its read-only source mount. It was not deployed. The build helper now gives
only the upload scratch directory a writable mount; source remains read-only.
The latest source-group changes still require a new exact-commit candidate build.

Read-only migration preparation resolved 49 legacy source item hierarchies using
98 native ShareFile metadata nodes. The revised dry run finds 184 identity groups,
78 duplicate groups and 99 extra root rows among 330 active roots. One group has
different vendor destinations and requires reconciliation. Twenty source hashes
still require verification; 27 roots have no Schedule A source. These are global
inventory counts, not a claim of first-50-client completion. No consolidation or
production changes have been performed by this preparation.

Final local regression on 2a86c52: 3,840 backend tests passed, three skipped and
330 subtests passed. The frontend build and all review-UI/transport contracts
passed. A subsequent reviewer-mutation check reproduced missing source-refresh
guards on broker, policy-type, plan-year and destination edits. Those paths now
wait for the same source refresh as ordinary fields; 56 focused tests passed,
including root and child-view guards, with five additional passing subtests.

All 20 previously unverified stored/original source objects now have read-only
SHA-256 proofs; converted original bytes were checked against their retained
ShareFile MD5 signature. The resulting tree-aware preflight covers 303 roots and
28 source views in 201 identity groups. It can consolidate 101 redundant roots
and six redundant views while retaining receipt-bearing canonical trees. One
different-destination group remains unresolved; 27 roots have no Schedule A.
These counts remain preparation evidence, not applied migration or live QA.

Recovery review additionally exercised the native automation-continuation helper,
rather than replacing that helper in a test. It exposed a swallowed failure that
cleared the saved command's continuation outbox. The worker now requests error
propagation from that helper and retries after backoff, preserving SAVED status
and the chosen value. Thirty native decision/Mongo/source-refresh tests passed.
Two legacy broker-test stubs were upgraded to complete Filing models; the 54
affected tests and 35 subtests passed without weakening production guards.

An isolated localhost-Mongo operator test interrupted consolidation after its
first supersession and resumed the same journal. Stable owner/job IDs, linked
aliases, retained reviewer fields/receipts, guarded partial state and idempotent
replay all passed; no production connection was used. Current client-ledger
capture has 49 surviving original clients (Woodland intentionally deleted),
302 visible roots and 28 source views before consolidation. A separate read-only
preservation baseline retained 17,938 fields, 31 reviewer choices and 162 receipt
contexts. These baselines do not authorize replaying any verified vendor update.

The full local suite on d8940bf passed 3,852 tests, three skips and 330 subtests.
Rollout now also uses an admission-only ShareFile maintenance pause. Both new
services first become stable with intake paused and content ownership disabled;
accepted work drains. Only then is the freshly revalidated ownership backfill
applied. Finally both services resume intake with content ownership enabled.
This prevents uploads during consolidation from bypassing the new ownership
registry. Native Memory/Mongo tests prove NEW sources remain discoverable and
are admitted after resume, while already accepted outbox work continues.

PRs #214 and #215 are merged and their compatible services are deployed. New
ShareFile intake remains temporarily paused until ownership verification and
the final enablement rollout complete. The applied backfill linked 201 content
groups, archived 101 redundant roots and six redundant child views, and retained
both records in one different-destination group. Source fields and receipts are
retained; the preservation comparison and live validation are still in progress.

A native rescan regression additionally reproduced loss of explicit Mark Missing
and Ignore choices on unchanged source values. Rescans now reuse the same reviewer
ownership rule as source-group refreshes. Forty focused import/consolidation
tests and four subtests passed against memory and isolated Mongo repositories.
The current production data audit found no additional such reviewer-owned fields.
This follow-up still requires exact-commit build and deployment before completion.

Release evidence at 13:21 UTC: PRs #214–216 are merged. API revision 269 and
worker revision 258 run immutable image c2c18d6, with content ownership enabled
and intake resumed. Health is 200, both services are stable, new-task error
checks are clear and the published frontend assets match their build hashes.
All 32 concurrent repeated imports using the eight Orange Bank filings' real
upload aliases retained canonical IDs, created no extraction jobs and preserved
fields and receipts. The controlled Keep Current path comparison measured
10,597 ms synchronously versus a 16 ms asynchronous acknowledgement, with the
queued choice subsequently saved. This is not a production latency percentile.

The full native refresh covered all 224 current cohort views without errors.
The initial browser screen pass covered all 49 surviving original clients;
remaining filing-level screens and native update/read-back checks continue.
Woodland remains intentionally deleted. A later audit found three previously
completed child views with newly pending Question 11 proposals. Automation's
completion shortcuts must therefore yield to a pending Question 11 policy
update; completed child views also obtain a fresh current snapshot. A native
regression reproduced the skipped write and now verifies No is written as 2,
ordinary conflicts and original extraction survive, and a second run does not
resend the update. A separate policy test covers the prior-receipt shortcut.
This additional completion fix is not live until its exact build is deployed.

## Current validation checkpoint — 2026-12-08 14:33 UTC

PR #217 is merged and live on API revision 270 / worker revision 259, image
digest `89cc469613f0760d75cc2fa0e17669263fac52234019c90dd0635ef4d9b5b222`.
Health is 200; services and target health are stable; task error checks are clear.
Published HTML, JavaScript and CSS match their tested build hashes. Intake is
enabled and content ownership remains enabled. The exact Linux build passed
3,821 tests with 44 skips; local completion-policy regressions also passed.

Browser coverage now includes every one of the 224 retained cohort ledger views,
plus retests of all seven initially stale Q11 screens. No current browser result
places Question 11 in Decisions Needed. The final native automation pass exited
successfully with 224 observations and zero execution exceptions. The three
completed-child Q11 canaries all obtained fresh complete current snapshots and
show No / wire 2, with no remaining Q11 proposal behind completion. This proves
coverage, not completion of every filing: real conflicts, account restrictions,
destination/year prerequisites and retained vendor failures remain independent.

The ledger has 49 surviving original clients; Woodland remains deliberately
deleted. Four roots were subsequently superseded during normal source handling,
leaving 220 active views at the final preservation snapshot. All 31 baseline
reviewer choices remain unchanged. Six ordinary cached source values changed
during existing source recovery/normalization; no fields disappeared. Migration's
earlier exact preservation proof retains all 17,938 fields and 328 review contexts
before those authorized native refreshes. Orange still has eight active canonical
roots and eight READY content owners despite mixed display-name capitalization.

The final comparison audit found zero equivalent-value conflicts and zero scalar
broker actions owned by the structured broker writer. The reported Orange address
still has a real source ZIP difference, 1094 versus 10940; it is not comma-only.

**Latency follow-up remains in progress.** A native production-route canary
accepted a new durable choice in 3,037 ms, while twenty idempotent retries were
approximately 0.13 seconds (retry p95 140 ms). It saved successfully without
changing the already chosen value. Retry timings are not ordinary-save p95.
A real localhost Mongo wire-delay regression reproduced serial-admission latency
at 1.25 seconds with 120 ms per database request. Admission now reads only its
binding metadata concurrently, reuses the field snapshot under its existing CAS,
and obtains an inserted atomic record in one operation. The focused native
Memory/Mongo decision suite passed 23 tests and four subtests before the final
save-verification assertion was added. Full regressions, review, exact build,
deployment and repeated live timings for this additional optimization remain.

The full local latency-candidate suite passed 3,863 tests, three skips and 338
subtests. A subsequent real Mongo response-delay test then reproduced a worker
finishing before the insert acknowledgement: admission could incorrectly change
SAVED to FAILED. Admission now conditionally fails only an unclaimed RESERVING
command and otherwise returns the existing queued/verifying/saved result. This
additional race fix must pass its focused/full regressions and a new exact build;
the earlier latency candidate must not be deployed in its place.
