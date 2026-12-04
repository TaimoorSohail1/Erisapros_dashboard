"""Generate complete, public-wording packets; exercise real PDF closure."""
from io import BytesIO
from textwrap import wrap
import pytest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject

from app.services.schedule_a_parallel_packet import PUBLIC_WORDS, CONTACT, IDENTITY_HEADER, SUMMARY_CAPTION, corroborated_parallel_packet
from app.services.schedule_a_closed_source import proof_matches
from app.services.extractor import extract_pdf_layout_text_pages

class Canvas:
    """Small deterministic PDF writer using the existing application dependency."""
    def __init__(self,output):
        self.output=output;self.writer=PdfWriter();self.commands=[];self.size=7
        self.font=self.writer._add_object(DictionaryObject({NameObject('/Type'):NameObject('/Font'),
            NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica'),
            NameObject('/Encoding'):NameObject('/WinAnsiEncoding')}))
    def setFont(self,name,size):self.size=size
    def drawString(self,x,y,value):
        encoded=value.encode('cp1252').hex()
        self.commands.append(f'BT /F1 {self.size} Tf {x} {y} Td <{encoded}> Tj ET')
    def showPage(self):
        page=self.writer.add_blank_page(width=612,height=792)
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):self.font})})
        stream=DecodedStreamObject();stream.set_data(('\n'.join(self.commands)+'\n').encode('ascii'))
        page[NameObject('/Contents')]=self.writer._add_object(stream);self.commands=[]
    def save(self):
        if self.commands:self.showPage()
        self.writer.write(self.output)


def text(c,value,*,y=750):
    c.setFont('Helvetica',7)
    for line in wrap(value.replace('\u25cf',''),110,break_long_words=False):
        c.drawString(50,y,line);y-=8


def table(c,values,widths,heights,y,spans=()):
    xs=[50];ys=[y+sum(heights)]
    for width in widths:xs.append(xs[-1]+width)
    for height in heights:ys.append(ys[-1]-height)
    starts={a:b for a,b in spans};covered=set()
    for (left,top),(right,bottom) in spans:
        covered.update((col,row) for row in range(top,bottom+1) for col in range(left,right+1) if (col,row)!=(left,top))
    c.setFont('Helvetica',6)
    for row,items in enumerate(values):
        for col,value in enumerate(items):
            if (col,row) in covered:continue
            right,bottom=starts.get((col,row),(col,row))
            width=xs[right+1]-xs[col];height=ys[row]-ys[bottom+1]
            c.commands.append(f'{xs[col]} {ys[bottom+1]} {width} {height} re S')
            lines=[part for line in str(value or '').splitlines() for part in wrap(line,max(2,int((width-6)/3)),break_long_words=False)]
            for number,line in enumerate(lines):c.drawString(xs[col]+3,ys[row]-8-number*7,line)


