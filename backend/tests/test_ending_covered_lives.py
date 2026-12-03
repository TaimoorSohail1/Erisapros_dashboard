from app.models import ExtractedField,ExtractedFieldStatus,FormType,NormalizedExtractionField,NormalizedExtractionResult
from app.services.schedule_a_extraction_pipeline import resolve_schedule_a_result
from app.services.schedule_a_population_recovery import population_updates
from app.services.schedule_a_scalar_context import covered_candidates
from test_schedule_a_payee_blocks import statement
from test_schedule_a_source_groups import pdf_bytes
from app.services.extractor import extract_pdf_layout_text_pages


def test_beginning_count_is_not_accepted_as_an_ending_count():
    field=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='101',confidence=.99,
        page=1,source_text='Number of covered lives: Beginning: 101 Ending: 100')
    resolve_schedule_a_result(NormalizedExtractionResult(provider='Synthetic source',fields=[field]))
    assert any(v.validator=='persons_covered_semantics' and v.status=='ERROR' for v in field.validation_results)


def test_a_stored_matched_beginning_count_recovers_only_the_verified_ending_count():
    content=pdf_bytes([statement().replace('–','-')]);pages=extract_pdf_layout_text_pages(content)
    field=ExtractedField(id='count',filing_id='f',source_field_name='1e. Persons Covered (End of Policy Year)',
        mapped_label='1e. Persons Covered (End of Policy Year)',normalized_field_name='persons',
        mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',form_type=FormType.SCHEDULE_A,
        value='101',proposed_value='101',status=ExtractedFieldStatus.MATCHED,
        source_text='Number of covered lives: Beginning: 101 Ending: 100',status_reason='Matched to FT Williams field rule.')
    updates=population_updates(content,pages,[field])
    assert len(updates)==1 and updates[0][1].value==updates[0][1].proposed_value=='100'
    assert updates[0][1].status==ExtractedFieldStatus.MATCHED
    assert field.value=='101'
    assert not population_updates(content,pages,[field.model_copy(update={'status':ExtractedFieldStatus.EDITED})])
    assert not population_updates(content,pages,[field.model_copy(update={'keep_current_context':'audited-choice'})])


def test_beginning_is_a_different_role_but_other_competing_counts_are_retained():
    field=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='100',
        candidate_values=['101','99'],source_text='Number of covered lives: Beginning: 101 Ending: 100')
    assert covered_candidates(field)==['100','99']
