import asyncio
from unittest.mock import AsyncMock, patch
import pytest

from app.models import FTWAutomationStatus, FTWFieldDecision
from app.repositories import MemoryRepository
from app.services.ftwilliams_automation import FTWAutomationPolicy, FTWAutomationService
import test_ftwilliams_automation as fixtures


@pytest.mark.parametrize('fault',[None,'no_supplied_review','fresh_conflict','changed_plan','query_failure'])
def test_group_refresh_happens_under_both_leases_and_fresh_checks_control_sending(fault):
    async def run():
        filing,review,field,settings=fixtures.FTWAutomationPolicyTests.safe_case()
        filing.schedule_a_parent_filing_id='parent'
        repo=MemoryRepository();repo.filings[filing.id]=filing;repo.fields[field.id]=field
        await repo.upsert_ftwilliams_review(review)
        fresh=review.model_copy(deep=True)
        if fault=='fresh_conflict':
            fresh.fields[0].decision=FTWFieldDecision.CONFLICT;fresh.fields[0].validation_blocking=True
            fresh.decision_required_count=1
        if fault=='changed_plan':fresh.ftw_browser_plan_id='DIFFERENT'
        key=FTWAutomationService._plan_lease_key(review)
        class CheckedReviewService(fixtures.FakeAutomationReviewService):
            async def prepare_review(self,filing_id,**kwargs):
                assert key in repo.ftw_automation_plan_leases
                assert (await repo.get_filing(filing_id)).automation_lease_id
                assert kwargs=={'send_queries':True,'reuse_current_snapshot':False}
                if fault=='query_failure':raise ValueError('Read-only current query failed')
                self.review=fresh
                return await super().prepare_review(filing_id,**kwargs)
        fake=CheckedReviewService(review,refreshed_review=fresh)
        with patch('app.services.schedule_a_group_workflow.assert_group_current',new=AsyncMock()):
            decision=await FTWAutomationService(repo=repo,settings=settings,review_service=fake).run(
                filing.id,review=None if fault=='no_supplied_review' else review)
        if fault in {None,'no_supplied_review'}:
            assert decision.status==FTWAutomationStatus.COMPLETED and len(fake.send_calls)==1
        else:
            assert not decision.eligible and not fake.send_calls
            if fault=='fresh_conflict':assert decision.status==FTWAutomationStatus.ACTION_NEEDED
        assert not repo.ftw_automation_plan_leases
        assert not (await repo.get_filing(filing.id)).automation_lease_id
    asyncio.run(run())


@pytest.mark.parametrize('confirmed',[False,True])
def test_new_record_with_missing_policy_number_requires_an_explicit_destination_decision(confirmed):
    filing,review,field,settings=fixtures.FTWAutomationPolicyTests.safe_case()
    review.schedule_a_match={'create_new':True,'contract':None,'new_target_confirmed':confirmed}
    decision=FTWAutomationPolicy(settings).evaluate(filing,review,[field])
    assert decision.eligible is confirmed
    if not confirmed:assert any('contract/policy number is missing' in r for r in decision.reasons)