def packet(*,wrong_total=False,extra_payment=False,unknown_purpose=False,negative_fee=False,wrong_footer=False,missing_payment=False,safeguard=False):
    out=BytesIO();c=Canvas(out)
    public=PUBLIC_WORDS['cover1'][0]
    header=('Metropolitan Life Insurance Company 501 U.S. Highway 22, 2nd Floor - West Bridgewater, NJ 08807 '
        'Sales & Broker Compensation Services ACDWSVSTD123 January 1, 2026 ATTENTION: '
        'EXAMPLE PERSON EXAMPLE CLIENT 42 MAIN ST BOSTON MA 02129 ')
    text(c,header+public+' 1 of 2');c.showPage()
    contact=(' EXAMPLE CONTACT, (123) 456-7890 or 800-ASK-4-MET and MetLife will assist you in obtaining this information. '
        'MetLife appreciates your business. 2 of 2')
    text(c,PUBLIC_WORDS['cover2'][0]+contact);c.showPage()
    front=PUBLIC_WORDS['front'][2 if safeguard else 0].replace('CDWS_CONTRACT','cdwsVSTD123').replace('YEAR','2025')
    front=front.replace('DATE','03/01/2025',1).replace('DATE','02/28/2026',1)
    text(c,front)
    plan=[['A Name of plan','B Three digit\nplan number',''],
        ["C Plan sponsor's name as shown on line 2a of Form 5500\nEXAMPLE CLIENT",'D Employer Identification Number',''],['Part I','','']]
    table(c,plan,[300,110,90],[20,32,14],520,[((1,1),(2,1)),((0,2),(2,2))])
    identity=[IDENTITY_HEADER,['','','','','(f) From','(g) To'],
        ['13-5581829','65978','VSTD123','313','03/01/2025','02/28/2026'],[SUMMARY_CAPTION,'','','','','']]
    spans=[((i,0),(i,1)) for i in range(4)]+[((4,0),(5,0)),((0,3),(5,3))]
    table(c,identity,[70,50,90,140,75,75],[58,16,20,42],310,spans)
    fee='-26' if negative_fee else '26'
    table(c,[['Total amount of commissions paid','Total Fees Paid / amount'],['18' if wrong_total else '17',fee]],
        [250,250],[22,18],215)
    c.showPage()
    footer=PUBLIC_WORDS['payment_footer'][0].replace('CDWS_CONTRACT','cdwsOTHER' if wrong_footer else 'cdwsVSTD123').replace('YEAR','2025').replace('NUMBER','2')
    text(c,footer)
    if not missing_payment:
        purpose='Commissions and Fees' if unknown_purpose else 'Supplemental Compensation'
        values=[['(a) Name and address of the agents, brokers or other persons to whom commissions or fees were paid','','','','','','',''],
            ['','','','','','','',''],['Commissions Paid','','','','Fees Paid','','','Organization code'],
            ['Coverage','Amount','Purpose','','Coverage','Amount','Purpose',''],
            ['Health','17','Base Commissions','','Health',fee,purpose,'03'],['','17','Sub-total','','',fee,'Sub-total','']]
        heights=[25,40,20,20,28,20]
        table(c,values,[70,45,115,5,70,45,100,50],heights,400,
            [((0,0),(7,0)),((0,1),(7,1)),((0,2),(3,2)),((4,2),(6,2)),((7,2),(7,3))])
        top=400+sum(heights)
        c.setFont('Helvetica',7)
        for x,label,value in [(54,'Name:','EXAMPLE BROKER LLC')]:
            c.drawString(x,top-40,label);c.drawString(x+32,top-40,value)
        for x,label,value,offset in [(54,'Address:','42 MAIN ST',32),(270,'City:','ARLINGTON HEIGHTS',18),
            (415,'ST:','IL',12),(455,'ZIP:','60006',18)]:
            c.drawString(x,top-56,label);c.drawString(x+offset,top-56,value)
    c.showPage()
    body=PUBLIC_WORDS['closing_body'][0].replace('CDWS_CONTRACT','cdwsVSTD123').replace('YEAR','2025').replace('NUMBER','4')
    text(c,body)
    table(c,[['Coverage','Amount'],['Health','1000'],['','1000'],['','']],[300,200],[20,20,20,20],400)
    text(c,'Footnote(s) '+PUBLIC_WORDS['footnote'][0]+(' Unallocated commission $100' if extra_payment else ''),y=320)
    c.save();return out.getvalue()


def read(content):
    pages=extract_pdf_layout_text_pages(content)
    coverage={'page_count':len(pages),'pages':[{'page':n,'readable':bool(t.strip())} for n,t in pages]}
    rows,proof=corroborated_parallel_packet(content,pages,coverage)
    return rows,proof,coverage


def test_real_pdf_closure_accounts_for_whole_packet_and_every_payment_cell():
    import hashlib
    content=packet();rows,proof,coverage=read(content)
    assert proof is not None and proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())
    assert len(rows)==1
    assert rows[0].commission_total=='17.00' and rows[0].fee_total=='26.00'
    assert rows[0].organization_code=='3'
    assert len(rows[0].payment_components)==2
    assert coverage['source_contract']=='VSTD123'


@pytest.mark.parametrize('fault',['wrong_total','extra_payment','unknown_purpose','wrong_footer','missing_payment'])
def test_unbalanced_unknown_or_missing_source_content_remains_unapproved(fault):
    rows,proof,_=read(packet(**{fault:True}))
    assert rows==[] and proof is None


def test_signed_source_adjustment_keeps_its_own_recipient_and_category():
    rows,proof,_=read(packet(negative_fee=True))
    assert proof is not None and rows[0].fee_total=='-26.00'


