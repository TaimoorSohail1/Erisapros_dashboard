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
