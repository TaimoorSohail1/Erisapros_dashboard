"""Close complete parallel-column packets without hiding unassigned payments.

Public wording is checked separately from typed policy, recipient and amount
cells. Every original word and every recipient cell has an independent PDFium
read. Unknown page content, images, annotations or unbalanced totals remain held.
"""
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import hashlib
import json
import re

from app.services.schedule_a_parallel_category_tables import (
    RECIPIENT_HEADING, _amount, _flat, _key, _require, identity_columns, recipient_table,
)

PUBLIC_WORDS = json.loads(Path(__file__).with_name('schedule_a_parallel_public_words.json').read_text())['regions']
LOGOS = {
    (396,90,'3d48902e52b9fd1c43f788b5dbd8da20f251eb0978508a945f7180698c580850'),
    (13,13,'05c2cbaa6c3e891bd9f0a8af22885da4638cfa2fae7b9127bd745e087e2aec6a'),
    (1152,308,'7a5864a7da35b2b32b49da4c327de19c56f449ef94785f4b348509aae3f8f431'),
}
PREMIUM_LABELS = {'AD&D','CII','DHMO-CA','Dental','Health','LIFE','Long Term Disability',
    'Temporary Disability','Vision','WSTD'}
IDENTITY_HEADER = ['(b) EIN','(c) NAIC code','(d) Contract or identification number',
    '(e) Approximate number of persons covered at end of policy or contract year','Policy or contract year','']
DETAIL_HEADER = ['','','','','(f) From','(g) To']
SUMMARY_CAPTION = ('2 Insurance fees and commissions paid to agents, brokers and other persons. '
    'Enter the total fees and total commissions below and list agents, brokers and other persons '
    'individually in descending order of the amount paid in the items on the following page(s) in Part 1.')
CONTACT = 'If you have any questions please contact your MetLife Account Representative:'


def _public(value):
    # A list bullet carries no business data in the fixed public letter text.
    return _flat(str(value or '').replace('\u25cf',''))


def _public_matches(role,text):
    return _public(text) in {_public(value) for value in PUBLIC_WORDS[role]}


def _date(value):
    parsed=datetime.strptime(value,'%m/%d/%Y')
    _require(re.fullmatch(r'\d{1,2}/\d{1,2}/\d{4}',value),'Ambiguous printed date')
    return parsed


def _covers(texts,contract):
    cover,second=texts[:2]
    marker='The Employee Retirement'
    _require(cover.count(marker)==1 and cover.endswith('1 of 2'),'Incomplete cover letter')
    prefix,body=cover.split(marker)
    _require(_public_matches('cover1',marker+body[:-6]),'Unassigned cover-letter body')
    issuer='Metropolitan Life Insurance Company 501 U.S. Highway 22, 2nd Floor - West Bridgewater, NJ 08807 Sales & Broker Compensation Services '
    _require(prefix.startswith(issuer),'Unrecognized issuer metadata')
    metadata=prefix[len(issuer):]
    code=re.match(r'ACDWS('+re.escape(contract)+r'(?:xxx)?)\s+',metadata,re.I)
    _require(code,'Cover identifier does not bind the printed policy')
    metadata=metadata[code.end():]
    dated=re.match(r'([A-Za-z]+ \d{1,2}, \d{4}) ATTENTION: (.+)$',metadata)
    _require(dated and len(dated[2])<=400,'Unclear recipient metadata')
    datetime.strptime(dated[1],'%B %d, %Y')
    _require(not re.search(r'\$|\d[\d,]*\.\d{2}\b|\b(?:fees?|commissions?|compensation|payments?|unallocated)\b',dated[2],re.I),
        'Unassigned cover payment cannot become customer metadata')
    _require(second.count(CONTACT)==1,'Incomplete contact footer')
    public,tail=second.split(CONTACT)
    _require(_public_matches('cover2',public+CONTACT),'Unassigned second cover page')
    _require(re.fullmatch(r" [A-Za-z][A-Za-z .'-]{0,80}, [0-9()+ -]{7,30} or 800-ASK-4-MET "
        r'and MetLife will assist you in obtaining this information\. '
        r'(?:MetLife|SafeGuard) appreciates your business\. 2 of 2',tail),'Unassigned contact/footer text')


