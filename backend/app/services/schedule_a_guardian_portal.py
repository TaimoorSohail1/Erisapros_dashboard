"""Read the complete labelled Guardian portal flow, across printed page breaks.

Summary payments must agree with each recipient's benefit detail and subtotal.
Each fee keeps its own named recipient. Explicit empty fee/reimbursement
sections support derived zeros only after every later premium and disclosure
section is accounted for. This reader never uses a provider answer or FTW data.
"""
from decimal import Decimal
import re

from app.models import SourceEvidence, ExtractionValidationResult
from app.services.schedule_a_recipient_contract_tables import _row, _cell, _finish
from app.services.schedule_a_broker_roster import _money

CASH=r'\$?\s*-?\d[\d,]*\.\d{2}(?!\d)'
ID=r'000[A-Z0-9]{3,10}'
NAME=r"[A-Za-z][A-Za-z &.,'()/-]{1,160}?"
INTRO=r'The following figure represents {kind} that are to be reported on Schedule A, Line 3, Element \({letter}\)\s*:?'


def _flat(text):return re.sub(r'\s+',' ',str(text or '')).strip()
def _decimal(text):return Decimal(_money(text))


def _packet(pages):
    text='';spans=[]
    for page,body in pages:
        lines=[]
        source_lines=[_flat(line) for line in body.splitlines() if _flat(line)]
        for index,line in enumerate(source_lines):
            if (re.fullmatch(r'\d+/\d+/\d+,?\s+\d+:\d+\s+[AP]M\s+Schedule A\s*/\s*5500s\s*-\s*(?:Employer|Producer)\s*\|\s*Guardian',line,re.I)
                    or re.fullmatch(r'https:(?://|/\(|//\()www\.guardiananytime\.com/reportsapp/(?:employer|broker)/reports/a5500\s+\d+/\d+',line,re.I)):
                continue
            # The portal disclosure arrow can OCR as a/aA. Only this complete
            # heading immediately before its exact caption is layout, never a
            # partial recipient name, payment line or arbitrary OCR suffix.
            if (re.fullmatch(r'Fees (?:a|aA)',line)
                    and index+1<len(source_lines) and source_lines[index+1].casefold()=='total fees'):
                line='Fees'
            if line:lines.append(line)
        body=' '.join(lines)
        start=len(text);text+=body+' ';spans.append((page,start,len(text)))
    return text.strip(),spans


def _page(spans,offset):
    return next(page for page,start,end in spans if start<=offset<end)


def _evidence(text,spans,start,end):
    return [SourceEvidence(provider='Complete Guardian portal source flow',page=page,
        source_text=text[max(start,left):min(end,right)].strip())
        for page,left,right in spans if max(start,left)<min(end,right)]


def _total(text,kind):
    label=r'Total commissions'
    # Browser print can put the amount between the words of the label.
    patterns=[label+rf' for {kind}\s+({CASH})',label+rf'\s+({CASH}) for {kind}',
              label+rf' for\s+({CASH}) {kind}']
    matches=[m for pattern in patterns for m in re.finditer(pattern,text,re.I)]
    return matches[0] if len(matches)==1 else None


def _entries(text,*,with_id=True):
    pattern=(rf'(?P<id>{ID})\s+' if with_id else '')+rf'(?P<name>{NAME})\s+(?P<amount>{CASH})'
    rows=[];offset=0
    while offset<len(text):
        match=re.match(pattern,text[offset:],re.I)
        if not match:return None
        rows.append((offset,match))
        offset+=match.end()
        while offset<len(text) and text[offset].isspace():offset+=1
    return rows


