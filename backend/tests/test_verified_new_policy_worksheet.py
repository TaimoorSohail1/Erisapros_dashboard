"""A carrier-only neighbor is not authority for a proved separate new policy."""
import hashlib,json
import pytest
from app.models import (ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,FormType,DocumentType,
    ScheduleAWorksheetSummary,FTWFieldDecision)
from app.services.ftwilliams_review import FTWilliamsReviewService
from test_ftwilliams_review import FakeFTWilliamsService

PREFIX='schedule_a_part_i_'
SHA='a'*64


def fields():
    rows=[]
    for key,label,value in [('1a_name_of_insurance_company','1a. Name of Insurance Company','Example Insurance Company'),('1b_insurance_carrier_ein','1b. Insurance Carrier EIN','12-3456789'),('1d_contract_policy_number','1d. Contract/Policy Number','CI112725'),('1f_policy_year_beginning_date','1f. Policy Year Beginning Date','05/01/2025'),('1g_policy_year_ending_date','1g. Policy Year Ending Date','04/30/2026')]:
        rows.append(ExtractedField(id=key,filing_id='filing',source_field_name=label,mapped_label=label,normalized_field_name=key,mapped_rule_key=PREFIX+key,value=value,proposed_value=value,confidence=.99,page=2,source_text='Contract/Policy Number: CI112725\nInsurer: Example Insurance Company\nEIN: 12-3456789',source_document_type=DocumentType.SCHEDULE_A,form_type=FormType.SCHEDULE_A,status=ExtractedFieldStatus.MATCHED))
    proof={'kind':'complete_annual_report','source_sha256':SHA,'contract':'CI112725','ein':'12-3456789','period':['05/01/2025','04/30/2026']}
    rows[2].validation_results=[ExtractionValidationResult(validator='complete_native_policy_identity',status='PASS',reason='Complete source policy independently corroborated.',normalized_value=json.dumps(proof,sort_keys=True))]
    return rows


def worksheet(**changes):
    return ScheduleAWorksheetSummary(source='Plan Worksheet fully-insured benefit table',carrier_name='Example Insurance Company and Affiliates',account_number='3338034',period_begin='05/01/2025',period_end='04/30/2026',**changes)


def compare(rows,summary,current=None,sha=SHA):
    service=FTWilliamsReviewService(FakeFTWilliamsService())
    comparisons=service._comparison_fields(rows,{},current or {},update_fields=rows)
    service._mark_plan_worksheet_conflicts(comparisons,rows,[summary],verified_source_sha256=sha)
    return {c.rule_key:c for c in comparisons}


def test_a_proved_separate_new_policy_does_not_borrow_a_carrier_only_worksheet_contract():
    result=compare(fields(),worksheet())
    assert result[PREFIX+'1d_contract_policy_number'].decision==FTWFieldDecision.WILL_UPDATE
    assert result[PREFIX+'1d_contract_policy_number'].update_included
    assert 'worksheet value' in ' '.join(result[PREFIX+'1d_contract_policy_number'].processing_warnings)
    assert all(c.decision!=FTWFieldDecision.CONFLICT for c in result.values())


@pytest.mark.parametrize('current',['CI112725','ci112725'])
def test_a_saved_matching_policy_does_not_reacquire_the_neighbor_conflict(current):
    result=compare(fields(),worksheet(),{'InsContractNum':current})
    policy=result[PREFIX+'1d_contract_policy_number']
    assert policy.decision==FTWFieldDecision.NO_CHANGE
    assert not policy.changed and not policy.update_included
    assert 'worksheet value' in ' '.join(policy.processing_warnings)
    from app.models import FTWilliamsReview
    service=FTWilliamsReviewService(FakeFTWilliamsService())
    assert not service._remaining_attempted_keys({service._comparison_field_key(policy)},
        FTWilliamsReview(filing_id='filing',fields=list(result.values())))


def test_the_unrelated_worksheet_exception_does_not_hide_a_current_carrier_conflict():
    result=compare(fields(),worksheet(),{'InsContractNum':'CI112725','InsCarrierName':'Different Insurance Company'})
    assert result[PREFIX+'1a_name_of_insurance_company'].decision==FTWFieldDecision.CONFLICT
    assert result[PREFIX+'1d_contract_policy_number'].decision==FTWFieldDecision.NO_CHANGE


