# Global automatic updates and Schedule A source priority

Status: shared policy released; frozen first-50 browser validation completed. See
`docs/qa/global-automatic-updates-2026-12-08.md` for release and preservation evidence.

## Decision

Use one shared policy across carriers. For equivalent fields, Schedule A takes
priority over the worksheet. Keep original readings and report discrepancies as
warnings. Different meaningful ordinary values against current FT Williams
require decisions, regardless of confidence. Matching values are no-ops; blank
extraction preserves current values. Zero is a value. Reviewer decisions survive.

Low confidence, missing proof and competing observations of a selected extraction
are warnings rather than approval gates. Unusable formats and unresolved targets
are separate technical prerequisites. Policy dates cannot supply plan-year dates.
Question 11 now follows the explicitly approved customer exception: propose No
(FTW indicator 2), preserve the original reading and review history, skip an
equivalent current No and automatically replace another current value. Source
warnings and previous Keep Current choices do not veto this one field policy.
Existing account/Bring Forward restrictions remain unchanged.

Recipient-level fields 3a–3e belong exclusively to the structured Brokers section.
Keep their definitions, aliases and original extraction internally. Distinct
Part III financial fields retain their own mappings.

Automatic broker updates merge usable extraction into the fresh current roster:
update uniquely identified recipients, add identifiable recipients, preserve
unmentioned current entries and skip unusable/ambiguous rows. Amounts do not
establish recipient identity. Recipient rows take priority over printed totals.
Explicit reviewer roster decisions retain their established behavior.

This supersedes independent-proof and completeness approval gates described in
the 2026-12-03 ADR for accepting otherwise usable broker/scalar values. It does
not change source grouping boundaries, byte/hash provenance, destination
authorization, reviewer bindings, leases or actual FTW readback verification.
An automatic acceptance is not described as independent source verification.
Automatic merge uses additive `write_strategy` and `acceptance_basis` metadata.
Existing proof-state and mode enum values remain unchanged so the previous
release can still deserialize records during a rolling release or rollback.

Independent changes may proceed while unrelated ordinary conflicts remain open.
Partial receipts must not mark an entire filing complete. Preserve completed
historical receipts and do not resend completed filings.

## Source selection before matching

Recover labelled values from the hash-bound original before matching, comparing
or constructing an update. Repeated primary coverage grids are deduplicated;
column headings cannot serve as policy IDs. A multi-year workbook requires a
unique declared-year tab with a compatible printed reporting period. An absent
current-year value never borrows an older year's value. Native numeric cells
own cents precision; a generic premium ledger total is not an experience-rated
line 9a amount. Selected readings replaced by recovery remain in the audit.

Use the same separated all-zero NAIC-prefix normalization at identity,
comparison and wire boundaries. Preserve real six/seven-digit source codes as
technical input issues. A separately labelled zero reporting unit can select
its printed contract base across carriers without deleting original digits.
New-destination preparation requires a usable selected policy/EIN pair and the
existing complete-query, authorization and duplicate checks; confidence alone
does not veto that preparation. A retained optical read can recover a labelled
value with an uncertainty warning, without claiming independent verification.

Completed benefit statements retain their own issuer, contract, population and
payments. Corroborated tables may contain multiple contracts on the same
physical page: keep the v1 page-view format intact and record the contract
column selection in the child's group key, context and extraction evidence.
Only scoped fields and recipient payments enter that child. Later whole-page
readers must not replace the selection. Unscoped readings remain archived.
Different benefit populations are not added without a printed combined count.

A verified Form-5500-only receipt remains on its parent and does not prevent
separating unsent Schedule A statements. Unknown outcomes, Schedule A writes,
reviewer ownership and source/field bindings keep their existing protections.
Broker purpose describes the service; it does not invalidate already explicit
Commission and Fees buckets. Typed payment columns retain their actual source
organization codes, including service administrators.

## Recipient moves and separate payments

In automatic MERGE mode, a uniquely named recipient in both usable source and
complete current rosters may update its prior address. This fallback uses the
existing canonical name aliases, never amounts or row order. Multiple offices
remain separate; ambiguous recipients are skipped while independent updates
continue. Manual matching defaults and explicit reviewer bindings are retained.

Combine separate source payments only when full canonical source name, address,
city, state, ZIP and organization code identify the same recipient. Group before
wire name truncation. Sum exact decimal amounts before the existing FTW numeric
conversion; deduplicate repeated observations by physical source page/cell ID,
not equal amounts. Original source rows, evidence and source-index actions remain
available. Unusable payments are excluded individually. The final merged XML
continues to own pending detection and readback, so retrying cannot add a duplicate
recipient or overwrite one payment component with another.

## Validation

Regression coverage must include source priority, real FTW conflicts, zero/empty,
technical formats, broker preservation including vendor-specific fields,
skipped rows, partial sends, reviewer choices and repeated no-op execution.
Deployment requires the reviewed tested commit and live first-50-client results.
