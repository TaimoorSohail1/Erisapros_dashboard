import asyncio

import pytest

from app.models import FTWAutomationStatus, FTWFieldDecision, ScheduleABrokerRow, ScheduleABrokerMatch
from app.repositories import MemoryRepository
from app.services.ftwilliams_automation import FTWAutomationPolicy, FTWAutomationService
import test_ftwilliams_automation as fixtures


def unchanged_case(editable):
    filing, review, field, settings = fixtures.FTWAutomationPolicyTests.safe_case()
    review.ftw_editable = editable
    comparison = review.fields[0]
    comparison.current_value = comparison.extracted_value
    comparison.changed = comparison.update_included = False
    comparison.decision = FTWFieldDecision.NO_CHANGE
    review.update_xml_schedule_a = None
    return filing, review, field, settings


@pytest.mark.parametrize('editable', [None, False])
def test_verified_no_change_does_not_require_write_permission(editable):
    filing, review, field, settings = unchanged_case(editable)
    decision = FTWAutomationPolicy(settings).evaluate(filing, review, [field])
    assert decision.status == FTWAutomationStatus.COMPLETED
    assert decision.eligible and decision.next_action is None


@pytest.mark.parametrize('editable', [None, False])
def test_actual_scalar_update_still_requires_editability(editable):
    filing, review, field, settings = fixtures.FTWAutomationPolicyTests.safe_case()
    review.ftw_editable = editable
    decision = FTWAutomationPolicy(settings).evaluate(filing, review, [field])
    assert decision.status == FTWAutomationStatus.ACTION_NEEDED
    assert any('editable' in reason for reason in decision.reasons)


def test_actual_broker_update_still_requires_editability():
    filing, review, field, settings = unchanged_case(None)
    review.schedule_a_broker_rows = [ScheduleABrokerRow(name='New Broker',commission_total='100',fee_total='0')]
    review.schedule_a_broker_matches = [ScheduleABrokerMatch(extracted_index=0,status='AUTO_NEW',resolved=True)]
    decision = FTWAutomationPolicy(settings).evaluate(filing, review, [field])
    assert decision.status == FTWAutomationStatus.ACTION_NEEDED
    assert any('editable' in reason for reason in decision.reasons)


@pytest.mark.parametrize('editable', [True, None])
def test_source_empty_roster_preserves_current_brokers_without_a_write(editable):
    from app.models import ScheduleABrokerRosterReview
    filing,review,field,settings=unchanged_case(editable)
    review.schedule_a_broker_roster=ScheduleABrokerRosterReview(state='VERIFIED_EMPTY',mode='REPLACE',existing_count=1,replacement_count=0)
    review.update_xml_schedule_a='<DOLScheduleAData />'
    assert FTWAutomationPolicy(settings).evaluate(filing,review,[field]).status == FTWAutomationStatus.COMPLETED


@pytest.mark.parametrize('editable,expected', [(True,FTWAutomationStatus.SAFE_TO_SEND),(None,FTWAutomationStatus.ACTION_NEEDED)])
def test_reviewer_confirmed_empty_replacement_still_requires_write_permission(editable,expected):
    from app.models import ScheduleABrokerRosterReview
    filing,review,field,settings=unchanged_case(editable)
    review.schedule_a_broker_roster=ScheduleABrokerRosterReview(state='VERIFIED_EMPTY',mode='REPLACE',
        existing_count=1,replacement_count=0,reviewer_confirmation={'empty_list_confirmed':True})
    review.broker_updates_pending=True
    review.update_xml_schedule_a='<DOLScheduleAData />'
    assert FTWAutomationPolicy(settings).evaluate(filing,review,[field]).status==expected


@pytest.mark.parametrize('problem', ['source', 'query', 'destination', 'broker'])
def test_no_change_retains_other_evidence_and_destination_holds(problem):
    filing, review, field, settings = unchanged_case(None)
    if problem == 'source':
        review.fields[0].validation_blocking = True
        review.fields[0].decision = FTWFieldDecision.BLOCKED
    elif problem == 'query':review.current_query_complete = False
    elif problem == 'destination':review.schedule_a_match = None
    elif problem == 'broker':review.schedule_a_broker_match_complete = False
    assert FTWAutomationPolicy(settings).evaluate(filing,review,[field]).status == FTWAutomationStatus.ACTION_NEEDED


def test_normal_automation_records_no_change_without_send_or_fake_receipt():
    async def scenario():
        filing, review, field, settings = unchanged_case(None)
        repo = MemoryRepository()
        filing = await repo.create_filing(filing)
        field.filing_id = review.filing_id = filing.id
        await repo.add_fields([field]);review.fields[0].field_id = field.id
        await repo.upsert_ftwilliams_review(review)
        service = fixtures.FakeAutomationReviewService(review)
        automation = FTWAutomationService(repo=repo,review_service=service,settings=settings)
        for _ in range(2):
            assert (await automation.run(filing.id,review=review)).status == FTWAutomationStatus.COMPLETED
        saved = await repo.get_filing(filing.id)
        assert saved.verified_update_action == 'NO_CHANGE' and saved.verified_update_count == 0
        assert saved.verified_receipt_id is None
        assert service.send_calls == []
        assert (await repo.get_ftwilliams_review(filing.id)).update_receipt is None
    asyncio.run(scenario())
