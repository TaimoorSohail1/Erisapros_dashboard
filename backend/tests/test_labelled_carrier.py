from io import BytesIO
from unittest.mock import patch
import pytest
from pypdf import PdfReader,PdfWriter
from pypdf.generic import DictionaryObject,NameObject,ArrayObject,BooleanObject,TextStringObject
from test_parallel_packet import Canvas
from app.services.extractor import extract_pdf_layout_text_pages
from app.services.schedule_a_labelled_carrier import labelled_primary_carrier
from app.services.schedule_a_overprinted_geometry import overprinted_native_source_agrees


def standard(fault=None,reports=1):
    output=BytesIO();c=Canvas(output)
    for n in range(reports):
        c.drawString(50,740,'GROUP INSURANCE INFORMATION REPORT - The Standard')
        name='Other Insurance Company' if fault=='different_carrier' and n else 'Standard Insurance Company'
        for y,label,value in [(680,'a) CARRIER:',name),(660,'b) EIN:','93-0242990'),(640,'c) NAIC CODE:','000-69019'),(620,'d) CONTRACT NUMBER:','POLICY42')]:
            c.drawString(50,y,label);c.drawString(250,y,value)
        if fault=='duplicate_role':c.drawString(50,590,'a) CARRIER: Standard Insurance Company')
        c.showPage()
        if fault!='no_certification':c.drawString(50,700,'Standard Insurance Company HEREBY CERTIFIES THAT THIS INFORMATION IS COMPLETE AND ACCURATE')
        c.drawString(50,670,'Different benefits retain separate counts and premiums.')
        c.showPage()
    c.save();return output.getvalue()


def shelter(fault=None):
    output=BytesIO();c=Canvas(output)
    c.drawString(50,740,'SHELTERPOINT SCHEDULE A INFORMATION')
    c.drawString(50,690,'NAME OF INSURANCE CARRIER : NAIC # : 81434 EIN # : 11-2284118')
    c.drawString(50,675,'ShelterPoint Life Insurance Company'+(' 1225 MAIN STREET' if fault=='merged_address' else ''))
    c.drawString(50,660,'1225 Franklin Avenue, Suite 475');c.drawString(50,645,'Garden City, NY 11530')
    if fault=='duplicate_role':c.drawString(50,620,'NAME OF INSURANCE CARRIER : NAIC # : 81434 EIN # : 11-2284118')
    c.drawString(50,500,'The premium payment for the policy period was received.')
    if fault in {'overprint','offset_overprint','conflicting_overprint'}:
        c.drawString(50 if fault!='offset_overprint' else 50.02,500,
            'A different premium was received.' if fault=='conflicting_overprint' else 'The premium payment for the policy period was received.')
    c.showPage();c.save();return output.getvalue()


def read(b):return labelled_primary_carrier(b,extract_pdf_layout_text_pages(b))


def test_repeated_benefit_reports_prove_only_the_shared_carrier():
    fields=read(standard(reports=2))
    assert [(f.field_name,f.value) for f in fields]==[('1a. Name of Insurance Company','Standard Insurance Company')]
    assert fields[0].page==1 and fields[0].source_text=='a) CARRIER: Standard Insurance Company'


@pytest.mark.parametrize('fault',['duplicate_role','no_certification','different_carrier'])
def test_incomplete_or_competing_standard_roles_remain_unproved(fault):
    assert read(standard(fault,reports=2))==[]


def test_shelterpoint_name_does_not_include_the_address():
    fields=read(shelter())
    assert len(fields)==1 and fields[0].value=='ShelterPoint Life Insurance Company'
    assert '1225' not in fields[0].value


@pytest.mark.parametrize('fault',['duplicate_role','merged_address'])
def test_unclear_shelterpoint_roles_are_not_recovered(fault):assert read(shelter(fault))==[]


def test_engine_suppressed_overprint_cannot_attest_equal_original_multiplicity():
    b=shelter('overprint')
    assert not overprinted_native_source_agrees(b,1)
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=False):assert read(b)==[]