def _empty_disclosures(text):
    """Consume complete known headers; leftover names, codes or money fail."""
    # A scan may read an opening bracket immediately before c/e. Consume only
    # the complete fixed element caption; additional names/amounts stay visible.
    ac=r'\(a\s*&\s*\(?c\)'
    bde=r'\(b[.,]\s*d\s*&\s*\(?e\)'
    patterns=[
        r'Indirect compensation\s*-\s*Schedule C, Part 1,\s*3, Elements\s*'+ac,
        r'The following figure represents indirect Compensation to be reported on Schedule C, Part 1,\s*3, Elements\s*'+ac,
        r'Contract Identification \(a\) Name and Address of Recipient of Indirect Compensation \(a\) Amount \(c\)',
        r'Contract Identification Name and Address of Recipient of Indirect Amount \(a\) Compensation \(a\) \(c\)',
        r'Total Indirect Compensation Paid\s*:',
        r'Indirect compensation\s*-\s*Schedule C, Part 1,\s*3, Elements\s*'+bde,
        r'The following figure represents indirect Compensation information to be reported on Schedule C, Part 1,\s*3, Elements\s*'+bde,
        r'Service Code \(b\) Name and Address \(d\) Indirect Compensation \(e\)',
        r'Back',
    ]
    if (not re.search(patterns[1],text,re.I) or not re.search(patterns[6],text,re.I)
            or len(re.findall(patterns[4],text,re.I))!=1):return False
    for pattern in patterns:text=re.sub(pattern,'',text,flags=re.I)
    return not text.strip()


