# Woodland broker matching and safe retesting

## Accepted behavior

Fix repeated-recipient matching globally. Successful eligible runs retain Completed;
skipped broker payments are informational and never add a review gate. Identical
reuploads reuse the existing filing; explicit Retry extraction starts a retest.

## Acceptance criteria

- Woodland Accident: Rose & Kiernan commission 1065, fees 360; NFP commission 43.
- Critical Illness: Rose & Kiernan commission 906, fees 430; NFP commission 64.
- Hospital Indemnity: Rose & Kiernan commission 1013, fees 322; NFP commission 29.
- Preserve VSTD: Rose & Kiernan commission 269, fees 812; NFP commission 72.
- Matching uses explicit roles within a recipient identity, never payment amounts.
- Duplicate reuploads do not create new filings or extraction jobs.
- Explicit retries retain source, history and applicable choices, use durable work,
  and reject concurrent active jobs. Show original upload and actual processing times.
- No duplicate payments or unnecessary vendor writes on repeat checks.
- Preserve automatic sending, Low Confidence labels, source/destination guards and
  the configured production EyeLevel bucket/credential reference.

## Investigation

Read-only source, extraction and fresh FTW inspection reproduced all three missed
payment groups. The existing global merger groups the source payments, but the
destination contains same-name/same-address rows with different organization roles.
The automatic matcher deliberately disables amount-based identity, leaving this
case ambiguous. VSTD already matches a unique office and is a preservation case.
The new alias uploads were recorded as CONTENT_ALIAS with no extraction rerun.

## Pre-release validation

- Required `npm run check`: passed, including production-bundle smoke, frontend
  behavior/type checks and 1,403 unittest cases (33 skipped).
- Final focused matching/send/readback/retry tests: 30 passed, 3 subtests passed.
- After the final unchanged-original duplicate guard: content ownership tests
  passed (18 cases, 2 subtests). The guard avoids fabricating duplicate uploads
  during ordinary scans; copied aliases still reuse one filing and job.
- Dashboard, field rules, ShareFile and local-agent UI checks passed.
- Local browser QA: existing Completed record -> explicit retry -> queued/extracting
  -> Completed. Exactly one retry execution, two total jobs including the original,
  no external writes, original Uploaded unchanged. The skipped-payment note was
  expandable and informational; retry/send controls disabled during reprocessing.
- Deterministic integration used the real prepare/send/readback path: role 3
  received 1065 commission / 360 fees, role 5 retained its independent values,
  unrelated broker entries and sibling Schedule A/Form 5500 values were preserved.
  Repeating comparison/send produced no additional vendor write.
- Frozen 20-client cohort: 109 records, 107 stored reviews and 20 FTW plan targets.
  Fresh read-only FTW queries succeeded for 19 targets; one target returned no
  Schedule A. Pure broker replay covered 83 records; 3 package overviews, 20
  records without extracted recipients and 3 unavailable destinations were
  reported separately. Only the three reported Woodland broker proposals changed;
  VSTD was unchanged. No new skipped payment was introduced by the candidate.
- Exploratory full pytest run: 3,896 passed, 14 failed, 33 skipped, 334 subtests.
  All 14 failures were reproduced on the unchanged previous release: two stale
  field-catalog counts and twelve expectations predating the approved automatic
  sponsor-address policy. They are not counted as passing tests. Required release
  checks and the affected tests above passed. No unrelated policy was changed to
  conceal these baseline failures.

## Release and production verification

Production revisions and fresh Woodland source-versus-FTW payment results will be
added after rollout. A green badge alone is not evidence that every source payment
reached FTW. External holds are reported separately.

Rollback baseline: API revision 277, worker revision 266, and the versioned
frontend entrypoint captured before release. Keep EyeLevel bucket 38340 and its
exact version-pinned credential reference. Only the immutable application image
may differ in the new task definitions.