def test_character_gate_accounts_for_both_exactly_overprinted_streams():
    from app.services.schedule_a_overprinted_geometry import overprinted_page_agrees
    chars=[{'text':v,'x0':x,'x1':x+8,'top':20,'bottom':30} for v,x in [('A',10),('B',20),('A',10),('B',20)]]
    class Physical:
        def __init__(self,items):self.chars=items
        def dedupe_chars(self,**kwargs):return Physical(chars[:2])
        def extract_words(self,**kwargs):return [{'text':'AB','x0':10,'x1':28,'top':20,'bottom':30}]
    class Independent:
        def count_chars(self):return 4
        def get_text_range(self,i,count):return 'ABAB'[i:i+count]
        def get_charbox(self,i,loose=False):return (10 if i%2==0 else 20,70,18 if i%2==0 else 28,80)
        def get_text_bounded(self,*args):return 'ABAB'
    assert overprinted_page_agrees(Physical(chars),Independent(),100)
    wrong=[dict(c) for c in chars];wrong[-1]['text']='C'
    assert not overprinted_page_agrees(Physical(wrong),Independent(),100)


@pytest.mark.parametrize('fault',['offset_overprint','conflicting_overprint'])
def test_different_glyphs_or_positions_are_not_a_duplicate_print(fault):
    b=shelter(fault)
    assert not overprinted_native_source_agrees(b,1)
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=False):assert read(b)==[]


@pytest.mark.parametrize('form',['empty','active','unknown_property','invalid_fields_type'])
def test_only_an_empty_structural_form_container_is_allowed(form):
    writer=PdfWriter();writer.append(PdfReader(BytesIO(standard())))
    fields=[] if form!='active' else [writer._add_object(DictionaryObject({NameObject('/T'):NameObject('/Unknown')}))]
    root=DictionaryObject({NameObject('/Fields'):ArrayObject(fields)})
    if form=='unknown_property':root[NameObject('/NeedAppearances')]=BooleanObject(True)
    if form=='invalid_fields_type':root[NameObject('/Fields')]=TextStringObject('')
    writer._root_object[NameObject('/AcroForm')]=writer._add_object(root);output=BytesIO();writer.write(output)
    result=read(output.getvalue())
    assert bool(result)==(form=='empty')


def test_native_engine_failure_preserves_other_extraction_fallbacks():
    with patch('pypdfium2.PdfDocument',side_effect=RuntimeError('Unreadable native source')):
        assert read(standard())==[] and read(shelter())==[]
        assert not overprinted_native_source_agrees(shelter('overprint'),1)


def test_independent_carrier_cell_disagreement_blocks_recovery():
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=True),patch('pypdfium2.PdfTextPage.get_text_bounded',return_value='other source'):
        assert read(standard())==[] and read(shelter())==[]


@pytest.mark.parametrize('family',['standard','shelter'])
def test_stored_role_repair_preserves_other_business_errors(family):
    from test_benefit_identity import field
    from app.models import ExtractedFieldStatus,ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    b=standard() if family=='standard' else shelter();f=field()
    f.value='HEREBY CERTIFIES THIS INFORMATION' if family=='standard' else 'Carrier and full address'
    f.status_reason='Sanity check: Value looks like table header or layout text captured by mistake, not a real name.'
    f.validation_results=[ExtractionValidationResult(validator='carrier_name',status='ERROR',reason='Wrong source role'),
        ExtractionValidationResult(validator='automatic_update_policy',status='ERROR',reason='Unresolved business restriction')]
    changes=benefit_identity_updates(b,extract_pdf_layout_text_pages(b),[f])
    assert len(changes)==1 and changes[0][1].status==ExtractedFieldStatus.LOW_CONFIDENCE
    assert changes[0][1].proposed_value=='' and changes[0][1].value in {'Standard Insurance Company','ShelterPoint Life Insurance Company'}
    assert any(v.validator=='automatic_update_policy' and v.status=='ERROR' for v in changes[0][1].validation_results)


def test_reviewed_carrier_choice_is_not_changed():
    from test_benefit_identity import field
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    b=standard();f=field();f.keep_current_context='Reviewed carrier choice'
    assert benefit_identity_updates(b,extract_pdf_layout_text_pages(b),[f])==[]
