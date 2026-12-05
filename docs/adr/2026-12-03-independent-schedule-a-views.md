# Independent Schedule A reviews within an original upload

Status: implemented locally; production validation pending.

Image-only Guardian portal reports require two complete hash-bound optical
packets, using both segmentation modes. Both must independently consume the
full payment flow and agree on contract, carrier EIN, NAIC, policy period,
recipient/address, organization code and every physical benefit or fee cell.
Equal aggregate totals alone do not corroborate different detail allocations.
Image-only Lincoln reporting packets can additionally use complete lossless
page reads with position-owned monetary cells reread in two segmentation
modes. A zero is never inferred from a failed subtotal: every cell, recipient
subtotal and printed category total must reconcile. Original page dimensions
are retained. Legible monetary values agreed by both complete-page reads at
the same source cell are preserved when a cropped variant is unreadable; any
different readable number remains a conflict. A complete valid policy identity agreed by the original reads
is preserved when an alternative segmentation produces an invalid reporting
unit; any different valid identifier or unclear monetary glyph retains review.
Only complete known footer URLs and bounded section-caption OCR variants are
layout. Additional names, payments, unknown text, missing pages or conflicting
readings retain review. A legacy single-mode read triggers a fresh original
read even when its captions wrap across lines; classification previews stay
single-mode. Broker recovery also requires the source contract and EIN to
agree with the filing. Reviewer-owned broker lists and client-approved scalar
amounts are preserved, along with receipts and original source packages.

## Problem

An uploaded PDF can contain several completed Schedule As, including benefits
that share a contract number. Treating the packet as one schedule mixes scalar
candidates, compares all recipients against one section total, and creates
destination ties. A conflict in one schedule then holds otherwise eligible
schedules.

## Decision

Retain the original upload and its original extracted fields and comparison.
Create nested filing records for independently corroborated page groups.
These records are immutable source views, not new uploads or dashboard packages.

Two native readers must agree on completed-header boundaries and the labelled
contract and benefit. A repeated contract alone is not a boundary. Unexplained
payments before the first completed header prevent automatic grouping.

Each view key contains the original storage key, exact original SHA-256 and
ordered original pages. Loading a view verifies those bytes before producing a
deterministic PDF containing only the selected pages and their form fields.
No new source object is uploaded. Retained OCR may be remapped only from reads
bound to those original bytes; its original hash and page remain recorded.

Each nested filing owns its extracted fields, broker roster, destination,
review, automation decision and receipt. Explicit source benefit evidence can
distinguish records sharing a contract; that matching evidence is never added
as an extracted update field. Existing FT Williams inventory values for sibling
records remain unchanged in the normal inventory-preserving XML.

The parent is an overview. It cannot be approved or sent as a combined schedule.
Its archived comparison and receipts remain intact. Dispatch evaluates every
child independently, including children after a held or failed sibling.

## Preservation and failure behavior

Grouping uses the parent's automation lease and deterministic child IDs.
Preparation failures leave a write-blocked preparing state. Retries reuse IDs
and never replace a ready child's fields or receipts. Source replacement,
parent reviewer changes, removal or rejection invalidate child authorization.

Existing Schedule A edits, manual destination choices and broker reviewer
choices require explicit source ownership before automatic separation. Shared
Form 5500 fields are copied; audited Keep Current choices can be rebound only
after verifying the original authorization, identical plan/year and unchanged
current value. Published rules are recorded on each initialized child.

A parent's durable validation hold applies to every child, including when the
hold was reserved after the child was created. The validation report records
individual page groups under the original frozen filing scope. There is no
automatic release of the no-send hold.

## Validation

Regression coverage includes repeated-contract groups, carrier statement
groups, source-view hash and page checks, form-value isolation, retry behavior,
reviewer-choice preservation, inherited send suppression, a real comparison
refresh with a unique benefit match, unchanged sibling XML values, and eligible
automation continuing on both sides of a conflicted sibling.

Live deployment, original-source extraction closure and the complete selected
50-client browser validation remain separate required gates. Group creation
does not itself verify a carrier logo, a complete recipient list, payment
totals or a missing FT Williams destination.

Recipient-owned Payee Code/Name/Address blocks and named four-column payment
grids have separate closed-source readers. Both retain every physical payment
cell and printed category, reconcile recipient or category subtotals, and
require an independent PDFium read of the source words. Unknown payments,
incomplete recipients, mismatched totals and images within the payment section
prevent automatic corroboration. A logo above the actual broker heading is
allowed; a repeated lettered field label is not that heading.

