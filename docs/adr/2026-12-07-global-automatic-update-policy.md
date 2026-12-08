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
Question 11 and existing account/Bring Forward restrictions remain unchanged.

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

## Validation

Regression coverage must include source priority, real FTW conflicts, zero/empty,
technical formats, broker preservation including vendor-specific fields,
skipped rows, partial sends, reviewer choices and repeated no-op execution.
Deployment requires the reviewed tested commit and live first-50-client results.
