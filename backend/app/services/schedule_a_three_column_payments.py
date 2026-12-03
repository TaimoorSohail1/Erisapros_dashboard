"""Read physical compensation columns and apply the approved outbound buckets.

The third printed column remains separate source evidence. The client rule
maps its confirmed compensation to Fees without requiring another decision.
"""
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
import re

from app.models import (ExtractionValidationResult, NormalizedExtractionField,
    ScheduleABrokerMoneyRow, ScheduleABrokerPaymentComponent, ScheduleABrokerRosterReview, ScheduleABrokerRow, SourceEvidence)
from app.services.broker_payment_policy import apply_payment_policy, VERSION

_CASH = re.compile(r'(?<![\w.,])(?:(?:[-+]\s*)?\$?\s*(?:\d[\d,]*)?\.\s*\d{2}(?![\d.])|0{1,2}(?![\w.,]))')
_END = re.compile(r'(?im)^\s*\d+[.)]?\s*(?:COVERAGE\s*/?\s*BENEFITS|NON[- ]?PARTICIPATING|EXPERIENCE[- ]?RATED)')
_CATEGORY = 'ADDITIONAL_COMPENSATION'


@dataclass
class CompensationGrid:
    rows: list
    additional: list
    complete: bool
    reason: str = ''
    cells: list = field(default_factory=list)


