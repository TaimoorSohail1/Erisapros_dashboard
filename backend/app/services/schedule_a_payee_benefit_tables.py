"""Corroborate ruled payee/benefit columns and their cross-page continuations."""
from collections import Counter
from datetime import datetime
from decimal import Decimal,InvalidOperation
import hashlib,json,re
from io import BytesIO

from app.models import ScheduleABrokerPaymentComponent,SourceEvidence
from app.services.schedule_a_native_brokers import _row,mark_closed_roster,mark_section_totals
from app.services.broker_payment_policy import apply_payment_policy

HEADER=['(A) Name & Address of Agents or Brokers to whom Commissions or Fees Paid',
    'Base Plan','# Covered','Total Premiums','(B) Amount of Commissions Paid',
    'Fees Paid (C) Amount / (D) Purpose','(E) Org Code']
MONEY=r'\d+(?:,\d{3})*\.\d{2}'
DATE=r'\d{4}-\d{2}-\d{2}'


def _flat(value):return re.sub(r'\s+',' ',str(value or '')).strip()


def _require(condition,reason='Incomplete or ambiguous payee-benefit source'):
    if not condition:raise ValueError(reason)


def _amount(value):
    _require(re.fullmatch(MONEY,_flat(value)), repr(value))
    return Decimal(_flat(value).replace(',',''))


def _one(pattern,text):
    matches=list(re.finditer(pattern,text,re.I|re.M))
    _require(len(matches)==1, pattern)
    return matches[0]


def _read_tables(tables):
    _require(tables and [t['page'] for t in tables]==list(range(1,len(tables)+1)))
    _require([_flat(v).casefold() for v in tables[0]['values'][0]]==[v.casefold() for v in HEADER])
    active=None;blocks=[];benefits={};money=[]
    for table in tables:
        data=table['values'][1:] if table['page']==1 else table['values']
        for index,cells in enumerate(data):
            identity,benefit,covered,premium,commission,fees,code=map(_flat,cells)
            if re.match(r'Payee:',identity,re.I):
                _require(active is None)
                parts=re.fullmatch(r'Payee:\s*(.+?)\s+-\s+Addr1:\s*(.*?)(?:\s+Addr2:\s*(.*?))?(?:\s+CSZ:\s*(.*))?',identity,re.I)
                _require(parts, identity)
                active={'name':parts[1],'addr1':parts[2],'addr2':parts[3],'csz':parts[4],
                    'page':table['page'],'premium':[],'commission':[],'fees':[],'components':[],
                    'codes':set(),'ids':set(),'quotes':[],'money':[]}
            elif re.match(r'CSZ:',identity,re.I):
                _require(active is not None and not active['csz'] and not any([benefit,covered,premium,commission,fees,code]))
                active['csz']=identity.split(':',1)[1].strip()
                active['quotes'].append((table['page'],'\n'.join(map(lambda v:str(v or ''),cells))))
                continue
            elif identity.casefold()=='totals':
                _require(active is not None and not benefit and covered=='0' and not code)
                sums=[sum(active[k],Decimal(0)) for k in ['premium','commission','fees']]
                _require(sums==list(map(_amount,[premium,commission,fees])))
                money.extend(map(_amount,[premium,commission,fees]))
                active['totals']=sums
                _require(len(active['codes'])==len(active['ids'])==1)
                active['quotes'].append((table['page'],'\n'.join(map(lambda v:str(v or ''),cells))))
                blocks.append(active);active=None
                continue
            else:_require(not identity)
            _require(active is not None and benefit and covered.isdigit())
            value=_amount(premium);active['premium'].append(value);money.append(value)
            signature=(int(covered),value);benefit_key=benefit.casefold()
            _require(benefit_key not in benefits or benefits[benefit_key]==signature)
            benefits[benefit_key]=signature
            org=re.fullmatch(r'(0?3) - Ins Agent or Broker (\d{6,})',code,re.I)
            _require(org, code)
            active['codes'].add(str(int(org[1])));active['ids'].add(org[2])
            quote='\n'.join(HEADER)+'\n'+'\n'.join(str(v or '') for v in cells)
            active['quotes'].append((table['page'],quote))
            def component(category,label,value):
                value=_amount(value);active[category].append(value);money.append(value)
                active['components'].append(ScheduleABrokerPaymentComponent(
                    component_id=f'page-{table["page"]}-payee-row-{index}-{category}-{label.lower().replace(" ","-")}',
                    source_label=label,amount=format(value,'.2f'),source_page=table['page'],source_text=quote))
            if commission:component('commission','Commission',commission)
            fee_parts=re.fullmatch(r'3 Service Fee(?: ('+MONEY+r'))? 4\*Bonus(?: ('+MONEY+r'))?',fees,re.I)
            _require(fee_parts, fees)
            for label,value in zip(['Service Fee','Bonus'],fee_parts.groups()):
                if value is not None:component('fees',label,value)
    _require(active is None and blocks)
    return blocks,benefits,money


