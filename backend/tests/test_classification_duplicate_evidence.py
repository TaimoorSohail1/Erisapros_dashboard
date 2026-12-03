from app.models import ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,FormType,ScheduleAContractType
from app.services.schedule_a_classification import classify_schedule_a_fields,apply_schedule_a_classification


def fields():
    common={'filing_id':'f','form_type':FormType.SCHEDULE_A,'value':'100','page':1,'source_text':'Gross Premium Paid: $100'}
    return [ExtractedField(source_field_name='10a. Total premiums',normalized_field_name='premium',
        mapped_rule_key='schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier',
        proposed_value='100',status=ExtractedFieldStatus.MATCHED,**common),
        ExtractedField(source_field_name='9a. Premiums: (1) Amount Received',normalized_field_name='received',
        mapped_rule_key='schedule_a_part_iii_9a_premiums_1_amount_received',proposed_value='',
        status=ExtractedFieldStatus.LOW_CONFIDENCE,validation_results=[ExtractionValidationResult(
            validator='cross_section_duplicate',status='ERROR',reason='Copied from incompatible premium section')],**common)]


def test_unsupported_copy_cannot_select_experience_rating_or_create_a_review_for_itself():
    source=fields();before=source[1].value
    assert classify_schedule_a_fields(source).contract_type==ScheduleAContractType.NONEXPERIENCE_RATED
    assert apply_schedule_a_classification(source).contract_type==ScheduleAContractType.NONEXPERIENCE_RATED
    assert source[1].value==before
    assert any(v.validator=='cross_section_duplicate' and v.status=='ERROR' for v in source[1].validation_results)


def test_reviewer_confirmation_and_explicit_rating_evidence_still_control_classification():
    source=fields();source[1].status=ExtractedFieldStatus.EDITED;source[1].proposed_value='100'
    assert classify_schedule_a_fields(source).contract_type==ScheduleAContractType.EXPERIENCE_RATED
    source=fields()
    assert classify_schedule_a_fields(source,['EXPLICIT_EXPERIENCE_RATED']).contract_type==ScheduleAContractType.EXPERIENCE_RATED
