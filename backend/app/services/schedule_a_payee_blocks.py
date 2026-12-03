"""Closed, recipient-owned Payee Code/Name/Address compensation blocks.

The compensation total reconciles each recipient; it is not another payment.
Category sums are derived from all blocks, never the first recipient's totals.
"""
from collections import Counter
from decimal import Decimal
from io import BytesIO
import re

from app.models import ScheduleABrokerPaymentComponent
from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_native_brokers import _row, mark_closed_roster

MONEY=r'\$\s*(?P<amount>-?\d[\d,]*\.\d{2})(?![\d.])'
START=re.compile(r'(?im)^[ \t]*Payee\s+Code\s*:[ \t]*(?P<code>\S+)[ \t]+Total\s+Commission\s*:[ \t]*'+MONEY+r'[ \t]*$')
NAME=re.compile(r'(?im)^[ \t]*Payee\s+Name\s*:[ \t]*(?P<name>[^\n]+?)[ \t]+Total\s+Administrative\s+and\s+Other\s+Fees\s*:[ \t]*'+MONEY+r'[ \t]*$')
ADDRESS=re.compile(r'(?im)^[ \t]*Payee\s+Address\s*:[ \t]*(?P<address>[^\n]*?)[ \t]+Total\s+Amount\s+of\s+Compensation\s*:[ \t]*'+MONEY+r'[ \t]*$')
CASH=re.compile(r'\$\s*-?\d[\d,]*(?:\.\d+)?')
DECIMAL=re.compile(r'(?<![\d.])-?\d[\d,]*\.\d{2}(?![\d.])')
UNIT=r'(?:(?:BLDG|BUILDING)\s+[A-Z0-9-]+(?:\s+(?:SUITE|STE|UNIT)\s*[A-Z0-9-]+)?|(?:SUITE|STE|UNIT|APT|FL|FLOOR|#)\s*[A-Z0-9-]+)'
UNIT_CITY=re.compile(r'^(?P<unit>'+UNIT+r')\s+(?P<city>[A-Z][A-Z .\x27-]+),?\s+(?P<state>[A-Z]{2})\s+(?P<zip>\d{5}(?:-\d{4})?)$',re.I)


def _value(match):
    return match['amount'].replace(',','')


def _address_lines(street,tail):
    lines=[street.strip()] if street.strip() else []
    for literal in tail.splitlines():
        line=literal.strip(' |_')
        if not line:continue
        if re.match(r'^(?:\*|RGO\s*:|Payee\b|Total\b)',line,re.I):break
        match=UNIT_CITY.fullmatch(line)
        if match:
            lines.extend([match['unit'],f"{match['city'].strip(', ')} {match['state']} {match['zip']}"])
        else:lines.append(line)
        # The postal line closes this recipient's address. Subsequent report
        # notes never become an address line or another recipient.
        if re.search(r'\b[A-Z]{2}\s+\d{5}(?:-\d{4})?$',line,re.I):break
        if len(lines)>4:break
    return lines


def closed_payee_rows(pages):
    if not pages or re.search(r'\bSchedule\s+C\b','\n'.join(t for _,t in pages),re.I):return []
    rows=[]
    for page,text in pages:
        headings=list(re.finditer(r'(?im)^[ \t]*COMPENSATION\*?[ \t]*$',text))
        if not headings:
            if re.search(r'\bPayee\s+(?:Code|Name|Address)\s*:|\$',text,re.I):return []
            continue
        if len(headings)!=1 or not re.search(r'FORM\s+5500[^\w\n]*SCHEDULE\s+A\b',text,re.I):return []
        if len(re.findall(r'(?im)^[ \t]*Policy\s+Number\s*:',text))!=1:return []
        prefix=text[:headings[0].start()]
        premium=re.search(r'(?im)^[ \t]*PREMIUM[ \t]*$',prefix)
        if premium:
            if re.search(r'\b(?:Payee|Bonus|Fees?|Commissions?|Compensation)\b',prefix[premium.end():],re.I):return []
            prefix=prefix[:premium.start()]
        prefix=re.sub(r'(?im)^[ \t]*Total\s+Premium\s*:[ \t]*\$\s*\d[\d,]*\.\d{2}[ \t]*$','',prefix)
        if CASH.search(prefix) or DECIMAL.search(prefix):return []
        body=text[headings[0].end():]
        starts=list(START.finditer(body))
        if not starts or len(starts)!=len(re.findall(r'\bPayee\s+Code\s*:',body,re.I)):return []
        expected=[]
        code_values=re.findall(r'\bORG\.?\s+NUMBER\s*:[ \t]*(\S+)',text,re.I)
        if len(set(code_values))>1:return []
        code=(code_values[0].lstrip('0') or '0') if code_values else None
        if code is not None and (not code.isdigit() or not 0<=int(code)<=9):return []
        for index,start in enumerate(starts):
            end=starts[index+1].start() if index+1<len(starts) else len(body)
            block=body[start.end():end]
            names=list(NAME.finditer(block));addresses=list(ADDRESS.finditer(block))
            if len(names)!=1 or len(addresses)!=1:return []
            name,address=names[0],addresses[0]
            if name.end()>address.start():return []
            commission,fees,total=map(_value,(start,name,address))
            if Decimal(commission)+Decimal(fees)!=Decimal(total):return []
            expected.extend([start['amount'],name['amount'],address['amount']])
            quote=start[0]+'\n'+block[:address.end()]+'\n'+block[address.end():].strip()
            row=_row(re.sub(r'\s+',' ',name['name']).strip(),_address_lines(address['address'],block[address.end():]),
                commission,fees,page,quote,provider='Closed recipient-owned payee compensation blocks')
            if row is None:return []
            if code is not None:row.organization_code=code;row.organization_code_defaulted=False
            row.printed_commission_total=commission;row.printed_fee_total=fees
            row.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-{page}-payee-{index}-{category}',
                source_label=label,amount=value,source_page=page,source_text=quote)
                for category,label,value in [('commission','Total Commission',commission),('fees','Total Administrative and Other Fees',fees)]]
            rows.append(row)
        # A fourth payment or an incomplete additional payee prevents proof.
        # Check bare decimals as well as currency signs so missing/malformed
        # currency notation cannot hide an unallocated amount.
        observed=[m[0].removeprefix('$').strip() for m in CASH.finditer(body)]
        normalize=lambda values:Counter(v.replace(',','').replace(' ','') for v in values)
        if normalize(observed)!=normalize(expected) or normalize(DECIMAL.findall(body))!=normalize(expected):return []
        if len(re.findall(r'\bPayee\s+Name\s*:',body,re.I))!=len(starts):return []
        if len(re.findall(r'\bPayee\s+Address\s*:',body,re.I))!=len(starts):return []
    if not rows:return []
    rows=apply_payment_policy(rows)
    return mark_closed_roster(rows,'Every payee block has explicit commission and fee cells, each reconciles to its own compensation total, and every compensation amount is accounted for.')