def portal_rows(pages):
    text,spans=_packet(pages)
    commissions=list(re.finditer(INTRO.format(kind='commissions',letter='b'),text,re.I))
    fees=list(re.finditer(INTRO.format(kind='fees',letter='c'),text,re.I))
    if len(commissions)!=1 or len(fees)!=1 or commissions[0].end()>=fees[0].start():return []
    intro=commissions[0];fee_intro=fees[0]
    metadata=text[:intro.start()]
    plan=re.search(r'Plan Number\b(.*?)(?:Guardian\W*s EIN|Approximate number|Group Insurance|Commissions|$)',metadata,re.I)
    if (not plan or len(set(re.findall(r'\b\d{8}\b',plan[1])))!=1
            or '$' in metadata or re.search(CASH,metadata) or not re.search(r'Schedule A\s*/\s*5500',metadata,re.I)):return []
    section=text[intro.end():fee_intro.start()].strip()
    plan_total=_total(section,'plan')
    if plan_total is None:return []
    summary=section[:plan_total.start()].strip()
    summary=re.sub(r'^(?:Total commissions\s*)?(?:Contract ID Contract name Commissions paid\s*)?','',summary,flags=re.I)
    entries=_entries(summary)
    if not entries:return []
    records={}
    for _,entry in entries:
        code=entry['id'].upper()
        if code in records:return []
        records[code]=(_flat(entry['name']),_decimal(entry['amount']))
    if sum((value[1] for value in records.values()),Decimal(0))!=_decimal(plan_total[1]):return []
    detail=section[plan_total.end():].strip()
    detail=re.sub(r'\s+Fees(?:\s+Total fees)?$','',detail,flags=re.I).strip()
    detail_start=text.index(detail,intro.end()) if detail else 0
    blocks=list(re.finditer(rf'({ID})\s*-\s*',detail,re.I))
    if len(blocks)!=len(records) or not blocks or detail[:blocks[0].start()].strip():return []
    rows=[];seen=set()
    for index,block in enumerate(blocks):
        code=block[1].upper()
        if code not in records or code in seen:return []
        seen.add(code);name,total=records[code]
        body=detail[block.end():blocks[index+1].start() if index+1<len(blocks) else len(detail)].strip()
        original_start=text.index(body,detail_start+block.end())
        if not body.casefold().startswith(name.casefold()+' '):return []
        body=body[len(name):].strip()
        address=re.match(r'^([^$]*?\b[A-Z]{2}\s+\d{5}(?:-\d{4})?)\s+',body,re.I)
        addresses=[address[1]] if address else []
        if address:body=body[address.end():]
        body=re.sub(r'^Group insurance coverages Commissions paid\s*','',body,flags=re.I)
        subtotal=_total(body,'contract')
        if subtotal is None or body[subtotal.end():].strip() or _decimal(subtotal[1])!=total:return []
        benefit_text=body[:subtotal.start()].strip()
        amounts=_entries(benefit_text,with_id=False)
        if not amounts or sum((_decimal(entry['amount']) for _,entry in amounts),Decimal(0))!=total:return []
        # The exact owner must be named again above its benefit detail.
        source=code+'-'+name+' '+body
        page=_page(spans,detail_start+block.start())
        row=_row(name,addresses,format(total,'.2f'),'0.00',page,source,provider='Complete Guardian portal commission block')
        if row is None:return []
        benefit_start=text.index(benefit_text,original_start+len(name))
        row.evidence=_evidence(text,spans,detail_start+block.start(),benefit_start+subtotal.end())
        for number,(offset,entry) in enumerate(amounts):
            payment_page=_page(spans,benefit_start+offset+entry.start('amount'))
            _cell(row,'Commission',format(_decimal(entry['amount']),'.2f'),f'page-{payment_page}-recipient-{code}-benefit-{number}')
            row.payment_components[-1].source_page=payment_page
            row.payment_components[-1].source_text=entry[0]
        rows.append(row)
    rest=text[fee_intro.end():].strip()
    fee_total=re.search(rf'Total Fees Paid\s*(?P<amount>{CASH})?',rest,re.I)
    if fee_total is None:return []
    fee_body=rest[:fee_total.start()].strip()
    fee_body=re.sub(r'^(?:Fees\s*)?(?:Total fees\s*)?(?:Contract ID Contract name Amount\s*)?','',fee_body,flags=re.I)
    fee_entries=_entries(fee_body)
    if fee_entries is None:return []
    fee_sum=sum((_decimal(e['amount']) for _,e in fee_entries),Decimal(0))
    if (fee_total['amount'] is None and fee_entries
            or fee_total['amount'] is not None and _decimal(fee_total['amount'])!=fee_sum):return []
    fee_body_start=text.index(fee_body,fee_intro.end()) if fee_body else None
    for index,(offset,entry) in enumerate(fee_entries):
        name=_flat(entry['name']);amount=format(_decimal(entry['amount']),'.2f')
        page=_page(spans,fee_body_start+offset+entry.start('amount'))
        row=_row(name,[],'0.00',amount,page,entry[0],provider='Complete Guardian portal named fee section')
        if row is None:return []
        row.evidence=_evidence(text,spans,fee_body_start+offset,fee_body_start+offset+entry.end())
        _cell(row,'Fees',amount,f'page-{page}-fee-{entry["id"]}-{index}');rows.append(row)
    rest=rest[fee_total.end():].strip()
    reimbursement_total=re.search(rf'Total Fees Paid\s*(?P<amount>{CASH})?',rest,re.I)
    if reimbursement_total is None:return []
    reimbursement=rest[:reimbursement_total.start()].strip()
    if not re.search(r'One time reimbursement',reimbursement,re.I):return []
    reimbursement=re.sub(r'^One time reimbursement\s*','',reimbursement,flags=re.I)
    reimbursement=re.sub(r'^However, the compensation (?:above|listed above) is not charged to your case in calculating new rates\.\s*','',reimbursement,flags=re.I)
    reimbursement=re.sub(r'^Recipient of One Time Reimbursement (?:no value )?Amount Paid\s*','',reimbursement,flags=re.I)
    reimburse_entries=_entries(reimbursement,with_id=False)
    if reimburse_entries is None:return []
    reimburse_sum=sum((_decimal(e['amount']) for _,e in reimburse_entries),Decimal(0))
    if (reimbursement_total['amount'] is None and reimburse_entries
            or reimbursement_total['amount'] is not None and _decimal(reimbursement_total['amount'])!=reimburse_sum):return []
    reimbursement_start=text.index(reimbursement,fee_intro.end()+fee_total.end()) if reimbursement else None
    for index,(offset,entry) in enumerate(reimburse_entries):
        name=_flat(entry['name']);amount=format(_decimal(entry['amount']),'.2f')
        page=_page(spans,reimbursement_start+offset+entry.start('amount'))
        row=_row(name,[],'0.00',amount,page,entry[0],provider='Complete Guardian portal reimbursement section')
        if row is None:return []
        row.evidence=_evidence(text,spans,reimbursement_start+offset,reimbursement_start+offset+entry.end())
        _cell(row,'One Time Reimbursement',amount,f'page-{page}-reimbursement-{index}');rows.append(row)
    rest=rest[reimbursement_total.end():].strip()
    rest=re.sub(r'^Group insurance coverages (?:no value )?Gross premium paid\s*','',rest,flags=re.I)
    premium_total=re.search(rf'Total premium paid\s+({CASH})',rest,re.I)
    if premium_total is None:return []
    premiums=_entries(rest[:premium_total.start()].strip(),with_id=False)
    if not premiums or sum((_decimal(e['amount']) for _,e in premiums),Decimal(0))!=_decimal(premium_total[1]):return []
    rest=rest[premium_total.end():].strip()
    disclosure=re.search(r'Indirect compensation\s*-\s*Schedule C|The following figure represents indirect',rest,re.I)
    if disclosure is None:return []
    unpaid=rest[:disclosure.start()].strip()
    due=list(re.finditer(CASH,unpaid))
    if len(due)!=1:return []
    due_label=_flat(unpaid[:due[0].start()]+' '+unpaid[due[0].end():])
    if due_label.casefold()!='premium due (unpaid) at the end of the year':return []
    if not _empty_disclosures(rest[disclosure.start():]):return []
    finished=_finish(rows,_decimal(plan_total[1]),fee_sum+reimburse_sum,printed_totals=False)
    for row in finished:
        if fee_total['amount'] is None or reimbursement_total['amount'] is None:
            row.evidence.append(SourceEvidence(provider='Complete empty Guardian portal section',page=row.source_page,
                source_text='Derived zero from a complete explicitly labelled empty payment section, not a printed zero.'))
        row.validation_results.append(ExtractionValidationResult(validator='complete_guardian_portal_payments',status='PASS',
            reason='Named summary payments reconcile to recipient-owned benefit detail; all fee, premium and empty Schedule C sections are accounted for.'))
    return finished