The approved payment policy maps explicit commission to Commission and
confirmed contingent compensation and general-agent overrides to Fees. Equal
payments in separate physical cells are retained separately. A compensation
subtotal or a printed B-column summary is reconciliation evidence, not another
payment.

Where a source explicitly labels Beginning and Ending covered lives, the end
of policy year field uses Ending. Previously matched beginning counts can be
recovered only when two source readers agree on the ending role within one
schedule. Reviewer edits, Keep Current and client-approved replacements remain
protected. This source-role correction is independent of the maximum-count
rule used for supported covered-population tables.

Repeated numbered carrier letters can instead be recipient copies of one
policy. They are combined only when their full coverage identity, period,
benefit continuation, premium and repeated policy totals agree. Distinct
recipient payments must reconcile once to those totals; repeated policy totals
and premiums are not added. Different benefits, duplicate recipient identities,
unexplained monetary cells or incomplete physical evidence prevent this path.
Independent source readers and payment-section image checks still apply.

A full cover-letter date is excluded from the fallback tabular payment reader.
For example, "August 5, 2026" is a date, while "August Benefits LLC" remains a
valid recipient name. Dates cannot supply spurious commission or fee amounts.

Word source verification uses complete native content parts rather than a
flattened text fallback. Two separate XML parsers must agree on every paragraph,
tab and line break. A single numbered contract, one complete recipient, both
labelled category totals and all monetary cells must reconcile. The body is a
logical Word source unit; this proof does not assert rendered pagination.

Cover-letter discussion of a possible addendum is not a paid addendum. A real
bonus, unmatched monetary token, competing form, blank fee cell, unresolved
revision, field, hidden text or unread payment image prevents closure. Existing
broker confirmation, reviewer fields, Keep Current, client-approved values and
unsaved alternative proposals remain protected. A verified source roster never
substitutes for FT Williams editability, destination or account authorization.

Image-only recipient-owned compensation statements can use two complete,
hash-bound OCR packets in distinct segmentation modes. Each packet must close
every labelled recipient subtotal and every payment token, cover every physical
page, and identify the same single contract and period. Recipient identity,
address, organization code and amounts must agree. Only outer table borders are
removed; internal unclear characters are never guessed. The stored contract
must match before a proof can replace an unconfirmed roster. Legacy documents
without retained OCR are read locally from the original bytes. Confirmed
brokers, reviewer fields and FT Williams receipts remain protected.

Address comparison recognizes standard street suffix abbreviations only after
a unique literal street/city/state/postal split. It retains house numbers,
units, locality, postal extensions and names such as St Charles. Formatting
equivalence keeps the current value and does not authorize a data change.

Carrier comparison also excludes a complete, explicitly labelled "a member of
the ... group" tagline after a legal company suffix. This is comparison-only:
the extraction and payload canonicalization retain the original text. The
remaining legal name must match under existing comparison rules. Truncated
taglines, geographic qualifiers, different legal carriers and sponsor names
remain significant. A matching name is excluded from updates; this rule does
not approve missing source evidence or bypass any other filing prerequisite.

EyeMed summary captions containing a contract number are parser provenance,
not quotations. New extraction and stored-field refresh recognize the exact
caption grammar. Literal quotes replace captions only where the original
source contains the value. Absent quotes follow the existing informational
single-value policy and never claim source verification. Competing candidates,
policy-group holds and reviewer/client-approved fields remain protected.

The reporting name and legal insurer are separate roles. A stored combined
"reporter on behalf of insurer" name compares using its explicit legal insurer.
A bare reporter name can be retained without a write only when a literal
"Information Compiled By ... on behalf of ..." source quote identifies both
roles, the legal name agrees and independently source-supported EIN and
contract match the selected FT Williams record. This creates no global alias
and does not confirm payment categories or authorize a destination.

When a durable validation hold covers a filing or its parent, preparing the
comparison preserves its previous send receipt, counters, per-field results,
readback evidence, approval time and verified-outcome summary. New comparison
fields, query results and blockers still refresh. This includes historical
NO_CHANGE completions that did not create a send receipt. Validation does not
invent a receipt or rewrite the historical outcome from the new comparison.
Ordinary refreshes outside a validation hold retain their existing behavior.

Guardian's ruled recipient tables have an additional independent closure path.
PDFplumber and PDFium must agree on every payment, subtotal, header and empty
cell. Every benefit commission belongs to its named recipient and reconciles
to its contract subtotal and the plan total. Fee and one-time reimbursement
rows retain their own recipients; confirmed reimbursements use the approved
Fees bucket while retaining the printed label. Their outbound aggregate is
corroborated arithmetic, never described as a newly printed grand total.

