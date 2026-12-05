"""Close complete native earnings-report recipients against printed columns.

Every physical payment and recipient block must be read independently. Printed
totals close the entire packet; they cannot repair a missing or ambiguous row.
"""
from collections import Counter
from decimal import Decimal
from io import BytesIO
import hashlib,json,re
from pypdf.errors import PdfReadError
from app.models import ScheduleABrokerPaymentComponent,SourceEvidence
from app.services.schedule_a_native_brokers import _row,mark_closed_roster,mark_section_totals

HEADER='Agent Address Block w/ Full Name Commissions Paid Fees Paid'
CASH=re.compile(r'\$\d+(?:,\d{3})*\.\d{2}')


def _flat(value):return re.sub(r'\s+',' ',str(value or '')).strip()
def _key(value):return re.sub(r'\s+','',str(value or '')).casefold()
def _require(value,reason):
    if not value:raise ValueError(reason)
def _amount(value):
    _require(CASH.fullmatch(value),'Unclear money cell')
    return Decimal(value[1:].replace(',',''))


def _physical_rows(document,independent):
    from app.services.schedule_a_closed_source import _lines
    rows=[];buffer=[];totals=None;boundary=None;cash=[]
    for n,page in enumerate(document.pages):
        lines=_lines(page.extract_words());start=0
        if n==0:
            headers=[i for i,line in enumerate(lines) if _flat(' '.join(w['text'] for w in line))==HEADER]
            _require(len(headers)==1,'Missing or competing payment headers')
            header=lines[headers[0]];paid=[w for w in header if w['text']=='Paid'];fees=[w for w in header if w['text']=='Fees']
            _require(len(paid)==2 and len(fees)==1 and paid[0]['x1']<fees[0]['x0'],'Unclear category columns')
            boundary=(paid[0]['x1']+fees[0]['x0'])/2
            start=headers[0]+1
        tp=independent[n].get_textpage()
        try:
            if n==0:
                for group in [header[:6],header[6:8],header[8:]]:
                    other=tp.get_text_bounded(min(w['x0'] for w in group)-.1,page.height-max(w['bottom'] for w in group)-.1,
                        max(w['x1'] for w in group)+.1,page.height-min(w['top'] for w in group)+.1)
                    _require(_key(' '.join(w['text'] for w in group))==_key(other),'Independent category header disagrees')
            for line in lines[start:]:
                _require(totals is None,'Unassigned text after final printed totals')
                top=min(w['top'] for w in line);bottom=max(w['bottom'] for w in line)
                text=' '.join(w['text'] for w in line)
                amounts=[w for w in line if CASH.fullmatch(w['text'])]
                if not amounts:
                    other=tp.get_text_bounded(0,page.height-bottom-.1,page.width,page.height-top+.1)
                    _require(_key(text)==_key(other),'Independent physical recipient line disagrees')
                    _require('$' not in text and not re.search(r'\d[,.]\d',text),'Unassigned or non-cent amount')
                    buffer.append((n+1,text));continue
                _require(len(amounts)==2 and amounts[0]['x1']<boundary<amounts[1]['x0'],'Unclear payment ownership or category')
                for cell in amounts:
                    other=tp.get_text_bounded(cell['x0']-.1,page.height-bottom-.1,cell['x1']+.1,page.height-top+.1)
                    _require(_key(cell['text'])==_key(other),'Independent physical payment cell disagrees')
                values=[_amount(w['text']) for w in amounts];cash.extend(values)
                extra=[w['text'] for w in line if w not in amounts]
                if extra==['Sum:']:
                    _require(not buffer and n==len(document.pages)-1,'Incomplete list before totals')
                    totals=values;continue
                _require(not extra and buffer,'Payment without a complete recipient block')
                identity=[t for _,t in buffer]
                street=next((i for i,t in enumerate(identity) if re.match(r'^(?:\d|P\.?\s*O\.?\s*BOX\b)',t,re.I)),None)
                _require(street and street<len(identity)-1,'Unclear recipient name or address')
                locality=r"[A-Za-z][A-Za-z .'-]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?"
                _require(re.fullmatch(locality,identity[-1]) and sum(bool(re.fullmatch(locality,t)) for t in identity)==1,'Incomplete or competing recipient locality')
                _require(not re.search(r'\b(?:commissions?|fees?|bonus|payments?)\b',' '.join(identity),re.I),'Unassigned payment description')
                name=' '.join(identity[:street]).lstrip('- ')
                quote=HEADER+'\n'+'\n'.join(identity)+'\n'+text
                row=_row(name,identity[street:],format(values[0],'.2f'),format(values[1],'.2f'),buffer[0][0],quote,
                    provider='Independent earnings-report recipient and payment lines')
                _require(row is not None,'Unclear source recipient')
                row.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-{n+1}-row-{len(rows)}-column-{i}',
                    source_label=['Commission','Fees'][i],amount=format(value,'.2f'),source_page=n+1,source_text=quote)
                    for i,value in enumerate(values)]
                rows.append(row);buffer=[]
        finally:tp.close()
    _require(rows and totals is not None and not buffer,'Missing recipients or printed totals')
    _require([sum(Decimal(getattr(r,key)) for r in rows) for key in ['commission_total','fee_total']]==totals,'Printed category totals disagree')
    return rows,totals,cash


