import pytest
from app.services.schedule_a_extraction_pipeline import _validate_contract


@pytest.mark.parametrize('value', ['081-001, 002', 'POLICY-A, POLICY-B'])
def test_literal_subgroup_lists_are_valid_contract_identifiers(value):
    result=_validate_contract(value)
    assert result.status=='PASS' and result.normalized_value==value


@pytest.mark.parametrize('value', [',', 'A,,B', '081-001,', ',081-001',
    '01/01/2025, 02/01/2025', 'Contract, POLICY-A', 'N/A, POLICY-A'])
def test_dates_headings_and_incomplete_lists_remain_invalid(value):
    assert _validate_contract(value).status=='ERROR'
