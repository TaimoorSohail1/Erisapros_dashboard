from io import BytesIO
from unittest.mock import patch
import pytest
from test_parallel_packet import Canvas
from app.services.extractor import extract_pdf_layout_text_pages
from app.services.schedule_a_native_carrier import native_primary_carrier


def aflac(fault=None,pages=1):
    stream=BytesIO();c=Canvas(stream)
    for n in range(pages):
        if n==0:
            c.drawString(50,740,'SCHEDULE A EARNINGS REPORT')
            c.drawString(50,700,'Group Number     Total Premium Collected     Group Covered Count')
            c.drawString(50,680,'GROUP42          $100.00                     7')
            c.drawString(50,640,'Group Address')
            c.drawString(300,640,'Name of Insurance Carrier' if fault!='wrong_heading' else 'Broker Name')
            c.drawString(50,620,'EXAMPLE EMPLOYER')
            c.drawString(300,620,'PLAN YEAR 2025' if fault=='wrong_value' else 'AFLAC')
            c.drawString(300,600,'1932 WYNNTON ROAD')
            c.drawString(300,580,'PLAN YEAR 04/01/2025-03/31/2026')
            if fault=='duplicate':
                c.drawString(50,540,'Group Address');c.drawString(300,540,'Name of Insurance Carrier')
                c.drawString(300,520,'AFLAC')
        else:c.drawString(50,740,'Agent payment continuation')
        c.showPage()
    c.save();return stream.getvalue()


def read(content):return native_primary_carrier(content,extract_pdf_layout_text_pages(content))


def test_primary_carrier_is_distinct_from_employer_address_and_plan_year():
    fields=read(aflac())
    assert [(f.field_name,f.value) for f in fields]==[('1a. Name of Insurance Company','AFLAC')]
    assert fields[0].source_text=='Name of Insurance Carrier\nAFLAC'


def test_long_earnings_packet_can_prove_name_without_approving_payments():
    fields=read(aflac(pages=10))
    assert len(fields)==1 and fields[0].value=='AFLAC'


def test_payment_continuation_pages_do_not_hide_a_unique_group_count():
    from app.services.schedule_a_benefit_identity import corroborated_benefit_identity
    content=aflac(pages=10)
    fields=corroborated_benefit_identity(content,extract_pdf_layout_text_pages(content))
    assert {f.field_name:f.value for f in fields}=={
        '1a. Name of Insurance Company':'AFLAC','1e. Persons Covered (End of Policy Year)':'7',
        '1d. Contract/Policy Number':'GROUP42','10a. Total premiums or subscription charges paid to carrier':'100.00'}


@pytest.mark.parametrize('fault',['wrong_heading','wrong_value','duplicate'])
def test_unknown_or_competing_carrier_roles_remain_held(fault):
    assert read(aflac(fault))==[]


@pytest.mark.parametrize('reader',['words','cells'])
def test_disagreeing_independent_native_read_cannot_recover(reader):
    target=('app.services.schedule_a_closed_source.native_source_words_agree' if reader=='words'
            else 'pypdfium2.PdfTextPage.get_text_bounded')
    with patch(target,return_value=False if reader=='words' else 'different value'):
        assert read(aflac())==[]


def test_hartford_primary_cells_recover_name_only_even_with_disputed_payments():
    from test_hartford_native_packet import document
    fields=read(document('subtotal'))
    assert [(f.field_name,f.value) for f in fields]==[('1a. Name of Insurance Company','HARTFORD LIFE AND ACCIDENT')]


@pytest.mark.parametrize('reason',[
    'Sanity check: Value looks like table header or layout text captured by mistake, not a real name.',
    'Extraction requires review; automatic proposal withheld. Value looks like narrative, a table row, or another non-carrier value.; Automatic extraction requires a source page and source text that supports the extracted value.',
])
def test_stored_narrative_hold_recovers_only_after_primary_source_role_proof(reason):
    from test_benefit_identity import field
    from app.models import ExtractedFieldStatus
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content=aflac();old=field();old.status_reason=reason;old.value='PLAN YEAR 2025'
    updates=benefit_identity_updates(content,extract_pdf_layout_text_pages(content),[old])
    assert len(updates)==1 and updates[0][1].value=='AFLAC'
    assert updates[0][1].status==ExtractedFieldStatus.MATCHED
    assert old.value=='PLAN YEAR 2025'


