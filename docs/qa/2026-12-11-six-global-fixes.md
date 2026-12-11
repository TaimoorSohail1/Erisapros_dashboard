# Six global automation fixes and 20-client validation

Status: implementation in progress; not released or live-validated.

User authorization: implement all six approved areas, test 20 clients, merge and
deploy without requesting another release approval. Preserve independent automatic
updates, source priority, real ordinary-field conflicts, optional low-confidence
labels, vendor access/target prerequisites, leases and actual readback verification.

## Completion checklist

- [x] Shared broker identity: truncated legal names, separate offices and unique
  remaining brand placeholders; Unum MLS and Marathon EyeMed.
- [x] Original-source payment recovery: Marathon Cigna, no guessed amounts.
- [x] Completed-state reassessment: retry eligible unfinished changes only.
- [x] Durable queued sends: normal contention is progress, not failure.
- [x] Valid extracted address policy: automatic update, empty/unusable preserves.
- [x] Shared verified worksheet decisions: client/plan/year/field/value binding,
  all eight requested groups including sponsor phone.
- [x] Full backend/frontend/build checks and code/browser review.
- [ ] Frozen 20-client before/after document, extraction and FTW evidence.
- [ ] Reviewed PR merged; exact merged artifacts deployed; rollback recorded.
- [ ] Post-release cohort readback, preservation and idempotency verification.

## Execution plan and release order

1. Freeze the production baseline and 20-client manifest. Retain source hashes,
   active root/child identities, published rule versions, current FTW parent and
   Schedule A records, saved choices and receipts. Never restore deleted inputs.
2. Finish and independently reproduce each reported defect before combining:
   - Processing popup: persist an idempotent send intent, queue plan-year
     contention, renew writer leases, recover uncertain writes through readback,
     and display queued/progress states instead of a false rejection.
   - Unum MLS: normalize supported truncated legal suffixes using complete office
     evidence; prove each paying recipient is selected and both amounts arrive.
   - Worksheet decisions: save only successfully verified choices scoped by
     workspace/client/plan/year and exact source/current values. Share the eight
     requested groups, treat begin/end as one pair, refresh existing siblings,
     reuse for future uploads, and invalidate when the source or target changes.
   - Marathon Cigna: recover the recipient amount from hash-bound original
     labelled cells, preserving the raw extraction and reviewer edits. Reassess
     Completed filings and resume only eligible unfinished work.
   - Marathon EyeMed: establish strong office matches first, then resolve a
     remaining generic name only when the source/target relationship is unique.
     Preserve separate offices, unrelated recipients and ambiguous entries.
   - Addresses: automatically send a valid complete extracted sponsor address,
     normalize harmless formatting, clear an obsolete unit when appropriate,
     and preserve current data when the source is incomplete or unusable.
3. Run focused regression checks after each fix, followed by combined backend,
   frontend, transport and build checks. Include failed saves, overlapping users,
   worker restarts, stale source/target/choice contexts, cross-client isolation,
   ambiguous broker offices, genuine ordinary-field conflicts and repeat no-ops.
4. Replay every active Schedule A in the frozen 20-client cohort against fresh
   FTW queries without vendor writes first. Compare the proposed recipients and
   payments with original documents; distinguish blocked prerequisites from
   app defects. Exercise actual writes on controlled disposable targets with
   baseline restoration and readback, including the sponsor-phone wire contract.
5. Review the complete diff and browser behavior. Fix any failed check and rerun
   the affected tests. Do not call a skipped recipient or a stale receipt a pass.
6. Update PR #228 with the final scope/evidence, complete review, mark ready,
   merge into the actual production release branch, and deploy artifacts built
   from the merged commit. Preserve current secrets and record rollback targets.
7. Verify API/worker/frontend versions and health, then verify the 20-client
   cohort live: expected fields and broker amounts, preserved unrelated data,
   automatic progress, shared choices, low-confidence labels and repeat no-ops.
   Report tested counts, any remaining genuine conflicts/access prerequisites,
   and release identifiers. If release checks fail, fix/retest or roll back;
   do not tell the client everything is fixed until this evidence exists.