def corroborated_scanned_payee_blocks(content, source_reads):
    """Close an image-only statement only when both complete OCR packets agree.

    Table borders at line edges are layout. Internal characters, names,
    addresses and digits are retained, so uncertain OCR cannot be guessed into
    agreement. Both modes must independently account for every payment cell.
    """
    import hashlib
    import json
    from pypdf import PdfReader
    from app.services.extractor import _broker_page_coverage
    from app.services.schedule_a_broker_roster import _key, _fingerprint
    from app.services.schedule_a_closed_source import ClosedSourceProof

    digest = hashlib.sha256(content).hexdigest()
    pdf = PdfReader(BytesIO(content))
    if not 1 <= len(pdf.pages) <= 20 or any((p.extract_text() or '').strip() for p in pdf.pages):
        return None
    packets = []
    for mode in (4, 6):
        reads = [r for r in source_reads or [] if r.get('psm') == mode
            and r.get('source_sha256') == digest]
        if (len(reads) != len(pdf.pages) or any(type(r.get('page')) is not int
                or not isinstance(r.get('text'), str) for r in reads)):
            return None
        original = sorted((r['page'], r['text']) for r in reads)
        if [n for n, _ in original] != list(range(1, len(pdf.pages) + 1)):
            return None
        if not all(p['readable'] for p in _broker_page_coverage(original)):
            return None
        packet = [(n, '\n'.join(line.strip(' \t|\r\f') for line in text.splitlines()))
            for n, text in original]
        text = '\n'.join(t for _, t in packet)
        contracts = re.findall(r'(?im)^Policy\s+Number\s*:\s*(\S+)\s*$', text)
        periods = re.findall(r'(?im)^Policy\s+Contract\s+Year\s*:\s*([^\n]+)$', text)
        # Do not combine separate statements or contracts into one destination.
        if len(contracts) != 1 or len(periods) != 1:
            return None
        rows = closed_payee_rows(packet)
        if not rows:
            return None
        signature = (contracts[0], periods[0], sorted(
            [(*_key(r), r.organization_code) for r in rows], key=repr))
        packets.append((original, rows, signature))
    if packets[0][2] != packets[1][2]:
        return None
    original, rows, _ = packets[0]
    coverage = {'source_sha256': digest, 'page_count': len(pdf.pages),
        'pages': _broker_page_coverage(original), 'source_read_modes': [4, 6],
        'source_contract': packets[0][2][0]}
    coverage_hash = hashlib.sha256(json.dumps(coverage, sort_keys=True,
        separators=(',', ':')).encode()).hexdigest()
    return original, rows, coverage, ClosedSourceProof(digest, _fingerprint(rows), coverage_hash)


def corroborated_payee_blocks(content,pages,coverage):
    rows=closed_payee_rows(pages)
    if not rows:return [],None
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_closed_source import _corroborate_numbered_words
    with pdfplumber.open(BytesIO(content)) as document:
        for page in document.pages:
            words=source_page(page).extract_words(x_tolerance=1,y_tolerance=2)
            headers=[w for w in words if re.fullmatch(r'COMPENSATION\*?',w['text'],re.I)]
            if len(headers)>1:return [],None
            # Native words cannot prove the contents of an image embedded in
            # the payment section. A logo above the section is not a payment.
            if headers and any(image['bottom']>headers[0]['top'] for image in page.images):return [],None
    return _corroborate_numbered_words(content,rows,coverage,reader=closed_payee_rows)
