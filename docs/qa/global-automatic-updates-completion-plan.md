# Complete the global automatic-update release and first-50 validation

## Objective and authorization

Finish the agreed global policy, release any remaining in-scope corrections and
validate the frozen first 50 clients. The user authorized routine implementation
decisions, PR merges, deployment and repeated live testing without further
permission requests. Initial human review and pre-release manual QA were
confirmed. Do not describe a case as fixed or complete without evidence.

This continues the [agreed policy](../adr/2026-12-07-global-automatic-update-policy.md)
and [release evidence](global-automatic-updates-2026-12-08.md).

## 1. Maintain the exact scope and baseline

- Keep the frozen 50 client keys, 304 root records and 17 nested Schedule A views:
  321 views total. Do not substitute passing cases.
- Retain original sources, before values, broker rosters, manual choices,
  completed receipts and current release/rollback versions.
- Record one result for every view, including grouping overviews, restricted
  accounts and documents that cannot be tested.

Exit condition: the final report reconciles to all 321 frozen views and 50 clients.

## 2. Apply the same behavior across all carriers

- Select Schedule A over worksheet data for equivalent fields. Do not map policy
  dates into Form 5500 plan-year dates.
- Compare normalized selected values with fresh FT Williams values: a meaningful
  ordinary-field difference requires a decision; matching values skip; blank
  current values accept available extraction; blank extraction preserves current.
- Keep zero as a real value. Confidence, missing proof and worksheet disagreement
  alone remain warnings.
- Route recipient fields 3a–3e through the Brokers section, avoiding duplicate
  ordinary rules, counts and writes. Keep 9c(1)(B) as a separate financial field.
- Merge extracted broker amounts automatically into the fresh roster, preserving
  unmentioned recipients, blank attributes and vendor metadata. Skip unusable or
  ambiguous rows with explicit warnings. Empty extraction cannot erase brokers.
- Keep uncertain destinations, missing authorization, invalid formats and query
  failures separate from ordinary-field conflicts.

Exit condition: shared regression tests demonstrate this policy, including
manual-choice preservation, partial sends, retries and failed readbacks.

## 3. Finish live testing of the selected views

Visit every remaining filing and child view in the authenticated live browser.
For unfinished cases, refresh through the normal UI and allow the normal
automation path. Check Decisions Needed, Will Update, broker handling, warnings
and destination prerequisites against the selected source and fresh current data.

Process independent plans concurrently only when they cannot share a write target;
test filings on the same plan sequentially. Never issue another send while a
previous outcome is unknown. Audit historically completed cases read-only.

Exit condition: each view has a browser observation or a documented, concrete
unavailability reason, rather than merely an offline prediction.

## 4. Diagnose and correct each reproduced in-scope failure

For a false review, wrong mapping, broker merge failure, rejected payload or
misleading status: retain the source/current/response evidence; reproduce it;
add a regression that fails before the correction; fix the shared cause; review
and run the relevant tests. Add a source-format exception only when the original
document proves a distinct format; never infer missing identifier digits.

Genuine FTW conflicts and external prerequisites are valid held outcomes. Do not
force choices, bypass editability or turn an unknown destination into a new record
just to increase the automatic-completion count.

Exit condition: each reported product defect has a tested correction or an
explicitly documented unresolved finding. Do not silently hide failed attempts.

## 5. Merge and release tested corrections

Use a focused PR against the production release branch. Run the necessary backend
and frontend checks and review the exact change. Merge under the user's standing
authorization, record rollback versions, build the exact commit and deploy through
the existing AWS process. Preserve automation settings, account restrictions,
infrastructure and queued work.

Verify both services use the intended image and are stable and healthy. For a
frontend release, verify the public asset hashes and completed CDN invalidation.
Documentation-only changes do not require a runtime deployment.

Exit condition: production versions match the tested commit; health checks pass.

## 6. Repeat affected tests after every release

Retest the original failing case and other selected cases exercising the same
shared rule. Verify saved values by actual FT Williams readback. Check that a
refresh or retry cannot duplicate recipients, create another schedule or resend
an already verified result. On an uncertain send, query before retrying; verify
restoration if the vendor rejected a replacement.

Exit condition: the failing behavior no longer reproduces, related checks pass
and the observed result is attributed to the live release.

## 7. Verify preservation and completion claims

After the last test, capture all 321 reviews again and compare with the baseline.
Check saved reviewer choices, completed historical fields/receipts, unmentioned
brokers and unrelated schedules. Distinguish partial verified writes from full
filing completion. Do not describe skipped broker rows as saved.

Exit condition: preservation evidence passes and no initiated update remains
unobserved or has an unknown outcome.

## 8. Deliver the final report

Provide searchable HTML and CSV showing, per client and filing:

- Before/after status and decision counts.
- Selected source and Schedule A priority outcomes.
- Verified ordinary and broker updates, matching skips and preserved values.
- Genuine current-value conflicts, separate prerequisites and warnings.
- Release version, test evidence, failures/restoration and unavailable cases.

Clearly state coverage and any unresolved in-scope defects. A valid held case is
not an automatic-update failure, and an offline replay is not live verification.

Exit condition: all 50 clients are accounted for and the report's totals and
individual results reconcile to the frozen scope and recorded evidence.

## Checkpoint: December 8, 2026, 00:38 UTC

- PRs #194–#204 are merged. Backend #204 and frontend #201 are live.
- The exact latest backend image passed 3,686 tests; 16 were skipped.
- Browser observations cover 217 of 321 views across 36 of 50 clients; this is
  observation coverage, not a claim that 217 filings completed.
- Universal Waste STD now has 17 verified fields after the policy-format fix.
- Bedgear is correctly held for an uncertain destination, with its earlier
  rejection and verified restoration retained.
- Optional broker address gaps no longer cause automatic-merge holds. Live
  preflight confirms those rows are accepted; independent carrier conflicts,
  ambiguous recipient identity and destination prerequisites still apply.
- Full live coverage, the final preservation comparison and final HTML/CSV report
  remain unfinished. Continue testing and fixing without routine approval waits.

## Remaining execution order

1. Finish the 104 unobserved views, keeping filings on the same plan sequential.
   Collect the terminal result of each initiated refresh before starting another
   on that plan. Do not reopen historically completed records for writes.
2. For each reproduced shared-rule defect, retain the failing evidence, add a
   failing regression, correct the shared implementation and run the relevant
   tests. Record external prerequisites and genuine conflicts separately.
3. Review and merge each tested correction under the standing authorization;
   build its exact commit, release it through the existing process and verify
   both service image digests, stability and health. Keep a verified rollback.
4. Retest the original failure and affected selected cases after the release.
   Confirm actual vendor readback and repeat-query behavior. If a defect remains,
   repeat steps 2–4; do not replace evidence with an approval bypass.
5. Once all initiated work is observed, take the final 321-view snapshot and
   audit completed receipts, manual choices, unmentioned recipients and unrelated
   records against the baseline. The intermediate preservation audit already
   passed for 90 historical records, 4,952 fields/receipts and 11 scalar choices.
6. Reconcile the final searchable HTML and CSV to all 50 clients and 321 views.
   Include before/after results, verified writes, conflicts, prerequisites,
   skipped rows, release versions and unresolved defects. Mark the work complete
   only after coverage, preservation and report verification pass.

Dashboard performance, allowlist expansion, unapproved Bring Forward, Question 11
and out-of-scope feature requests remain outside this plan.