def read_compensation_grid(pages):
    """No guessed columns: every currency-bearing recipient line has 3 cells."""
    from app.services.extractor import _columnar_broker_address
    rows, additional, cells = [], [], []
    combined=''; offsets=[]
    for page,text in pages:
        offsets.append((len(combined),page));combined+=text+'\n'
    headers=[]
    possible=list(re.finditer(r'NAME\s+AND\s+ADDRESS\s+OF\b',combined,re.I))
    for index,candidate in enumerate(possible):
        limit=min(candidate.end()+400,possible[index+1].start() if index+1<len(possible) else len(combined))
        heading=combined[candidate.start():limit]
        if (all(re.search(r'\b'+word+r'\b',heading,re.I) for word in ('SALES','COMMISSION','FEES','ADDITIONAL','COMPENSATION'))
                and not re.search(r'\bBONUS(?:ES)?\b',heading,re.I)):
            headers.append(candidate)
    if not headers:return None
    header=headers[0]
    body=combined[header.start():];end=_END.search(body)
    complete=bool(end) and len(headers)==1
    for _,text in pages:
        if (re.search(r'SUPPLEMENTAL\s+COMPENSATION\s+DATA',text,re.I)
                and not re.search(r'No\s+Additional\s+Compensation',text,re.I)):
            complete=False  # A separate positive/unknown disclosure is not zero.
    if end:
        body=body[:end.start()]
    literal_lines=body.splitlines();literal_offsets=[];offset=header.start()
    for line in literal_lines:literal_offsets.append(offset);offset+=len(line)+1
    entries=[];index=0
    while index<len(literal_lines):
        if (index+2<len(literal_lines) and all(_CASH.fullmatch(literal_lines[i].strip()) for i in range(index,index+3))):
            entries.append((' '.join(literal_lines[i].strip() for i in range(index,index+3)),index));index+=3
        else:entries.append((literal_lines[index],index));index+=1
    lines=[text for text,_ in entries]
    header_words=set('NAME AND ADDRESS OF EACH SOLICITING AGENT OR BROKER RECEIVING COMPENSATION SALES ADDITIONAL COMMISSION FEES PAID'.split())
    candidates=[]
    for index,line in enumerate(lines):
        cash=list(_CASH.finditer(line))
        if not cash:continue
        name=line[:cash[0].start()].strip();name_index=index
        if not name:
            parts=[]
            for prior in range(index-1,max(-1,index-5),-1):
                value=lines[prior].strip()
                if not value or _CASH.search(value) or re.search(r'\b[A-Z]{2}\s+\d{5}(?:-\d{4})?$',value):break
                if set(re.findall(r'[A-Z]+',value.upper())) <= header_words:break
                parts.insert(0,value);name_index=prior
            name=' '.join(parts)
        if (len(cash)!=3 or not name or not re.search(r'[A-Za-z]',name)
                or any(line[a.end():b.start()].strip() for a,b in zip(cash,cash[1:]))
                or line[cash[-1].end():].strip()):
            complete=False;continue
        amounts=[format(Decimal(re.sub(r'[$,\s]','',m[0])),'.2f') for m in cash]
        candidates.append((index,name_index,name,amounts))
    if not candidates:complete=False
    for position,(index,name_index,name,amounts) in enumerate(candidates):
            page=next(page for start,page in reversed(offsets) if start<=literal_offsets[entries[name_index][1]])
            stop=candidates[position+1][1] if position+1<len(candidates) else len(lines)
            address = [line.strip() for line in lines[index+1:stop]
                       if line.strip() and not re.fullmatch(r'[-_\s]+', line)]
            # A footer, unresolved payment or currency in a supposed address is
            # not silently accepted as another recipient's address.
            if any(_CASH.search(line) for line in address):
                complete = False
            street, unit, city, state, zip_code = _columnar_broker_address(address)
            locality=next((i for i,line in enumerate(address) if re.search(r'\b[A-Z]{2}\s+\d{5}(?:-\d{4})?$',line,re.I)),None)
            if locality is not None and locality!=len(address)-1:
                complete=False
            if address and not any((street,unit,city,state,zip_code)):
                street = ' '.join(address)
            literal_stop=entries[stop][1] if stop<len(entries) else len(literal_lines)
            quote = '\n'.join(literal_lines[entries[name_index][1]:literal_stop]).strip()
            source = '\n'.join(literal_lines[:5])+'\n'+quote
            commission, fees, extra = amounts
            purpose = ('COMMISSIONS AND FEES' if Decimal(commission) and Decimal(fees)
                       else 'FEES' if Decimal(fees) else 'COMMISSIONS')
            row = ScheduleABrokerRow(name=name, address_line_1=street, address_line_2=unit,
                city=city,state=state,zip_code=zip_code,organization_code='3',organization_code_defaulted=True,
                commission_total=commission,fee_total=fees,purpose=purpose,
                commission_rows=[ScheduleABrokerMoneyRow(amount=commission,purpose='Sales Commission')],
                fee_rows=[ScheduleABrokerMoneyRow(amount=fees,purpose='Fees')],
                commission_source_text=source,fee_source_text=source,source_page=page,confidence=.96,
                evidence=[SourceEvidence(provider='Explicit three-column compensation grid',page=page,source_text=source)],
                decision='AUTOMATIC')
            row.payment_components=[ScheduleABrokerPaymentComponent(
                component_id=f'page-{page}-recipient-{len(cells)}-column-{column}',
                source_label=label,amount=amount,source_page=page,source_text=source)
                for column,(label,amount) in enumerate(zip(('Sales Commission','Fees','Additional compensation'),amounts))]
            if Decimal(extra):
                additional.append({'name':name,'address':', '.join(v for v in (street,unit,city,state,zip_code) if v),
                    'page':page,'amount':extra,'payment_category':_CATEGORY,
                    'source_form':'SCHEDULE_A_ADDITIONAL_COMPENSATION','source_text':source,
                    'outbound_category':'FEE','payment_rule_version':VERSION})
            rows.append(apply_payment_policy([row])[0])
            cells.append((page,name,street,unit,city,state,zip_code,*amounts))
    # Merge repeated physical payments only for the exact same full recipient
    # address. The cell inventory still preserves each original payment.
    merged={}
    from app.services.schedule_a_broker_roster import _key
    for row in rows:
        key=_key(row)[:-2]
        if key not in merged:merged[key]=row;continue
        prior=merged[key]
        for attr in ('commission_total','fee_total'):
            setattr(prior,attr,format(Decimal(getattr(prior,attr))+Decimal(getattr(row,attr)),'.2f'))
        prior.commission_rows+=row.commission_rows;prior.fee_rows+=row.fee_rows
        prior.payment_components+=row.payment_components
        prior.printed_commission_total=format(Decimal(prior.printed_commission_total)+Decimal(row.printed_commission_total),'.2f')
        prior.printed_fee_total=format(Decimal(prior.printed_fee_total)+Decimal(row.printed_fee_total),'.2f')
        prior.evidence+=row.evidence;prior.validation_results+=row.validation_results
        if row.decision=='REVIEW_REQUIRED':prior.decision='REVIEW_REQUIRED'
    return CompensationGrid(list(merged.values()),additional,bool(rows) and complete,
        '' if rows and complete else 'The three-column compensation grid is incomplete; retain all payments for review.',cells)


