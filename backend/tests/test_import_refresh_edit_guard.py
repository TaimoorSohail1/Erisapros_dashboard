"""A source refresh must not race a broker or destination reviewer choice."""
from unittest.mock import patch

import pytest

from app.models import (Filing, ScheduleASourceGroupContext, FTWilliamsManualMatchRequest, FTWilliamsScheduleAMatchRequest,
    FTWilliamsBrokerMatchesRequest, FTWilliamsScheduleABrokerRowsRequest, FTWilliamsScheduleAContractTypeRequest)
from app.repositories import MemoryRepository
from app.services.ftwilliams_review import FTWilliamsReviewService


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', ['root', 'source_view'])
@pytest.mark.parametrize('method', [
    'apply_manual_plan_match', 'resolve_plan_year_conflict', 'select_schedule_a_match',
    'set_schedule_a_broker_matches', 'update_schedule_a_broker_rows', 'set_schedule_a_contract_type',
])
async def test_reviewer_mutations_wait_for_source_refresh(method, scope):
    repo = MemoryRepository()
    filing = await repo.create_filing(Filing(file_name='source.pdf', content_type='application/pdf',
        file_size=1, s3_key='source', import_reprocessing_job_id='refresh-operation'))
    if scope == 'source_view':
        from app.services.automation_validation import source_binding
        from app.services.schedule_a_group_workflow import parent_field_binding
        parent = filing
        filing = await repo.create_filing(Filing(file_name='view.pdf', content_type='application/pdf',
            file_size=1, s3_key='source-view', schedule_a_parent_filing_id=parent.id,
            schedule_a_source_group=ScheduleASourceGroupContext(group_key='life', original_source_key='source',
                original_source_sha256='a'*64, original_file_name='source.pdf', pages=[1], view_sha256='b'*64,
                parent_source_binding=source_binding(parent), parent_field_binding=parent_field_binding([]), ready=True)))
        await repo.update_filing(parent.id, {'schedule_a_group_ids': [filing.id], 'schedule_a_grouping_state': 'READY'})
    before = filing.model_dump(mode='json')
    payload = {
        'apply_manual_plan_match': FTWilliamsManualMatchRequest(ftw_customer_id='customer', ftw_plan_id='plan', year='2025'),
        'resolve_plan_year_conflict': 'USE_WORKSHEET',
        'select_schedule_a_match': FTWilliamsScheduleAMatchRequest(ftw_seq_no='1'),
        'set_schedule_a_broker_matches': FTWilliamsBrokerMatchesRequest(),
        'update_schedule_a_broker_rows': FTWilliamsScheduleABrokerRowsRequest(),
        'set_schedule_a_contract_type': FTWilliamsScheduleAContractTypeRequest(contract_type='NONEXPERIENCE_RATED'),
    }[method]
    with patch('app.services.ftwilliams_review.get_repository', return_value=repo):
        with pytest.raises(ValueError, match='being refreshed'):
            await getattr(FTWilliamsReviewService(), method)(filing.id, payload)
    assert (await repo.get_filing(filing.id)).model_dump(mode='json') == before
