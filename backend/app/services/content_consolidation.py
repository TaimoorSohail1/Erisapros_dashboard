"""Canonical selection for a previously proven same-content/client/year group.

Selection is read-only. Operators must snapshot and recheck the group under
leases before linking aliases or superseding a row; this does not replay writes.
"""
from datetime import datetime, timezone


def choose_canonical(candidates):
    if not candidates:
        raise ValueError('No proven content owners were supplied.')
    if any(c.get('active_work') or c.get('review_status') == 'UPDATE_UNKNOWN' for c in candidates):
        raise ValueError('Active or uncertain work must be reconciled before consolidating content.')
    targets = [tuple(c.get('target') or ()) for c in candidates]
    parents = {t[:3] for t in targets if len(t) >= 3 and all(t[:3])}
    records = {t[:4] for t in targets if len(t) >= 4 and all(t[:4])}
    if len(parents) > 1 or len(records) > 1:
        raise ValueError('The content owners have different FT Williams destinations.')

    def order(candidate):
        created = candidate['created_at']
        if isinstance(created, str):
            created = datetime.fromisoformat(created.replace('Z', '+00:00'))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return (not candidate.get('receipt'), not candidate.get('manual_choices'),
                created.timestamp(), candidate['filing_id'])

    canonical = min(candidates, key=order)
    selected = {tuple(choice['key']): choice['value'] for choice in canonical.get('manual_choices', [])}
    for candidate in candidates:
        for choice in candidate.get('manual_choices', []):
            if selected.get(tuple(choice['key'])) != choice['value']:
                raise ValueError('A noncanonical reviewer choice needs reconciliation/rebinding before consolidation.')
    return canonical['filing_id']
