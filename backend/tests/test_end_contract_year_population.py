"""An explicitly labelled policy-contract-year end count is not an enrollment tier."""
import pytest
from app.models import NormalizedExtractionField
from app.services.schedule_a_extraction_pipeline import _validate_persons_covered_semantics


@pytest.mark.parametrize("period", ["policy contract year", "policy or contract year", "contract year"])
@pytest.mark.parametrize("count", ["0", "34", "1,234"])
def test_explicit_ending_policy_contract_population_survives_agency_wording(period, count):
    field = NormalizedExtractionField(
        field_name="1e. Persons Covered (End of Policy Year)", value=count.replace(",", ""), page=1,
        source_text=f"Employee Income Securities Act of 1974\nApproximate number of persons covered at end of {period}: {count}",
    )
    assert _validate_persons_covered_semantics(field).status == "PASS"


@pytest.mark.parametrize("problem", ["different_count", "beginning", "previous_period"])
def test_a_real_population_difference_or_wrong_period_still_needs_review(problem):
    label = "end of policy contract year"
    if problem == "beginning":
        label = "beginning of policy contract year"
    elif problem == "previous_period":
        label = "end of previous policy contract year"
    field = NormalizedExtractionField(
        field_name="1e. Persons Covered (End of Policy Year)", value="35" if problem == "different_count" else "34",
        page=1, source_text=f"Employees\nApproximate number of persons covered at {label}: 34",
    )
    assert _validate_persons_covered_semantics(field).status == "ERROR"


@pytest.mark.parametrize("other", [
    "Approximate number of persons covered at end of policy contract year: 35",
    "Total covered persons: 35",
])
def test_another_source_total_cannot_be_hidden_by_the_new_ending_label(other):
    field = NormalizedExtractionField(
        field_name="1e. Persons Covered (End of Policy Year)", value="34", page=1,
        source_text="Employees\nApproximate number of persons covered at end of policy contract year: 34\n" + other,
    )
    assert _validate_persons_covered_semantics(field).status == "ERROR"