def _metadata(pages):
    _require([n for n,_ in pages]==list(range(1,len(pages)+1)) and 2<=len(pages)<=20)
    main=pages[0][1];joined='\n'.join(text for _,text in pages)
    _require(re.search(r'Schedule\s+A\s*\(Form\s*5500\)\s*Worksheet',main,re.I))
    _require(re.findall(r'\bSection\s+(\d+)\s*:',joined,re.I)==['1','2','3','8','10'])
    for section,label in [(1,'Coverage'),(2,'Insurance Fee and Commissions Information'),
            (3,'Persons Receiving Commissions and Fees'),(8,'Benefit and Contract Type'),(10,'Non-Experience Rated Contracts')]:
        _one(r'Section\s+'+str(section)+r'\s*:\s*'+r'\s+'.join(map(re.escape,label.split())),joined)
    _require(not re.search(r'\bSchedule\s+C\b|\bAddendum\b',joined,re.I))
    _require(not re.search(r'\b(?:(?:unallocated|additional|other)\s+(?:compensation|fees?|commissions?|payments?)|bonus\s+amount)\s*(?:amount|paid)?\s*[:=-]?\s*\$?\s*\d',joined,re.I))
    contract=_one(r'^\s*Group\s+Number\s*:\s*([A-Z0-9/-]+)\s*$',main)[1]
    _one(r'^\s*Group\s+Name\s*:\s*\S[^\n]+$',main)
    start=_one(r'Section\s+1\s*:\s*Coverage',main).end();end=_one(r'Section\s+2\s*:',main).start()
    coverage=main[start:end]
    _require(re.search(r'ID\s+Number',coverage,re.I))
    _one(r'\(D\)\s*Contract\s+or\s+(?:ID\s+Number\s*:?\s*)?'+re.escape(contract)+r'(?![A-Z0-9/-])',coverage)
    ein=_one(r'\bEIN\s*:\s*(\d{2}-\d{7})(?!\d)',coverage)[1]
    _one(r'\bNAIC\s+Code\s*:\s*(\d{5})(?!\d)',coverage)
    period=_one(r'Plan Start Date\s*-\s*Plan End Date\s*:\s*('+DATE+r')-('+DATE+r')',main)
    _require(datetime.strptime(period[1],'%Y-%m-%d')<=datetime.strptime(period[2],'%Y-%m-%d'))
    dates=re.findall(r'\b(?:From|To)\s*(?:\([FG]\))?\s*('+DATE+r')',coverage,re.I)
    _require(dates==[period[1],period[2]])
    return contract,ein,joined


def corroborated_payee_benefit_tables(content,pages,coverage):
    # Most documents are other formats. Avoid touching their existing readers.
    if not pages or not re.search(r'Section\s+3\s*:\s*Persons\s+Receiving\s+Commissions\s+and\s+Fees',pages[0][1],re.I):return [],None
    try:return _corroborated(content,pages,coverage)
    except (AssertionError,ValueError,TypeError,InvalidOperation,KeyError,IndexError):return [],None