def corroborated_guardian_portal(content,pages,coverage):
    if (not re.search(r'\bGuardian\b','\n'.join(t for _,t in pages),re.I)
            or len(pages)!=coverage.get('page_count') or len(coverage.get('pages',[]))!=len(pages)
            or not all(p.get('readable') for p in coverage.get('pages',[]))):return [],None
    try:rows=portal_rows(pages)
    except (ValueError,TypeError,StopIteration):return [],None
    if not rows:return [],None
    from collections import Counter
    from io import BytesIO
    import hashlib,json
    import pdfplumber
    import pypdfium2 as pdfium
    from app.services.schedule_a_closed_source import _PDFIUM_LOCK,ClosedSourceProof
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_broker_roster import _key,_fingerprint
    normalize=lambda value:re.sub(r'\s+','',str(value or '')).casefold()
    try:
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as document:
            if len(document.pages)!=coverage.get('page_count'):return [],None
            independent=portal_rows([(i+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '')
                                     for i,p in enumerate(document.pages)])
            if Counter(_key(r) for r in rows)!=Counter(_key(r) for r in independent):return [],None
            engine=pdfium.PdfDocument(content)
            try:
                if len(engine)!=len(pages):return [],None
                for index,p in enumerate(document.pages):
                    source=source_page(p)
                    lines=source.extract_text_lines(return_chars=False)
                    if not lines:return [],None
                    titles=[line for line in lines if re.fullmatch(r'\d{4} Schedule A\s*/\s*5500 Information',_flat(line['text']),re.I)]
                    for image in p.images:
                        # The modern export places a wide branding image above
                        # its first native title. It cannot overlap any data.
                        if not (index==0 and titles and image['bottom']<min(t['top'] for t in titles)
                                and image['bottom']<=110 and image['bottom']-image['top']<=80
                                and image['x1']-image['x0']<=p.width*.6):return [],None
                    physical=engine[index];reader=physical.get_textpage()
                    try:
                        for line in lines:
                            value=reader.get_text_bounded(line['x0']-.1,physical.get_height()-line['bottom']-.1,
                                line['x1']+.1,physical.get_height()-line['top']+.1)
                            if normalize(value)!=normalize(line['text']):return [],None
                        # Also reject additional text outside the primary line
                        # boxes. Per-line agreement prevents character swaps;
                        # whole-page inventory catches omitted extra payments.
                        full=reader.get_text_bounded(0,0,physical.get_width(),physical.get_height())
                        if Counter(normalize(full))!=Counter(normalize(' '.join(line['text'] for line in lines))):return [],None
                    finally:reader.close();physical.close()
            finally:engine.close()
    except Exception:
        return [],None
    return rows,ClosedSourceProof(hashlib.sha256(content).hexdigest(),_fingerprint(rows),
        hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())


