"""Shared automatic recipient updates, without carrier-specific matching rules."""
from copy import deepcopy

from app.models import ScheduleABrokerRow, ScheduleABrokerPaymentComponent
from app.services.automatic_broker_merge import merge_brokers


def source(address, zip_code, commission='100', fees='0', **changes):
    return ScheduleABrokerRow(name='EXAMPLE BROKER LLC', address_line_1=address,
        city='ATLANTA', state='GA', zip_code=zip_code,
        commission_total=commission, fee_total=fees, **changes)


def current(address, zip_code):
    return {'NameXX': 'EXAMPLE BROKER LLC', 'AddressLine1XX': address,
        'CityXX': 'ATLANTA', 'StateXX': 'GA', 'ZipCodeXX': zip_code,
        'CommPdAmtXX': '1', 'FeesPdAmtXX': '0'}


def test_equivalent_street_abbreviation_matches_each_office_without_name_only_fallback():
    rows = [source('200 GALLERIA PKWY STE 1950', '30339-5946'),
            source('500 RIVER DRIVE', '30340', commission='200')]
    before = deepcopy([r.model_dump() for r in rows])
    matches, merged, actions = merge_brokers(rows, [
        current('500 RIVER DR', '30340'), current('200 GALLERIA PARKWAY SUITE 1950', '30339')])
    assert [m.ftw_index for m in matches] == [1, 0]
    assert [r.commission_total for r in merged] == ['200.00', '100.00']
    assert all(a['action'] == 'UPDATE' for a in actions)
    assert [r.model_dump() for r in rows] == before


def component(cell, amount, page=1):
    return ScheduleABrokerPaymentComponent(component_id=cell, source_page=page,
        source_label='Commission', amount=amount, source_text='Printed commission')


def test_group_counts_physical_cells_once_and_equal_distinct_cells_separately():
    rows = [source('100 MAIN ST', '30339', payment_components=[component('a', '10'), component('b', '10')]),
            source('100 MAIN STREET', '30339', payment_components=[component('a', '10'), component('a', '10', page=2)])]
    before = deepcopy([r.model_dump() for r in rows])
    _, merged, actions = merge_brokers(rows, [])
    assert len(merged) == 1
    assert merged[0].commission_total == '30.00'
    assert len(merged[0].payment_components) == 3
    assert [a['action'] for a in actions] == ['ADD', 'ADD']
    assert [r.model_dump() for r in rows] == before


def test_new_recipient_combines_buckets_but_preserves_zero_and_negative_values():
    rows = [source('100 MAIN ST', '30339', commission='10.25', fees=None),
            source('100 MAIN ST', '30339', commission='-2.25', fees='0')]
    _, merged, _ = merge_brokers(rows, [])
    assert len(merged) == 1
    assert merged[0].commission_total == '8.00'
    assert merged[0].fee_total == '0.00'


def test_ambiguous_changed_address_skips_only_that_recipient():
    rows = [source('100 NEW ST', '30339'), source('900 OTHER ST', '30340')]
    rows[1].name = 'ANOTHER BROKER LLC'
    _, merged, actions = merge_brokers(rows, [current('100 OLD ST', '30339'), current('200 OLD ST', '30339')])
    assert [a['action'] for a in actions] == ['SKIPPED', 'ADD']
    assert merged[:2] == [None, None]
    assert merged[2].name == 'ANOTHER BROKER LLC'


def test_same_name_at_different_offices_is_not_combined():
    rows = [source('100 MAIN ST', '30339'), source('200 MAIN ST', '30340')]
    _, merged, _ = merge_brokers(rows, [])
    assert len(merged) == 2


def test_names_that_truncate_to_same_wire_name_are_not_combined():
    rows = [source('100 MAIN ST', '30339'), source('100 MAIN ST', '30339')]
    for row, suffix in zip(rows, ['FIRST', 'SECOND']):
        row.name = 'A' * 70 + suffix
    _, merged, _ = merge_brokers(rows, [])
    assert len(merged) == 2


def test_unusable_payment_does_not_suppress_another_recipient():
    rows = [source('100 MAIN ST', '30339', commission='unreadable'), source('200 MAIN ST', '30340')]
    rows[1].name = 'ANOTHER BROKER LLC'
    _, merged, actions = merge_brokers(rows, [])
    assert [a['action'] for a in actions] == ['SKIPPED', 'ADD']
    assert len(merged) == 1


def test_unusable_payment_does_not_suppress_usable_payment_for_same_recipient():
    rows = [source('100 MAIN ST', '30339', commission='unreadable'),
            source('100 MAIN ST', '30339', commission='100', fees='25')]
    matches, merged, actions = merge_brokers(rows, [])
    assert [a['action'] for a in actions] == ['SKIPPED', 'ADD']
    assert [m.extracted_index for m in matches] == [0, 1]
    assert len(merged) == 1
    assert merged[0].commission_total == '100.00'
    assert merged[0].fee_total == '25.00'
