"""A generated zero without an extracted amount is not an outbound update."""
from copy import deepcopy
import pytest
from app.models import ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,FormType,ScheduleAContractType,FTWilliamsReview
from app.services.ftwilliams_review import FTWilliamsReviewService,_is_source_less_zero_default
from app.services.ftwilliams_tags import resolve_ftw_current_tag

REASON='Automatically derived as zero for a nonexperience-rated Schedule A, but needs Review because page-level classification evidence is missing or uncertain.'
KEYS=[('schedule_a_part_iii_9a_4_earned_1_2_3','9a(4). Earned'),
    ('schedule_a_part_iii_9b_3_incurred_claims_add_1_and_2','9b(3). Incurred claims'),
    ('schedule_a_part_iii_9c_1_h_total_retention','9c(1)(H). Total retention')]


def generated(key=KEYS[0][0],label=KEYS[0][1]):
    return ExtractedField(filing_id='f',source_field_name=label,normalized_field_name=key,mapped_rule_key=key,
        mapped_label=label,form_type=FormType.SCHEDULE_A,value='',proposed_value='0',
        status=ExtractedFieldStatus.LOW_CONFIDENCE,confidence=.5,status_reason=REASON)


@pytest.mark.parametrize('key,label',KEYS)
@pytest.mark.parametrize('current',['','0.00','84.11'])
def test_unsourced_classification_default_preserves_blank_or_current_without_a_write(key,label,current):
    field=generated(key,label);before=field.model_dump(mode='json');service=FTWilliamsReviewService()
    tag=resolve_ftw_current_tag(field);assert tag
    updates=service._safe_update_fields([field],FormType.SCHEDULE_A,{tag:current})
    assert updates==[]
    row=service._comparison_fields([field],{},{tag:current},update_fields=updates,
        schedule_a_contract_type=ScheduleAContractType.NONEXPERIENCE_RATED)[0]
    assert row.decision==('KEEP_CURRENT' if current else 'SKIP_EMPTY')
    assert row.proposed_value==current and row.extracted_value==''
    assert not row.changed and not row.update_included and not row.validation_blocking
    assert 'without a write' in row.decision_reason
    assert field.model_dump(mode='json')==before


@pytest.mark.parametrize('problem',['explicit_zero','explicit_nonzero','quote','page','unknown_error',
    'unrecognized_reason','accepted_classification','wrong_rule','edited','ignored','keep_current',
    'client_reason','client_validation'])
def test_default_omission_never_hides_source_values_errors_or_human_choices(problem):
    field=generated()
    if problem=='explicit_zero':field.value='0'
    elif problem=='explicit_nonzero':field.value='42.00'
    elif problem=='quote':field.source_text='Earned premium: 0.00'
    elif problem=='page':field.page=1
    elif problem=='unknown_error':field.validation_results=[ExtractionValidationResult(validator='candidate_conflict',status='ERROR',reason='Two actual source values disagree.')]
    elif problem=='unrecognized_reason':field.status_reason='Automatic zero is uncertain; confirm the actual source.'
    elif problem=='accepted_classification':field.status_reason='Automatically derived as zero for a nonexperience-rated Schedule A using accepted classification evidence.';field.status=ExtractedFieldStatus.MATCHED
    elif problem=='wrong_rule':field.mapped_rule_key='schedule_a_part_iv_11_did_the_insurance_company_fail_to_provide_any_information_necessary_to_complete_schedule_a'
    elif problem=='edited':field.status=ExtractedFieldStatus.EDITED
    elif problem=='ignored':field.status=ExtractedFieldStatus.IGNORED
    elif problem=='keep_current':field.keep_current_context='Reviewed current value'
    elif problem=='client_reason':field.status_reason='Client-approved default zero.'
    else:field.validation_results=[ExtractionValidationResult(validator='amount',status='PASS',reason='The client approved this value.')]
    assert not _is_source_less_zero_default(field)


