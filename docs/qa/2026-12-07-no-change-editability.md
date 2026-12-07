# Edit permission applies to writes

The automation policy previously required confirmed FT Williams edit permission
before deciding whether a verified review contained any update. A true no-change
result performs no vendor write and can finish after the normal source,
destination and current-query checks without that permission.

Move the editability prerequisite after calculation of scalar and broker changes.
Actual scalar updates, broker updates and a verified empty replacement of an
existing broker roster still require edit permission. Explicitly count that empty
replacement as a write so it cannot be recorded as NO_CHANGE.

Regression checks cover unknown and false editability, actual scalar and broker
writes, empty replacements, unresolved source/query/destination/broker checks,
and two normal automation runs producing NO_CHANGE without a vendor call or a
fabricated receipt. Local full-suite result: 3,598 passed, 3 skipped and 324
subtests passed. Exact-image validation and live checks remain release gates.

The inspected Align filing is deliberately not a positive no-change example.
Its scalar fields agree, but its verified broker replacement contains changed
payments and recipients. Its editability hold remains valid. A separate UI issue
must expose those pending broker changes when the scalar Will Update count is
zero. This change does not remove that hold or approve that replacement.