def apply_compensation_grid(result, pages):
    """Correct typed source mapping, preserving provider history and human work."""
    status = result.schedule_a_broker_roster
    if (status and status.reviewer_confirmation) or any(
            v.validator.startswith('reviewer_') and v.status=='PASS'
            for row in result.schedule_a_broker_rows for v in row.validation_results):
        return False
    grid=read_compensation_grid(pages)
    if grid is None:
        return False
    from app.services.schedule_a_broker_roster import note_incomplete_source_roster
    if not grid.complete:
        note_incomplete_source_roster(result,grid.reason)
        return False
    raw=dict(result.raw) if isinstance(result.raw,dict) else {}
    raw['three_column_compensation_recovery']={'previous_rows':[r.model_dump(mode='json') for r in result.schedule_a_broker_rows],
        'additional_compensation':grid.additional,'source':'Explicit sales commission / fees / additional compensation columns'}
    raw['authoritative_broker_table']=True
    result.raw=raw
    result.schedule_a_broker_rows=grid.rows
    status=status.model_copy(deep=True) if status else ScheduleABrokerRosterReview()
    # Already allocated source components are retained in raw recovery evidence,
    # not presented again as unresolved disclosures (which would double count).
    status.other_disclosures=[d for d in status.other_disclosures if d.get('payment_category')!=_CATEGORY]
    status.reasons=[]
    status.state,status.mode='NEEDS_REVIEW','PRESERVE'
    result.schedule_a_broker_roster=status
    # These are source-column sums, not proof of a complete independently read roster.
    for prefix,key,label in (('3b.','commission_total','3b. Amount of Commissions'),('3c.','fee_total','3c. Amount of Fees')):
        total=format(sum(Decimal(getattr(r,key)) for r in grid.rows),'.2f')
        source=('Sum of explicitly labelled sales commission cells.\n' if prefix=='3b.'
            else 'Client-approved Fees sum of printed fees and confirmed additional compensation cells; original printed categories retained.\n')
        source+='\n'.join(e.source_text for r in grid.rows for e in r.evidence)
        result.fields=[f for f in result.fields if not f.field_name.startswith(prefix)]
        result.fields.append(NormalizedExtractionField(field_name=label,value=total,candidate_values=[total],
            confidence=.96,page=grid.rows[0].source_page,source_text=source,
            evidence=[SourceEvidence(provider='Explicit source column sum',page=grid.rows[0].source_page,source_text=source)]))
    return True


def corroborated_grid(content, native_pages, retained):
    """Two complete, hash-bound source reads must agree on every physical cell."""
    sha=hashlib.sha256(content).hexdigest()
    # Unrelated layouts keep their existing reader and do not pay for another
    # PDF decode. This also avoids coupling their fixture/API contracts here.
    candidates=[*native_pages,*[(r.get('page'),r.get('text','')) for r in retained or [] if r.get('source_sha256')==sha]]
    if not any(read_compensation_grid([(page,text)]) is not None for page,text in candidates):return None
    from pypdf import PdfReader
    from io import BytesIO
    count=len(PdfReader(BytesIO(content)).pages)
    packets=[]
    if [n for n,_ in native_pages]==list(range(1,count+1)) and all(t.strip() for _,t in native_pages):
        packets.append(native_pages)
        import pdfplumber
        with pdfplumber.open(BytesIO(content)) as pdf:
            packets.append([(i+1,p.extract_text(layout=True) or '') for i,p in enumerate(pdf.pages)])
    for mode in {r.get('psm') for r in retained or []}:
        packet=sorted((r['page'],r['text']) for r in retained if r.get('psm')==mode
            and r.get('source_sha256')==sha and type(r.get('page')) is int and isinstance(r.get('text'),str))
        if [n for n,_ in packet]==list(range(1,count+1)):
            packets.append(packet)
    grids=[(packet,read_compensation_grid(packet)) for packet in packets]
    grids=[(p,g) for p,g in grids if g is not None and g.complete]
    if len(grids)<2:
        return None
    def signature(grid):
        return sorted(grid.cells,key=repr)
    def payments(grid):
        return sorted((cell[0],cell[1],*cell[-3:]) for cell in grid.cells)
    if any(payments(grid)!=payments(grids[0][1]) for _,grid in grids[1:]):
        return None
    from app.services.extractor import _broker_page_coverage
    packet,grid=max(grids,key=lambda pair:sum(p['readable'] for p in _broker_page_coverage(pair[0])))
    coverage={'source_sha256':sha,'page_count':count,'pages':_broker_page_coverage(packet)}
    from app.services.schedule_a_closed_source import ClosedSourceProof
    from app.services.schedule_a_broker_roster import _fingerprint
    address_conflict=any(signature(other)!=signature(grid) for _,other in grids)
    coverage_gap=not all(all(p['readable'] for p in _broker_page_coverage(packet)) for packet,_ in grids)
    if address_conflict or coverage_gap:
        for row in grid.rows:
            row.decision='REVIEW_REQUIRED'
            row.validation_results.append(ExtractionValidationResult(validator='source_section_ambiguity',status='ERROR',
                reason=('Independent source reads agree on payment columns but disagree on recipient address text. Confirm the recipient details before replacement.'
                    if address_conflict else 'Payment columns agree across source reads, but another page lacks complete readable evidence. Verify the complete source before replacement.')))
        return packet,grid,coverage,None
    proof=ClosedSourceProof(sha,_fingerprint(grid.rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
    return packet,grid,coverage,proof
