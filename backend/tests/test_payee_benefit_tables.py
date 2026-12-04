"""Exercise carried, ruled benefit rows through original PDF verification."""
from io import BytesIO
import asyncio,hashlib
from unittest.mock import patch
import pytest

HEADER=['(A) Name & Address of\nAgents or Brokers to\nwhom Commissions\nor Fees Paid','Base Plan','# Covered','Total\nPremiums',
    '(B) Amount of\nCommissions\nPaid','Fees Paid\n(C) Amount\n/ (D)\nPurpose','(E) Org\nCode']
ORG1='3 - Ins\nAgent or\nBroker\n1264826'
ORG2='3 - Ins\nAgent or\nBroker\n1183053'

def source(problem=None):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
    output=BytesIO();writer=PdfWriter();commands=[]
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
    font_ref=writer._add_object(font)
    def next_page():
        page=writer.add_blank_page(width=612,height=792)
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font_ref})})
        stream=DecodedStreamObject();stream.set_data('\n'.join(commands).encode())
        page[NameObject('/Contents')]=writer._add_object(stream);commands.clear()
    def text(value,x,y,size=7):
        value=value.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
        commands.append(f'BT /F1 {size} Tf {x} {y} Td ({value}) Tj ET')
    def line(text,y):
        value=text.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
        commands.append(f'BT /F1 8 Tf 30 {y} Td ({value}) Tj ET')
    def table(rows,widths,top,heights):
        xs=[30];ys=[top]
        for width in widths:xs.append(xs[-1]+width)
        for height in heights:ys.append(ys[-1]-height)
        for x in xs:commands.append(f'{x} {ys[-1]} m {x} {ys[0]} l S')
        for y in ys:commands.append(f'{xs[0]} {y} m {xs[-1]} {y} l S')
        for row,y in zip(rows,ys):
            for value,x in zip(row,xs):
                for index,part in enumerate(value.splitlines()):text(part,x+3,y-10-index*8)
    line('Group Number: POLICY42',760);line('Group Name: Example Welfare Plan',748)
    line('Plan Start Date - Plan End Date: 2025-04-01-2026-03-31',736)
    line('Schedule A (Form5500)Worksheet',720);line('Section 1: Coverage',702)
    line('(A) Name of Insurance Carrier: EXAMPLE INSURANCE COMPANY  (B) EIN: 12-3456789  (C) NAIC Code: 12345',688)
    line('(D) Contract or ID Number: POLICY42  Approx. no. of Persons cov. At End of Policy Year  Total (E) 7',674)
    line('(E) Policy or Contract Year (F) From (F) 2025-04-01 (G) To (G) 2026-03-31',660)
    line('Section 2: Insurance Fee and Commissions Information',642)
    table([['','(A) Commissions Paid','(B) Fees Paid'],['Total (from below)','30.00','11.00']],[150,200,200],630,[20,20])
    line('Section 3: Persons Receiving Commissions and Fees',575)
    first=[HEADER,
        ['Payee: First Broker LLC -\nAddr1: 1 Main Street\nCSZ: Boston MA 02110','Basic Life','3','100.00','', '3 Service\nFee\n10.00\n4*Bonus\n1.00',ORG1],
        ['','Vision','4','200.00','','3 Service\nFee\n0.00\n4*Bonus\n0.00',ORG1],
        ['Totals','','0','300.00','0.00','11.00',''],
        ['Payee: Second Broker LLC -\nAddr1: 2 Other Street','Basic Life','3','100.00','10.00','3 Service\nFee\n4*Bonus',ORG2]]
    second=[['CSZ: New York NY\n10001','','','','','',''],
        ['','Vision','4','200.00','20.00','3 Service\nFee\n4*Bonus',ORG2],
        ['Totals','','0','300.00','30.00','0.00','']]
    if problem=='duplicate_cell':second.insert(2,['','Vision','4','200.00','20.00','3 Service\nFee\n4*Bonus',ORG2])
    if problem=='wrong_total':second[-1][4]='31.00'
    if problem=='unowned':first[1][0]=''
    if problem=='placeholder_name':first[1][0]=first[1][0].replace('First Broker LLC','N/A')
    if problem=='mixed_id':first[2][-1]=ORG2
    if problem=='different_code':first[2][-1]=ORG1.replace('3 - Ins','4 - Ins')
    if problem=='unknown_fee':first[1][5]='Unclassified\n11.00'
    if problem=='extra_fee':first[1][5]+='\n5.00'
    if problem=='unknown_continuation':second[0][0]='An unassigned recipient'
    if problem=='missing_totals':second=second[:-1]
    if problem=='other_premium':second[1][3]='201.00'
    table(first,[130,70,60,60,80,80,70],560,[65,80,70,22,70])
    next_page();table(second,[130,70,60,60,80,80,70],750,[35]+[70]*(len(second)-2)+[22])
    line('Base and additional compensation are reported in the labelled table above.',300)
    next_page();line('Section 8: Benefit and Contract Type',750)
    line('(A) [X] Health (C) [X] Vision (D) [X] Life Ins.',735)
    line('Section 10: Non-Experience Rated Contracts',700)
    line('(A) Total Premiums Paid to Carrier 300.00',680)
    if problem=='unallocated_money':line('Unallocated compensation 5.00',660)
    if problem=='unallocated_integer':line('Unallocated compensation 5',660)
    if problem=='additional_integer':line('Additional compensation paid: 5',660)
    if problem=='unknown_section':line('Section 4: Other payments 5',660)
    next_page();writer.write(output);return output.getvalue()