An explicitly present, physically empty recipient/amount/total table supports
a derived zero. A missing table or an unnamed payment does not. An empty pair
of Schedule C disclosure tables can coexist with a complete Schedule A proof;
any populated disclosure remains outside this path. Unknown payments outside
decoded tables, conflicting plan identities, payment images and independent
cell disagreements preserve the hold. This does not waive missing editable
destinations, reviewer choices or any other automation prerequisite.

The Guardian portal flow also has a complete native reader for browser prints
and modern exports. It joins source page breaks, reconciles every named
commission summary against that recipient's benefit detail and subtotal, and
keeps independently named fee recipients separate. Summary and subtotal cells
are corroboration, not additional payments. Each component retains its actual
payment page, including a fee whose recipient ID appears on the previous page.

Both native layouts must decode the same complete roster. PDFium must agree
on every physical text line and the entire page's character inventory; this
avoids a word-boundary crop including the adjacent slash in “Schedule A/5500”
without ignoring text or financial discrepancies. A bounded branding image may
precede the first native title in a modern export. Images in payment/data
regions remain disallowed. The reader consumes all later premium amounts and
both empty Schedule C disclosures; extra names, payments, unknown sections,
missing totals or independent disagreements prevent closure. Recipient and
roster reviewer confirmations remain protected during stored-source recovery.

The literal US address splitter also recognizes an ordinal before Floor/FL
(for example, “21ST FLOOR”). It retains that exact unit separately from the
street and city. This prevents a complete source address from acquiring a
partial-address hold during independent recovery. A missing city or competing
street/city boundaries still fail; no postal or unit value is inferred.

An optional earned-premium, incurred-claims or retention zero generated solely
because classification evidence is absent is not an extracted amount. Where
the original value, source page and quote are all absent, the known generated
fallback is omitted from outbound updates. Blank destinations remain blank and
valid current amounts remain unchanged. This does not confirm a rating type or
alter the stored source checks. Explicit source zeros, genuine validation errors,
reviewer/client-approved values, invalid current amounts and actual rating
conflicts remain protected. Insurance Schedule A Question 11 is unchanged.

A held policy date that selected the opposite From/To role can be recovered
from a complete source proof for the same literal contract and carrier EIN.
Both source reads must agree on the sole printed period and all payment cells;
the field's existing quote and physical page must identify that exact pair.
Only the known automatic candidate-conflict hold with no alternative proposal
or validation error is eligible. Duplicate fields and reviewer/client choices
are preserved. Recovery also works after the broker roster is already verified,
without changing that roster. Current FT Williams dates do not participate in
source recovery; a remaining current/source difference still requires review.

Mixed native/image packets require complete physical-page coverage before
grouping. Both native readers must return the same page inventory and agree
on which pages lack text. Physically empty pages retain their positions after
independent PDF-operator/geometry verification. Other unread pages require one
complete, hash-bound read in each optical mode. Missing, duplicated, stale or
disagreeing reads cannot be used to attach an unread report to its neighbor.

Fresh optical reads render only a deterministic, hash-verified view of the
unread original pages. Their view hash, view page and original-page selection
remain recorded when mapped back to the original packet and onward to a child.
No source object is uploaded or rewritten. Completed Guardian portal, Health
Net service statements and Kaiser carrier headers have explicit boundary and
identity grammars. Both source packets must agree on those identities as well
as page boundaries. An incomplete recognizable header blocks grouping instead
of silently merging with an adjacent schedule. Health Net group suffixes never
invent a master contract. Boundary verification does not attest recipients,
payment totals, source scalar interpretations or a destination. Client-approved
Schedule A choices require source ownership before grouping, just like manual
edits and explicit Keep Current choices.

The literal ending-population validator recognizes policy contract year and
policy or contract year labels without relying on a generic text-gap limit.
An ending label does not suppress a competing printed population total or
approve a beginning/prior-period value. Existing client-approved population
rules retain their separate evidence and precedence.

Worksheet summaries can list sibling carriers from other package documents.
Their multiplicity warrants inspecting this PDF's own headers, but does not
establish multiple physical schedules or force a verified single scan through
group creation. Actual native header boundaries, unread pages adjacent to a
recognized header, or explicit source-group errors determine that routing.
This preserves an independently verified single-source broker roster while
retaining the complete-page requirement for an actual mixed-source packet.

Kaiser's seven-slot insurance statement has a complete source reader. Every
recipient's separately labelled commission and fee cells must agree with the
same named recipient; all seven slots, printed category totals, premium and
later certification are consumed. Bonus detail is included in the printed fee
cell and is not added again. Nonzero unnamed slots, unresolved nonmonetary
compensation, extra money, missing sections and differing physical cells fail
closure. The Part IV issuer certification signer is not a paid broker.