@pytest.mark.parametrize('protection',['human','unknown','business','wrong_key'])
def test_role_recovery_preserves_unrelated_holds_and_reviewer_choices(protection):
    from test_benefit_identity import field
    from app.models import ExtractedFieldStatus,ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content=aflac();old=field();old.status_reason='Sanity check: Value looks like table header or layout text captured by mistake, not a real name.'
    if protection=='human':old.keep_current_context='Reviewer approved current'
    if protection=='unknown':old.status_reason='Unknown additional hold'
    if protection=='wrong_key':old.mapped_rule_key='schedule_a_part_i_1d_contract_policy_number'
    if protection=='business':old.validation_results=[ExtractionValidationResult(validator='automatic_update_policy',status='ERROR',reason='Genuine restriction')]
    updates=benefit_identity_updates(content,extract_pdf_layout_text_pages(content),[old])
    if protection=='business':
        assert len(updates)==1 and updates[0][1].status==ExtractedFieldStatus.LOW_CONFIDENCE
        assert updates[0][1].proposed_value=='' and updates[0][1].validation_results[0].reason=='Genuine restriction'
    else:assert updates==[]


def test_new_extraction_recovers_carrier_and_retains_old_candidate_trace():
    from app.models import NormalizedExtractionField,NormalizedExtractionResult
    from app.services.schedule_a_benefit_identity import reconcile_benefit_identity
    content=aflac()
    result=NormalizedExtractionResult(provider='test',fields=[NormalizedExtractionField(
        field_name='1a. Name of Insurance Company',value='PLAN YEAR 2025')])
    reconcile_benefit_identity(result,content,extract_pdf_layout_text_pages(content))
    assert next(f for f in result.fields if f.field_name.startswith('1a.')).value=='AFLAC'
    assert result.raw['benefit_identity_source_recovery']['previous_fields'][0]['value']=='PLAN YEAR 2025'


def test_recovery_does_not_admit_a_widget_or_unknown_annotation():
    from pypdf import PdfReader,PdfWriter
    from pypdf.generic import ArrayObject,DictionaryObject,NameObject
    writer=PdfWriter();writer.append(PdfReader(BytesIO(aflac())))
    annotation=DictionaryObject({NameObject('/Type'):NameObject('/Annot'),NameObject('/Subtype'):NameObject('/Widget')})
    writer.pages[0][NameObject('/Annots')]=ArrayObject([writer._add_object(annotation)])
    output=BytesIO();writer.write(output)
    assert read(output.getvalue())==[]


def test_unavailable_native_pdf_cannot_interrupt_an_existing_ocr_fallback():
    pages=[(1,'SCHEDULE A EARNINGS REPORT\nName of Insurance Carrier\nAFLAC')]
    assert native_primary_carrier(b'%PDF-scanned',pages)==[]


def test_competing_complete_readers_do_not_choose_one_carrier():
    from app.services.schedule_a_benefit_identity import corroborated_benefit_identity
    from app.models import NormalizedExtractionField
    content=aflac()
    other=[NormalizedExtractionField(field_name='1a. Name of Insurance Company',value='DIFFERENT INSURER'),
        NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='7')]
    with patch('app.services.schedule_a_benefit_identity._corroborated_benefit_identity',return_value=other):
        fields=corroborated_benefit_identity(content,extract_pdf_layout_text_pages(content))
    assert [(f.field_name,f.value) for f in fields]==[('1e. Persons Covered (End of Policy Year)','7')]


@pytest.mark.parametrize('protected',['1a. Name of Insurance Company','1e. Persons Covered (End of Policy Year)'])
def test_independent_role_recovery_preserves_one_reviewed_role_without_hiding_the_other(protected):
    from app.models import NormalizedExtractionField,NormalizedExtractionResult
    from app.services.schedule_a_benefit_identity import reconcile_benefit_identity
    content=aflac()
    name=NormalizedExtractionField(field_name='1a. Name of Insurance Company',value='Reviewed carrier' if protected.startswith('1a.') else 'PLAN YEAR 2025')
    count=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='9')
    human=name if protected.startswith('1a.') else count;human.decision='KEEP_CURRENT'
    before=human.model_dump(mode='json');result=NormalizedExtractionResult(provider='test',fields=[name,count])
    reconcile_benefit_identity(result,content,extract_pdf_layout_text_pages(content))
    byname={f.field_name:f for f in result.fields}
    assert byname[protected].model_dump(mode='json')==before
    if protected.startswith('1a.'):assert byname[count.field_name].value=='7'
    else:assert byname[name.field_name].value=='AFLAC'
