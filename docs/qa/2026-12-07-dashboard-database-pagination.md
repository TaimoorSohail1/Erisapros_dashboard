# Dashboard database pagination

The first company-pagination release still materialized all dashboard filings
in the application. Live initial loading exceeded the frontend's eight-second
deadline, so the previous frontend index was restored. Backend compatibility
and automatic FT Williams sending were retained.

Read-only production-network profiling measured 432 filing summaries at
14–16 seconds and approximately 1.5 MB after encoding. The compact Mongo
projection alone still transferred approximately 977 KB in ten seconds;
Mongo execution was twelve milliseconds. Application grouping took about
three milliseconds. An additional query index is not justified by this trace.

The new repository methods aggregate identity, package deduplication, filters,
company summaries, totals and pagination inside Mongo. Only page summaries
cross the connection; expanding a company requests its compact filing rows.
The legacy listing route remains compatible. Non-ASCII identity metadata uses
the existing Python identity rules through a narrow read-only query.

The read-only production-network comparison checked page one and two, page
size 50, search, no results, completed status, review status and contract type.
All eight results matched the existing Python reference (excluding response
timestamp), and the first lazy company's filing IDs matched. Aggregation took
523–641 milliseconds and returned about 10 KB for 25 companies or 20 KB for
50 companies. These are backend diagnostic timings, not browser completion
or a browser p95 claim.

Release validation must run the exact candidate's application suite and the
existing original-source corpus. After backend rollout, republish the frontend
and verify authenticated fresh loads, both page sizes, filters, later pages,
expansion and refresh/retry. Measure twenty browser loads before accepting the
three-second p95 target. Preserve the working frontend index for rollback.

No source documents, reviewer choices, FT Williams destinations, receipts,
automation configuration or account restrictions are changed by this fix.
