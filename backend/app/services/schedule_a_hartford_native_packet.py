"""Close native Hartford producer tables from every physical payment column.

Each printed subtotal must equal its policy rows before the approved payment
mapping is applied. Repeated producer blocks retain separate physical cells.
"""
from collections import Counter
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import hashlib
import json
import re

from app.models import ScheduleABrokerPaymentComponent
from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_native_brokers import _row, mark_closed_roster

HEADERS=('Producer and Address','Org Code','Policy Number','Commissions Paid',
    'Fees Paid','Bonus Paid','Additional Compensation Paid')
LABELS=['Commission','Fees','Bonus Paid','Additional Compensation']
CASH=re.compile(r'\$\s*(-?\d+(?:,\d{3})*\.\d{2})(?![\d.])')
PUBLIC_LOGO=(932,926,'e87b7476da17fa3ef893b05d00319c7977afdebdbb50bf1ccbec1e667ade238c')
# Issuer cover signature, inspected in its non-payment closing position.
ISSUER_SIGNATURE=(400,93,'9723fa3d2d5512bc3c19b8bb1292bb0532f7ffb952e20c4bada6b60f07f8d0f9')


def _key(value):return re.sub(r'[^a-z]','',str(value or '').casefold())
def _flat(value):return re.sub(r'\s+',' ',str(value or '')).strip()
def _require(value,reason):
    if not value:raise ValueError(reason)


def _cash(value):
    value=str(value or '').strip()
    _require(CASH.fullmatch(value),'Unclear payment cell')
    return Decimal(CASH.fullmatch(value)[1].replace(',',''))


def producer_table(cells,contract,index,page=3):
    _require(len(cells)==3 and all(len(row)==7 for row in cells),'Incomplete producer grid')
    _require(list(map(_key,cells[0]))==list(map(_key,HEADERS)),'Unknown payment columns')
    identity,code,contracts,*columns=cells[1]
    _require(re.fullmatch(r'0?[1-9]',str(code or '').strip()),'Unclear organization code')
    policies=str(contracts or '').splitlines()
    root=re.sub(r'[^A-Z0-9]','',contract.upper())
    _require(policies and len(policies)==len(set(policies)) and all(
        re.fullmatch(r'[A-Z0-9]+(?:-[A-Z0-9]+)?',policy)
        and re.sub(r'[^A-Z0-9]','',policy).startswith(root) for policy in policies),'Competing policy allocation')
    amounts=[[_cash(value) for value in str(column or '').splitlines()] for column in columns]
    _require(all(len(values)==len(policies) for values in amounts),'Missing policy payment')
    _require(cells[2][:3]==['','','Total'],'Unclear subtotal ownership')
    totals=[_cash(value) for value in cells[2][3:]]
    _require(all(sum(values,Decimal(0))==total for values,total in zip(amounts,totals)),'Printed subtotal mismatch')
    lines=str(identity or '').splitlines()
    street=next((i for i,line in enumerate(lines) if re.match(r'^(?:\d|P\.?\s*O\.?\s*BOX\b)',line,re.I)),None)
    _require(street and street<len(lines)-1,'Missing recipient or address')
    name=_flat(' '.join(lines[:street]));address=lines[street:]
    _require(re.fullmatch(r"[A-Za-z][A-Za-z .'-]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?",address[-1]),'Incomplete recipient locality')
    quote='\n'.join(' | '.join(str(value or '') for value in row) for row in cells)
    row=_row(name,address,format(totals[0],'.2f'),format(totals[1],'.2f'),page,quote,
        provider='Independent physical Hartford producer cells')
    _require(row is not None,'Unclear producer name')
    row.organization_code=str(int(code));row.organization_code_defaulted=False
    row.printed_commission_total=format(totals[0],'.2f');row.printed_fee_total=format(totals[1],'.2f')
    row.payment_components=[ScheduleABrokerPaymentComponent(
        component_id=f'page-{page}-producer-{index}-policy-{p}-column-{column}',
        source_label=LABELS[column],amount=format(amount,'.2f'),source_page=page,source_text=quote)
        for column,values in enumerate(amounts) for p,amount in enumerate(values)]
    physical=[value for values in amounts for value in values]+totals
    return row,physical


def _premium_grid(cells,contract):
    _require(len(cells)>=3 and all(len(row)==4 for row in cells),'Incomplete premium grid')
    _require(list(map(_key,cells[0]))==list(map(_key,['Policy Number','Type of Benefit','Premium Applied','Approximate # of Lives Covered'])),'Unclear premium roles')
    _require(cells[-1][0:2]==['','Total'] and not cells[-1][3],'Unclear premium subtotal')
    premiums=[]
    for policy,benefit,amount,count in cells[1:-1]:
        if not any([policy,benefit,amount,count]):continue
        values=[str(value or '').splitlines() for value in [policy,benefit,amount,count]]
        _require(values[0] and len({len(v) for v in values})==1 and set(values[0])=={contract},'Multiple premium policies')
        _require(all(re.fullmatch(r'\d+(?:,\d{3})*',v) for v in values[3]),'Unclear covered count')
        premiums.extend(_cash(v) for v in values[2])
    total=_cash(cells[-1][2])
    _require(premiums and sum(premiums,Decimal(0))==total,'Premium subtotal mismatch')
    return premiums+[total]