@pytest.mark.parametrize('current',['','0','84.11'])
def test_real_update_xml_omits_an_unwritten_default_and_preserves_inventory(current):
    service=FTWilliamsReviewService();zero=generated();tag=resolve_ftw_current_tag(zero)
    policy=ExtractedField(filing_id='f',source_field_name='Persons covered',normalized_field_name='persons',
        mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',form_type=FormType.SCHEDULE_A,
        value='12',proposed_value='12',page=1,source_text='Persons covered: 12',status=ExtractedFieldStatus.MATCHED,confidence=.99)
    current_values={'ScheduleDesc':'EXAMPLE','InsContractNum':'EXAMPLE-1','InsPrsnCvdCnt':'10',tag:current}
    records=[{'ftw_seq_no':'1','query_results':current_values},{'ftw_seq_no':'2',
        'query_results':{'ScheduleDesc':'OTHER','InsContractNum':'OTHER-2',tag:'99.00'}}]
    before=deepcopy(records)
    safe=service._safe_update_fields([zero,policy],FormType.SCHEDULE_A,current_values)
    assert zero not in safe and policy in safe
    xml=service._build_schedule_a_update_xml(safe,records,'1',{'year':'2025'},all_record_fields=[])
    documents=service._update_documents(xml,'DOLScheduleAData')
    selected=next(d for d in documents if d.get('InsContractNum')=='EXAMPLE-1')
    sibling=next(d for d in documents if d.get('InsContractNum')=='OTHER-2')
    assert selected.get(tag,'')==current and sibling[tag]=='99.00'
    if current!='0':assert selected.get(tag)!='0'
    assert records==before


def test_generated_zero_omission_does_not_waive_an_actual_rating_mismatch():
    from app.services.ftwilliams_automation import FTWAutomationPolicy
    review=FTWilliamsReview(filing_id='f',schedule_a_contract_type=ScheduleAContractType.NONEXPERIENCE_RATED,
        schedule_a_contract_type_confirmed=True,schedule_a_contract_type_mismatch=True,
        schedule_a_contract_type_evidence=['PREMIUM_AMOUNT_PRESENT'],
        ftw_schedule_a_contract_type_reason='Experience-rated because line 9 values are present.')
    assert FTWAutomationPolicy._contract_type_mismatch_requires_decision(review)


def test_new_schedule_payload_does_not_manufacture_optional_zero_amounts():
    service=FTWilliamsReviewService();zeros=[generated(key,label) for key,label in KEYS]
    persons=ExtractedField(filing_id='f',source_field_name='Persons covered',normalized_field_name='persons',
        mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',form_type=FormType.SCHEDULE_A,
        value='12',proposed_value='12',page=1,source_text='Persons covered: 12',status=ExtractedFieldStatus.MATCHED,confidence=.99)
    safe=service._safe_update_fields([*zeros,persons],FormType.SCHEDULE_A,{})
    assert safe==[persons]
    xml=service._build_schedule_a_update_xml(safe,[],None,{'year':'2025'},add_new_schedule_a=True,new_schedule_desc='EXAMPLE')
    documents=service._update_documents(xml,'DOLScheduleAData')
    assert len(documents)==1
    assert all(resolve_ftw_current_tag(field) not in documents[0] for field in zeros)


def test_default_omission_does_not_hide_invalid_money_in_the_current_record():
    service=FTWilliamsReviewService();field=generated();tag=resolve_ftw_current_tag(field)
    current={'ScheduleDesc':'EXAMPLE','InsContractNum':'EXAMPLE-1',tag:'invalid amount'}
    safe=service._safe_update_fields([field],FormType.SCHEDULE_A,current)
    row=service._comparison_fields([field],{},current,update_fields=safe)[0]
    assert row.decision=='BLOCKED' and row.validation_blocking and not row.update_included
    assert row.proposed_value=='invalid amount' and 'current FT Williams' in row.decision_reason
