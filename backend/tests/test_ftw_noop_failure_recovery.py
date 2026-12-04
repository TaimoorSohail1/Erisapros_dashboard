import pytest
from app.models import FTWilliamsReview,FTWilliamsComparisonField,ScheduleABrokerRosterReview
from app.services.ftwilliams_review import FTWilliamsReviewService


def review(**changes):
    result=FTWilliamsReview(filing_id='test',current_query_sent=True,current_query_success=True,
        current_query_complete=True,current_year_exists=True,ftw_editable=True,active_failure=True,
        update_attempted_count=0,update_remaining_count=0,broker_updates_pending=False,
        fields=[FTWilliamsComparisonField(label='Already matches',decision='NO_CHANGE',changed=False,update_included=False)])
    return result.model_copy(update=changes,deep=True)


def test_preflight_failure_with_fresh_matching_values_can_complete_as_noop():
    assert FTWilliamsReviewService()._can_finalize_reconciled_noop(review(),had_active_failure=True)


@pytest.mark.parametrize('changes',[
    {'current_query_success':False},{'current_query_complete':False},{'current_query_complete':None},
    {'current_year_exists':False},{'ftw_editable':None},{'ftw_editable':False},{'bring_forward_required':True},
    {'update_remaining_count':1},{'update_verification_mismatches':[{'tag':'ChangedValue'}]},
    {'update_attempted_count':1,'update_verification_success':False},
    {'broker_updates_pending':True},{'schedule_a_broker_roster':ScheduleABrokerRosterReview(mode='PRESERVE')},
    {'update_xml_schedule_a':'<DOLScheduleAData />'},
    {'fields':[FTWilliamsComparisonField(label='Conflict',decision='CONFLICT')]},
    {'fields':[FTWilliamsComparisonField(label='Blocked',decision='BLOCKED',validation_blocking=True)]},
    {'fields':[FTWilliamsComparisonField(label='Pending',decision='WILL_UPDATE',changed=True,update_included=True)]},
])
def test_recovery_retains_real_changes_failures_and_prerequisites(changes):
    assert not FTWilliamsReviewService()._can_finalize_reconciled_noop(review(**changes),had_active_failure=True)