def corroborated_hartford_native_packet(content,pages,coverage):
    marker='Annual Statement of Premiums and Producer Compensation'
    if len(pages)!=3 or not all(marker.casefold() in _flat(text).casefold() for _,text in pages[1:]):return [],None
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import native_source_words_agree,_PDFIUM_LOCK,ClosedSourceProof
        from app.services.schedule_a_sunlife_period import _agree_cells
        from app.services.schedule_a_pdf_source import source_page
        from app.services.schedule_a_broker_roster import _fingerprint
        from app.services.schedule_a_pdf_annotations import has_unaccounted_annotations
        _require([n for n,_ in pages]==[1,2,3],'Incomplete original packet')
        flat=[_flat(text) for _,text in pages]
        _require('Hartford' in flat[0] and 'certifies the accuracy and completeness' in flat[0]
            and 'Sincerely' in flat[0] and not CASH.search(flat[0]),'Unclear cover certification')
        packet='\n'.join(text for _,text in pages)
        cash=CASH.findall(packet)
        bare=re.findall(r'(?<![\d.])-?\d+(?:,\d{3})*\.\d+(?![\d.])',packet)
        _require(packet.count('$')==len(cash)
            and Counter(Decimal(v.replace(',','')) for v in bare)==Counter(Decimal(v.replace(',','')) for v in cash),'Unassigned or non-cent money')
        _require(not re.search(r'\b(?:commissions?|fees?|bonus|additional\s+compensation|payments?)\s*(?:paid\s*)?:?\s*-?\d+(?:,\d{3})*(?![.\d])',packet,re.I),'Unassigned integer payment')
        _require(not re.search(r'\bSchedule\s+C\b',' '.join(flat),re.I),'Separate service disclosure')
        owners=[re.findall(r'(?m)^\s*For:\s*([^\n]+)',text) for _,text in pages[1:]]
        _require(all(len(v)==1 for v in owners) and _flat(owners[0][0])==_flat(owners[1][0]),'Competing policyholder')
        periods=re.findall(r'Plan/Policy\s+Year\s*-\s*(\d{2}/\d{2}/\d{4})\s+to\s+(\d{2}/\d{2}/\d{4})',flat[1])
        _require(len(periods)==1 and datetime.strptime(periods[0][0],'%m/%d/%Y')<=datetime.strptime(periods[0][1],'%m/%d/%Y'),'Unclear policy period')
        reader=PdfReader(BytesIO(content))
        _require(len(reader.pages)==3 and not reader.trailer['/Root'].get('/AcroForm')
            and not has_unaccounted_annotations(reader.pages),'Unknown interactive source content')
        _require(native_source_words_agree(content,3),'Complete independent native words disagree')
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
            for n,page in enumerate(reader.pages):
                for picture in page.images:
                    image=picture.image.convert('RGB');key=(*image.size,hashlib.sha256(image.tobytes()).hexdigest())
                    _require(key==PUBLIC_LOGO or (n==0 and key==ISSUER_SIGNATURE),'Unknown image content')
            for n,page in enumerate(doc.pages):
                _require(all(box['bottom']<180 or (n==0 and box['top']>400 and box['bottom']<700) for box in page.images),'Unknown image placement')
            policy=source_page(doc.pages[1]);tables=policy.find_tables();tp=independent[1].get_textpage()
            try:
                identity=[t for t in tables if t.extract() and list(map(_key,t.extract()[0]))==list(map(_key,['Name of Insurance Carrier','EIN','NAIC Code','Policy Number']))]
                _require(len(identity)==1 and len(identity[0].extract())==2 and _agree_cells(identity[0],tp,policy.height),'Unclear insurer identity cells')
                insurer,ein,naic,contract=map(_flat,identity[0].extract()[1])
                _require('hartford' in insurer.casefold() and re.fullmatch(r'\d{2}-\d{7}',ein)
                    and re.fullmatch(r'\d{5}',naic) and re.fullmatch(r'[A-Z0-9]+',contract),'Invalid insurer identity')
                premium=[t for t in tables if t.extract() and _key(t.extract()[0][0])=='policynumber']
                _require(len(premium)==1 and _agree_cells(premium[0],tp,policy.height),'Unclear premium cells')
                premium_cash=_premium_grid(premium[0].extract(),contract)
                _require(Counter(Decimal(v.replace(',','')) for v in CASH.findall(pages[1][1]))==Counter(premium_cash),'Unassigned premium-page money')
            finally:tp.close()
            producer=source_page(doc.pages[2]);tp=independent[2].get_textpage();rows=[];physical=[]
            try:
                tables=[t for t in producer.find_tables() if t.extract() and _key(t.extract()[0][0])=='producerandaddress']
                _require(tables and len(re.findall(r'Producer\s+and\s+Address',pages[2][1],re.I))==len(tables),'Missing producer block')
                for i,table in enumerate(tables):
                    _require(_agree_cells(table,tp,producer.height),'Independent producer cells disagree')
                    row,cash=producer_table(table.extract(),contract,i);rows.append(row);physical.extend(cash)
                _require(Counter(Decimal(v.replace(',','')) for v in CASH.findall(pages[2][1]))==Counter(physical),'Unassigned producer-page money')
            finally:tp.close()
        rows=apply_payment_policy(rows)
        mark_closed_roster(rows,'Every producer, policy and all four payment columns agree across physical cells and complete independent native words; each printed category subtotal reconciles before bonus and additional compensation map to Fees.')
        digest=hashlib.sha256(content).hexdigest()
        _require(coverage.get('source_sha256')==digest and coverage.get('page_count')==3
            and [p.get('page') for p in coverage.get('pages',[])]==[1,2,3]
            and all(p.get('readable') for p in coverage.get('pages',[])),'Incomplete retained page coverage')
        coverage.update(source_contract=contract,source_carrier_ein=ein,source_policy_period=list(periods[0]),
            source_layout='Complete native Hartford four-column producer packet',physical_payment_cells=len(physical))
        proof=ClosedSourceProof(digest,_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
        return rows,proof
    except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError):return [],None
