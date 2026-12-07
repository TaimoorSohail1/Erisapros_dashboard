"""Separate source groups cannot silently reuse a sibling's untyped record."""
import asyncio
from datetime import datetime
from unittest.mock import AsyncMock,patch
import pytest
from app.models import FTWilliamsReview,FTWilliamsStatusItem,FTWilliamsUpdateReceipt
from app.services.ftwilliams_review import FTWilliamsReviewService
from test_schedule_description_identity import identity,record


@pytest.mark.parametrize('mode,expected',[
    ('unknown',False),('prior_auto_match',False),('pending_auto_create',False),
    ('own_verified_schedule_receipt',True),('form_only_receipt',False),
    ('explicit_benefit',True),('opposite_benefit',False),('manual',True),('ordinary',True),
])
def test_fresh_query_distinguishes_unknown_group_ownership_from_verified_or_manual_target(mode,expected):
    async def run():
        service=FTWilliamsReviewService();fields=identity()
        raw=record(seq='4',contract='POLICY200',description='STANDARD')
        if mode=='explicit_benefit':raw['query_results']['LifeInsurInd']='1'
        if mode=='opposite_benefit':raw['query_results']['TempDisabInd']='1'
        status=FTWilliamsStatusItem(type='ScheduleA',error_code='0',ftw_seq_no='4',query_results=raw['query_results'])
        snapshot={'query_request_xmls':[],'query_response_xmls':[],'form_5500_current':{'PlanName':'Current'},
            'form_5500_error':None,'form_5500_query_failed':False,'schedule_statuses':[status],
            'schedule_a_error':None,'schedule_a_query_failed':False}
        review=None
        if mode in {'prior_auto_match','manual','pending_auto_create','own_verified_schedule_receipt','form_only_receipt'}:
            match={'ftw_seq_no':'4'}
            if mode=='manual':match['source']='MANUAL'
            if mode=='pending_auto_create':match={'create_new':True,'source':'AUTO_NEW_SCHEDULE_A',
                'schedule_desc':'STANDARD','contract':'POLICY200','carrier_ein':'22-0832760'}
            review=FTWilliamsReview(filing_id='f',year='2025',schedule_a_match=match)
            if mode in {'own_verified_schedule_receipt','form_only_receipt'}:
                review.update_verification_attempted=True;review.update_verification_success=True
                review.update_receipt=FTWilliamsUpdateReceipt(receipt_id='verified-own-target',verified_at=datetime.utcnow(),
                    action='FORM_5500_UPDATED' if mode=='form_only_receipt' else 'SCHEDULE_A_CREATED',year='2025',ftw_seq_no='4')
        with patch.object(service,'_current_data_snapshot',AsyncMock(return_value=snapshot)):
            result=await service._run_current_queries_for_year(fields,{'year':'2025'},review,
                source_group_benefit=None if mode=='ordinary' else 'LIFE INSURANCE')
        assert bool(result['matched_schedule_a']) is expected,result
        assert len(result['schedule_a_records'])==1,'Rejected targets must still survive complete-set replacement.'
        assert result['current_query_complete'] is True
        if mode=='pending_auto_create':assert result.get('invalidate_automatic_create') is True
        assert status.query_results==raw['query_results'],'Matching must not fabricate vendor benefit flags.'
    asyncio.run(run())
