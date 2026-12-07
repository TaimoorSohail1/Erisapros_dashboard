"""Printed combined From/To roles must not reuse the beginning as the end."""
from io import BytesIO
import pytest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from app.models import ExtractedField, ExtractedFieldStatus, FormType, DocumentType
from app.services.extractor import extract_pdf_layout_text_pages
from app.services.schedule_a_benefit_identity import corroborated_benefit_identity, benefit_identity_updates

BEGIN = 'schedule_a_part_i_1f_policy_year_beginning_date'
END = 'schedule_a_part_i_1g_policy_year_ending_date'


def source(period='03/01/2025-02/28/2026', extra=''):
    lines = ['EXAMPLE INSURANCE COMPANY', 'Schedule A (Form 5500) Insurance Information',
        'Issued: 05/20/2026', 'Part I: Information Concerning Insurance Contract Coverage, Fees, and Commissions',
        '1 Coverage:', 'a Insurance Carrier EXAMPLE INSURANCE COMPANY', 'b EIN 123456789',
        'c NAIC 12345', 'd Contract ID Number 000042', 'Contracts 167',
        'e Number of persons covered 314', 'f Policy from/to '+period,
        '2 Insurance Fees and Commissions:', 'Part III: Welfare Benefit Contract Information']
    if extra: lines.extend(extra.splitlines())
    writer=PdfWriter();page=writer.add_blank_page(width=612,height=792)
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Courier')})
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
    commands=['BT /F1 7 Tf 20 760 Td 15 TL']
    for line in lines:
        escaped=line.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
        commands.append('('+escaped+') Tj T*')
    commands.append('ET');stream=DecodedStreamObject();stream.set_data('\n'.join(commands).encode())
    page[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);content=out.getvalue()
    return content,extract_pdf_layout_text_pages(content)


def field(key=END, **updates):
    return ExtractedField(filing_id='test',mapped_rule_key=key,form_type=FormType.SCHEDULE_A,
        source_document_type=DocumentType.SCHEDULE_A,source_field_name='Policy ending date',normalized_field_name='policy_end',
        value='03/01/2025',proposed_value='03/01/2025',status=ExtractedFieldStatus.MATCHED,
        **updates)


def test_combined_policy_pair_recovers_separate_roles_without_using_issue_date():
    content,pages=source()
    result={f.field_name:f.value for f in corroborated_benefit_identity(content,pages)}
    assert result=={'1f. Policy Year Beginning Date':'03/01/2025','1g. Policy Year Ending Date':'02/28/2026'}


def test_stored_wrong_end_is_recovered_and_manual_choices_survive():
    content,pages=source();original=field();before=original.model_dump()
    recovered=benefit_identity_updates(content,pages,[original])
    assert len(recovered)==1 and recovered[0][1].value==recovered[0][1].proposed_value=='02/28/2026'
    assert original.model_dump()==before
    for changes in [{'status':ExtractedFieldStatus.EDITED},{'keep_current_context':{'current_value':'03/01/2025'}}]:
        assert benefit_identity_updates(content,pages,[original.model_copy(update=changes)])==[]


@pytest.mark.parametrize('period,extra', [
    ('03/01/2025-02/30/2026',''), ('03/01/2026-02/28/2025',''),
    ('03/01/2025-03/01/2026',''),
    ('03/01/2025-02/28/2026','f Policy from/to 04/01/2025-03/31/2026'),
    ('03/01/2025-02/28/2026','d Contract ID Number 000043'),
])
def test_invalid_or_competing_policy_roles_remain_unresolved(period,extra):
    content,pages=source(period,extra)
    assert corroborated_benefit_identity(content,pages)==[]


def test_unaccounted_annotation_does_not_qualify_as_native_date_proof():
    from pypdf import PdfReader
    from pypdf.annotations import FreeText
    content,_=source();writer=PdfWriter();writer.append_pages_from_reader(PdfReader(BytesIO(content)))
    writer.add_annotation(page_number=0,annotation=FreeText(text='Different policy ending 12/31/2025',rect=(30,30,400,60)))
    out=BytesIO();writer.write(out);changed=out.getvalue()
    assert corroborated_benefit_identity(changed,extract_pdf_layout_text_pages(changed))==[]
