from decimal import Decimal
from io import BytesIO
import pytest
from test_parallel_packet import Canvas,text
from app.models import (ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,FormType,DocumentType,
    NormalizedExtractionField,NormalizedExtractionResult,FTWilliamsStatusItem,FTWFieldDecision)
from app.services.extractor import extract_pdf_layout_text_pages
from app.services.schedule_a_policy_aliases import (RULE,LABEL,VALIDATOR,declared_policy_aliases,
    explicit_alias_updates,verified_contract_equivalence)
from app.services.schedule_a_benefit_identity import benefit_identity_updates,reconcile_benefit_identity


def source(fault=None):
    output=BytesIO();canvas=Canvas(output)
    text(canvas,'I certify that the attached information is correct. Group Number(s): OLD001')
    canvas.showPage();text(canvas,'This page intentionally left blank.');canvas.showPage()
    lines=['Name of Carrier: Example Life Insurance Company - NAIC Code 12345','EIN Number: 12-3456789',
        'Group Identification NEW001','Number:','Legacy Group ID: OLD001',
        'Data for Period: 01-01-2025 to 12-31-2025','Benefits Provided Persons Covered','Life & AD&D 15']
    if fault=='duplicate':lines.append('Legacy Group ID: OTHER001')
    if fault=='missing_primary':lines=[line for line in lines if not line.startswith('Group Identification')]
    if fault=='invalid_period':lines[5]='Data for Period: 01-01-2025 to 09-31-2025'
    for n,line in enumerate(lines):canvas.drawString(50,740-n*15,line)
    canvas.showPage();canvas.showPage();canvas.save()
    content=output.getvalue();return content,extract_pdf_layout_text_pages(content)


def field(value='OLD001'):
    return ExtractedField(filing_id='test',source_field_name=LABEL,normalized_field_name='contract_policy_number',mapped_rule_key=RULE,
        mapped_label=LABEL,form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,
        value=value,proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.')


def verified(value='OLD001'):
    content,pages=source();return benefit_identity_updates(content,pages,[field(value)])[0][1]


def test_both_explicit_identifiers_are_source_supported_without_using_ftw():
    content,pages=source();original=field();before=original.model_dump(mode='json')
    metadata=declared_policy_aliases(content,pages)
    assert metadata['primary']=='NEW001' and metadata['legacy']=='OLD001'
    updated=benefit_identity_updates(content,pages,[original])[0][1]
    assert updated.status==ExtractedFieldStatus.MATCHED and updated.proposed_value=='OLD001'
    assert verified_contract_equivalence(updated,'NEW001',current_values={'InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345','LifeInsurInd':'1'})
    assert explicit_alias_updates(content,pages,[updated])==[]
    assert original.model_dump(mode='json')==before


@pytest.mark.parametrize('fault',['duplicate','missing_primary','invalid_period'])
def test_unproved_alias_relationship_stays_in_review(fault):
    content,pages=source(fault)
    assert declared_policy_aliases(content,pages) is None
    assert explicit_alias_updates(content,pages,[field()])==[]


def test_unknown_extracted_identifier_is_not_an_alias():
    content,pages=source()
    assert explicit_alias_updates(content,pages,[field('UNRELATED001')])==[]


def test_reviewed_values_and_unrelated_business_hold_are_preserved():
    content,pages=source();reviewed=field();reviewed.status=ExtractedFieldStatus.EDITED
    assert explicit_alias_updates(content,pages,[reviewed])==[]
    held=field();held.validation_results=[ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason='A separate policy allocation needs confirmation.')]
    after=explicit_alias_updates(content,pages,[held])[0][1]
    assert after.status==ExtractedFieldStatus.LOW_CONFIDENCE and not after.proposed_value
    assert not verified_contract_equivalence(after,'NEW001')


@pytest.mark.parametrize('fault',['foreign_current','modified_quote','missing_proof','reviewed'])
def test_alias_equivalence_requires_unchanged_typed_source_proof(fault):
    value=verified();current='NEW001'
    context={'InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345','LifeInsurInd':'1'}
    assert verified_contract_equivalence(value,current,current_values=context)
    if fault=='foreign_current':current='OTHER001'
    if fault=='modified_quote':value.source_text+='changed'
    if fault=='missing_proof':value.validation_results=[]
    if fault=='reviewed':value.status=ExtractedFieldStatus.EDITED
    assert not verified_contract_equivalence(value,current,current_values=context)


