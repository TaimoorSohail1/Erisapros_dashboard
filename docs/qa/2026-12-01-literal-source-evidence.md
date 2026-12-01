# Literal source evidence and matching-value review

Native carrier parsers stored provenance captions as if they were PDF quotations.
The source validator consequently reported contradictions for correct identifiers
and dates, even when current FT Williams values matched.

## Change

- Recognize the existing native-parser provenance captions in the shared validator.
  Captions without quotes represent missing evidence, never a source contradiction.
- Bind supported native identity fields to literal text from their actual page;
  retain parser provenance separately in the evidence provider.
- Refresh legacy captions from the hash-verified existing PDF before comparing
  current FT Williams data. Use transactional preimage checks and preserve edits,
  Keep Current choices, candidate conflicts and real source contradictions.
- If a quote cannot be recovered, record missing evidence with no source page;
  do not retain a false contradiction or claim that the value was source-verified.
- Retain broker identity, payment classification, complete-list and reconciliation
  requirements. This change cannot approve a broker list or assign missing fees.

## Acceptance and validation

- The reported Guardian contract and both policy dates must compare as No change;
  normalized carrier names must also compare as No change.
- Policy dates printed on the second PDF page must cite page 2.
- Literal contradictory evidence, conflicting candidates, edited values and
  current-value choices remain protected.
- Existing-file recovery must perform no uploads or provider extraction requests.
- Regression coverage includes carrier parsers, scalar decisions, source recovery,
  broker address handling and real payment/source holds.

The exact stored-source replay recovered all four reported fields and returned
No change for each. Production deployment and existing-filing refresh receipts
are retained with the task's private verification artifacts, outside the repository.