Automation invariants: matching values skip; usable independent updates continue;
broker extraction is authoritative for the correctly identified recipient; valid
extracted addresses update automatically; low confidence remains informational;
other genuine ordinary-field conflicts retain review; source ownership, target,
year, editability, leases and vendor readback checks remain mandatory.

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
phone was verified with an actual `SDPhoneNum` write/readback on a prior disposable
QA target; the complete original parent and Schedule A state was restored and
the private authorization run closed. Coupled-year sharing, worksheet extraction
caching, durable sibling refresh and queue restart/ownership checks now pass.

Browser QA on the candidate against a deterministic vendor confirmed queue
acknowledgement, reload recovery and completion after contention cleared: exactly
one broker write, unrelated recipient preserved, two ordinary field conflicts
left unchanged. Early browser-fixture attempts lacked a complete simulated
edit-check response and stopped before writing; these were corrected before the
successful run. Frontend review/dashboard/rules/ShareFile/agent checks, queued
transport tests, TypeScript production build and built-app smoke passed.

The latest full backend run reached 1,386 tests with one new rule-metadata error;
the missing optional metadata was corrected and all 19 field-rule tests pass.
The latest combined focused run passes 106 cases. A final full run, final-candidate
cohort replay, exact artifact release and live cohort readback are still required.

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

## Final pre-release evidence

The final candidate passed 1,396 backend tests (33 conditional skips), followed
by the 12 shared-choice cases after an additional worksheet-ownership guard.
Frontend performance/review/queued-transport/dashboard/rules/ShareFile/agent
checks, TypeScript build and production-bundle smoke passed. Browser QA verified
queue/reload/resume/one-write behavior and preservation of unrelated conflicts.
All seven shared scalar groups and the eighth coupled date group have coverage.
Older hash-bound DOCX imports can recover the optional phone field without
replacing other fields or reviewer choices.

The 20-client final-code replay covered 98 active records: 20 verified simulated
writes with repeat no-ops, 64 with no eligible changes, 12 held, and two package
overviews. This is a simulation against captured live FTW queries, not a claim
that these production writes have already happened. Holds were six stale source
group bindings, three incomplete queries, and three unconfirmed editability
checks. These prerequisites were retained. Earlier replay-harness limitations
(read-only archive queries and empty repeat selections) were corrected before
this final run. The EyeMed repeat check exposed a real flat-address identity
defect, which was fixed and covered through actual dispatch/readback integration.

| Client | Active records | Simulated verified writes | No eligible changes | Held | Overview |
| --- | ---: | ---: | ---: | ---: | ---: |
| Commerce Media | 3 | 3 | 0 | 0 | 0 |
| Major League Soccer | 8 | 2 | 3 | 2 | 1 |
| Marathon Asset Management | 5 | 5 | 0 | 0 | 0 |
| Sage Hill School | 4 | 1 | 3 | 0 | 0 |
| Association to Benefit Children | 6 | 0 | 6 | 0 | 0 |
| Freedom Solutions Group | 2 | 0 | 0 | 2 | 0 |
| Orange Bank and Trust | 6 | 1 | 5 | 0 | 0 |
| Noho Hospitality | 7 | 0 | 7 | 0 | 0 |
| Tuscan Brands | 3 | 0 | 3 | 0 | 0 |
| Leclerc Foods | 7 | 1 | 6 | 0 | 0 |
| Industrial Project Innovation | 2 | 1 | 1 | 0 | 0 |
| Align Credit Union | 6 | 0 | 3 | 3 | 0 |
| Universal Waste Systems | 11 | 1 | 9 | 1 | 0 |
| BioProcure | 3 | 0 | 3 | 0 | 0 |
| W. B. Mason | 4 | 1 | 3 | 0 | 0 |
| Seven Hills Rhode Island | 8 | 1 | 2 | 4 | 1 |
| Posse Foundation | 6 | 3 | 3 | 0 | 0 |
| GlenKirk | 2 | 0 | 2 | 0 | 0 |
| Bedgear | 3 | 0 | 3 | 0 | 0 |
| Lee Kennedy | 2 | 0 | 2 | 0 | 0 |

Production authorization is the user's explicit instruction to finish, test,
merge and deploy without another permission decision. Agent code review and
browser QA were completed; no additional human review is claimed. PR #228 is
reviewable with this evidence. Merge, exact-commit image deployment and live
readback remain pending at this checkpoint.
