"""One selected representation must work before matching and at serialization."""
import pytest
from app.models import DocumentType, ExtractedFieldStatus, FormType
from app.services.ftwilliams_contract import normalize_ftw_update_value, FTWPayloadValidationError
from app.services.ftwilliams_tags import values_meaningfully_different
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.source_contract_formatting import normalize_source_contract_fields
from test_schedule_description_identity import identity, record


@pytest.mark.parametrize('printed,expected',[('000-13573','13573'),('0 - 69019','69019'),('000-00000','00000')])
def test_printed_naic_prefix_has_one_identity_comparison_and_wire_value(printed,expected):
    assert normalize_ftw_update_value(FormType.SCHEDULE_A,'InsCarrierNAICCode',printed)==expected
    assert not values_meaningfully_different(expected,printed,tag='InsCarrierNAICCode')


@pytest.mark.parametrize('printed',['541612','933 0303','133-13573','1357','135730'])
def test_real_identifier_digits_are_never_trimmed_to_fit(printed):
    with pytest.raises(FTWPayloadValidationError):
        normalize_ftw_update_value(FormType.SCHEDULE_A,'InsCarrierNAICCode',printed)


@pytest.mark.parametrize('carrier,ein',[('Example Life','22-2222222'),('Another Insurer','11-1111111')])
def test_source_bound_zero_unit_is_carrier_independent(carrier,ein):
    ff=identity(contract='00001012345000000',ein=ein)
    ff[0].value=ff[0].proposed_value=carrier
    policy=ff[-1];policy.source_document_type=DocumentType.SCHEDULE_A
    policy.page=1;policy.source_text='Group Policy Number: 000010123450 00000'
    selected=normalize_source_contract_fields(ff)
    assert selected[-1].value=='00001012345000000'
    assert selected[-1].proposed_value=='000010123450'
    status=record(contract='000010123450',ein=ein)
    from app.models import FTWilliamsStatusItem
    matches=FTWilliamsReviewService()._top_schedule_a_matches(selected,[FTWilliamsStatusItem(ftw_seq_no='1',query_results=status['query_results'])])
    assert len(matches)==1


@pytest.mark.parametrize('value',['($-1,234.50)','($1,234.50)','-1,234.50'])
def test_accounting_signs_remain_negative_in_wire_and_comparison(value):
    assert normalize_ftw_update_value(FormType.SCHEDULE_A,'WlfrRetOthChrgsAmt',value)=='-1234.5'
    assert not values_meaningfully_different('-1234.50',value,tag='WlfrRetOthChrgsAmt')


def test_new_destination_uses_selected_identity_at_any_confidence():
    ff=identity(contract='GROUP-42',ein='11-1111111')
    for field in ff:field.confidence=.2;field.status=ExtractedFieldStatus.LOW_CONFIDENCE
    result=FTWilliamsReviewService()._automatic_new_schedule_a_match(ff,[],[])
    assert result and result['contract']=='GROUP-42' and result['carrier_ein']=='11-1111111'


@pytest.mark.parametrize('contract',['Policy','Contract number','N/A','', '2025/01/01'])
def test_new_destination_needs_a_usable_identifier_even_at_high_confidence(contract):
    ff=identity(contract=contract,ein='11-1111111')
    assert FTWilliamsReviewService()._automatic_new_schedule_a_match(ff,[],[]) is None
