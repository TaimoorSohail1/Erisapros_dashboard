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
