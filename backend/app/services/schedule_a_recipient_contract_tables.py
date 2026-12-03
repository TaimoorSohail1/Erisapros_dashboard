"""Independently read recipient-labelled commission blocks and fee tables.

Producer/contract identifiers are not recipients. A subtotal stays inside its
own named recipient block; a plan total never substitutes for that subtotal.
"""
from collections import defaultdict,Counter
from decimal import Decimal
import hashlib,json,re

from app.models import ScheduleABrokerPaymentComponent
from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_broker_roster import _key,_money,_fingerprint
from app.services.schedule_a_native_brokers import _row as _native_row,mark_section_totals

AMOUNT=r'\$?\s*(-?\d[\d,]*\.\d{2})(?!\d)'
HEADER=re.compile(r'Name\s+(?:and\s+Address\s+)?of\s+Recipient\s+of\s+(Commissions|Fees)',re.I)


def _row(name,address,*args,**kwargs):
    row=_native_row(name,address,*args,**kwargs)
    if row and len(address)==1:
        from app.services.broker_address_policy import split_flat_source_address
        parts=split_flat_source_address(address[0])
        if parts:row.address_line_1,row.address_line_2,row.city,row.state,row.zip_code=parts
    return row


def _decimal(value):
    clean=_money(value)
    return Decimal(clean) if clean is not None else None


def _cell(row,label,value,key):
    row.payment_components.append(ScheduleABrokerPaymentComponent(component_id=key,source_label=label,
        amount=value,source_page=row.source_page,source_text=row.commission_source_text or row.fee_source_text or ''))


def _finish(rows,commission,fees,*,printed_totals=True):
    if not rows or commission is None or fees is None:return []
    if (sum((_decimal(r.commission_total) for r in rows),Decimal(0))!=commission
            or sum((_decimal(r.fee_total) for r in rows),Decimal(0))!=fees):return []
    grouped=defaultdict(list)
    for row in rows:grouped[re.sub(r'\W','',row.name.casefold())].append(row)
    merged=[]
    for same_name in grouped.values():
        addresses={_key(r)[1:-2] for r in same_name if any(_key(r)[1:-2])}
        blank=[r for r in same_name if not any(_key(r)[1:-2])]
        if len(addresses)>1:
            if blank:return []  # A blank-address payment has no unique recipient.
            merged.extend(same_name);continue
        known=next((r for r in same_name if any(_key(r)[1:-2])),same_name[0]).model_copy(deep=True)
        known.commission_total=format(sum((_decimal(r.commission_total) for r in same_name),Decimal(0)),'.2f')
        known.fee_total=format(sum((_decimal(r.fee_total) for r in same_name),Decimal(0)),'.2f')
        known.payment_components=[p for r in same_name for p in r.payment_components]
        known.evidence=[e for r in same_name for e in r.evidence]
        merged.append(known)
    rows=apply_payment_policy(merged)
    if printed_totals:
        mark_section_totals(rows,str(commission),str(fees),[])
    return rows


def text_rows(pages):
    combined='\n'.join(text for _,text in pages)
    if (re.search(r'(?im)^\s*Schedule\s+C\s*(?:$|\(Form\s+5500\)|Part\s+I\s+Service)',combined)
            or re.search(r'(?:Bonus\s+Amount|Additional\s+Compensation(?:\s+Paid)?)\s*:?\s*'+AMOUNT,combined,re.I)):
        return []
    totals=[re.findall(pattern+AMOUNT,combined,re.I) for pattern in
        (r'Total\s+Commissions\s+Paid\s+On\s+Plan\s*:\s*',r'Total\s+Fees\s+Paid\s*:?[ \t]*')]
    if any(len(t)!=1 for t in totals):return []
    rows=[]
    for page,text in pages:
        headings=list(HEADER.finditer(text))
        for index,heading in enumerate(headings):
            body=text[heading.end():headings[index+1].start() if index+1<len(headings) else len(text)]
            if heading[1].casefold()=='commissions':
                start=re.search(r'Group\s+Insurance\s+Coverage',body,re.I)
                total=re.search(r'Total\s+For\s+Contract\s*:\s*'+AMOUNT,body,re.I)
                if start is None or total is None:return []
                identity=[line.strip() for line in body[:start.start()].splitlines() if line.strip()]
                identity=[re.sub(r'^\d{3,}[A-Za-z]+\d+\s*','',line).strip()
                    if not re.fullmatch(r'\d+',line) else '' for line in identity]
                identity=[line for line in identity if line and not re.fullmatch(r'Contract|Identification',line,re.I)]
                if not identity:return []
                detail=body[start.end():total.start()]
                amounts=re.findall(AMOUNT+r'\s*$',detail,re.M)
                if not amounts or sum((_decimal(v) for v in amounts),Decimal(0))!=_decimal(total[1]):return []
                row=_row(identity[0],identity[1:],format(_decimal(total[1]),'.2f'),'0.00',page,
                    heading[0]+'\n'+body[:total.end()],provider='Recipient-bound text contract subtotal')
                if row is None:return []
                _cell(row,'Commission',row.commission_total,f'page-{page}-commission-block-{index}')
                rows.append(row)
            else:
                total=re.search(r'Total\s+Fees\s+Paid\s*:?\s*'+AMOUNT,body,re.I)
                if total is None:return []
                lines=[line.strip() for line in body[:total.start()].splitlines() if line.strip()]
                if lines and lines[0].casefold()=='amount':lines=lines[1:]
                for number,line in enumerate(lines):
                    if re.fullmatch(r'Contract|Identification',line,re.I):continue
                    match=re.fullmatch(r'\S*\d\S*\s{2,}(.+?)\s{2,}'+AMOUNT,line)
                    if not match:return []
                    row=_row(match[1],[],'0.00',format(_decimal(match[2]),'.2f'),page,
                        heading[0]+'\n'+line,provider='Recipient-bound text fee cell')
                    if row is None:return []
                    _cell(row,'Fees',row.fee_total,f'page-{page}-fee-block-{index}-row-{number}')
                    rows.append(row)
    return _finish(rows,*(_decimal(t[0]) for t in totals))


