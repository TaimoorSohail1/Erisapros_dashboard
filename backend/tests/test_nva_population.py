import pytest
from app.services.schedule_a_nva_population import labelled_counts,nva_population

TEXT='''National Vision Administrators, L.L.C.
FORM 5500 DATA
NVA Group #: 4202
For the Period: 2025-03-01 to 2026-02-28
Carrier: Heartland
NAIC Code: 11686
Heartland EIN#: 02-0663236
Counts
Contracts 325
Lives 536
Rates
Single $8.41
'''


def test_lives_and_contracts_have_separate_source_roles():
    assert labelled_counts([(1,TEXT)])==('4202','02-0663236','11686','2025-03-01','2026-02-28','325','536','Heartland')


@pytest.mark.parametrize('problem',['another_group','another_count','missing_ein','wrong_role','fractional','reversed_period','invalid_period','contracts_exceed_lives','extra_page'])
def test_unclear_population_or_policy_is_not_recovered(problem):
    text=TEXT;pages=None
    if problem=='another_group':text+='NVA Group #: 4203'
    if problem=='another_count':text+='Counts Contracts 2 Lives 3 Rates'
    if problem=='missing_ein':text=text.replace('Heartland EIN#: 02-0663236','')
    if problem=='wrong_role':text=text.replace('Lives 536','Employees 536')
    if problem=='fractional':text=text.replace('Lives 536','Lives 536.5')
    if problem=='reversed_period':text=text.replace('2026-02-28','2024-02-28')
    if problem=='invalid_period':text=text.replace('2026-02-28','2026-02-30')
    if problem=='contracts_exceed_lives':text=text.replace('Lives 536','Lives 20')
    if problem=='extra_page':pages=[(1,text),(2,'Additional population')]
    assert labelled_counts(pages or [(1,text)]) is None


def test_two_native_readers_recover_lives_without_broker_approval():
    from test_guardian_portal_payments import pdf
    from app.services.extractor import extract_pdf_layout_text_pages
    content=pdf([(1,TEXT)])
    fields=nva_population(content,extract_pdf_layout_text_pages(content))
    assert len(fields)==7
    assert fields[0].value=='Heartland' and fields[4].value=='536'


def test_carrier_cell_does_not_include_the_parallel_broker_column():
    text=TEXT.replace('Carrier: Heartland','Carrier: Heartland        RSC INSURANCE BROKERAGE, INC. DBA')
    assert labelled_counts([(1,text)])[-1]=='Heartland'
    assert labelled_counts([(1,text+'\nCarrier: Another Insurer')]) is None


@pytest.mark.parametrize('value',['0','536'])
def test_old_ambiguous_column_hold_can_recover_a_source_count(value):
    from app.models import ExtractedField,ExtractedFieldStatus,FormType,DocumentType,ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates,LEGACY_COLUMN_HOLD
    from app.services.extractor import extract_pdf_layout_text_pages
    from test_guardian_portal_payments import pdf
    content=pdf([(1,TEXT)]);pages=extract_pdf_layout_text_pages(content)
    field=ExtractedField(filing_id='test',source_field_name='Persons',normalized_field_name='persons',mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',value=value,proposed_value='',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,status=ExtractedFieldStatus.LOW_CONFIDENCE,status_reason=LEGACY_COLUMN_HOLD,
        validation_results=[ExtractionValidationResult(validator='lives_covered_column_ambiguous',status='ERROR',reason='Old column ambiguity.')])
    updates=benefit_identity_updates(content,pages,[field]);assert len(updates)==1
    assert updates[0][1].value=='536' and updates[0][1].status==ExtractedFieldStatus.MATCHED
    field.status=ExtractedFieldStatus.EDITED
    assert benefit_identity_updates(content,pages,[field])==[]