Both complete native readers or both hash-bound optical modes must agree on
the policy identity, metadata, recipients, addresses and individual monetary
cells. A native read cannot attest unread image contents. A complete legacy
single optical mode may trigger a fresh pair without any provider call or
original upload. Source recovery still requires the stored contract and EIN
to match the independently read identity.

An unchanged, automatically extracted scalar may then be rebound to its
verified source role. A printed Contract Year month range supports its first
and last calendar-day boundaries; those days are explicitly described as
derived rather than separately printed. A single verified recipient and its
labelled payment cells support the matching broker name and derived purpose.
Different values/proposals, duplicate fields, other validation errors, other
forms and reviewer/client choices remain held. This recovery does not choose
a missing FT Williams destination or resolve a source/current value conflict.

Health Net service-organization statements close separately from destination
matching. Both complete native readers must decode all named recipient cells,
the separately labelled bonus, the overall compensation total and any premium
detail page. Each detail amount reconciles to the premium summary, but neither
premium nor compensation summaries are additional broker payments. Duplicate
suffix rows, extra amounts, missing sections, unread payment images and a
nonzero shared bonus with multiple recipients cannot close the roster.

A separately printed bonus/miscellaneous-compensation cell belongs in Fees,
retaining its own component and source quote; it is not added to Commission.
This category correction also applies to the generic bounded statement reader.
Active-employee counts remain distinct from ending covered lives. Printed group
suffixes do not create a master contract, and verified broker payments do not
approve a missing destination or change reviewer choices or filing receipts.

Legacy population warnings may exist only in status_reason, without structured
validation entries. Only the exact known automatic warning is eligible for this
recovery; unknown reasons, other forms, edits, Keep Current and client-approved
values remain protected. The current original bytes must match their source
hash before recovery, and two native readers must agree on the population role.

A literal ending-population label can refresh the unchanged extracted value.
Unread images on that source page, competing totals or a different extracted
number prevent this literal recovery. A wrapped coverage grid can instead use
its complete typed row: EIN, five-digit NAIC, contract, persons covered and two
valid ordered dates, with all six printed role labels present. Separate policy
rows remain ambiguous; character offsets in wrapped headings are not required
to match the data row's text offsets. Contract/count signatures must agree in
both readers. Other validation errors survive, and this does not choose an FTW
destination or resolve a genuine source/current difference.

A numbered worksheet can print its ending-persons total as `Total (E)` beside
the abbreviated `Approx. no. of Persons cov.` heading. This total requires the
complete bounded coverage section, matching group/contract identity, EIN, NAIC,
ending-year role and valid ordered From/To dates in both original native reads.
An explicit unchanged zero remains a source fact even when premiums are paid;
only the exact automatic zero/premium confirmation is superseded by that proof.
Other business confirmations, different counts and human choices remain held.

A native Word main form and its compensation addendum can close together when
they repeat the same plan and contract, each paid recipient is named, Schedule C
is blank, and every monetary cell in all content parts is accounted for. The
separate bonus is Fees for its literal recipient. Recipient names and physical
cells remain separate; scalar category fields use the verified aggregate without
counting summary cells twice. Address fragments cannot substitute for an unnamed
payee. Revisions, fields, unread form images, unexplained money, competing forms
and changed source hashes prevent closure. Native Word references describe one
logical body with distinct sections rather than asserting rendered pagination.

A complete two-page insurance-information report can carry one literal payee
across multiple benefit rows with blank name cells. A named row starts a new
recipient; an unnamed first row, unknown purpose, incomplete address, different
organization code, competing policy/period or extra payment prevents closure.
Both original native reads must agree on every physical component as well as
the recipient totals. PDFium independently verifies all physical source words.

Printed commission/fee columns reconcile before outbound classification.
`Supp Compensation` is an explicit abbreviation for supplemental compensation
and maps to Fees under the existing client rule. Its original column, amount,
recipient and distinct cell remain retained; the classified totals are derived
sums and are not represented as printed source totals. Complete gross-premium
detail must separately reconcile to the printed premium total, and all monetary
cells across both pages must be consumed. A printed total mismatch stays held;
missing payments are never manufactured to balance it.

Only one issuer signature image wholly bounded by the certification's By/date
field is nonpayment content in this format. Images on the payment page, in the
premium section, outside that signature field, multiple images and annotations
prevent this complete native proof. The certification signer is not a broker.

