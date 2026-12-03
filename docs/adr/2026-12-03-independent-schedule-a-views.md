# Independent Schedule A reviews within an original upload

Status: implemented locally; production validation pending.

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
