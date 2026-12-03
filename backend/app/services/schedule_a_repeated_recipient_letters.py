"""Different recipients disclosed on otherwise identical numbered policy letters."""
from collections import Counter
from decimal import Decimal
from io import BytesIO
import re

from app.models import SourceEvidence
from app.services.schedule_a_native_brokers import mark_closed_roster,mark_section_totals,recipient_key

CASH=re.compile(r'\$\s*(-?\d[\d,]*(?:\.\d+)?)')
DECIMAL=re.compile(r'(?<![\d.])-?\d[\d,]*\.\d+(?![\d.])')
HEADING=re.compile(r'(?im)^\s*3[.\s]+Persons\s+receiving\s+commissions\b')
IDENTITY=(('a',r'Insurance\s+carrier'),('b',r'[^\n]*?\bEIN'),('c',r'[^\n]*?\bNAIC\s+Code'),
    ('d',r'Contract\s+or\s+ID\s+number'),('e',r'Number\s+covered\s+at\s+end\s+of\s+year'),
    ('f',r'Policy\s+or\s+contract\s+year\s*[-\u2013]\s*From'),('g',r'Policy\s+or\s+contract\s+year\s*[-\u2013]\s*To'))


def repeated_recipient_letters(pages):
    starts=[(page,text) for page,text in pages if HEADING.search(text)]
    if len(starts)<2 or len(pages)!=len(starts)*2:return []
    if [p for p,_ in pages]!=list(range(1,len(pages)+1)) or [p for p,_ in starts]!=list(range(1,len(pages)+1,2)):return []
    from app.services.schedule_a_numbered_recipient import _single_numbered_recipient
    rows=[];keys=[];totals=[];premiums=[];headers=[];benefit_sections=[]
    normalize=lambda values:Counter(Decimal(v.replace(',','')) for v in values)
    for page,text in starts:
        parsed=_single_numbered_recipient([(page,text)],reconcile=False)
        if not parsed:return []
        row,total,header=parsed
        if not re.search(r'\b1\s+Coverage\s+Information\b',header,re.I):return []
        key=[]
        for letter,label in IDENTITY:
            values=re.findall(r'(?im)^\s*\('+letter+r'\)\s+'+label+r'\s{2,}(\S[^\n]*)$',header)
            if len(values)!=1:return []
            key.append(re.sub(r'\s+',' ',values[0]).strip().casefold())
        if not re.fullmatch(r'\d{2}-\d{7}',key[1]) or not re.fullmatch(r'\d{5}',key[2]):return []
        if not all(re.fullmatch(r'\d{1,2}/\d{1,2}/\d{4}',value) for value in key[-2:]):return []
        # The two section summaries are repeated policy totals. They are
        # compared once with all distinct recipients, never added as payments.
        if normalize(CASH.findall(header))!=normalize(total):return []
        expected=[*total,row.commission_total,row.fee_total]
        if normalize(CASH.findall(text))!=normalize(expected):return []
        continuation=dict(pages)[page+1]
        if not re.search(r'(?im)^\s*Part\s+III\s+Welfare\s+Benefit\s+Contract\s+Information',continuation):return []
        premium=re.findall(r'Total\s+premium\s+and\s+subscription\s+charges\s*\$\s*([\d,]+\.\d{2})',continuation,re.I)
        if len(premium)!=1 or normalize(CASH.findall(continuation))!=normalize(premium):return []
        # Bare decimal extras must not evade the currency-cell accounting.
        if normalize(DECIMAL.findall(text))!=normalize(expected) or normalize(DECIMAL.findall(continuation))!=normalize(premium):return []
        benefit_sections.append(re.sub(r'\s+',' ',continuation).strip().casefold())
        rows.append(row);keys.append(tuple(key));totals.append(total);premiums.append(Decimal(premium[0].replace(',','')));headers.append((page,header))
    if len(set(keys))!=1 or len(set(totals))!=1 or len(set(premiums))!=1 or len(set(benefit_sections))!=1:return []
    if len({recipient_key(r) for r in rows})!=len(rows):return []
    commission,fees=map(Decimal,totals[0])
    if sum(Decimal(r.commission_total) for r in rows)!=commission or sum(Decimal(r.fee_total) for r in rows)!=fees:return []
    mark_section_totals(rows,str(commission),str(fees),[SourceEvidence(page=p,source_text=h) for p,h in headers])
    return mark_closed_roster(rows,'Distinct recipients on matching policy copies reconcile once to the same printed policy totals; all monetary cells are accounted for.')


def corroborated_recipient_letters(content,pages,coverage):
    rows=repeated_recipient_letters(pages)
    if not rows:return [],None
    import pdfplumber
    from app.services.schedule_a_closed_source import _corroborate_numbered_words,_lines
    from app.services.schedule_a_pdf_source import source_page
    with pdfplumber.open(BytesIO(content)) as document:
        for page in document.pages:
            headers=[line[0] for line in _lines(source_page(page).extract_words(x_tolerance=1,y_tolerance=2))
                if re.search(r'\b3\s+Persons\s+receiving\s+commissions',' '.join(w['text'] for w in line),re.I)]
            if page.images and (len(headers)!=1 or any(i['bottom']>headers[0]['top'] for i in page.images)):return [],None
    return _corroborate_numbered_words(content,rows,coverage,reader=repeated_recipient_letters)
