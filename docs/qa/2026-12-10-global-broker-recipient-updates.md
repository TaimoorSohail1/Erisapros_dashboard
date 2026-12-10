# Global broker recipient updates

## Scope and acceptance

Fix automatic recipient matching and separate commission/fee payments in the
shared MERGE path. Do not change ordinary conflict decisions, confidence gates,
destination/year authorization, extraction layouts or explicit reviewer choices.
Preserve unrelated current rows and vendor-specific properties. No new approval
step. The user has authorized testing, merge and production release without
additional permission prompts; routine human release gates are waived.

Reported cases: Sage Hill MetLife, SafeGuard and Blue Shield; Association to
Benefit Children Standard. MetLife/SafeGuard and Standard match the approved
layouts. Blue Shield exercises the same shared matcher, without adding a new
carrier extraction layout.

## Evidence before release

- Prepare/send/readback integration proves a uniquely identified moved recipient
  updates automatically; original extraction and unrelated vendor rows survive.
- Separate commission and fee rows become one recipient update. New-recipient
  integration proves one ADD and no duplicate write on repeat.
- Unit coverage includes distinct offices, physical source-cell deduplication,
  equal amounts from different cells, zero/negative amounts, truncated-name
  collisions, ambiguous matches and unusable rows isolated from usable payments.
- Final full backend run: 3,865 passed, 33 skipped, 334 subtests passed. One
  existing GroundX SDK deprecation warning; no failures.
- Frontend review UI regression scripts and TypeScript type check passed.
  `git diff --check` passed. No frontend changes or redeployment are needed.
- Fresh read-only first-50 snapshot: 321 frozen views, 260 currently present,
  61 missing/deleted; deleted sources are not recreated. Replayed 220 MERGE
  reviews / 439 source rows. Skipped rows fall from 81 to 36; 33 views change.
- Reported examples: MetLife 4→0 skipped, SafeGuard 3→0, Blue Shield 1→0,
  Standard 1→0. This is deterministic offline evidence, not a vendor write claim.
- Live browser baseline: Sage Hill MetLife is completed with historical receipt;
  advanced review opens normally. Do not resend completed scalar fields.

Private snapshots, exact hashes and detailed replay rows are retained outside the
repository in the chat's `broker-global-release` artifact directory.

## Release and live verification checklist

- Final complete backend test, frontend review compatibility and diff checks.
- Review exact diff and create PR against `codex/automated-ftw-workflow`.
- Capture current production task/image rollback references; build exact merged
  commit and release API plus worker without changing environment controls.
- Confirm healthy rollout and query fresh vendor values for the reported cases.
- Re-evaluate only outstanding broker changes through normal reviewed services;
  preserve completed receipts and unrelated ordinary fields.
- Verify saved recipient amounts, addresses, unmentioned rows and repeat no-op.
- Recheck first-50 live state, report genuine remaining skips/access prerequisites
  separately, and retain all verification receipts.