def test_stored_ruled_benefit_rows_recover_commission_columns_and_explicit_codes():
    from app.models import Filing,ScheduleABrokerRow,FTWilliamsReview,ExtractedField,ExtractedFieldStatus,FormType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=source();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='First Broker LLC',commission_total='0',fee_total='11',organization_code='1264826'),
                ScheduleABrokerRow(name='Second Broker LLC',commission_total='10',fee_total='20',organization_code='1183053')]))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='3c. Amount of Fees',normalized_field_name='fees',
            mapped_rule_key='schedule_a_part_i_3c_amount_of_fees',value='11',status=ExtractedFieldStatus.EDITED,form_type=FormType.SCHEDULE_A)])
        protected=fields[0].model_dump(mode='json')
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2));receipt=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert saved.schedule_a_broker_roster is not None and saved.schedule_a_broker_roster.mode=='REPLACE'
        assert [(r.name,r.commission_total,r.fee_total,r.organization_code) for r in saved.schedule_a_broker_rows]==[
            ('First Broker LLC','0.00','11.00','3'),('Second Broker LLC','30.00','0.00','3')]
        assert sum(len(r.payment_components) for r in saved.schedule_a_broker_rows)==6
        assert after[0].model_dump(mode='json')==protected
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==receipt
    asyncio.run(run())

@pytest.mark.parametrize('problem',['duplicate_cell','wrong_total','unowned','mixed_id','different_code','unknown_fee','extra_fee',
    'unknown_continuation','missing_totals','other_premium','unallocated_money','unallocated_integer','additional_integer','unknown_section','placeholder_name'])
def test_ambiguous_continuations_and_unreconciled_cells_do_not_close(problem):
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_payee_benefit_tables import corroborated_payee_benefit_tables
    content=source(problem);pages=extract_pdf_layout_text_pages(content)
    coverage={'page_count':len(pages),'pages':_broker_page_coverage(pages)}
    assert corroborated_payee_benefit_tables(content,pages,coverage)==([],None)


def test_both_whole_words_and_independent_payment_cells_must_agree():
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_payee_benefit_tables import corroborated_payee_benefit_tables
    content=source();pages=extract_pdf_layout_text_pages(content)
    coverage={'page_count':len(pages),'pages':_broker_page_coverage(pages)}
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=False):
        assert corroborated_payee_benefit_tables(content,pages,coverage)==([],None)
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=True),patch('pypdfium2.PdfTextPage.get_text_bounded',return_value='different source cell'):
        assert corroborated_payee_benefit_tables(content,pages,coverage)==([],None)


@pytest.mark.parametrize('location',['header','payment','continuation'])
def test_only_artwork_above_the_initial_source_sections_is_nonpayment(location):
    from pypdf import PdfReader,PdfWriter
    from pypdf.generic import DictionaryObject,NameObject,NumberObject,DecodedStreamObject
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_payee_benefit_tables import corroborated_payee_benefit_tables
    writer=PdfWriter()
    for page in PdfReader(BytesIO(source())).pages:writer.add_page(page)
    target=writer.pages[1 if location=='continuation' else 0]
    image=DecodedStreamObject();image.set_data(bytes([20,20,20]));image.update({NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Image'),
        NameObject('/Width'):NumberObject(1),NameObject('/Height'):NumberObject(1),NameObject('/ColorSpace'):NameObject('/DeviceRGB'),NameObject('/BitsPerComponent'):NumberObject(8)})
    target['/Resources'][NameObject('/XObject')]=DictionaryObject({NameObject('/Art'):writer._add_object(image)})
    y=765 if location=='header' else 500
    stream=DecodedStreamObject();stream.set_data(target.get_contents().get_data()+f'\nq 10 0 0 10 580 {y} cm /Art Do Q'.encode())
    target[NameObject('/Contents')]=writer._add_object(stream);output=BytesIO();writer.write(output);content=output.getvalue()
    pages=extract_pdf_layout_text_pages(content);coverage={'page_count':len(pages),'pages':_broker_page_coverage(pages)}
    rows,proof=corroborated_payee_benefit_tables(content,pages,coverage)
    assert (proof is not None)==(location=='header')


def test_optimized_python_cannot_disable_source_reconciliation(tmp_path):
    import os,subprocess,sys
    from pathlib import Path
    good=tmp_path/'complete.pdf';bad=tmp_path/'disputed.pdf'
    good.write_bytes(source());bad.write_bytes(source('wrong_total'))
    script='''import sys
from pathlib import Path
from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
from app.services.schedule_a_payee_benefit_tables import corroborated_payee_benefit_tables
for path,expected in [(sys.argv[1],True),(sys.argv[2],False)]:
 content=Path(path).read_bytes();pages=extract_pdf_layout_text_pages(content)
 rows,proof=corroborated_payee_benefit_tables(content,pages,{'page_count':len(pages),'pages':_broker_page_coverage(pages)})
 if bool(rows and proof)!=expected:raise SystemExit(1)
'''
    env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parents[1])+os.pathsep+os.environ.get('PYTHONPATH','')}
    result=subprocess.run([sys.executable,'-O','-c',script,str(good),str(bad)],env=env,capture_output=True,text=True)
    assert result.returncode==0,result.stderr