def _outside_words(page,tables):
    """Leave captions crossing rules visible; never mask a whole table box."""
    words=page.extract_words(x_tolerance=1,y_tolerance=2);owned=set()
    for table in tables:
        for boxes,values in zip(table.rows,table.extract()):
            for box,value in zip(boxes.cells,values):
                if not box or not _flat(value):continue
                selected=[(i,w) for i,w in enumerate(words) if box[0]-.2<=w['x0']<=w['x1']<=box[2]+.2
                    and box[1]-.2<=w['top']<=w['bottom']<=box[3]+.2]
                if _key(' '.join(w['text'] for _,w in selected))!=_key(value):continue
                _require(not any(i in owned for i,_ in selected),'Multiply assigned physical words')
                owned.update(i for i,_ in selected)
    return _flat(' '.join(w['text'] for i,w in enumerate(words) if i not in owned))


def _metadata_words(text,contract,year,printed_number):
    # Validate before substituting the source-owned metadata slots. Arbitrary
    # numbers or allocations are not erased by general numeric normalization.
    identifiers=re.findall(r'\bcdws([A-Za-z0-9]+)\b',text,re.I)
    _require(all(re.fullmatch(re.escape(contract)+r'(?:xxx)?',value,re.I) for value in identifiers),'Competing policy footer')
    text=re.sub(r'\bcdws[A-Za-z0-9]+\b','CDWS_CONTRACT',text,flags=re.I)
    for value in re.findall(r'\b\d{1,2}/\d{1,2}/\d{4}\b',text):_date(value)
    text=re.sub(r'\b\d{1,2}/\d{1,2}/\d{4}\b','DATE',text)
    text=re.sub(r'\b'+re.escape(year)+r'\b','YEAR',text)
    # These are official form page numbers, not PDF ordinals. Nonexperience
    # packets omit the pension page 3 and may have unnumbered recipient pages.
    # Every physical PDF page is covered independently by the enclosing loop.
    printed=re.findall(r'\bPage (\d+)\b',text)
    _require(len(printed)<=1 and all(int(value)==printed_number for value in printed),'Unexpected official form page number')
    return re.sub(r'\bPage \d+\b','Page NUMBER',text)


def _front(tables,text):
    _require(len(tables)==3,'Unexpected Part I tables')
    plan,identity,summary=[table.extract() for table in tables]
    _require(len(plan)==3 and all(len(row)==3 for row in plan),'Incomplete plan identity grid')
    plan_name=_flat(plan[0][0]);plan_number=_flat(plan[0][1])
    _require(plan_name.startswith('A Name of plan') and plan_number.startswith('B Three digit plan number') and not plan[0][2],
        'Unassigned plan header')
    name_value=plan_name.removeprefix('A Name of plan').strip()
    number_value=plan_number.removeprefix('B Three digit plan number').strip()
    _require((not number_value or re.fullmatch(r'\d{3}',number_value)) and len(name_value)<=200
        and not re.search(r'\$|\b(?:unallocated|fees?|commissions?|payments?)\b',name_value,re.I),'Unassigned plan-header value')
    prefix="C Plan sponsor's name as shown on line 2a of Form 5500"
    sponsor=_flat(plan[1][0])
    _require(sponsor.startswith(prefix) and _flat(plan[1][1])=='D Employer Identification Number'
        and not plan[1][2] and list(map(_flat,plan[2]))==['Part I','',''],'Unassigned plan metadata')
    name=sponsor[len(prefix):].strip()
    _require(name and len(name)<=200 and not re.search(r'\$|\b(?:unallocated|fees?|commissions?|payments?)\b',name,re.I),'Unassigned compensation in plan name')
    _require(len(identity)==4 and all(len(row)==6 for row in identity),'Incomplete policy identity grid')
    _require(list(map(_flat,identity[0]))==IDENTITY_HEADER and list(map(_flat,identity[1]))==DETAIL_HEADER,'Competing identity roles')
    _require(_key(identity[3][0])==_key(SUMMARY_CAPTION) and not any(identity[3][1:]),'Unassigned identity-grid caption')
    ein,naic,contract,persons,start,end=map(_flat,identity[2])
    _require(re.fullmatch(r'\d{2}-\d{7}',ein) and re.fullmatch(r'\d{5}',naic)
        and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/-]{0,39}',contract)
        and re.fullmatch(r'\d+',persons),'Unclear printed identity')
    _require(_date(start)<=_date(end),'Reversed printed policy dates')
    fiscal=re.findall(r'fiscal plan year beginning (\d{2}/\d{2}/\d{4}) , and ending (\d{2}/\d{2}/\d{4})',text)
    _require(fiscal==[(start,end)],'Competing printed policy period')
    years=set(re.findall(r'Schedule A \(Form 5500\) (\d{4})',text))
    _require(len(years)==1,'Missing report-year footer')
    _require(len(summary)==2 and all(len(row)==2 for row in summary)
        and list(map(_flat,summary[0]))==['Total amount of commissions paid','Total Fees Paid / amount'],'Incomplete printed totals')
    return {'contract':contract,'ein':ein,'naic':naic,'persons':persons,'dates':[start,end],
        'year':years.pop(),'totals':[_amount(value) for value in summary[1]]}


