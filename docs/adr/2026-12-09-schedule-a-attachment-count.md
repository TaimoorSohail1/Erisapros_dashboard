# Form 5500 Schedule A attachment count

## Decision

Maintain Form 5500 line 10b(3), `NumSchAAttachedCnt`, from the complete current-year
FT Williams Schedule A inventory. Last year's count, uploads, carrier names and
extraction views cannot determine this number. Update `SchAAttachedInd` alongside
the count; an explicitly empty inventory permits count zero and indicator zero.

The global capability is independently controlled by
`FTW_ATTACHMENT_COUNT_SYNC_ENABLED` (default false). The accepted release scope
includes enabling this flag after disposable-plan write/read-back proof. Existing
automation controls, target/account restrictions and source validation holds stay
in effect. Scoped private QA sources cannot receive independent count writes.
Active re-imports and mid-query deletions also prevent count writes. There is no
new public write endpoint or bulk historical migration.

Maintenance runs after ordinary automation/manual sends, including verified
no-ops, under the shared database plan/year lease. It renews the unexpired lease
during enumeration and before writing; a lost/expired lease cannot authorize a
stale write. Combined vendor responses are expanded into individual sequence
records and their cardinality must reconcile. Unavailable/partial inventories
never imply zero. Read-back checks the count/indicator, other parent values and
all Schedule A values and broker subparts. Lost acknowledgements trigger queries,
not blind resends. An inventory change permits one fresh recount.

The count-only payload contains no extracted field or broker changes. Completed
historical filings can therefore receive this repair without resending their
receipts. Metadata is patched independently onto the existing review. A count
failure remains a separate pending/unavailable notice; ordinary review decisions,
verified results and broker receipts remain intact. A later normal continuation
or scoped maintenance invocation retries from a fresh inventory. This feature
does not add a periodic historical retry job.

## Validation and rollout

- Eighteen focused tests cover blank/wrong/matching counts, confirmed zero,
  duplicate policy identities, gaps and slots above 20, incomplete inventories,
  lock/target changes, concurrent filings, vendor rejection, lost acknowledgement,
  validation-only and private QA holds, concurrent re-import/deletion and
  automatic/manual integration.
- Full backend baseline: 1,353 tests passed, 33 skipped, followed by all eighteen
  focused tests after the final QA-source guard. Review/dashboard/field-rule/
  ShareFile/agent UI checks, polling checks, production build and built-app smoke
  test passed.
- Disposable 2025 FT Williams plan accepted count one and zero and returned exact
  read-back. Its original blank count/indicator were restored; other parent
  fields and Schedule A inventory were unchanged.
- Read-only Noho enumeration confirmed seven distinct current-year records
  (sequences 1 through 7), a blank attachment count and an unlocked Form 5500.
- Browser control currently fails during runtime initialization before executing
  any browser action. API evidence is not browser QA. Live browser verification
  remains required before the full task can be declared complete.

Release must record the prior API/worker task definitions and S3 index version,
deploy the exact reviewed commit, enable only the new flag, verify service health,
and perform a scoped Noho count-only repair with preserved-data/read-back/no-op
evidence. Rollback restores the previous task definitions and frontend index;
it does not delete customer records or Schedule As.
