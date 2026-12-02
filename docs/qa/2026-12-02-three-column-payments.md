# Three-column broker payment mapping

The reported MLS Unum PDF prints sales commission 3,415.63, paid fees 0,
and additional compensation 170.64. The provider put the third amount into
Purpose; the independent two-column fallback treated it as fees and truncated
the recipient name. The resulting provider/source mismatch held the roster.

The shared, heading-based reader now keeps the three source categories separate,
including OCR-spaced and literal zero cells, signed payments, wrapped names and
cross-page addresses. Every monetary row must have exactly three cells; missing
recipients, extra monetary cells, multiple primary grids and unclassified
supplemental disclosures cannot establish a complete automatic roster.

Additional compensation is retained as a named, source-bound disclosure in the
existing classification flow. It is never put into Purpose or silently added to
paid fees. A reviewer can explicitly classify that exact amount, with the reason,
source and destination bound to the confirmation. Only that classification adds
it to the corresponding reconciliation category. Confirmed human work survives.

Fresh processing and existing-file recovery use the same reader. Full independent
source agreement can establish an automatic roster when no classification or
other review is needed. Matching payment cells with address/page disagreements
can repair payment mapping while retaining the separate review hold; they do not
grant automatic replacement permission. Stored recovery verifies the exact PDF
hash and uses complete saved OCR packets or independent native PDF readers.

Acceptance checks include the real OCR spacing, negative values, zero additional
compensation, missing/fourth cells, supplemental headings, stale hashes,
disagreeing columns, manual confirmations and explicit additional classification.
The multipage fixture was updated to require that separate additional
compensation stays out of printed fees rather than continuing the old mapping.

Production receipts and per-filing results are generated outside the repository.
The release must pass the backend suite, Linux image suite, frontend build and
broker review checks before merge/deployment. No reupload or provider ingest is
part of the existing-file replay. A live FT Williams write is not inferred from
a correct comparison or source recovery.
