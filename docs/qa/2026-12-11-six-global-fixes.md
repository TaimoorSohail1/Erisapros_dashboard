# Six global automation fixes and 20-client validation

Status: implementation in progress; not released or live-validated.

User authorization: implement all six approved areas, test 20 clients, merge and
deploy without requesting another release approval. Preserve independent automatic
updates, source priority, real ordinary-field conflicts, optional low-confidence
labels, vendor access/target prerequisites, leases and actual readback verification.

## Completion checklist

- [ ] Shared broker identity: truncated legal names, separate offices and unique
  remaining brand placeholders; Unum MLS and Marathon EyeMed.
- [ ] Original-source payment recovery: Marathon Cigna, no guessed amounts.
- [ ] Completed-state reassessment: retry eligible unfinished changes only.
- [ ] Durable queued sends: normal contention is progress, not failure.
- [ ] Valid extracted address policy: automatic update, empty/unusable preserves.
- [ ] Shared verified worksheet decisions: client/plan/year/field/value binding,
  all eight requested groups including sponsor phone.
- [ ] Full backend/frontend/build checks and code/browser review.
- [ ] Frozen 20-client before/after document, extraction and FTW evidence.
- [ ] Reviewed PR merged; exact merged artifacts deployed; rollback recorded.
- [ ] Post-release cohort readback, preservation and idempotency verification.

## Development evidence

Baseline: production branch `codex/automated-ftw-workflow`, commit `f035221`.
Unrelated user changes in the original worktree are retained.

The Unum regression initially failed because the paying recipient was SKIPPED.
After the shared matcher change, the real prepare/send/readback integration passes
and repeating the operation sends nothing. The focused matching/send run currently
passes 41 unittest cases. Unit tests also keep multiple unresolved offices separate
and prevent an unrelated company at the same address from receiving the payment.

These are development checks, not proof of production deployment or cohort success.

The current 20-client baseline contains 98 active filing records (including child
views), 5,392 extracted fields, 97 saved vendor reviews, 190 raw extraction records
and 51 durable field-decision operations. Private source data remains outside Git.
Six unavailable original-template controls were replaced by W.B. Mason, Seven
Hills Rhode Island, Posse Foundation, GlenKirk, Bedgear and Lee Kennedy. All five
mandatory reported clients remain in the cohort. Capture is a baseline only;
the 98 records have not yet passed candidate replay or live release verification.

Development progress includes: source-bound physical recipient-cell recovery
replays the real Cigna PDF from 1,304 to 13,304; address tests exercise real changed
street/unit/ZIP writes and removal of an obsolete unit; Completed policy tests
retain idempotency while exposing pending work; queued sends pass a busy-plan to
single verified-write test. Shared scalar decisions pass Keep Extracted, Keep
Current, changed-vendor, changed-worksheet and separate-client cases. Sponsor
phone is exposed by a fresh vendor query as `SDPhoneNum`; write capability is not
yet verified. Coupled-year sharing, worksheet extraction caching, sibling refresh,
queue recovery hardening, complete release checks and cohort verification remain.

## Validation cohort

Freeze stable client/workspace and FTW target identities before dispatch. Mandatory:
Commerce Media, Major League Soccer, Marathon Asset Management, Sage Hill School,
Association to Benefit Children. Controls: Litera Microsystems, Fuller Theological
Seminary, CareQuest Institute for Oral Health, Freedom Solutions Group, Bank of
Bartlett, Vitco Distributors, Apollo Management Holdings, Orange Bank and Trust,
Noho Hospitality, Tuscan Brands, Leclerc Foods, Industrial Project Innovation,
Align Credit Union, Universal Waste Systems, BioProcure. If a nonmandatory control
is unavailable, record a coverage-equivalent active replacement from the frozen
first-50 cohort. Deleted sources must not be silently restored.

Record the source hashes, all active root/child Schedule A IDs, expected proposals,
actual selected writes, before/after values, preserved fields and row identities,
receipts, skipped reasons and repeat-run results. A skipped recipient does not
count as fixed. A no-change case does not count as a tested write path.
