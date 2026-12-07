from decimal import Decimal
import pytest
from app.models import NormalizedExtractionField,NormalizedExtractionResult
from app.services.schedule_a_semantic_layer import SemanticDocument,enrich_schedule_a_result,_premium_candidates
from app.services.schedule_a_extraction_pipeline import _validate_candidate_consistency,_validate_financial_section_context


def values(text):
    return [Decimal(c.value.replace(',','')) for c in _premium_candidates(SemanticDocument.from_page_texts([(1,text)]))]


@pytest.mark.parametrize('experience,nonexperience',[
    ('8 Experienced-rated contracts:','9 Non-Experienced Rated Contracts:'),
    ('9 Experience-rated contracts','10 Non-experience-rated contracts'),
    ('8 Experience Rated Contracts:','9 Non Experience Rated Contracts:'),
])
def test_experience_premium_is_not_a_competing_nonexperience_candidate(experience,nonexperience):
    text=experience+'\na Premiums Received $0\n'+nonexperience+'\na Total premiums paid to carrier $3,293,755'
    assert values(text)==[Decimal('3293755')]
    field=NormalizedExtractionField(field_name='10a. Total premiums or subscription charges paid to carrier',value='3,293,755',candidate_values=['3,293,755'],confidence=.99)
    result=enrich_schedule_a_result(NormalizedExtractionResult(provider='test',fields=[field]),SemanticDocument.from_page_texts([(1,text)]),rules=[])
    assert _validate_candidate_consistency(result.fields[0]).status=='PASS'


def test_an_experience_only_premium_does_not_create_a_nonexperience_value():
    assert values('9 Experience-rated contracts:\na Premiums Received $300')==[]


def test_inapplicable_experience_heading_does_not_claim_adjacent_premium_rows():
    text=('9. Experience-Rated Contracts This section not applicable for this Plan\n'
          '(a) Total premiums or subscriptions charges paid to carrier $4,138,871\n'
          '10. Nonexperience- (b) If the carrier incurred any specific costs')
    assert values(text)==[Decimal('4138871')]
    from app.services.schedule_a_semantic_layer import _premium_section_owners
    doc=SemanticDocument.from_page_texts([(1,text)])
    assert all(owner is None for owner in _premium_section_owners(doc).values()), 'Unknown geometry must not authorize automatic source recovery'


def test_real_conflicting_nonexperience_amounts_and_explicit_zero_are_retained():
    assert values('9 Non-Experienced Rated Contracts:\na Total premiums paid to carrier $0\na Total premiums paid to carrier $300')==[Decimal('0'),Decimal('300')]
    assert values('9 Non-Experienced Rated Contracts:\na Total premiums paid to carrier $0')==[Decimal('0')]


def test_explicit_line_ten_starts_its_own_role_after_an_experience_section():
    assert values('9 Experience-rated contracts:\na Premiums Received $100\n10a. Total premiums paid to carrier $300')==[Decimal('300')]


def test_unscoped_legacy_labels_are_unchanged_and_narrative_is_not_a_section_header():
    assert values('Total premiums paid to carrier $300')==[Decimal('300')]
    assert values('Notes about experience-rated contracts: retain your records.\nTotal premiums paid to carrier $300')==[Decimal('300')]


@pytest.mark.parametrize('quote',['9 Non-Experienced Rated Contracts:\na Total premiums paid to carrier $300','Total premiums paid to carrier $300'])
def test_equivalent_financial_heading_grammar_is_valid_source_context(quote):
    field=NormalizedExtractionField(field_name='10a. Total premiums or subscription charges paid to carrier',value='300',source_text=quote,confidence=.99)
    assert _validate_financial_section_context(field).status=='PASS'


def test_parallel_conflicting_headers_do_not_establish_a_single_section_owner():
    from app.services.schedule_a_semantic_layer import SemanticLine
    doc=SemanticDocument(lines=[SemanticLine(1,1,'8 Experience-rated contracts:',0,30),
        SemanticLine(1,1,'9 Non-Experienced Rated Contracts:',50,90),
        SemanticLine(1,2,'Premiums Received $0'),SemanticLine(1,3,'Total premiums paid to carrier $300')],pages={1:''})
    assert [c.value for c in _premium_candidates(doc)]==['0','300']
