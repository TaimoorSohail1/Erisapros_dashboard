"""Choose a content owner without discarding approvals or uncertain outcomes."""
from datetime import datetime

import pytest

from app.services.content_consolidation import choose_canonical


def candidate(identity, **changes):
    return {'filing_id': identity, 'created_at': datetime(2026, 1, 1), 'receipt': False,
            'review_status': 'CURRENT_QUERIED', 'manual_choices': [], 'target': ('customer', 'plan', '2025', '2'),
            'active_work': False, **changes}


def test_verified_original_wins_over_newer_uploaded_copy():
    original = candidate('original', receipt=True)
    copy = candidate('copy', created_at=datetime(2026, 1, 2))
    assert choose_canonical([copy, original]) == 'original'


def test_reviewer_choice_then_oldest_breaks_ties():
    choice = {'key': ('SCHEDULE_A', 'carrier'), 'value': 'Chosen carrier'}
    original = candidate('original', manual_choices=[choice])
    copy = candidate('copy', created_at=datetime(2026, 1, 2))
    assert choose_canonical([copy, original]) == 'original'
    assert choose_canonical([candidate('copy', created_at=datetime(2026, 1, 2)), candidate('original')]) == 'original'


@pytest.mark.parametrize('changes', [
    {'review_status': 'UPDATE_UNKNOWN'},
    {'active_work': True},
    {'target': ('different-customer', 'plan', '2025', '2')},
])
def test_pending_or_different_destinations_require_reconciliation_before_consolidation(changes):
    with pytest.raises(ValueError):
        choose_canonical([candidate('original', receipt=True), candidate('copy', **changes)])


def test_a_choice_on_a_noncanonical_record_cannot_silently_disappear():
    with pytest.raises(ValueError, match='reviewer'):
        choose_canonical([candidate('original', receipt=True), candidate('copy', manual_choices=[
            {'key': ('SCHEDULE_A', 'carrier'), 'value': 'Chosen carrier'}])])