An otherwise fully read report with disputed printed category totals can
recover the literal recipient rows for review, including omitted continuation
cells. Both native reads and every physical word must still agree. This path
does not supply a closed-roster proof to attestation, keeps an explicit total
reconciliation error and never changes the roster to REPLACE. It also refuses
to assign an unknown difference across category transfers. The original printed
totals and the known allocations remain separate; reviewer choices, receipts
and source packages stay protected. Missing provider history is not permission
to approve the discrepancy or to retain an already disproven partial row sum.

The same two-page report can independently establish carrier and master-policy
identity even if its payment totals remain disputed. The carrier name is bounded
by the literal (a)/(b)/(c) identity roles, agrees with the certification's named
carrier, and repeats the same EIN and NAIC on both pages. The master contract
must agree in the policies-covered heading, the second-page employer/contract
heading and the explicitly labelled contract footer. Coverage benefit codes and
employee counts cannot replace this master identifier. Both native layout reads
and every original physical word must agree, with the same bounded signature
exception and single ordered coverage period. This identity proof supplies no
broker-roster approval and never chooses an FTW destination or overrides a
source/current conflict. New extraction and stored verification use the same
role proof. Known automatic candidate errors can be superseded, while unrelated
errors, human edits, Keep Current, client-approved values and original provider
trace remain preserved.

A ruled payee/benefit worksheet can carry a named recipient and its labelled
address across a physical page break. The header assigns seven distinct roles:
recipient, benefit, covered count, premium, commission, fee/purpose and
organization code. Each recipient subtotal, category grand total and premium
subtotal must reconcile. Repeated benefit premiums agree across recipients and
are counted once against the source gross premium, while every physical money
cell remains accounted for. Service-fee and bonus components stay in Fees;
blank detail cells do not become invented zero-payment components.

Both native whole-word reads and PDFium's independent decoding of every ruled
cell must agree. A described `3 - Ins Agent or Broker` is the organization code;
the separate repeated long number remains source context and never replaces it.
Only bounded header artwork above the initial source sections is nonpayment
image content. Unknown purposes, extra recipients, conflicting identifiers,
unallocated money, missing subtotals and images within payment content prevent
closure. The explicitly labelled Addr1 and CSZ values remain literal; the
existing optional-address policy governs them without inventing a street or
adding a new street-number requirement. Human choices and existing receipts
remain protected by the common stored-source transaction.

An explicit missing-name marker such as N/A, None, Unknown or Not Applicable
cannot establish a named payment recipient, even when every amount reconciles.
Shared native readers reject that marker as an entity and provider-row
validation retains it literally with a recipient-name review error. This is an
exact-marker rule, not a substring filter: names such as NA Insurance LLC remain
valid. A placeholder never authorizes assigning its payment to a current or
guessed broker, and general Schedule C unit prices cannot fill that gap.
Completeness checks reapply this name requirement to historical automatic
proofs, so an old attestation cannot bypass the corrected native/provider
validation. The check does not mutate stored names, reviewer choices or receipts.

A complete role-labelled insurance letter can distinguish an administrator's
EIN from the explicitly labelled insurer EIN. Its literal subgroup contract
list remains one source identifier; accepting commas does not choose or create
an FTW destination. Both full native reads and each physical word must agree.
Every commission cell remains with its named recipient, including equal amounts
paid to different recipients. A dash beside a percentage does not negate the
separately printed positive money cell. Percentage amounts, covered-population
components and policy dates must reconcile. The common source transaction can
derive category sums without claiming a separate aggregate was printed.

Blank-page verification is shared by page coverage and native word comparison:
both PDF drawing operators and independent geometry must contain no source
content. Truly empty pages, whitespace text, and exactly white background fills
or outlines can qualify. Painted or whitespace pages must additionally render
completely white in the independent PDFium engine. Nonwhite marks, including
marks later covered by white paint, images, annotations and nonwhitespace text
remain held. The PDFium lock is reentrant because a native word comparison can
invoke this pixel check. An empty text result alone is insufficient. Word
comparison uses the inside of each original line band; expanding vertically can
read glyph fragments from adjacent tightly spaced lines. Disagreeing words still
fail verification; no expected-value fallback or fuzzy match is used.

Native Kaiser packets can include the issuer's cover and explicit blank-page
notices. Only known public cover boilerplate is excluded, with its variable
sponsor, reporting period and issue date bound to the statement. The template
hash is not a client or document fingerprint. Unknown cover words or payments
prevent closure. All seven numbered recipient slots, all 31 monetary cells,
printed category totals, premium and certification remain required. Unused
None/zero slots are excluded only after the actual named paid recipients and
the complete source inventory corroborate. One image strictly between the
completed certification and its named signer is classified as an issuer
signature; payment images, misplaced images and annotations prevent closure.

