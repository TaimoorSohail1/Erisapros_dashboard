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
    '566 S SAN PEDRO ST LOS ANGELES CA 90013',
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
