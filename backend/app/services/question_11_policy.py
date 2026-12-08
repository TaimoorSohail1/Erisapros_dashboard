"""Explicit customer policy; original extraction and evidence remain unchanged."""
from app.models import ExtractedFieldStatus, FormType, FTWFieldDecision
from app.services.ftwilliams_tags import resolve_ftw_update_tag

POLICY_REASON = 'Customer policy: Schedule A Question 11 always sends No; original extraction retained in the audit.'


def has_pending_question_11_update(review) -> bool:
    """A prior completion cannot waive a newly applicable customer policy."""
    return bool(review and any(field.ftw_tag == 'InsFailProvideInfoInd'
        and field.decision == FTWFieldDecision.WILL_UPDATE for field in review.fields))

def is_question_11(field) -> bool:
    return field.form_type == FormType.SCHEDULE_A and resolve_ftw_update_tag(field) == 'InsFailProvideInfoInd'

def apply_question_11_policy(field) -> bool:
    if not is_question_11(field):
        return False
    field.proposed_value = 'No'
    field.status = ExtractedFieldStatus.MATCHED
    field.status_reason = POLICY_REASON
    return True