Scanned fixed captions can contain an unread apostrophe in "Plan Sponsor's
Name" or "during your plan's contract year". Only that character position in
those complete captions is accepted as punctuation. Source values are not
repaired this way: a replacement character in a recipient name or address
requires review. The independent statement signatures also include the later
premium amount, so two otherwise matching payment lists cannot attest that all
physical monetary cells agree when their premium reads differ.

Scanned Kaiser packets can use separately rendered whole-page and horizontal
core reads in both Tesseract modes. The horizontal region preserves the full
page height, so recipient headings and certification rows cannot be clipped.
Every numbered slot and monetary cell must agree with the whole-page inventory.
Cover header and public-body regions retain actual TSV word positions in the
original pixels. The sponsor, reporting period and certification date must
agree across both modes and the statement. Only the fixed public boilerplate
uses punctuation normalization; client values are never guessed or repaired.

All cover ink inside the horizontal region must belong to read words or a
geometrically verified postal barcode. Unknown margin words, extra money,
unassigned cover numbers or payment terms, missing physical words and unread
blank-notice ink prevent closure. Native text or annotations cannot bypass
their existing guards through an optical retry. Missing OCR tools or an
incomplete capture retains the hold. The shared stored-source transaction
continues to preserve reviewer edits, Question 11, package documents and FTW
receipts.

Optical lines group by overlapping vertical ink rather than a fixed distance
between word bottoms; short punctuation and descending letters still belong
to the same printed line. Cover ink accounting uses the union of actual full
and separately captured region word boxes after their text and positions
corroborate. A clipped full-page word box cannot require inventing a larger box
or treating its correctly read crop as unknown ink.

Compact broker/commission/fee grids first use their existing coordinate read.
When tightly tracked letters split a heading or name, both two-point and
three-point word spacing must independently agree with every native recipient,
address and payment cell. No recipient spelling is repaired. The independent
PDFium read must still agree on every original word, including blank-page
verification. An annotation or unread image prevents closure.

Known public Ameritas issuer logos and the generic public account sign-in QR
code are recognized by decoded pixel content, with location restricted above
the first source policy caption. The original QR encodings were independently
decoded to the same generic public portal URL; no client-specific image or
document hash establishes a recipient. Unknown, repeated, misplaced or changed
images remain held. This image classification has no production QR-decoder
dependency and cannot classify an image in payment content as header artwork.
An amount before the grid must belong to an explicitly labelled gross-premium
cell; another recipient or unassigned amount cannot be silently treated as
premium. Unexpected amounts after the grid or on another page also stay held.

An independent bounded native word read can include descenders from adjacent
printed lines even when both engines decode the actual word correctly. A
second geometric check uses PDFium font boxes to assign every nonwhitespace
character to exactly one full-page word. Tight glyph boxes must independently
explain the complete bounded output, including every neighboring fragment.
Both checks retain all punctuation and monetary signs; neither strips a prefix
based on an expected word. Unassigned characters, duplicate ownership, unknown
positions and actual text differences fail. This alternate check verifies the
entire physical page, including reviewer notes, and establishes no image or
broker-list completeness by itself. Other source-role, payment, total, image,
annotation and destination requirements remain in force.

### Rechecking legacy machine holds against current source roles

An explicitly labelled policy/benefit/premium/lives table may wrap its lives
heading above the other three headings. Join only that aligned schema and
read whole typed rows when a centred heading overlaps right-aligned currency.
Both original readers must still agree on the complete counts and one policy.
Unreadable, unaligned or additional policy rows remain ambiguous.

Life/AD&D report coverage codes can contain an ampersand and printed population
counts can contain thousands separators. These characters do not change the
separately labelled master-policy role. Complete premium detail, continuation
ownership, printed category totals and independent word checks still apply.

After complete recipient cells independently establish a category sum, replace
old component/reconciliation checks derived from the superseded recipient list.
Revalidate the recovered amount and retain all unrelated errors. Never mark a
field matched while leaving a superseded payment error attached. Distinct
proposals, reviewer edits and Keep Current choices remain protected.

A nonblocking field without an FT Williams update contract is informational.
Keep it visible and excluded from sending without manufacturing an approval
decision. Actual validation errors and destination prerequisites still apply.

### Complete annual-policy reports and adjacent role errors

Annual reports with a cover and one explicitly labelled insurance/recipient
page can close only after the entire packet agrees across native layout,
independent physical-role extraction and independent PDFium words. Each named
recipient owns its two payment columns and physical component identifiers.
Blank dollar-sign template slots are not payments; every actual currency or
bare decimal cell must be accounted for. Additional pages, annotations,
unassigned payments, competing roles, repeated agent identities or unknown
images retain review. Only inspected public issuer artwork and its solid
transparency mask are recognized, restricted to the header region.