def test_comparison_and_full_replace_preserve_the_current_valid_identifier():
    from app.services.ftwilliams_review import FTWilliamsReviewService
    from app.services.ftwilliams_tags import resolve_ftw_update_tag
    from app.services.xml_builder import update_values_for_form,full_replace_values_for_schedule_a
    contract=verified('NEW001');original=contract.model_dump(mode='json')
    current={'InsContractNum':'OLD001','InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345','LifeInsurInd':'1'}
    compared=FTWilliamsReviewService()._comparison_fields([contract],{},current,update_fields=[contract])[0]
    assert compared.decision==FTWFieldDecision.NO_CHANGE and not compared.changed and not compared.update_included
    assert compared.proposed_value=='OLD001'
    assert update_values_for_form([contract],FormType.SCHEDULE_A,current_values=current)=={}
    premium=ExtractedField(filing_id='test',source_field_name='10a. Total premiums',normalized_field_name='premium',mapped_rule_key='schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value='100.00',proposed_value='100.00')
    tag=resolve_ftw_update_tag(premium);current[tag]='90.00'
    outgoing=full_replace_values_for_schedule_a([contract,premium],current)
    assert outgoing['InsContractNum']=='OLD001' and Decimal(outgoing[tag])==100
    import xml.etree.ElementTree as ET
    xml=FTWilliamsReviewService()._build_schedule_a_update_xml([contract,premium],
        [{'ftw_seq_no':'1','query_results':current}],'1',{'customer_id':'test','plan_id':'plan','year':'2025'})
    document=ET.fromstring(xml)
    assert document.findtext('.//InsContractNum')=='OLD001' and Decimal(document.findtext('.//'+tag))==100
    assert contract.model_dump(mode='json')==original


def test_alias_destination_matching_requires_both_source_insurer_identifiers():
    from app.services.ftwilliams_review import FTWilliamsReviewService
    service=FTWilliamsReviewService();contract=verified()
    current={'InsContractNum':'NEW001','InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345','LifeInsurInd':'1'}
    assert not service._schedule_identity_conflicts([contract],FTWilliamsStatusItem(query_results=current))
    for wrong in [{'InsCarrierEIN':'98-7654321'},{'InsCarrierNAICCode':'54321'},{'LifeInsurInd':'0','DentalInd':'1'}]:
        assert service._schedule_identity_conflicts([contract],FTWilliamsStatusItem(query_results={**current,**wrong}))


@pytest.mark.parametrize('decision',['','KEEP_CURRENT'])
def test_provider_cannot_supply_its_own_alias_attestation(decision):
    normalized=NormalizedExtractionField(field_name=LABEL,value='OLD001',decision=decision,validation_results=[ExtractionValidationResult(
        validator=VALIDATOR,status='PASS',normalized_value='provider-claimed-proof',reason='Claimed alias')])
    result=NormalizedExtractionResult(provider='test',fields=[normalized])
    reconcile_benefit_identity(result,b'unrecognized',[(1,'Unrecognized source')])
    assert not any(v.validator==VALIDATOR for v in result.fields[0].validation_results)
    assert result.fields[0].value=='OLD001' and result.fields[0].decision==decision


def test_new_extractions_use_the_same_source_alias_proof():
    content,pages=source()
    normalized=NormalizedExtractionField(field_name=LABEL,value='OLD001',candidate_values=['OLD001','NEW001'])
    result=NormalizedExtractionResult(provider='test',fields=[normalized])
    reconcile_benefit_identity(result,content,pages)
    output=result.fields[0]
    assert output.value=='OLD001' and output.candidate_values==['OLD001']
    assert any(v.validator==VALIDATOR and v.status=='PASS' for v in output.validation_results)
    assert not any(v.status=='ERROR' for v in output.validation_results)
    from app.services.schedule_a_extraction_pipeline import apply_schedule_a_pipeline
    final=apply_schedule_a_pipeline(result,authoritative=True)
    contract=next(f for f in final.fields if f.field_name==LABEL)
    assert contract.value=='OLD001' and not any(v.status=='ERROR' for v in contract.validation_results)


def test_two_eligible_alias_destinations_still_require_a_unique_match():
    from app.services.ftwilliams_review import FTWilliamsReviewService
    service=FTWilliamsReviewService();contract=verified()
    current={'InsContractNum':'NEW001','InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345','LifeInsurInd':'1'}
    one=FTWilliamsStatusItem(ftw_seq_no='1',query_results=current)
    two=FTWilliamsStatusItem(ftw_seq_no='2',query_results=current)
    assert service._match_schedule_a_status([contract],[one])==one
    assert service._match_schedule_a_status([contract],[one,two]) is None


@pytest.mark.parametrize('wrong',[{}, {'DentalInd':'1'}, {'LifeInsurInd':'1','DentalInd':'1'}, {'LifeInsurInd':'1','InsPolicyToDate':'12/31/2024'}])
def test_cross_alias_cannot_hide_an_unknown_or_different_coverage_or_period(wrong):
    value=verified('NEW001')
    current={'InsContractNum':'OLD001','InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345',**wrong}
    assert not verified_contract_equivalence(value,'OLD001',current_values=current)


def test_unknown_existing_alias_coverage_does_not_prepare_a_duplicate_record():
    from app.services.ftwilliams_review import FTWilliamsReviewService
    contract=verified('NEW001')
    ein=ExtractedField(filing_id='test',source_field_name='1b. Insurance Carrier EIN',normalized_field_name='carrier_ein',mapped_rule_key='schedule_a_part_i_1b_insurance_carrier_ein',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value='12-3456789',proposed_value='12-3456789',status=ExtractedFieldStatus.MATCHED,confidence=.99)
    current={'InsContractNum':'OLD001','InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345'}
    assert FTWilliamsReviewService()._automatic_new_schedule_a_match([contract,ein],[FTWilliamsStatusItem(query_results=current)],[{'query_results':current}]) is None


@pytest.mark.parametrize('fault',['json_shape','missing_period','bad_period','bad_benefit_shape'])
def test_malformed_alias_proof_fails_closed(fault):
    import json
    value=verified();proof=next(v for v in value.validation_results if v.validator==VALIDATOR)
    metadata=json.loads(proof.normalized_value)
    if fault=='json_shape':metadata=[]
    if fault=='missing_period':del metadata['period']
    if fault=='bad_period':metadata['period'][0]='09/31/2025'
    if fault=='bad_benefit_shape':metadata['benefit_tags']='LifeInsurInd'
    proof.normalized_value=json.dumps(metadata)
    assert not verified_contract_equivalence(value,value.value)
