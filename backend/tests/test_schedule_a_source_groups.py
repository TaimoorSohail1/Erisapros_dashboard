"""Separate completed source schedules even when contract numbers repeat."""
from io import BytesIO
import hashlib
import pytest
from pypdf import PdfReader,PdfWriter
from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject,ArrayObject,TextStringObject,NumberObject

from app.services.schedule_a_source_groups import (
    partition_schedule_a_pages,corroborated_partition,source_view_key,decode_source_view,materialize_source_view,
)


def header(contract='POLICY-42',persons='100'):
    return f'''PART I
1) COVERAGE -
a) CARRIER: Example Insurance Company
b) EIN: 12-3456789
c) NAIC CODE: 12345
d) CONTRACT NUMBER: {contract}
e) NUMBER OF PERSONS COVERED: {persons}
f) FROM: 03/01/2025
g) TO: 02/28/2026
2) INSURANCE FEES AND COMMISSIONS PAID TO AGENTS, BROKERS AND OTHER PERSONS
'''


def packet():
    return [(1,header()),(2,'PART III - POLICY-42\n7) BENEFIT TYPE: LIFE INSURANCE'),
        (3,header()),(4,'PART III - POLICY-42\n7) BENEFIT TYPE: LONG TERM DISABILITY'),
        (5,header()),(6,'PART III - POLICY-42\n7) BENEFIT TYPE: TEMPORARY DISABILITY')]


def pdf_bytes(texts):
    writer=PdfWriter()
    for text in texts:
        page=writer.add_blank_page(width=612,height=792)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Courier')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
        commands=['BT /F1 7 Tf 20 760 Td 12 TL']
        for line in text.splitlines():
            literal=line.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
            commands.append(f'({literal}) Tj T*')
        commands.append('ET');stream=DecodedStreamObject();stream.set_data('\n'.join(commands).encode())
        page[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);return out.getvalue()


def test_same_contract_and_count_do_not_collapse_different_completed_schedules():
    groups=partition_schedule_a_pages(packet())
    assert [g.pages for g in groups]==[(1,2),(3,4),(5,6)]
    assert [g.contract_number for g in groups]==['POLICY-42']*3
    assert [g.benefit for g in groups]==['LIFE INSURANCE','LONG TERM DISABILITY','TEMPORARY DISABILITY']
    assert len({g.group_key for g in groups})==3


def test_addendum_or_repeated_contract_mention_is_not_another_schedule():
    pages=packet()[:2]+[(3,'Addendum to Schedule A\nPart I\nContract number: POLICY-42\nBonus Amount: $25.00')]
    assert [g.pages for g in partition_schedule_a_pages(pages)]==[(1,2,3)]
    assert not partition_schedule_a_pages([(1,'Reference to PART I, coverage and contract number in the instructions.')])


def test_completed_carrier_statements_are_separate_from_instruction_pages():
    def statement(contract,benefit):
        return f'''INSURANCE INFORMATION
FORM 5500 – SCHEDULE A
EIN: 12-3456789
NAIC: 12345
Policyholder Name: Example sponsor
Policy Number: {contract}
Policy Type: {benefit}
Number of covered lives: Beginning: 101 Ending: 100
Policy Contract Year: 03/01/2025 to 02/28/2026
Total Premium: $12345.00
'''
    pages=[(1,statement('LIFE-42','GROUP LIFE')),(2,'TO OUR POLICYHOLDERS\nInstructions to file the annual report.'),
           (3,statement('LTD-81','LONG TERM DISABILITY')),(4,'Instructions to file the annual report.')]
    groups=corroborated_partition(pages,pages)
    assert [g.pages for g in groups]==[(1,2),(3,4)]
    assert [g.contract_number for g in groups]==['LIFE-42','LTD-81']
    assert [g.benefit for g in groups]==['GROUP LIFE','LONG TERM DISABILITY']


def test_two_readers_must_agree_on_boundaries_and_benefit_identity():
    pages=packet()
    assert len(corroborated_partition(pages,pages))==3
    altered=[(p,t.replace('LONG TERM DISABILITY','DENTAL')) for p,t in pages]
    assert not corroborated_partition(pages,altered)
    assert not corroborated_partition(pages,pages[:4])


def test_view_is_bound_to_original_bytes_and_contains_only_selected_pages():
    original=pdf_bytes([text for _,text in packet()]);digest=hashlib.sha256(original).hexdigest()
    key=source_view_key('stored/original.pdf',digest,(3,4))
    view=decode_source_view(key)
    selected=materialize_source_view(original,view)
    assert len(PdfReader(BytesIO(selected)).pages)==2
    joined='\n'.join(p.extract_text() for p in PdfReader(BytesIO(selected)).pages)
    assert 'LONG TERM DISABILITY' in joined and 'LIFE INSURANCE' not in joined and 'TEMPORARY DISABILITY' not in joined
    assert selected==materialize_source_view(original,view)
    with pytest.raises(ValueError,match='source'):
        materialize_source_view(original+b'changed',view)
    for pages in ((0,1),(2,1),(1,1),(7,),()):
        with pytest.raises(ValueError):materialize_source_view(original,decode_source_view(source_view_key('stored/original.pdf',digest,pages)))


def test_storage_reads_derived_view_without_uploading_or_overwriting_original(tmp_path,monkeypatch):
    from app.services.storage import StorageService
    original=pdf_bytes(['FIRST PAGE','SECOND PAGE']);path=tmp_path/'source.pdf';path.write_bytes(original)
    key=source_view_key('stored/source.pdf',hashlib.sha256(original).hexdigest(),(2,))
    monkeypatch.setenv('AWS_REGION','');monkeypatch.setenv('APP_ENVIRONMENT','development')
    from app.config import get_settings
    get_settings.cache_clear()
    selected=StorageService().load_pdf(key,local_path=str(path))
    assert len(PdfReader(BytesIO(selected)).pages)==1
    assert 'SECOND PAGE' in PdfReader(BytesIO(selected)).pages[0].extract_text()
    assert path.read_bytes()==original
    get_settings.cache_clear()


def test_view_does_not_leak_acroform_values_from_unselected_schedules():
    writer=PdfWriter();fields=ArrayObject()
    for i in range(3):
        page=writer.add_blank_page(width=612,height=792)
        widget=DictionaryObject({NameObject('/Type'):NameObject('/Annot'),NameObject('/Subtype'):NameObject('/Widget'),
            NameObject('/FT'):NameObject('/Tx'),NameObject('/T'):TextStringObject(f'contract-{i}'),
            NameObject('/V'):TextStringObject(f'PRIVATE-POLICY-{i}'),NameObject('/P'):page.indirect_reference,
            NameObject('/Rect'):ArrayObject([NumberObject(v) for v in [20,20,200,40]])})
        reference=writer._add_object(widget);fields.append(reference)
        page[NameObject('/Annots')]=ArrayObject([reference])
    writer._root_object[NameObject('/AcroForm')]=writer._add_object(DictionaryObject({NameObject('/Fields'):fields}))
    out=BytesIO();writer.write(out);original=out.getvalue()
    key=source_view_key('original.pdf',hashlib.sha256(original).hexdigest(),[2])
    view=materialize_source_view(original,decode_source_view(key))
    selected=PdfReader(BytesIO(view))
    assert set(selected.get_fields())=={'contract-1'}
    assert selected.get_fields()['contract-1']['/V']=='PRIVATE-POLICY-1'
    assert b'PRIVATE-POLICY-0' not in view and b'PRIVATE-POLICY-2' not in view