def _corroborated(content,pages,coverage):
    contract,ein,joined=_metadata(pages)
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    tables=[];summaries=[];art=[]
    with pdfplumber.open(BytesIO(content)) as document:
        _require(len(document.pages)==len(pages) and not any(p.annots for p in document.pages))
        for number,page in enumerate(document.pages,1):
            if page.images:
                labels=[w for w in source_page(page).extract_words() if w['text'].casefold()=='section']
                _require(number==1 and labels and all(image['bottom']<min(w['top'] for w in labels) for image in page.images))
                art.extend({'page':number,'role':'header_artwork_above_source_sections','box':[i[k] for k in ['x0','top','x1','bottom']]} for i in page.images)
            for table in source_page(page).find_tables():
                values=table.extract();columns=max(map(len,values))
                if columns==7:tables.append({'page':number,'values':values,'cells':[row.cells for row in table.rows]})
                elif columns==3 and len(values)==2 and _flat(values[1][0]).casefold()=='total (from below)':summaries.append(values)
        blocks,benefits,money=_read_tables(tables)
        _require(len(summaries)==1 and [_flat(v).casefold() for v in summaries[0][0]]==['','(a) commissions paid','(b) fees paid'])
        commission,fees=map(_amount,summaries[0][1][1:]);money.extend([commission,fees])
        _require(sum((b['totals'][1] for b in blocks),Decimal(0))==commission)
        _require(sum((b['totals'][2] for b in blocks),Decimal(0))==fees)
        _require(len(re.findall(r'\bPayee\s*:',joined,re.I))==len(blocks))
        gross=_one(r'Total Premiums Paid to Carrier\s+('+MONEY+r')',joined)[1]
        _require(sum((v[1] for v in benefits.values()),Decimal(0))==_amount(gross))
        money.append(_amount(gross))
        _require(Counter(money)==Counter(Decimal(v.replace(',','')) for v in re.findall(r'(?<![\w.,])'+MONEY+r'(?![\d.])',joined)))
    from app.services.schedule_a_closed_source import native_source_words_agree
    _require(native_source_words_agree(content,len(pages)) and _table_cells_agree(content,tables))
    rows=[]
    for b in blocks:
        address=[v for v in [b['addr1'],b['addr2'],b['csz']] if v]
        row=_row(b['name'],address,format(b['totals'][1],'.2f'),format(b['totals'][2],'.2f'),b['page'],
            '\n'.join(text for _,text in b['quotes']),provider='Corroborated ruled payee-benefit columns')
        _require(row is not None)
        row.organization_code=next(iter(b['codes']));row.organization_code_defaulted=False
        row.payment_components=b['components']
        row.evidence.extend(SourceEvidence(provider='Ruled payee continuation cell',page=page,source_text=text) for page,text in b['quotes'])
        rows.append(row)
    rows=apply_payment_policy(rows)
    _require(not any(v.status=='ERROR' for r in rows for v in r.validation_results))
    mark_section_totals(rows,str(commission),str(fees),[])
    mark_closed_roster(rows,'Every ruled payee/benefit cell is independently decoded, all recipient and category totals reconcile, and every monetary cell has one source role. Secondary identifiers cannot replace the explicitly described organization code.')
    from app.services.schedule_a_closed_source import ClosedSourceProof
    from app.services.schedule_a_broker_roster import _fingerprint
    coverage.update({'source_contract':contract,'source_carrier_ein':ein})
    if art:coverage['non_payment_images']=art
    digest=hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return rows,ClosedSourceProof(hashlib.sha256(content).hexdigest(),_fingerprint(rows),digest)


def _table_cells_agree(content,tables):
    import pypdfium2 as pdfium
    from app.services.schedule_a_closed_source import _PDFIUM_LOCK
    normalize=lambda value:re.sub(r'\s+','',str(value or '')).casefold()
    with _PDFIUM_LOCK:
        document=pdfium.PdfDocument(content)
        try:
            for table in tables:
                page=document[table['page']-1];text=page.get_textpage()
                try:
                    height=page.get_height()
                    for cells,values in zip(table['cells'],table['values']):
                        for bounds,value in zip(cells,values):
                            if bounds is None:
                                if value:return False
                                continue
                            x0,top,x1,bottom=bounds
                            if normalize(text.get_text_bounded(x0+.05,height-bottom+.05,x1-.05,height-top-.05))!=normalize(value):return False
                finally:text.close();page.close()
        finally:document.close()
    return True