This proof replaces duplicated extraction rows with the original physical
rows, rather than deduplicating by a similar name or payment. The carrier role
excludes adjacent benefit descriptions. Machine-matched and purely confidence
held identities may be rechecked with the same complete source proof; manual
choices, distinct proposals and unrelated validation errors remain protected.

When both complete report reads explicitly say the covered population must be
obtained from a census, a premium is not evidence for a headcount. Use the
already configured customer missing-population default with its explicit
default evidence; never describe it as a printed zero. Preserve original
machine candidates in the trace and continue ordinary FTW/destination checks.
Question 11 behavior remains unchanged.

### Separate source policies and carrier-only worksheet rows

A unique same-carrier worksheet row is a useful lookup fallback, but does not
prove that a different, independently verified new policy has that row's
contract number. Suppress this fallback conflict only when the complete annual
source identity and recipient roster bind the same original source hash, all
identity fields are machine matched without errors or reviewer ownership, the
source and worksheet periods agree, and the selected FTW policy has no current
contract value or already matches the verified source contract. Keep this proof
after creation/readback; the unrelated neighbor must not regain authority merely
because the new policy was saved. Exact-policy worksheet differences, near suffixes, grouped
contract references, existing FTW policy differences and unknown provenance
retain ordinary review. The source proof is server-produced, never accepted
from provider claims. Normal destination, account and send checks still apply.

### Printed attention-label punctuation at the outbound address boundary

Production FTW rejected `ATTN:` at the end of a broker address with error 62;
replacement rollback restored and verified the original Schedule A records.
Remove only the colon after the explicit ATTN/ATTENTION address label before
outbound normalization. Retain every address word and the original source row,
payment and recipient. This observed format correction does not authorize
rewriting arbitrary punctuation or changing address ownership. Schema checking
and actual saved-value readback use the same normalized outbound contract.

### Complete Lincoln primary roles accompany broker recovery

A successful broker-only recovery does not verify the outgoing scalar values.
Complete lossless Lincoln packets must also compare their labelled premium
charge in both page modes, retaining monetary-cell disagreement checks. Bind
any scalar repair to the same original source hash, policy identity, page
coverage and complete reconciled roster proof. Never use current FTW amounts
to choose the source amount. Preserve unrelated validation holds and all
reviewer-owned field values.

When both complete source reads agree on a separately printed zero reporting
unit and the cover independently names its policy base, retain the unit in
source evidence and write the policy base as the contract identifier. Never
trim arbitrary trailing zeros, a nonzero unit or an unseparated ambiguous
identifier. A cached scalar proof applies only to its exact source hash and
repaired value. Source canaries must verify actual outbound policy and premium
XML as well as broker category totals and preserved sibling schedules.

### Recover native intake participant answer cells by their labels

Some original intake forms number the active beginning-of-year row `6`, while
others use `6(a)(1)`. Neither number nor the preceding bracketed footnote is
the participant answer. Accept both numbering layouts only with the complete
role label. For existing missing fields, require two native OOXML readers to
agree on the three physical cells: ordinal, label and explicit whole-number
answer. Reject duplicate labels, hidden or revised text, ambiguous answers,
struck answers, unsupported body artwork and mismatched original file hashes.

This proof covers the two participant answer roles only. It does not attest
to the whole broker list or use current FTW counts as source evidence. Store
the original hash and physical table/row/cell evidence. Repair only missing,
unowned worksheet fields with an atomic preimage check; preserve other
validation errors, manual decisions, original packages and archived parents.
The deferred Schedule A question 11 is unrelated and remains unchanged.

### Complete Allied commission ledgers retain dates and aggregate precision

Recognize the complete one-sheet monthly commission layout only when every
populated cell belongs to an explicit issuer, broker, group, period, payment,
total or population role. Compare raw OOXML cells to workbook values, decoding
serial dates with the original workbook epoch. Check all twelve payment
months, their following commission/check dates, every commission formula,
both aggregate formula caches and explicit two-decimal currency formats.
Calculate the aggregate from original premium values and commission formulas;
never sum individually rounded monthly amounts to replace the displayed total.
The cache and independent aggregate must agree at displayed precision.

Reject extra recipients/categories, unknown sheets/artwork, missing caches,
hidden or struck data, unsupported formats and outside-period payments. A
2012 payment printed within a 2025 ledger remains a source discrepancy.
Zero fees are derived only from this closed commission-only statement, with
that distinction retained in evidence. Source labels can recover missing,
unowned carrier/TIN, group identifier and premium roles; preserve nonblank
values, manual decisions and unrelated errors. A reporting period alone does
not establish the policy beginning/ending dates. Broker replacement still
requires exact source group and carrier-EIN binding and atomic persistence.

