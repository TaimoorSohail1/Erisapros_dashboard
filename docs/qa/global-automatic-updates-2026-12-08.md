# Global automatic updates: review and validation

Status: local implementation tested; human review, manual QA, deployment and live first-50 validation pending.

## Result to review

The shared policy selects Schedule A over a worksheet for equivalent fields,
compares the selected value with current FT Williams, and requires an ordinary
field decision only for a meaningful current-value conflict. Blank extraction
preserves current data; matching values do not write; zero remains a value.
Low confidence and missing corroboration remain warnings. Invalid formats and
unconfirmed destinations remain separate prerequisites.

Broker updates use extracted values without amount-conflict approval. They merge
into a fresh vendor roster, preserve unmentioned current entries and vendor
attributes, add identifiable recipients, and skip unusable or ambiguous rows.
Recipient fields 3a–3e have one structured owner and do not appear in ordinary
review or active Field Rules. Part III financial fields remain separate.

Independent updates proceed while unrelated conflicts or Schedule A target/type
prerequisites remain pending. Coupled identity/year changes remain protected.
Readback verifies submitted values; partial writes cannot claim full completion.
No account restrictions, automation settings, Bring Forward permissions or
Question 11 behavior were changed.

## Automated evidence

- Full backend pytest run: 3,636 passed, 327 subtests passed, three skipped.
  One existing GroundX SDK deprecation warning. No failures.
- Additional Schedule A reference-source matrix: all five equivalent reference
  fields against blank, matching and conflicting current values; 15 added cases
  passed in the 39-test global-policy run.
- Final focused run of the global-policy and real send/readback integration
  modules: 44 passed on the committed implementation.
- Real prepare/send/readback integration tests use a deterministic vendor
  boundary, not production FTW. They cover merge preservation, legacy scalar
  fallback, idempotence, long recipient names, actual automation with an unrelated
  conflict, and a Form 5500-only write with an unmatched Schedule A destination.
- Review, dashboard, Field Rules, ShareFile, FTW Agent and polling tests passed.
- Frontend production build and built-app smoke test passed. The existing bundle
  size advisory remains; dashboard performance work is outside this change.
- `git diff --check` passed.
- Root `npm run check` passed, including typecheck, build, smoke, compileall and
  unittest discovery (1,252 tests, three skips). Its full output is retained in
  the local release log.

Test changes replace old approval-policy expectations with the agreed behavior.
They retain actual source-proof assertions, invalid-format checks, manual choices,
destination identity, current-data race checks, leases and vendor readback.

## Frozen first-50 replay

The frozen scope contains 50 unique company keys, 304 root filings and 17 nested
Schedule A views: 321 records in total. The baseline includes 17,485 extracted
fields. Snapshot SHA-256:

`42851ff7d1df74a55bba1220e5f80ecbf62ea3702bd4e1adbada35950ad60da1`

Read-only replay completed with zero replay errors. Company summaries are joined
by frozen company key, not display name. All 321 records belong to the 50 keys.

| Offline measure | Result |
| --- | ---: |
| Recorded decisions across all views, before / after | 470 / 271 |
| Decisions excluding completed records and grouping overviews, before / after | 466 / 267 |
| Active filing views | 229 |
| Active views predicted safe to send | 156 |
| Active views still requiring action | 55 |
| Active views outside the existing automation allowlist | 11 |
| Active views requiring Bring Forward | 2 |
| Active views predicted already matching / usable processing complete | 5 |
| Completed records preserved read-only | 87 |
| Grouping overview records | 5 |

These are offline predictions using stored current data and captured runtime
policy settings. No production writes or FTW requests occurred. Candidate counts
are subject to fresh authorization, target, editability and payload prerequisites.
Skipped broker rows are explicitly reported, not described as successfully saved.

Searchable HTML and CSV artifacts are under the local output directory
`C:/Users/Hp/Erisapros_dashboard/outputs/global-policy-2026-12-07/replay/`.
Private snapshots and customer reports are not committed to the repository.

## Release and manual QA gates

The exact diff needs human review under the feature-delivery workflow. Confirm
the removal of source-only approval gates and the automatic broker merge policy.
Deployment authorization already exists, but human code review and manual QA
have not been completed or explicitly waived.

Browser and native computer-use initialization both fail before any page opens:
`failed to write kernel assets: The system cannot find the path specified. (os error 3)`.
No live browser checks can be claimed from the offline replay or DOM tests.

After access is restored:

1. Verify blank/current/matching/conflicting ordinary values in the browser.
2. Confirm Schedule A wins over worksheet differences without an extra decision.
3. Confirm broker rows process without approval and absent current entries remain.
4. Confirm recipient fields are absent from ordinary review and active Field Rules.
5. Confirm partial results leave real conflicts and deferred target changes intact.
6. Verify manual choices, Question 11, permissions and completed receipts remain.
7. Review the tested diff and record approval or an explicit gate waiver.
8. Record current API/worker/image and frontend rollback artifacts, then release
   the exact tested pushed commit through the AWS runbook.
9. Reprocess unfinished frozen-scope filings through normal services, respecting
   leases, manual destinations, account restrictions and Bring Forward controls.
10. Visit every frozen filing and nested schedule; collect actual FTW readback,
    browser timestamps and final outcomes in the HTML/CSV report.

## Current production verification

Read-only ECS inspection still showed API task definition 255 and ShareFile
worker definition 244, one running task each and no pending tasks. These local
changes have not been deployed. Re-read actual production state and capture
frontend rollback assets immediately before any release.

Both services use image digest
`sha256:fab6a1d649a7ec9414df6ee829027fcd1860fd04c0db71c3aa03640a587a8899`.
The current frontend index was saved locally with SHA-256
`1d0bc4a077f29c9f43396e1713ce6010ed39a8aea7981224c0086ec3e43fa630`.
The production release branch is `codex/automated-ftw-workflow`; this work remains
on the separate `codex/global-schedule-a-automation-v2` branch.

The original-source audit read 617 unique stored documents: 554 have native text
and 63 require OCR or visual inspection. All 654 available stored-hash checks
passed, including the original/view bindings of all 17 nested schedules. Four
worksheet-only intake packages are waiting for Schedule A and are not stored
document parsing failures. The initial harness's five read errors were these
metadata-only reference keys; the retained evidence distinguishes them from
actual parser failures (zero among stored documents).

The historical layout replay manifest is absent from both checkouts. Readability,
hash consistency and backend fixture checks do not establish semantic accuracy
or substitute for the remaining manual/live checks.