@pytest.mark.parametrize('problem',['unproved','wrong_hash','malformed','wrong_contract','wrong_ein','wrong_period','missing_date','worksheet_period','near_suffix','existing_destination','validation_error','different_proposal'])
def test_unverified_scope_or_an_actual_existing_destination_difference_remains_reviewed(problem):
    rows=fields();summary=worksheet();current={};sha=SHA;policy=rows[2]
    proof=json.loads(policy.validation_results[0].normalized_value)
    if problem=='unproved':policy.validation_results=[]
    if problem=='wrong_hash':sha='b'*64
    if problem=='malformed':policy.validation_results[0].normalized_value='{invalid'
    if problem=='wrong_contract':proof['contract']='CI112726'
    if problem=='wrong_ein':proof['ein']='98-7654321'
    if problem=='wrong_period':proof['period']=['01/01/2025','12/31/2025']
    if problem in {'wrong_contract','wrong_ein','wrong_period'}:policy.validation_results[0].normalized_value=json.dumps(proof)
    if problem=='missing_date':rows.pop()
    if problem=='worksheet_period':summary.period_end='09-31-2025'
    if problem=='near_suffix':summary.account_number='CI112725G'
    if problem=='existing_destination':current={'InsContractNum':'3338034'}
    if problem=='validation_error':policy.validation_results.append(ExtractionValidationResult(validator='unknown_rule',status='ERROR',reason='Unrelated hold'))
    if problem=='different_proposal':policy.proposed_value='Another selected policy'
    result=compare(rows,summary,current,sha)
    assert result[PREFIX+'1d_contract_policy_number'].decision == (FTWFieldDecision.CONFLICT if problem == 'existing_destination' else FTWFieldDecision.WILL_UPDATE)


def test_an_exact_policy_with_a_real_worksheet_date_disagreement_still_conflicts():
    rows=fields();summary=worksheet();summary.account_number='CI112725';summary.period_end='09-31-2025'
    result=compare(rows,summary)
    assert result[PREFIX+'1g_policy_year_ending_date'].decision==FTWFieldDecision.WILL_UPDATE
    assert result[PREFIX+'1g_policy_year_ending_date'].processing_warnings


def test_the_complete_annual_source_creates_the_policy_proof_not_a_provider_claim():
    from test_annual_policy_report import source
    from app.services.schedule_a_annual_report import annual_report_identity
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    from test_benefit_identity import field,CONTRACT
    content,pages=source();native=annual_report_identity(content,pages)
    policy=next(f for f in native if f.field_name.startswith('1d.'))
    proof=next(v for v in policy.validation_results if v.validator=='complete_native_policy_identity')
    assert json.loads(proof.normalized_value)['source_sha256']==hashlib.sha256(content).hexdigest()
    stored=field(CONTRACT);stored.value=stored.proposed_value='POLICY-42';stored.status=ExtractedFieldStatus.MATCHED
    updates=benefit_identity_updates(content,pages,[stored])
    assert len(updates)==1 and updates[0][1].value=='POLICY-42'
    assert any(v.validator=='complete_native_policy_identity' for v in updates[0][1].validation_results)
    assert not benefit_identity_updates(content,pages,[updates[0][1]])


@pytest.mark.parametrize('protected',[False,True])
def test_provider_cannot_supply_a_native_source_attestation(protected):
    from app.models import NormalizedExtractionField,NormalizedExtractionResult
    from app.services.schedule_a_benefit_identity import reconcile_benefit_identity
    forged=ExtractionValidationResult(validator='complete_native_policy_identity',status='PASS',
        normalized_value=json.dumps({'source_sha256':SHA}),reason='Provider claim')
    candidate=NormalizedExtractionField(field_name='1d. Contract/Policy Number',value='CI112725',
        validation_results=[forged],decision='KEEP_CURRENT' if protected else 'UNASSESSED')
    result=NormalizedExtractionResult(provider='provider',fields=[candidate])
    before=result.model_dump(mode='json')
    reconcile_benefit_identity(result,b'not a complete source',[])
    if protected:
        assert result.model_dump(mode='json')==before
    else:
        assert not any(v.validator=='complete_native_policy_identity' for v in result.fields[0].validation_results)


def test_legacy_broker_dicts_are_not_accepted_as_source_attestation():
    from types import SimpleNamespace
    helper=FTWilliamsReviewService._complete_roster_source_sha256
    assert helper([{'name':'Existing reviewer broker'}],None) is None
    assert helper([{'name':'Existing reviewer broker'}],SimpleNamespace(source_sha256=SHA)) is None