### Refresh grouped destinations after acquiring the shared plan lease

A parent's pending child previews can all predate the first child's successful
update. New-record broker previews bind the entire current Schedule A set, so
that sibling write correctly invalidates their old snapshot. Refresh each
pending child with an uncached vendor query after acquiring both its filing
lease and the shared plan lease, then evaluate the fresh review. Retain the
normal final pre-send refresh and snapshot comparison. Actual concurrent
target changes and invalidated reviewer confirmations still stop the update.
If the refreshed plan identity differs, release the original leases and stop
before sending. A caller that omits its review must still acquire the plan
lease using the stored review.

Carrier identity alone does not establish a policy identity. Automatic new
record selection requires a trusted source policy number; a pre-existing
unconfirmed create proposal with no contract also remains held. Preserve an
explicit confirmed destination decision. A multi-group report with no single
master policy number needs that genuine source/target clarification, even
when its recipient roster and participant counts are verified.

## Complete Sun Life packets and zero-payment preservation

Read every physical account, insurer, covered-person, policy-date, premium,
commission, bonus and additional-payment cell. Require complete original PDF
coverage and independent glyph geometry. Three fixed decorative public-letter
bullets are accounted for separately; all other cover words still agree and
have a checked public or typed metadata role. A table border can intersect
glyph ink in this form, so cell ownership uses word centers after complete
glyph agreement. Check every top-level and nested cell, account for every
remaining word, and reject unknown images, embedded content or annotations.

Combine repeated payment blocks only for the same exact name, full address
and printed organization code. Preserve physical component identities. Base
commissions reconcile to the printed commission total. Bonuses and additional
payments are recipient-owned fees under the existing customer rule; their sum
is derived from classified cells, not falsely described as a printed fee
total. Retain historical bonus-period and prorating footnotes as printed.

A complete statement with zero commissions and no named payment blocks does
not authorize an empty replacement roster. Save a server-derived source hash
binding, remove unconfirmed extraction-only payees, and reverify the original
source before each destination preview. A complete current query may proceed
as a field-only update when the selected broker list is empty or every current
commission and fee is explicitly zero. Preserve all current broker identities.
Positive, missing or unrecognized current payment fields remain review holds.
New schedules still require normal unique policy/destination checks. Source
verification never changes manual fields, Keep Current, confirmed broker lists,
account/year restrictions, Question 11 policy or prior receipts. Use the
repository's source/field preimage transaction when saving recovered values.

### Retain existing ZIP+4 when the source supplies the same ZIP5

For a combined sponsor address, a source five-digit ZIP does not require a
write when the complete normalized street, unit, city, state and primary ZIP
agree with the current address. Retain FT Williams' more specific ZIP+4;
do not trim it from the stored value or repack address components during an
unrelated update. This is directional: a new explicit extension, differing
extensions, differing primary ZIPs and any other component changes remain
meaningful. Standalone ZIP fields and malformed/short postal identifiers are
not made equivalent by this rule. Original worksheet values remain unchanged.

### Distinct date roles in a combined policy From/To cell

A complete one-page native coverage grid may print both dates in its `Policy
from/to` row. Require exactly one ordered set of insurer, EIN, NAIC, contract,
persons-covered and combined-period roles, together with complete independent
PDFium character ownership. Unaccounted forms, annotations, images, duplicate
roles, invalid dates and periods exceeding the configured twelve-month bound
do not qualify. Recover only the two scalar dates under the existing source
hash/CAS and reviewer protections. This proves no broker roster or destination,
and it never copies dates from FT Williams or the plan worksheet.

### Omitted native header values in paired benefit reports

The Standard's flattened paired reports can expose populated header values to
PDFium and pdfplumber while pypdf layout output retains only their labels.
Fill omitted contract/benefit group roles only when page boundaries agree,
every explicit original role agrees, both supplied packets bind to re-read
original bytes, the existing complete insurer/logo/certification proof passes,
and independent character ownership covers every native page. Read an inline
`1) COVERAGE -` benefit only on that physical line; an empty label must not
consume the following carrier row. This proves group metadata, not a roster or
destination. Existing reviewer, source-binding, lease and receipt guards remain.

Before first saving preparing child fields, reapply source business holds using
the corroborated physical pages. A populated long NAIC beside its printed label
must remain the literal identifier under review, even if a legacy parser has
already shortened it. Keep each group's covered count and financial evidence
with its own immutable page view; never merge populations or payment ownership.
