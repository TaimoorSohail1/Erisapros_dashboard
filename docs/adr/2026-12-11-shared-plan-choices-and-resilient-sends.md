# Shared plan decisions and resilient automatic updates

Status: accepted implementation policy; release evidence is tracked separately.

The customer authorized six global fixes, a 20-client validation cohort and
production release. Carrier-specific exceptions must not replace shared rules.

## Decisions

- Manual sends persist an idempotent command before acknowledging admission.
  Contention on the existing plan/year writer lease is queued progress. Multiple
  workers claim commands atomically, renew ownership, and retain dispatched
  selected XML with credentials masked. After an uncertain write, saved values
  must be read back before work can resume; an observation timeout is not
  authorization to resend.
- The same plan/year serialization still protects automatic sends and complete
  Schedule A replacement. A lost writer lease stops further work and requires
  fresh vendor state. No lease or editability protection is removed.
- Successfully saved worksheet decisions can be reused only within the same
  workspace, stable client identity, FTW customer/plan and year, and equivalent
  source/current value pair. Begin/end dates form one coupled decision. Explicit
  filing choices win. New worksheet values or unexpected FTW values invalidate
  reuse. A newly approved custom value remains resolved after readback confirms
  it. Shared decision versions are rechecked at dispatch.
- Existing sibling views are refreshed through durable jobs; future uploads
  reuse matching decisions. Local worksheet parsing is cached by source hash,
  client, rule version, filename year hint and parser version. Empty results and
  uncertain provider work are not cached. Sponsor phone uses the SDPhoneNum wire
  contract verified by a disposable write, readback and complete restoration.
- Valid, complete extracted sponsor addresses update automatically, including
  meaningful street, unit and ZIP changes. Missing/unusable source addresses
  preserve existing data. Harmless formatting remains a no-op; a complete new
  address without a unit clears the obsolete unit. Explicit local choices win.
- Broker identity matching may recognize supported truncated legal names at
  the same complete location. Strong office matches precede a unique remaining
  brand placeholder. Amounts and row order do not establish recipient identity;
  ambiguous entries and unrelated offices are preserved.
- Existing recipient amounts may be recovered from uniquely labelled physical
  cells of the hash-bound original source after policy-group ownership checks.
  This does not prove roster completeness, manufacture an unnamed recipient, or
  allocate a difference between recipient amounts and printed section totals.
- Completed is reassessed when independently eligible unfinished work exists.
  Verified existing updates are preserved and repeating a successful operation
  must produce no additional writes.

Matching values still skip. Usable independent fields and brokers still send
automatically. Low confidence is informational. Other meaningful ordinary-field
conflicts retain review. Destination/year/access prerequisites and actual vendor
readback remain authoritative.