def _closing(tables):
    premium=[]
    for table in tables:
        values=table.extract()
        if len(values[0])==1:
            _require(all(_flat(cell) in {'','X'} for row in values for cell in row),'Unassigned checkbox-cell content')
        else:
            _require(list(map(_flat,values[0]))==['Coverage','Amount'],'Unexpected closing-page grid')
            premium.append(values)
    _require(len(premium)==1,'Missing or competing premium tables')
    values=premium[0]
    _require(len(values)>=4 and all(len(row)==2 for row in values),'Incomplete premium table')
    _require(not _flat(values[-1][0]) and not _flat(values[-1][1]) and not _flat(values[-2][0]),'Retention amount is not an empty source cell')
    amounts=[]
    for label,value in values[1:-2]:
        _require(_flat(label) in PREMIUM_LABELS,'Unassigned premium coverage role')
        amount=_amount(value);_require(amount>=0,'Unclear premium adjustment');amounts.append(amount)
    _require(amounts and sum(amounts,Decimal(0))==_amount(values[-2][1]),'Premium totals do not reconcile')


def _read_cells(table,textpage,height,*,recipient=False):
    for row_number,(boxes,values) in enumerate(zip(table.rows,table.extract())):
        if recipient and row_number==1:continue  # Independently owned labelled identity columns.
        for box,value in zip(boxes.cells,values):
            if box is None:
                _require(not value,'Unassigned merged-cell content');continue
            x0,top,x1,bottom=box
            actual=textpage.get_text_bounded(x0+.05,height-bottom+.05,x1-.05,height-top-.05)
            _require(_key(value)==_key(actual),'Independent physical cell disagrees')


