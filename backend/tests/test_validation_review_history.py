import asyncio
from datetime import datetime

import pytest

import app.repositories as repositories
from app.models import DocumentType, ExtractedField, Filing, FormType, FTWilliamsReview, FTWilliamsUpdateReceipt
from app.services.ftwilliams_review import FTWilliamsReviewService


@pytest.mark.parametrize('changed', [False, True])
@pytest.mark.parametrize('with_receipt', [False, True])
def test_validation_comparison_preserves_completed_history(changed, with_receipt):
    asyncio.run(_validation_comparison(changed, with_receipt))


async def _validation_comparison(changed, with_receipt):
    repo = repositories.MemoryRepository()
    previous = repositories._repository
    repositories._repository = repo
    try:
        verified_at = datetime(2026, 11, 25, 17, 0, 0, 123000)
        receipt = FTWilliamsUpdateReceipt(receipt_id='historical-receipt',
            action='SCHEDULE_A_UPDATED', verified_at=verified_at.replace(microsecond=123456),
            year='2025', ftw_seq_no='1') if with_receipt else None
        action = 'SCHEDULE_A_UPDATED' if with_receipt else 'NO_CHANGE'
        filing = await repo.create_filing(Filing(file_name='worksheet', content_type='text/plain',
            file_size=0, s3_key='none', document_type=DocumentType.PLAN_WORKSHEET,
            automation_validation_run_id='validation',
            verified_update_count=int(with_receipt), verified_update_at=verified_at,
            verified_update_action=action, verified_receipt_id=receipt.receipt_id if receipt else None))
        await repo.add_fields([ExtractedField(filing_id=filing.id,
            source_field_name='1a. Plan Name', normalized_field_name='plan_name',
            mapped_rule_key='form_5500_part_i_1a_plan_name', mapped_label='1a. Plan Name',
            form_type=FormType.FORM_5500, source_document_type=DocumentType.PLAN_WORKSHEET,
            value='Changed Plan' if changed else 'Original Plan',
            proposed_value='Changed Plan' if changed else 'Original Plan', status='MATCHED')])
        existing = FTWilliamsReview(filing_id=filing.id, status='UPDATE_SENT',
            current_query_sent=True, current_query_success=True, current_query_complete=True,
            current_year_exists=True, form_5500_current_values={'PlanName':'Original Plan'},
            update_verification_attempted=True, update_verification_success=True,
            update_attempted_count=int(with_receipt), update_confirmed_count=int(with_receipt),
            update_receipt=receipt,
            update_results=[{'field_id':'historical-field', 'tag':'PlanName', 'label':'Plan Name',
                'sent_value':'Original Plan', 'status':'VERIFIED'}] if with_receipt else [])
        await repo.upsert_ftwilliams_review(existing)
        service = FTWilliamsReviewService()
        service.ftwilliams.status = lambda: {'configured':False}
        prepared = await service.prepare_review(filing.id, send_queries=False)
        saved = await repo.get_filing(filing.id)
        assert saved.verified_update_count == int(with_receipt)
        assert saved.verified_update_at == verified_at
        assert saved.verified_update_action == action
        assert prepared.update_receipt == receipt  # No historical receipt is invented or replaced.
        assert prepared.update_verification_attempted is True
        assert prepared.update_verification_success is True
        assert prepared.update_attempted_count == prepared.update_confirmed_count == int(with_receipt)
        assert prepared.update_remaining_count == 0
        assert prepared.update_results == existing.update_results
        assert len(prepared.fields) == 1
        assert prepared.fields[0].changed is changed
        if changed:
            assert prepared.fields[0].decision.value == 'CONFLICT'
    finally:
        repositories._repository = previous
