"""Guardian's empty labelled cells are different from an omitted section."""
from io import BytesIO
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from app.services.extractor import extract_pdf_layout_text_pages, extract_schedule_a_broker_rows_from_document
from app.services.schedule_a_closed_source import closed_native_roster, proof_matches
import hashlib
import pytest


def guardian_pdf(*, fee='', fee_name='', reimbursement='', reimbursement_name='',
                 schedule_c='', unassigned='', subtotal='100.00', omit_fees=False,
                 second_policy=False):
    writer=PdfWriter()
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),
                           NameObject('/BaseFont'):NameObject('/Helvetica')})
    font_ref=writer._add_object(font)
    def page():
        p=writer.add_blank_page(width=700,height=900)
        p[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font_ref})})
        return p,[]
    def text(commands,x,y,value):
        value=value.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
        commands.append(f'BT /F1 8 Tf {x} {y} Td ({value}) Tj ET')
    def table(commands,top,xs,rows,heights=None):
        heights=heights or [32]*len(rows)
        ys=[top]
        for h in heights:ys.append(ys[-1]-h)
        commands.extend(f'{x} {ys[-1]} m {x} {ys[0]} l S' for x in xs)
        commands.extend(f'{xs[0]} {y} m {xs[-1]} {y} l S' for y in ys)
        for i,row in enumerate(rows):
            for j,cell in enumerate(row):
                for k,line in enumerate(cell.splitlines()):text(commands,xs[j]+4,ys[i]-12-k*10,line)
    def finish(p,commands):
        stream=DecodedStreamObject();stream.set_data(('\n'.join(commands)+'\n').encode('ascii'))
        p[NameObject('/Contents')]=writer._add_object(stream)
    p,c=page()
    for y,line in [(870,'The Guardian Life Insurance Company of America'),(850,'Schedule A / 5500'),
                   (830,'Name of Plan: EXAMPLE WELFARE PLAN'),(810,'Plan Number: 00123456'),
                   (790,'Data for Period From: 3/1/25 To: 2/28/26'),
                   (770,'The following figure represents commissions reported on Schedule A, Line 3, Element (b):')]:text(c,30,y,line)
    table(c,750,[30,140,500,660],[
        ['Contract Identification','Name and Address of Recipient of Commissions',''],
        ['000ID123','ALPHA ADVISORY INC\n50 EXAMPLE ROAD BOSTON MA 02110',''],
        ['','Group Insurance Coverage(s) For Above Contract','Commissions Paid'],
        ['','Short Term Disability','60.00'],['','Life','40.00'],['','Total For Contract:',subtotal],
        ['','Total Commissions Paid On Plan:',subtotal]],heights=[32,42,32,25,25,25,25])
    if not omit_fees:
        table(c,475,[30,140,500,660],[['Contract Identification','Name of Recipient of Fees','Amount'],
            ['000F123' if fee_name else '',fee_name,fee],['','Total Fees Paid',fee]])
    table(c,355,[30,500,660],[['Recipient of One Time Reimbursement','Amount Paid'],
        [reimbursement_name,reimbursement],['Total Fees Paid:',reimbursement]])
    table(c,235,[30,500,660],[['Group Insurance Coverage(s) For Above Contract','Gross Premium Paid'],
        ['Short Term Disability','999.00'],['Totals:','999.00']])
    if unassigned:text(c,30,90,unassigned)
    finish(p,c)
    p,c=page()
    text(c,30,870,'Plan Number: '+('00999999' if second_policy else '00123456'))
    text(c,30,850,'The following figure represents Indirect Compensation reported on Schedule C, Part 1, 3, Elements (a & c)')
    table(c,810,[30,140,500,660],[['Contract Identification (a)','Name and Address of Recipient of Indirect Compensation (a)','Amount (c)'],
        ['','OTHER RECIPIENT' if schedule_c else '',schedule_c],['','Total Indirect Compensation Paid:','']])
    table(c,680,[30,140,500,660],[['Service Code (b)','Name and Address (d)','Indirect Compensation (e)'],['','','']])
    finish(p,c)
    out=BytesIO();writer.write(out);return out.getvalue()


def read(content):
    coverage={}
    extract_schedule_a_broker_rows_from_document(content,'guardian.pdf',page_coverage=coverage)
    rows,proof=closed_native_roster(content,extract_pdf_layout_text_pages(content),coverage)
    return rows,proof,coverage


def test_complete_empty_fee_tables_and_empty_schedule_c_do_not_hold_verified_commission():
    content=guardian_pdf()
    rows,proof,coverage=read(content)
    assert proof is not None
    assert proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())
    assert [(r.name,r.commission_total,r.fee_total) for r in rows]==[('ALPHA ADVISORY INC','100.00','0.00')]
    assert all(v.validator!='native_printed_broker_section_totals' for r in rows for v in r.validation_results)
    assert any('empty' in e.source_text.lower() for r in rows for e in r.evidence)


def test_named_fee_and_reimbursement_remain_owned_by_their_printed_recipients():
    rows,proof,_=read(guardian_pdf(fee='20.00',fee_name='BETA BROKER LLC',
                                  reimbursement='7.00',reimbursement_name='GAMMA SERVICES INC'))
    assert proof is not None
    assert sorted((r.name,r.commission_total,r.fee_total) for r in rows)==[
        ('ALPHA ADVISORY INC','100.00','0.00'),('BETA BROKER LLC','0.00','20.00'),
        ('GAMMA SERVICES INC','0.00','7.00')]
    assert next(r for r in rows if r.name=='GAMMA SERVICES INC').payment_components[0].source_label=='One Time Reimbursement'


def test_unclear_or_unreconciled_payment_sections_remain_held():
    for content in [guardian_pdf(subtotal='101.00'),guardian_pdf(fee='20.00'),
                    guardian_pdf(schedule_c='5.00'),guardian_pdf(unassigned='Additional payment $9.00'),
                    guardian_pdf(unassigned='Additional payment $9'),
                    guardian_pdf(omit_fees=True),guardian_pdf(second_policy=True)]:
        assert read(content)[1] is None


def test_disagreement_between_physical_cell_readers_prevents_proof():
    with patch('pypdfium2.PdfTextPage.get_text_bounded',return_value='disagreement'):
        assert read(guardian_pdf())[1] is None


@pytest.mark.asyncio
async def test_stored_source_refresh_recovers_a_complete_roster_without_reviewer_approval():
    from app.models import Filing
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    content=guardian_pdf()
    sha=hashlib.sha256(content).hexdigest()
    repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='guardian.pdf',content_type='application/pdf',
        file_size=len(content),s3_key='source',package_documents=[{'document_type':'SCHEDULE_A',
        'file_name':'guardian.pdf','source_sha256':sha,'s3_key':'source'}]))
    with patch('app.services.storage.StorageService.load_pdf',return_value=content):
        updated,_=await verify_stored_schedule_a_source(repo,filing,[])
    assert updated.schedule_a_broker_roster.mode=='REPLACE'
    assert updated.schedule_a_broker_roster.reviewer_confirmation is None
    assert len(updated.schedule_a_broker_rows)==1
    assert updated.schedule_a_broker_rows[0].fee_total=='0.00'