def _scan_packets(content,source_reads):
    from io import BytesIO
    import hashlib
    from pypdf import PdfReader
    digest=hashlib.sha256(content).hexdigest();pdf=PdfReader(BytesIO(content))
    count=len(pdf.pages)
    if not 1<=count<=20 or any((p.extract_text() or '').strip() for p in pdf.pages):return None
    packets={}
    for mode in (4,6):
        reads=[r for r in source_reads or [] if isinstance(r,dict)
            and r.get('source_sha256')==digest and r.get('psm')==mode]
        if (len(reads)!=count or any(type(r.get('page')) is not int
                or not isinstance(r.get('text'),str) or not r['text'].strip() for r in reads)):
            continue
        pages=sorted((r['page'],r['text']) for r in reads)
        if [p for p,_ in pages]==list(range(1,count+1)):packets[mode]=pages
    return digest,count,packets


def guardian_portal_needs_second_read(content,source_reads):
    """Recognize a complete legacy single OCR mode, never certify its roster."""
    inputs=_scan_packets(content,source_reads)
    if inputs is None or len(inputs[2])!=1:return False
    text=_flat('\n'.join(t for _,t in next(iter(inputs[2].values()))))
    return bool(re.search(r'\bGuardian\b',text,re.I) and re.search(r'Schedule A\s*/\s*5500',text,re.I)
        and re.search(INTRO.format(kind='commissions',letter='b'),text,re.I)
        and re.search(INTRO.format(kind='fees',letter='c'),text,re.I))


def corroborated_scanned_guardian_portal(content,source_reads):
    """Require both complete optical reads to close the same policy and cells."""
    import hashlib,json
    from datetime import datetime
    from app.services.extractor import _broker_page_coverage,normalize_ocr_text
    from app.services.schedule_a_broker_roster import _fingerprint,_key,_organization_code
    from app.services.schedule_a_closed_source import ClosedSourceProof
    inputs=_scan_packets(content,source_reads)
    if inputs is None or set(inputs[2])!={4,6}:return None
    digest,count,packets=inputs;answers=[]
    normalize=lambda value:re.sub(r'[^a-z0-9]','',str(value or '').casefold())
    for mode in (4,6):
        original=packets[mode]
        if not all(p['readable'] for p in _broker_page_coverage(original)):return None
        pages=[(p,normalize_ocr_text(t)) for p,t in original]
        text,_=_packet(pages)
        intro=re.search(INTRO.format(kind='commissions',letter='b'),text,re.I)
        if intro is None:return None
        metadata=text[:intro.start()]
        plan=re.search(r'Plan Number\b(.*?)(?:Guardian\W*s EIN|Approximate number|Group Insurance|Commissions|$)',metadata,re.I)
        contracts=set(re.findall(r'\b\d{8}\b',plan[1])) if plan else set()
        identifiers=re.findall(r"Guardian['’]s EIN\s+Guardian['’]s NAIC\s+(\d{2}-\d{7})\s+(\d{5})\b",metadata,re.I)
        periods=re.findall(r'\bFrom\s+To\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\b',metadata,re.I)
        if len(contracts)!=1 or len(identifiers)!=1 or len(periods)!=1:return None
        try:
            if datetime.strptime(periods[0][0],'%m/%d/%Y')>datetime.strptime(periods[0][1],'%m/%d/%Y'):return None
            rows=portal_rows(pages)
        except (ValueError,TypeError,StopIteration):return None
        if not rows:return None
        # Check individual physical benefit/fee cells, not just equal totals.
        # Whitespace/punctuation is formatting; differing letters/digits remain.
        cells=sorted((normalize(r.name),p.source_page,p.source_label,p.amount,normalize(p.source_text))
            for r in rows for p in r.payment_components)
        signature=(next(iter(contracts)),identifiers[0],periods[0],
            sorted([(*_key(r),_organization_code(r)) for r in rows],key=repr),cells)
        answers.append((original,rows,signature))
    if answers[0][2]!=answers[1][2]:return None
    original,rows,identity=answers[0]
    coverage={'source_sha256':digest,'page_count':count,'pages':_broker_page_coverage(original),
        'source_read_modes':[4,6],'source_contract':identity[0],'source_carrier_ein':identity[1][0],
        'source_policy_period':list(identity[2])}
    coverage_hash=hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return original,rows,coverage,ClosedSourceProof(digest,_fingerprint(rows),coverage_hash)
