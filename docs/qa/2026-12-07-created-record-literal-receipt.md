# Display literal readback for newly assigned Schedule A sequences

Expanding the live newly created Schedule A receipt showed Blank for returned
values despite successful independent verification. Its saved vendor observation
contains the correct premium and identifiers at actual sequence 3. The sent new
record had no expected sequence; the receipt helper incorrectly searched only
the pre-send expected sequence after the review acquired sequence 3.

Bind a new record's literal observation to its assigned actual sequence. Reject
duplicate observations, mismatched expected/actual pairs and other records.
Retain explicitly returned blank values and the vendor's literal formatting.

The filing-detail response can project previously missing result values from the
same durable verified observation. Require matching receipt year/sequence and
reject a changed plan URL. Preserve existing returned values, the original stored
review and receipt; no persistence or vendor call is performed. Unknown evidence
remains unavailable. The UI distinguishes Not returned from an explicit Blank.

Both added regressions failed before correction. Thirty focused checks and 15
subtests passed. The full local suite passed 3,605 tests with 3 skips and 327
subtests. Review UI, TypeScript/Vite and production rendering passed. Two actual
captured receipt cases, paired with the original source pages, independently
verified the literal premiums and preserved the original receipts/stored reviews
with zero vendor calls. Exact-image checks, release and live retesting remain
required; completed updates must not be resent to repair this display.
