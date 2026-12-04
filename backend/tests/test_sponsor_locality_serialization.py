"""Exercise the actual unchanged-address write and subsequent review boundary."""
from copy import deepcopy
import xml.etree.ElementTree as ET

import pytest

from app.models import ExtractedField, FormType, DocumentType, ExtractedFieldStatus
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.xml_builder import update_values_for_form, build_single_document_update_xml


SOURCE = '100 WOODLAND POND CIRCLE NEW PALTZ NY 12561'


def field(value=SOURCE, **changes):
    return ExtractedField(filing_id='filing', source_field_name='1f. Plan Sponsor Address',
        normalized_field_name='plan_sponsor_address', mapped_rule_key='form_5500_part_i_1f_plan_sponsor_address',
        form_type=FormType.FORM_5500, source_document_type=DocumentType.PLAN_WORKSHEET,
        value=value, proposed_value=value, status=ExtractedFieldStatus.MATCHED,
        source_text=value, confidence=1, **changes)


def current(**changes):
    return {'SDAddressLine1': '100 WOODLAND POND CIRCLE', 'SDAddressLine2': '',
        'SDCity': 'NEW PALTZ', 'SDState': 'NY', 'SDZipCode': '12561', **changes}


def test_unchanged_combined_address_is_never_repacked_when_another_field_changes():
    sponsor = field()
    other = ExtractedField(filing_id='filing', source_field_name='Plan name',
        normalized_field_name='plan_name',
        mapped_rule_key='form_5500_part_i_1a_plan_name', form_type=FormType.FORM_5500,
        value='NEW PLAN', proposed_value='NEW PLAN')
    values = update_values_for_form([sponsor, other], FormType.FORM_5500,
        current_values=current(PlanName='OLD PLAN'))
    assert values == {'PlanName': 'NEW PLAN'}


@pytest.mark.parametrize('bad', [
    current(SDAddressLine1='100 WOODLAND POND CIRCLE NEW PALTZ', SDAddressLine2='NY 12561'),
    current(SDAddressLine1='100 WOODLAND POND CIRCLE NEW PALTZ NY 12561'),
    current(SDAddressLine2='NEW PALTZ NY 12561'),
])
def test_exact_repeated_locality_is_an_actual_component_repair_not_display_suppression(bad):
    before = deepcopy(bad)
    sponsor = field()
    comparison = FTWilliamsReviewService()._comparison_fields([sponsor], bad, {}, update_fields=[sponsor])[0]
    assert comparison.decision.value == 'WILL_UPDATE'
    assert comparison.update_included
    assert 'locality' in comparison.decision_reason
    values = update_values_for_form([sponsor], FormType.FORM_5500, current_values=bad)
    repaired = {**bad, **values}
    assert repaired == current()
    assert bad == before
    after = FTWilliamsReviewService()._comparison_fields([sponsor], repaired, {}, update_fields=[sponsor])[0]
    assert after.decision.value == 'NO_CHANGE'
    assert update_values_for_form([sponsor], FormType.FORM_5500, current_values=repaired) == {}
    xml = build_single_document_update_xml('DOL5500Data', [sponsor], FormType.FORM_5500,
        transaction_type='1', customer_id='test', plan_id='plan', year='2025', current_values=bad)
    if bad['SDAddressLine2']:
        assert ET.fromstring(xml).find('.//SDAddressLine2') is not None


@pytest.mark.parametrize('changes', [
    {'SDCity': 'OLD PALTZ'}, {'SDState': 'NJ'}, {'SDZipCode': '12562'},
    {'SDAddressLine1': '101 WOODLAND POND CIRCLE NEW PALTZ'},
    {'SDAddressLine2': 'NY 12561 SUITE 200'},
    {'SDCity': ''}, {'SDState': ''}, {'SDZipCode': ''},
])
def test_different_or_incomplete_address_does_not_get_automatic_repair(changes):
    bad = current(SDAddressLine1='100 WOODLAND POND CIRCLE NEW PALTZ', SDAddressLine2='NY 12561')
    bad.update(changes)
    sponsor = field()
    result = FTWilliamsReviewService()._comparison_fields([sponsor], bad, {}, update_fields=[sponsor])[0]
    assert result.decision.value != 'WILL_UPDATE'


def test_known_city_split_uses_source_state_and_zip_without_borrowing_current_values():
    values = update_values_for_form([field('200 OAK CIRCLE NEW PALTZ NJ 12562')],
        FormType.FORM_5500, current_values=current())
    assert values == {'SDAddressLine1': '200 OAK CIRCLE', 'SDState': 'NJ', 'SDZipCode': '12562'}


def test_new_address_has_a_literal_circle_street_boundary_without_existing_locality():
    values = update_values_for_form([field()], FormType.FORM_5500)
    assert values == {'SDAddressLine1': '100 WOODLAND POND CIRCLE',
        'SDCity': 'NEW PALTZ', 'SDState': 'NY', 'SDZipCode': '12561'}


def test_an_ordinary_changed_address_does_not_clear_a_real_unit():
    values = update_values_for_form([field('200 OAK CIRCLE NEW PALTZ NY 12561')],
        FormType.FORM_5500, current_values=current(SDAddressLine2='SUITE 200'))
    assert values == {'SDAddressLine1': '200 OAK CIRCLE'}


def test_excluded_or_client_owned_field_is_not_automatically_approved_by_repair():
    bad = current(SDAddressLine2='NEW PALTZ NY 12561')
    sponsor = field()
    result = FTWilliamsReviewService()._comparison_fields([sponsor], bad, {}, update_fields=[])[0]
    assert not result.update_included
    sponsor.status_reason = 'The client approved keeping the existing address'
    result = FTWilliamsReviewService()._comparison_fields([sponsor], bad, {}, update_fields=[sponsor])[0]
    assert result.decision.value == 'CONFLICT'


def test_unit_survives_exact_component_repair():
    sponsor = field('100 WOODLAND POND CIRCLE SUITE 200 NEW PALTZ NY 12561')
    bad = current(SDAddressLine1='100 WOODLAND POND CIRCLE', SDAddressLine2='SUITE 200 NEW PALTZ NY 12561')
    values = update_values_for_form([sponsor], FormType.FORM_5500, current_values=bad)
    assert values == {'SDAddressLine2': 'SUITE 200'}
