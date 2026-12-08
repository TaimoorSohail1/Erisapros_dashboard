import pytest

from app.services.ftwilliams_tags import values_meaningfully_different


@pytest.mark.parametrize('suffix,abbreviation', [
    ('STREET', 'ST'), ('AVENUE', 'AVE'), ('ROAD', 'RD'), ('PARKWAY', 'PKWY'),
    ('DRIVE', 'DR'), ('BOULEVARD', 'BLVD'), ('LANE', 'LN'), ('COURT', 'CT'),
    ('TRAIL', 'TRL'), ('PLACE', 'PL'),
])
def test_unique_street_suffix_formatting_is_not_a_sponsor_address_conflict(suffix, abbreviation):
    assert not values_meaningfully_different(
        f'566 S. SAN PEDRO {suffix}, LOS ANGELES CA 90013-2102',
        f'566 S SAN PEDRO {abbreviation} LOS ANGELES, CA 90013-2102', tag='PlanSponsorAddress')


@pytest.mark.parametrize('other', [
    '567 S SAN PEDRO ST LOS ANGELES CA 90013-2102',
    '566 S SAN PEDRO ST SUITE 2 LOS ANGELES CA 90013-2102',
    '566 S SAN PEDRO ST SAN DIEGO CA 90013-2102',
    '566 S SAN PEDRO ST LOS ANGELES CA 90014-2102',
])
def test_actual_address_components_are_never_discarded(other):
    assert values_meaningfully_different(
        '566 S. SAN PEDRO STREET, LOS ANGELES CA 90013-2102', other, tag='PlanSponsorAddress')


def test_saint_city_names_and_non_address_fields_do_not_use_street_suffix_aliases():
    assert values_meaningfully_different('10 ST CHARLES NY 10001', '10 STREET CHARLES NY 10001', tag='PlanSponsorAddress')
    assert values_meaningfully_different('10 Main St St Louis MO 63101', '10 Main Street Street Louis MO 63101', tag='PlanSponsorAddress')
    assert values_meaningfully_different('San Pedro Street', 'San Pedro St', tag='PlanSponsorName')


@pytest.mark.parametrize('suffix', ['COURT', 'CT'])
def test_zip_plus_four_without_hyphen_preserves_existing_and_suffix_equivalence(suffix):
    assert not values_meaningfully_different(
        '12764 EXAMPLE COURT, TEST TOWN VA 12345-6789',
        f'12764 EXAMPLE {suffix} TEST TOWN VA 123456789', tag='PlanSponsorAddress')
    assert values_meaningfully_different(
        '12764 EXAMPLE COURT, TEST TOWN VA 12345-6789',
        f'12764 EXAMPLE {suffix} TEST TOWN VA 123456788', tag='PlanSponsorAddress')


@pytest.mark.parametrize('current,source', [
    ('10631 VINEDALE STREET, SUN VALLEY CA 91352-2825', '10631 Vinedale Street, Sun Valley, CA 91352'),
    ('566 S. SAN PEDRO STREET, LOS ANGELES CA 90013-2102', '566 S SAN PEDRO ST LOS ANGELES CA 90013'),
    ('12764 EXAMPLE COURT, TEST TOWN VA 123456789', '12764 EXAMPLE CT TEST TOWN VA 12345'),
    ('10 Main St St Louis MO 63101-1234', '10 Main St St Louis MO 63101'),
])
def test_source_zip_five_retains_more_specific_current_address_without_a_write(current, source):
    assert not values_meaningfully_different(current, source, tag='PlanSponsorAddress')
    # Explicit new postal detail remains a proposed change in the other direction.
    assert values_meaningfully_different(source, current, tag='PlanSponsorAddress')


@pytest.mark.parametrize('source', [
    '567 S SAN PEDRO ST LOS ANGELES CA 90013',
    '566 S SAN PEDRO ST SUITE 2 LOS ANGELES CA 90013',
    '566 S SAN PEDRO ST SAN DIEGO CA 90013',
    '566 S SAN PEDRO ST LOS ANGELES NY 90013',
    '566 S SAN PEDRO ST LOS ANGELES CA 90014',
    '566 S SAN PEDRO ST LOS ANGELES CA 9001',
    '566 S SAN PEDRO ST LOS ANGELES CA 90013210',
])
def test_retaining_current_postal_extension_never_hides_other_components(source):
    assert values_meaningfully_different(
        '566 S. SAN PEDRO STREET, LOS ANGELES CA 90013-2102', source, tag='PlanSponsorAddress')


def test_postal_extension_retention_is_address_only_and_does_not_pad_zip_digits():
    assert values_meaningfully_different('02129-1234', '2129', tag='PlanSponsorAddress')
    assert values_meaningfully_different('91352-2825', '91352', tag='SDZipCode')


@pytest.mark.parametrize('current, source', [
    ('12 3 MAIN ST BOSTON MA 02110', '123 MAIN ST BOSTON MA 02110'),
    ('10 MAIN ST UNIT 1 23 BOSTON MA 02110', '10 MAIN ST UNIT 123 BOSTON MA 02110'),
])
def test_formatting_equivalence_never_joins_distinct_numeric_components(current, source):
    assert values_meaningfully_different(current, source, tag='PlanSponsorAddress')