def test_an_independent_reader_disagreement_cannot_be_approved(monkeypatch):
    monkeypatch.setattr('app.services.schedule_a_closed_source.native_source_words_agree',lambda *a:False)
    assert read(packet())[1] is None


@pytest.mark.parametrize('mutation',['missing_cover','missing_closing','extra_page','annotation','unknown_image'])
def test_incomplete_or_unaccounted_pdf_surfaces_remain_unapproved(mutation):
    from pypdf import PdfReader
    from pypdf.generic import NumberObject
    from pypdf.annotations import Text
    source=PdfReader(BytesIO(packet()));writer=PdfWriter()
    for index,page in enumerate(source.pages):
        if mutation=='missing_cover' and index==1:continue
        if mutation=='missing_closing' and index==len(source.pages)-1:continue
        writer.add_page(page)
    if mutation=='extra_page':writer.add_blank_page(width=612,height=792)
    if mutation=='annotation':writer.add_annotation(3,Text(rect=(50,50,100,100),text='Additional fee $100'))
    if mutation=='unknown_image':
        image=DecodedStreamObject();image.set_data(bytes([255,0,0]))
        image.update({NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Image'),
            NameObject('/ColorSpace'):NameObject('/DeviceRGB'),NameObject('/Width'):NumberObject(1),
            NameObject('/Height'):NumberObject(1),NameObject('/BitsPerComponent'):NumberObject(8)})
        writer.pages[3]['/Resources'][NameObject('/XObject')]=DictionaryObject({NameObject('/Im0'):writer._add_object(image)})
    output=BytesIO();writer.write(output)
    assert read(output.getvalue())[1] is None


@pytest.mark.asyncio
async def test_normal_stored_source_path_repairs_roster_without_inventing_approval():
    import hashlib
    from unittest.mock import patch,AsyncMock
    from app.models import Filing,ExtractedField,FormType,ScheduleABrokerRow
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    content=packet();sha=hashlib.sha256(content).hexdigest();repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='metlife.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
        package_documents=[{'document_type':'SCHEDULE_A','file_name':'metlife.pdf','source_sha256':sha,'s3_key':'original'}],
        schedule_a_broker_rows=[ScheduleABrokerRow(name='STALE BROKER',commission_total='999',fee_total='0')]))
    fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name=key,normalized_field_name=key,
        mapped_rule_key='schedule_a_part_i_'+key,form_type=FormType.SCHEDULE_A,value=value,proposed_value=value)
        for key,value in [('1b_insurance_carrier_ein','13-5581829'),('1d_contract_policy_number','VSTD123')]])
    with patch('app.services.storage.StorageService.load_pdf',return_value=content),\
            patch('app.services.ftwilliams.FTWilliamsService.send_xml',new=AsyncMock(side_effect=AssertionError('No vendor transport'))) as send:
        saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
    send.assert_not_awaited()
    assert saved.package_documents==filing.package_documents
    assert saved.schedule_a_broker_roster.mode=='REPLACE'
    assert saved.schedule_a_broker_roster.reviewer_confirmation is None
    assert [(r.name,r.commission_total,r.fee_total) for r in saved.schedule_a_broker_rows]==[('EXAMPLE BROKER LLC','17.00','26.00')]


@pytest.mark.asyncio
async def test_existing_reviewer_confirmation_is_preserved():
    import hashlib
    from unittest.mock import patch
    from app.models import Filing,ScheduleABrokerRow,ScheduleABrokerRosterReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    content=packet();sha=hashlib.sha256(content).hexdigest();repo=MemoryRepository()
    approved=ScheduleABrokerRow(name='CLIENT CONFIRMED BROKER',commission_total='999',fee_total='0')
    filing=await repo.create_filing(Filing(file_name='metlife.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
        package_documents=[{'document_type':'SCHEDULE_A','file_name':'metlife.pdf','source_sha256':sha,'s3_key':'original'}],
        schedule_a_broker_rows=[approved],schedule_a_broker_roster=ScheduleABrokerRosterReview(
            mode='REPLACE',reviewer_confirmation={'reviewer':'client','confirmed':True})))
    before=filing.model_dump(mode='json')
    with patch('app.services.storage.StorageService.load_pdf',side_effect=AssertionError('Approved roster must not be replaced')) as load:
        saved,_=await verify_stored_schedule_a_source(repo,filing,[])
    load.assert_not_called()
    assert saved.model_dump(mode='json')==before
