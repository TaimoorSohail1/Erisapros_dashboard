from app.models import ExtractedField, ExtractedFieldStatus, FormType, FTWFieldDecision
from app.services.ftwilliams_review import FTWilliamsReviewService


def fields():
    result=[]
    for key,value,label in [('1a_name_of_insurance_company','Metropolitan Life Insurance Company','1a. Name of Insurance Company'),
        ('1b_insurance_carrier_ein','13-5581829','1b. Insurance Carrier EIN'),
        ('1d_contract_policy_number','VSTD123','1d. Contract/Policy Number')]:
        result.append(ExtractedField(id=key,filing_id='f',source_field_name=label,normalized_field_name=key,
            mapped_rule_key='schedule_a_part_i_'+key,mapped_label=label,form_type=FormType.SCHEDULE_A,
            value=value,proposed_value=value,page=1,source_text=f'{label}: {value}',status=ExtractedFieldStatus.MATCHED))
    return result


def compare(current, source=None):
    return FTWilliamsReviewService()._comparison_fields(source or fields(),{},
        {'InsCarrierName':'METROPOLITAN LIFE INSUREANCE COMPANY','InsCarrierEIN':'13-5581829','InsContractNum':'VSTD123',**current})[0]


def test_verified_source_can_correct_one_spelling_error_in_the_same_identified_carrier():
    row=compare({})
    assert row.decision==FTWFieldDecision.WILL_UPDATE
    assert row.update_included
    assert 'spelling' in row.decision_reason.lower()


def test_name_changes_and_unsupported_identity_still_need_review():
    for current in [{'InsCarrierEIN':'13-5581828'}, {'InsContractNum':'DIFFERENT'},
                    {'InsCarrierName':'Fidelity Security Life Insurance Company'}]:
        assert compare(current).decision==FTWFieldDecision.CONFLICT
    source=fields();source[0].source_text=None
    assert compare({},source).decision==FTWFieldDecision.CONFLICT


def test_source_verified_legal_qualifiers_do_not_require_overwriting_a_carrier_shorthand():
    source=fields()
    source[0].value=source[0].proposed_value='The Example Life Insurance Company of America'
    source[0].source_text='Name of Insurance Company: '+source[0].value
    row=compare({'InsCarrierName':'EXAMPLE'},source)
    assert row.decision==FTWFieldDecision.NO_CHANGE
    assert row.proposed_value=='EXAMPLE' and not row.update_included
    assert compare({'InsCarrierName':'EXAMPLE OF NEW YORK'},source).decision==FTWFieldDecision.CONFLICT
    source[0].status=ExtractedFieldStatus.EDITED
    assert compare({'InsCarrierName':'EXAMPLE'},source).decision==FTWFieldDecision.WILL_UPDATE
    source=fields();source[1].status=ExtractedFieldStatus.LOW_CONFIDENCE;source[1].proposed_value=''
    assert compare({},source).decision==FTWFieldDecision.CONFLICT


def test_exact_legal_carrier_with_membership_tagline_is_retained_without_a_write():
    source=fields()
    source[0].value=source[0].proposed_value='reliancestandard LIFE INSURANCE COMPANY A MEMBER OF THE TOKIO MARINE GROUP'
    source[0].source_text=None
    source[0].page=None
    original=source[0].model_dump(mode='json')
    current='RELIANCE STANDARD LIFE INSURANCE COMPANY'
    row=compare({'InsCarrierName':current},source)
    assert row.decision==FTWFieldDecision.NO_CHANGE
    assert not row.update_included
    assert row.current_value==current
    assert source[0].model_dump(mode='json')==original
    from app.services.ftwilliams_tags import canonical_carrier_legal_name
    assert canonical_carrier_legal_name(source[0].value)==source[0].value
    for different in ['FIRST RELIANCE STANDARD LIFE INSURANCE COMPANY',
                      'RELIANCE STANDARD LIFE INSURANCE COMPANY OF NEW YORK',
                      'Fidelity Security Life Insurance Company']:
        assert compare({'InsCarrierName':different},source).decision==FTWFieldDecision.CONFLICT


def test_membership_words_do_not_hide_unlabelled_or_incomplete_name_changes():
    from app.services.ftwilliams_tags import values_meaningfully_different
    current='Example Life Insurance Company'
    for value in ['Example Life Insurance Company Member Group',
                  'Example Life Insurance Company A MEMBER OF THE OTHER INSURANCE COMPANY',
                  'Example Life Insurance Company A MEMBER OF THE TOKIO MARINE G',
                  'Example Life Insurance Company A MEMBER OF THE TOKIO MARINE GROUP (New York)']:
        assert values_meaningfully_different(current,value,tag='InsCarrierName')
    tagline=current+' A MEMBER OF THE TOKIO MARINE GROUP'
    assert values_meaningfully_different(current,tagline,tag='PlanSponsorName')


def test_report_compiler_name_is_retained_only_with_explicit_source_relationship_and_policy_identity():
    source=fields()
    legal='Fidelity Security Life Insurance Company of New York'
    source[0].value=source[0].proposed_value=legal
    source[0].source_text='Information Compiled By: EyeMed Vision Care on behalf of the '+legal
    current={'InsCarrierName':'EYEMED VISION CARE'}
    row=compare(current,source)
    assert row.decision==FTWFieldDecision.NO_CHANGE and not row.update_included
    assert row.proposed_value=='EYEMED VISION CARE'
    assert source[0].value==legal and 'behalf' in row.decision_reason
    for change in [{'InsCarrierEIN':'99-9999999'}, {'InsContractNum':'OTHER'},
                   {'InsCarrierName':'OTHER VISION CARE'}]:
        assert compare({**current,**change},source).decision==FTWFieldDecision.CONFLICT
    for quote in ['Information Compiled By: EyeMed Vision Care',
                  'EyeMed Vision Care on behalf of the '+legal,
                  'Information Compiled By: EyeMed Vision Care on behalf of the Other Life Insurance Company',
                  'Information Compiled By: EyeMed Vision Care on behalf of the '+legal+'; payments administered elsewhere']:
        changed=[f.model_copy(deep=True) for f in source];changed[0].source_text=quote
        assert compare(current,changed).decision==FTWFieldDecision.CONFLICT
    source[0].status=ExtractedFieldStatus.EDITED
    assert compare(current,source).decision==FTWFieldDecision.WILL_UPDATE


def test_combined_reporting_name_keeps_the_same_legal_insurer_without_a_name_write():
    from app.services.ftwilliams_tags import values_meaningfully_different
    stored='EYEMED VISION CARE ON BEHALF OF FIDELITY SECURITY LIFE INSURANCE CO.'
    legal='Fidelity Security Life Insurance Company'
    assert not values_meaningfully_different(stored,legal,tag='InsCarrierName')
    assert values_meaningfully_different(stored,legal+' of New York',tag='InsCarrierName')
    assert values_meaningfully_different(stored,'Other Life Insurance Company',tag='InsCarrierName')
    assert values_meaningfully_different(stored,legal,tag='PlanSponsorName')
    assert values_meaningfully_different(stored,'EyeMed Vision Care',tag='InsCarrierName')
