"""A roster-level source hold must not create duplicate scalar decisions."""
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.models import FTWilliamsReview, FTWilliamsComparisonField, ScheduleABrokerRosterReview
from app.services.ftwilliams_review import FTWilliamsReviewService


def comparison():
    return FTWilliamsComparisonField(field_id="commission", label="3b. Amount of Commissions",
        form_type="SCHEDULE_A", rule_key="schedule_a_part_i_3b_amount_of_commissions", extracted_value="3",
        decision="BLOCKED", validation_status="REVIEW_REQUIRED", validation_message="Unclear source amount",
        validation_blocking=True, update_included=False)


def test_empty_unverified_roster_owns_scalar_rows_but_retains_one_real_broker_hold():
    service = FTWilliamsReviewService(SimpleNamespace())
    field = comparison()
    other = FTWilliamsComparisonField(label="Policy date", rule_key="schedule_a_part_i_1f_policy_year_beginning_date",
        decision="CONFLICT", current_value="07/01/2024", extracted_value="07/01/2025")
    roster = ScheduleABrokerRosterReview(mode="PRESERVE", reasons=["The source list needs verification"])
    service._mark_structured_broker_comparisons([field, other], [], roster=roster)
    assert field.decision == "NO_CHANGE" and not field.validation_blocking and not field.update_included
    assert field.extracted_value == "3", "Original evidence must remain available for inspection"
    assert other.decision == "CONFLICT"
    review = FTWilliamsReview(filing_id="filing", fields=[field], schedule_a_broker_roster=roster)
    assert service._review_decision_count_updates(review)["decision_required_count"] == 0
    assert "broker roster needs completeness/payment review" in service._review_validation_blocking_error(review)


def test_absent_roster_still_has_structured_ownership_without_a_duplicate_scalar_hold():
    field = comparison()
    FTWilliamsReviewService(SimpleNamespace())._mark_structured_broker_comparisons([field], [], roster=None)
    assert field.decision == "NO_CHANGE" and not field.validation_blocking
    assert field.field_owner == 'BROKERS'


def test_verified_roster_with_uncertain_destination_still_counts_as_one_decision():
    roster = ScheduleABrokerRosterReview(mode="REPLACE", destination_ready=False)
    review = FTWilliamsReview(filing_id="filing", fields=[], schedule_a_broker_roster=roster)
    assert FTWilliamsReviewService(SimpleNamespace())._review_decision_count_updates(review)["decision_required_count"] == 0
    assert roster.destination_ready is False


@pytest.mark.parametrize("rule", ["3a_name_of_agent_broker_person", "3b_amount_of_commissions", "3c_amount_of_fees", "3d_purpose", "3e_organizational_code"])
def test_every_recipient_scalar_uses_the_same_roster_owner(rule):
    field = comparison().model_copy(update={"rule_key": "schedule_a_part_i_" + rule})
    roster = ScheduleABrokerRosterReview(mode="PRESERVE")
    FTWilliamsReviewService(SimpleNamespace())._mark_structured_broker_comparisons([field], [], roster=roster)
    assert field.decision == "NO_CHANGE" and not field.update_included
