# Include blocked source values in decision totals

Live validation after release 38 showed Homeboy's two benefit overview cards
reporting zero decisions while each child review correctly displayed one
blocked printed NAIC value (`000-69019`). The shared summary counted conflicts,
broker holds and year conflicts, but omitted blocked fields from its total.

Count every nonretired BLOCKED comparison once in decision_required_count.
blocked_field_count remains a diagnostic subset, not an additional amount to
add to the decision total. Preserve existing broker deduplication and year
decisions. This changes counts, not source acceptance or send eligibility.

The dashboard's detail label is now 'review items', since the total includes
source uncertainty and broker decisions as well as literal value conflicts.
Technical review details use 'Decisions needed' for the same total.

The regression reproduces the printed long NAIC through safe-field selection
and comparison, verifies one decision/one blocked field/no update, and retains
all identifier digits. API coverage also verifies retired fields stay excluded
while a genuine invalid value and a conflict count as two decisions.

Release validation must retain the existing 90 original-source gates and add
the total assertion to the original Homeboy child-view case. Reprocess saved
reviews normally so stored child and parent summaries use the corrected total.
Then verify overview cards, dashboard totals and Decisions Needed in the live
browser. Keep automatic sending enabled and do not approve the long NAIC.