def corroborated_aflac_payments(content,pages,coverage):
    from app.services.schedule_a_aflac_population import labelled_group_count
    selected=labelled_group_count(pages)
    if selected is None:return [],None
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK,native_source_words_agree,ClosedSourceProof
        from app.services.schedule_a_broker_roster import _fingerprint
        from app.services.extractor import extract_aflac_broker_rows
        reader=PdfReader(BytesIO(content));digest=hashlib.sha256(content).hexdigest()
        _require(not reader.trailer['/Root'].get('/AcroForm') and len(reader.pages)==len(pages)
            and not any(p.get('/Annots') or p.images for p in reader.pages),'Unaccounted source content')
        _require(native_source_words_agree(content,len(pages)),'Complete native source words disagree')
        _require(not re.search(r'\bSchedule\s+C\b',' '.join(t for _,t in pages),re.I),'Separate service disclosure')
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
            physical=[(i+1,p.extract_text(layout=True) or '') for i,p in enumerate(doc.pages)]
            _require(labelled_group_count(physical)==selected,'Group metadata disagrees')
            _require(sum(_flat(t).count(HEADER) for _,t in physical)==1,'Competing recipient list')
            rows,totals,cash=_physical_rows(doc,independent)
        # An existing layout parser supplies a separate complete-recipient read;
        # it cannot fill an absent physical block or change any category.
        other=extract_aflac_broker_rows(pages)
        def signature(items):
            return Counter((_key(r.name),_key(' '.join(str(getattr(r,k) or '') for k in
                ['address_line_1','address_line_2','city','state','zip_code'])),Decimal(r.commission_total.replace(',','')),Decimal(r.fee_total.replace(',','')),r.source_page) for r in items)
        _require(signature(rows)==signature(other),'Complete recipient reads disagree')
        packet='\n'.join(t for _,t in physical);all_cash=CASH.findall(packet)
        _require(packet.count('$')==len(all_cash),'Unassigned currency or non-cent payment')
        _require(Counter(_amount(v) for v in all_cash)==Counter([Decimal(selected[1].replace(',',''))]+cash),'Unassigned packet money')
        evidence=[SourceEvidence(provider='Printed earnings-report commission and fee totals',page=len(pages),
            source_text='Sum: '+format(totals[0],'.2f')+' | '+format(totals[1],'.2f'))]
        mark_section_totals(rows,format(totals[0],'.2f'),format(totals[1],'.2f'),evidence)
        mark_closed_roster(rows,'Every recipient block and both payment columns agree across independent native reads and reconcile exactly to the final printed category totals.')
        _require(coverage.get('source_sha256')==digest and coverage.get('page_count')==len(pages)
            and [p.get('page') for p in coverage.get('pages',[])]==list(range(1,len(pages)+1))
            and all(p.get('readable') for p in coverage['pages']),'Incomplete source coverage')
        coverage.update(source_layout='Complete native earnings-report payment columns',source_group_number=selected[0],
            physical_recipient_count=len(rows),physical_payment_cells=len(cash))
        proof=ClosedSourceProof(digest,_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
        return rows,proof
    except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError,PdfReadError):return [],None