def table_rows(page_tables):
    rows=[];totals=[[],[]]
    for page,tables in page_tables:
        for table_index,table in enumerate(tables):
            if not table:continue
            header=next(((i,str(cell or ''),HEADER.search(str(cell or ''))) for i,cell in enumerate(table[0])
                if HEADER.search(str(cell or ''))),None)
            for cells in table:
                joined=' '.join(str(c or '') for c in cells)
                for index,pattern in enumerate((r'Total\s+Commissions\s+Paid\s+On\s+Plan\s*:\s*',r'Total\s+Fees\s+Paid\s*:?[ \t]*')):
                    totals[index].extend(re.findall(pattern+AMOUNT,joined,re.I))
            if header is None:continue
            column,_,kind=header
            if kind[1].casefold()=='commissions':
                if len(table)<4 or len(table[1])<=column or not table[1][column]:return []
                recipient=str(table[1][column]).splitlines()
                amount_column=next((i for cells in table[2:] for i,c in enumerate(cells)
                    if re.fullmatch(r'Commissions\s+Paid',str(c or '').strip(),re.I)),None)
                if amount_column is None:return []
                subtotal=[];detail=[]
                for cells in table[3:]:
                    label=' '.join(str(c or '') for c in cells[:amount_column])
                    value=str(cells[amount_column] or '').strip() if len(cells)>amount_column else ''
                    if re.search(r'Total\s+Commissions\s+Paid\s+On\s+Plan',label,re.I):continue
                    if re.search(r'Total\s+For\s+Contract',label,re.I):subtotal.append(_decimal(value))
                    elif label.strip():detail.append(_decimal(value))
                if len(subtotal)!=1 or subtotal[0] is None or not detail or None in detail or sum(detail,Decimal(0))!=subtotal[0]:return []
                row=_row(recipient[0],recipient[1:],format(subtotal[0],'.2f'),'0.00',page,
                    json.dumps(table),provider='Physical recipient contract-table cells')
                if row is None:return []
                _cell(row,'Commission',row.commission_total,f'page-{page}-table-{table_index}-commission')
                rows.append(row)
            else:
                amount_column=next((i for i,c in enumerate(table[0]) if str(c or '').strip().casefold()=='amount'),None)
                if amount_column is None:return []
                for index,cells in enumerate(table[1:]):
                    label=' '.join(str(c or '') for c in cells[:amount_column])
                    if re.search(r'Total\s+Fees\s+Paid',label,re.I):continue
                    if len(cells)<=amount_column or len(cells)<=column or not cells[column] or _decimal(cells[amount_column]) is None:return []
                    recipient=str(cells[column]).splitlines()
                    row=_row(recipient[0],recipient[1:],'0.00',format(_decimal(cells[amount_column]),'.2f'),page,
                        json.dumps([table[0],cells]),provider='Physical recipient fee-table cells')
                    if row is None:return []
                    _cell(row,'Fees',row.fee_total,f'page-{page}-table-{table_index}-fee-{index}')
                    rows.append(row)
    if any(len(t)!=1 for t in totals):return []
    return _finish(rows,*(_decimal(t[0]) for t in totals))


def corroborated_recipient_contract_tables(content,pages,coverage):
    native=text_rows(pages)
    if not native:return [],None
    import pdfplumber
    from io import BytesIO
    with pdfplumber.open(BytesIO(content)) as document:
        if len(document.pages)!=coverage.get('page_count'):return [],None
        physical=table_rows([(i+1,p.extract_tables()) for i,p in enumerate(document.pages)])
    if not physical or Counter(_key(r) for r in native)!=Counter(_key(r) for r in physical):return [],None
    from app.services.schedule_a_closed_source import ClosedSourceProof
    return native,ClosedSourceProof(hashlib.sha256(content).hexdigest(),_fingerprint(native),
        hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
