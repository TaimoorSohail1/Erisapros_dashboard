from unittest.mock import patch
from app.models import ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,FormType
from app.services.schedule_a_population_recovery import population_updates

TABLE='''Benefit                 Participants**          People covered as of end of
                                                year plan***
Total                   85                      187

*** The people covered total uses the actuarial factor 2.2.
'''


def field():
    return ExtractedField(id='count',filing_id='f',source_field_name='1e. Persons Covered (End of Policy Year)',
        mapped_label='1e. Persons Covered (End of Policy Year)',normalized_field_name='persons',
        mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',form_type=FormType.SCHEDULE_A,
        value='85',proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        validation_results=[ExtractionValidationResult(validator='candidate_conflict',status='ERROR',reason='85 or 187'),
            ExtractionValidationResult(validator='source_value_conflict',status='ERROR',reason='Excerpt includes footnotes')])


def test_printed_covered_population_wins_over_participants_and_footnote_factor():
    item=field()
    with patch('app.services.schedule_a_population_recovery.independent_population_pages',return_value=[(1,TABLE)]):
        updates=population_updates(b'checked source',[(1,TABLE)],[item])
    assert len(updates)==1
    after=updates[0][1]
    assert after.value==after.proposed_value=='187'
    assert after.status==ExtractedFieldStatus.MATCHED
    assert all(v.status!='ERROR' for v in after.validation_results)
    assert item.value=='85'


def test_reader_disagreement_and_reviewer_choices_cannot_be_overwritten():
    for item,other in [(field(),TABLE.replace('187','188')),
                       (field().model_copy(update={'status':ExtractedFieldStatus.EDITED}),TABLE),
                       (field().model_copy(update={'keep_current_context':'reviewed-current'}),TABLE)]:
        with patch('app.services.schedule_a_population_recovery.independent_population_pages',return_value=[(1,other)]):
            assert not population_updates(b'checked source',[(1,TABLE)],[item])
