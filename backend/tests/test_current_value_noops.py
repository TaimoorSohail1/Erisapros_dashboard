import pytest
from app.models import ExtractedField, ExtractionValidationResult, ExtractedFieldStatus, FormType, FTWFieldDecision
from app.services.ftwilliams_review import FTWilliamsReviewService


def field(prefix, key, value, proposal=''):
    return ExtractedField(id='f',filing_id='filing',source_field_name=prefix,normalized_field_name=key,
        mapped_rule_key=key,mapped_label=prefix,form_type=FormType.SCHEDULE_A,
        value=value,proposed_value=proposal,status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld. The available source text disagrees.',
        validation_results=[ExtractionValidationResult(validator='source_value_conflict',status='ERROR',reason='Source candidates differ.')])


@pytest.mark.parametrize('item,tag,current',[
    (field('1f. Policy Year Beginning Date','schedule_a_part_i_1f_policy_year_beginning_date','03/01/2025'),'InsPolicyFromDate','03/01/2025'),
    (field('1g. Policy Year Ending Date','schedule_a_part_i_1g_policy_year_ending_date','02/28/2026','02/28/2026'),'InsPolicyToDate','02/28/2026'),
    (field('1e. Persons Covered (End of Policy Year)','schedule_a_part_i_1e_persons_covered_end_of_policy_year','187'),'InsPrsnCoveredEoyCnt','187'),
])
def test_equivalent_current_value_is_retained_without_a_write_or_source_approval(item,tag,current):
    before=item.model_dump()
    comparison=FTWilliamsReviewService()._comparison_fields([item],{},{tag:current},update_fields=[])[0]
    assert comparison.decision==FTWFieldDecision.NO_CHANGE
    assert not comparison.changed and not comparison.update_included and not comparison.validation_blocking
    assert item.value == before['value']
    assert item.validation_results == [ExtractionValidationResult(**v) for v in before['validation_results']]


def test_different_value_or_missing_current_keeps_its_source_hold():
    for current in ('','03/01/2025'):
        item=field('1f. Policy Year Beginning Date','schedule_a_part_i_1f_policy_year_beginning_date','01/01/2025')
        comparison=FTWilliamsReviewService()._comparison_fields([item],{},{'InsPolicyFromDate':current})[0]
        assert comparison.decision == (FTWFieldDecision.CONFLICT if current else FTWFieldDecision.WILL_UPDATE)
        assert not comparison.validation_blocking
        assert comparison.processing_warnings
