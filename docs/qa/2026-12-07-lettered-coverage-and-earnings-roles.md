# Completed Coverage headers and earnings-report source roles

Live review of the frozen 50-company population reproduced two extraction
patterns. A two-page completed Schedule A packet used `PART I: Coverage`
without a numbered `1. Coverage` row. Grouping missed both boundaries; the
fallback parser truncated `5892_200` and `5892_100` to `5892` and selected a
compensation heading as the insurer. Separately, earnings-report fields used
the parser caption as a quotation, producing source-conflict holds even when
the group number and premium were present in one labelled source row.

The shared Coverage reader requires the complete lettered carrier, EIN, NAIC,
contract, covered-person and policy-period roles. Two native readings must
agree. Packet identity signatures include every role, and contract suffixes
are preserved. Single-page scalar recovery additionally checks the original
PDF's physical words and rejects unaccounted images, fields or annotations.

A separate closed commission-only reader accounts for the printed commission
total, one complete recipient/address block, its matching commission and the
nonexperience premium. All currency tokens must be assigned. No extra payment,
recipient, fee, missing address or unexplained continuation is approved. The
zero fee represents absence of a fee component in this closed disclosure,
not an asserted printed zero. Existing source-bound roster and destination
checks remain required before any update.

Earnings-report recovery reuses the independent full-document group-row proof
for the group/policy identifier and collected premium. It establishes no
carrier EIN role from the differently labelled CONTRACT NUMBER cell. The
original EIN hold and reviewer-owned values remain protected.

Regression checks cover intact suffixes, independent identity disagreement,
separate source views, correct carrier and population roles, complete and
incomplete compensation disclosures, invalid periods, rejected physical-word
reads, reviewer choices and unrelated validation errors. Original-source
MemoryRepository checks reproduce both production documents, verify separate
policy values and brokers, and assert zero vendor calls or production writes.

Release evidence must retain all previous original-source cases. The earnings
case's previous blanket "all identity holds unchanged" assertion is replaced
only for the newly proved group role: require the exact independently read
Group Number, a verified quote, valid field checks and an unchanged EIN hold.
Unrelated fields and all other source assertions stay protected. Deployment
and live reprocessing are separate gates; this note does not claim completion
of the 50-company live validation.
