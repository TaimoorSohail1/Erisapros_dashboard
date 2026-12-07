# Shared premium, benefit-year and broker-review fixes

## Reproduced failures

- Seven Hills' native Schedule A premium was held because the semantic layer
  added the experience-rated zero to the nonexperience premium candidates.
  The original source hash is
  `96f8c6ebf21044395261120ffd7591e08d62ecc51456abc3adec30ee3610e7f3`.
- Homeboy's 2025 parent produced legacy benefit views without `filing_year`.
  The normal lookup then fell back to 2026. The original hash is
  `1e75bd78d55d36246a0128c5339ee4ae9157342baf934b8f7c4ce18b4f124d7a`.
- An existing structured broker roster with no extracted rows did not own the
  duplicate flat recipient fields. The frozen 50-company baseline contains
  twelve such filings and twenty-six scalar holds. The roster's underlying
  completeness hold is not resolved by hiding duplicates.

## Changes

Keep generic premium candidates with their explicit experience/nonexperience
section. Conflicting parallel captions and captions marked not applicable do
not establish ownership. Unknown amounts remain candidates; an explicit zero
and genuine competing amounts remain evidence.

Recover a stored candidate-conflict premium only when two original native
reads, complete character ownership and labelled policy identity agree on one
owned nonexperience amount. Preserve unrelated errors and reviewer choices.

Carry filing-year metadata into new source views. For legacy views, use the
still-bound parent's year at normal lookup. Refuse automatic year correction
when an old different-year review has a manual destination, reviewer-owned
field, year resolution, attempted send, receipt or active failure. Do not edit
original package metadata or account restrictions in this recovery.

An existing structured roster owns flat recipient fields even when no rows
were extracted. Preserve their evidence but exclude duplicate automatic scalar
proposals and decisions. Keep one unresolved roster decision for incomplete
source or an uncertain destination. An absent roster does not hide a scalar
hold. Existing reviewer edits remain authoritative.

## Verification and release requirements

Focused tests cover section ownership, explicit zero, competing amounts,
source identity mismatch, preserved identifiers, reviewer choices, normal
lookup, stale group binding, manual destinations and unresolved broker holds.
The local suite passed 3,565 tests before the additional not-applicable-caption
regression; the updated focused premium suite passed 28 tests afterward.
The exact release image must run the application suite and retain all previous
88 original-source cases, adding the original Seven Hills premium and Homeboy
legacy-year failures. Offline proof alone is not production validation.

Deploy with automatic sending enabled and all existing settings preserved.
Reprocess affected filings normally, then verify fresh destination queries,
review counts, remaining source holds and any receipts/readback in the live
application. Do not label the fixes resolved globally until the full frozen
50-company live validation is complete.
