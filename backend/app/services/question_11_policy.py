"""Explicit customer policy; original extraction and evidence remain unchanged."""
from app.models import ExtractedFieldStatus, FormType
from app.services.ftwilliams_tags import resolve_ftw_update_tag

POLICY_REASON = 'Customer policy: Schedule A Question 11 always sends No; original extraction retained in the audit.'

def is_question_11(field) -> bool:
    return field.form_type == FormType.SCHEDULE_A and resolve_ftw_update_tag(field) == 'InsFailProvideInfoInd'

def apply_question_11_policy(field) -> bool:
    if not is_question_11(field):
        return False
    field.proposed_value = 'No'
    field.status = ExtractedFieldStatus.MATCHED
    field.status_reason = POLICY_REASON
    return True