def corroborated_parallel_packet(content,pages,coverage):
    """Return proof only after all source pages, recipients and totals close."""
    if len(pages)<5 or not any('Sales & Broker Compensation Services' in _flat(text) for _,text in pages[:1]):return [],None
    try:
        _require([n for n,_ in pages]==list(range(1,len(pages)+1))
            and len(pages)==coverage.get('page_count') and len(coverage.get('pages',[]))==len(pages)
            and all(p.get('readable') for p in coverage['pages']),'Incomplete source coverage')
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK,ClosedSourceProof,native_source_words_agree
        from app.services.schedule_a_pdf_source import source_page
        from app.services.schedule_a_broker_roster import _fingerprint
        from app.services.schedule_a_native_brokers import mark_closed_roster,mark_payment_columns,mark_section_totals
        from app.services.broker_payment_policy import apply_payment_policy
        native=PdfReader(BytesIO(content));root=native.trailer['/Root']
        _require(not root.get('/AcroForm') and not root.get('/OCProperties')
            and not (root.get('/Names') or {}).get('/EmbeddedFiles'),'Unaccounted embedded content')
        for page in native.pages:
            _require(not page.get('/Annots'),'Unaccounted annotation')
            for image in page.images:
                pixels=image.image.convert('RGB')
                _require((*pixels.size,hashlib.sha256(pixels.tobytes()).hexdigest()) in LOGOS,'Unaccounted image')
        _require(native_source_words_agree(content,len(pages)),'Independent full-document words disagree')
        blocks=[]
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as geometry,pdfium.PdfDocument(content) as independent:
            _require(len(geometry.pages)==len(independent)==len(pages),'Source page count changed')
            physical=[source_page(p) for p in geometry.pages]
            texts=[_flat(' '.join(w['text'] for w in p.extract_words(x_tolerance=1,y_tolerance=2))) for p in physical]
            tables=[p.find_tables() for p in physical]
            _require(not tables[0] and not tables[1],'Unassigned cover table')
            metadata=_front(tables[2],texts[2]);_covers(texts,metadata['contract'])
            outside=_metadata_words(_outside_words(physical[2],tables[2]),metadata['contract'],metadata['year'],None)
            _require(_public_matches('front',outside),'Unassigned Part I content')
            carrier=re.findall(r'\(a\) Name of insurance carrier (.+?) Totals \* For Paperwork',outside)
            _require(len(carrier)==1 and 2<=len(carrier[0])<=70,'Unclear labelled insurer name')
            metadata['carrier']=carrier[0]
            for index in range(2,len(pages)):
                page=independent[index];textpage=page.get_textpage();height=page.get_height()
                try:
                    if index==2:
                        # Filled policy roles and totals must agree cell by cell.
                        _read_cells(tables[index][1],textpage,height)
                        _read_cells(tables[index][2],textpage,height)
                    elif index==len(pages)-1:
                        _closing(tables[index])
                        outside=_metadata_words(_outside_words(physical[index],tables[index]),metadata['contract'],metadata['year'],4)
                        _require(outside.count('Footnote(s)')==1,'Missing closing footer')
                        body,notes=outside.split('Footnote(s)')
                        notes=notes.replace('The commissions and fees reported on page 2 have been aggregated at a total coverage level.','')
                        _require(_public_matches('closing_body',body) and _public_matches('footnote',notes),'Unassigned closing payment or note')
                    else:
                        _require(tables[index],'Missing recipient continuation table')
                        for number,table in enumerate(tables[index]):
                            values=table.extract()
                            _require(_key(values[0][0])==_key(RECIPIENT_HEADING),'Unassigned payment-page table')
                            identity=identity_columns(physical[index],table.rows[1].cells[0],textpage,height)
                            block=recipient_table(values,identity,page=index+1,table_number=number)
                            _read_cells(table,textpage,height,recipient=True);blocks.append(block)
                        outside=_metadata_words(_outside_words(physical[index],tables[index]),metadata['contract'],metadata['year'],2)
                        _require(_public_matches('payment_footer',outside),'Unassigned continuation payment or text')
                finally:textpage.close();page.close()
        _require(blocks,'No complete recipient list')
        _require([sum((getattr(b,attr) for b in blocks),Decimal(0)) for attr in ('commission','fees')]==metadata['totals'],'Printed section totals do not reconcile')
        rows=[b.row for b in blocks]
        mark_section_totals(rows,*(str(v) for v in metadata['totals']),[])
        for row in rows:mark_payment_columns(row)
        rows=apply_payment_policy(rows)
        mark_closed_roster(rows,'Every physical recipient, payment column and subtotal agrees across two native engines; the complete packet contains only typed source cells and recognized public wording. All recipient and printed category totals reconcile before the client payment mapping.')
        coverage.update(source_contract=metadata['contract'],source_carrier_ein=metadata['ein'],
            source_carrier_name=metadata['carrier'],source_naic=metadata['naic'],source_persons_covered=metadata['persons'],
            source_policy_period=metadata['dates'],source_layout='Complete parallel commission/fee packet',
            physical_recipient_tables=len(blocks),physical_payment_cells=sum(len(r.payment_components) for r in rows))
        return rows,ClosedSourceProof(hashlib.sha256(content).hexdigest(),_fingerprint(rows),
            hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
    except Exception:
        return [],None
