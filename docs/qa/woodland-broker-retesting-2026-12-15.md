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
- Final backend unittest run on the merged backend: 1,405 cases, 34 skipped, passed.
- Final full pytest run: 3,902 passed, 14 failed, 34 skipped, 334 subtests.
  All 14 failures were reproduced on the unchanged previous release: two stale
  field-catalog counts and twelve expectations predating the approved automatic
  sponsor-address policy. They are not counted as passing tests. Required release
  checks and the affected tests above passed. No unrelated policy was changed to
  conceal these baseline failures.

## Release and production verification

Implementation [PR #231](https://github.com/TaimoorSohail1/Erisapros_dashboard/pull/231)
merged and deployed on 15 December 2026. Backend commit
`e920338375e7ab67fa14ecbf1ae01e4bf93acb73`; API revision 278 and worker revision 267.
Image digest: `sha256:316d2c9c15ad21ca65064e056cb5c9fe8893dcd10ba1117cbb53ae028a65fd09`.
API health returned `ok`; both services reached steady state at 1/1 running.
The deployed frontend entrypoint and both assets matched the built hashes;
CloudFront invalidation completed. Existing Cognito sign-in remained enabled.

### Fresh FT Williams payment readback

These are actual saved values returned by FT Williams after the browser retries,
compared with the original PDFs. They are not inferred from a Completed badge.

| Woodland MetLife schedule | Rose & Kiernan commission | Rose & Kiernan fees | NFP commission | Result |
|---|---:|---:|---:|---|
| Accident (#9) | $1,065 | $360 | $43 | Corrected and verified |
| Critical Illness (#10) | $906 | $430 | $64 | Corrected and verified |
| Hospital Indemnity (#11) | $1,013 | $322 | $29 | Corrected and verified |
| VSTD (#4) | $269 | $812 | $72 | Already correct; preserved |

- All four finished with automation Completed and zero skipped broker entries.
- Each browser retry created exactly one new extraction job, reused its existing
  filing, retained the original upload date and source packet, saved immutable
  pre-retry history, and completed its durable outbox entry.
- The role-5 Rose entries and all NFP entries were preserved. NFP fees remain zero.
- Only the intended role-3 payments in schedules 9, 10 and 11 and the corresponding
  commission/fee totals changed. VSTD and all other Woodland schedules were unchanged.
- Woodland retained 12 FTW Schedule A records before and after: no duplicate
  Schedule A or broker was added. Its parent Form 5500 was unchanged.
- Four fresh comparison plus repeat-automation checks returned Completed, no
  outstanding eligible fields/brokers, and **zero vendor write attempts**.
- Frozen 20-client/109-record after snapshot: no control extracted-field changes;
  all 18 readable non-Woodland FTW plan targets were unchanged. The one unavailable
  target was reported separately. The 83 broker replay cases introduced no new skips.

### Live browser observations and final UI follow-up

On each existing record, Retry extraction was available on the normal page. A
single click disabled repeat submission, showed Reprocessing queued and the
current Extraction step, and progressed back to Completed. Uploaded remained the
original date; Last processed moved to the new run. Historical verification
receipts remained available.

Live QA found a short cleanup interval where the run had completed but its owner
guard had not yet been released. The page could stop polling during that interval,
leaving Retry disabled until a refresh. The frontend follow-up keeps polling until
the existing guard clears. It also keeps Review pending during a fresh extraction
even when an older verified receipt exists. This changes presentation/polling only;
it does not change automation, broker matching or sending. Review, queued-send and
type checks passed, including the actual polling expression before/after cleanup.

### Explicit validation limits

Three records could not be independently replayed against a unique fresh target:
Freedom Solutions/Lincoln Life, Posse Foundation/LTA11, and Woodland/Reliance
Schedule A 4. They were preserved, not counted as successful broker cases and not
newly retried. One FTW plan query returned no Schedule A; other unavailable cases
lacked a unique destination in this read-only comparison.

The 20-client cohort included Commerce Media, Major League Soccer, Marathon Asset
Management, Sage Hill, Association to Benefit Children, Freedom Solutions, Orange
Bank, Noho, Tuscan, Leclerc, Industrial Project Innovation, Align, Universal Waste,
BioProcure, W. B. Mason, Seven Hills, Posse, GlenKirk, Bedgear and Woodland. This is
regression evidence for the selected cohort, not a guarantee about every future
carrier document.

Private source PDFs, source/FTW snapshots, build/deployment receipts, test logs and
machine-checked preservation results are retained in the local release evidence
directory `woodland-broker-release-2026-12-15`. They are not committed because raw
vendor errors can contain credentials. The public-safe report contains the
observed values and counts needed for review.

Rollback baseline: API revision 277, worker revision 266, and the versioned
frontend entrypoint captured before release. Keep EyeLevel bucket 38340 and its
exact version-pinned credential reference. Only the immutable application image
may differ in the new task definitions.
