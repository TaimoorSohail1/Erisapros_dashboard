"""A placeholder cannot become a real recipient merely because totals balance."""
import pytest
from app.models import NormalizedExtractionResult,ScheduleABrokerRow
from app.services.broker_recipient_names import is_missing_recipient_name
from app.services.extractor import is_probable_person_or_entity_name
from app.services.schedule_a_extraction_pipeline import apply_schedule_a_pipeline


@pytest.mark.parametrize('name',['N/A','n / a','(N/A)','Not Applicable','None','Unknown','Not Provided','No broker','No agents','TBD'])
def test_missing_recipient_markers_remain_held_and_literal(name):
    assert is_missing_recipient_name(name)
    assert not is_probable_person_or_entity_name(name)
    row=ScheduleABrokerRow(name=name,commission_total='10.00',fee_total='0.00',source_page=1,
        commission_source_text='Name and Address of Recipient: '+name+'; Commissions Paid: 10.00; Fees Paid: 0.00',
        organization_code='3')
    result=apply_schedule_a_pipeline(NormalizedExtractionResult(provider='source',fields=[],schedule_a_broker_rows=[row]),authoritative=True)
    after,=result.schedule_a_broker_rows
    assert after.name==name and after.decision=='REVIEW_REQUIRED'
    assert any(v.validator=='broker_name_semantics' and v.status=='ERROR' and 'placeholder' in v.reason for v in after.validation_results)


@pytest.mark.parametrize('name',['NA Insurance LLC','Unknown Insurance Services LLC','None Such Agency Inc','Not Applicable Insurance Company'])
def test_placeholder_words_inside_actual_entity_names_are_not_rejected(name):
    assert not is_missing_recipient_name(name)
    assert is_probable_person_or_entity_name(name)


@pytest.mark.parametrize('name,expected',[('N/A',False),('None',False),('NA Insurance LLC',True)])
def test_old_automatic_roster_proofs_cannot_turn_a_placeholder_into_a_recipient(name,expected):
    from app.models import ExtractionValidationResult
    from app.services.schedule_a_broker_roster import broker_roster_is_complete,_fingerprint,VALIDATOR
    row=ScheduleABrokerRow(name=name,commission_total='10.00',fee_total='0.00',organization_code='3',decision='AUTOMATIC')
    proof='a'*64+':'+_fingerprint([row])+':'+'b'*64+':v2'
    row.validation_results=[ExtractionValidationResult(validator=VALIDATOR,status='PASS',normalized_value=proof,reason='Historical automatic proof')]
    before=row.model_dump(mode='json')
    assert broker_roster_is_complete([row]) is expected
    assert row.model_dump(mode='json')==before


def test_attestation_preserves_the_literal_placeholder_and_explains_the_hold():
    from app.services.schedule_a_broker_roster import attest_source_broker_roster,VALIDATOR
    row=ScheduleABrokerRow(name='N/A',commission_total='55209.00',fee_total='0.00',organization_code='3')
    result=NormalizedExtractionResult(provider='stored source',fields=[],schedule_a_broker_rows=[row])
    attest_source_broker_roster(result,[row.model_copy(deep=True)],'a'*64)
    assert result.schedule_a_broker_rows[0].name=='N/A'
    assert result.schedule_a_broker_roster.mode=='PRESERVE'
    assert 'missing-name placeholder' in result.schedule_a_broker_roster.reasons[0]
    assert not any(v.validator==VALIDATOR and v.status=='PASS' for v in row.validation_results)
