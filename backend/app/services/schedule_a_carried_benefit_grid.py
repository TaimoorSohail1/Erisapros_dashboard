"""Close a complete two-page report whose blank name cells continue one payee.

Printed category totals reconcile before the outbound compensation policy is
applied. Purpose-labelled supplemental compensation retains its physical cell;
it does not become another payment or inherit another recipient's identity.
"""
from collections import Counter
from datetime import datetime
from decimal import Decimal,InvalidOperation
from io import BytesIO
import re

from app.models import ScheduleABrokerPaymentComponent,ExtractionValidationResult
from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_native_brokers import _row,mark_closed_roster
from app.services.schedule_a_broker_roster import _key
from app.services.schedule_a_compensation_addendum import _identity

AMOUNT=r'-?\d[\d,]*\.\d{2}'
SUMMARY=r'-?\d+(?:[ \t]*,[ \t]*\d{3})*\.\d{1,2}'
DECIMAL=re.compile(r'(?<![\w.,])-?\d[\d,]*\.\d+(?![\d.])')
DATE=r'\d{1,2}/\d{1,2}/\d{4}'
ROW=re.compile(r'^\s*(?P<contract>[A-Z0-9&/-]+)\s{2,}(?P<name>.*?)\s{2,}'
    r'(?P<commission>'+AMOUNT+r')\s+(?P<fees>'+AMOUNT+r')\s{2,}'
    r'(?P<purpose>.*?)\s{2,}(?P<code>0?\d)\s*$',re.I)


def _one(pattern,text,flags=re.I|re.M):
    found=list(re.finditer(pattern,text,flags))
    return found[0] if len(found)==1 else None


def _money(value):return Decimal(re.sub(r'\s+','',value).replace(',',''))


def _policy(line):
    found=re.fullmatch(r'\s*(.+?)\s{2,}([A-Z0-9][A-Z0-9/-]+)\s*',line,re.I)
    return (re.sub(r'\s+',' ',found[1]).strip().casefold(),found[2].casefold()) if found and re.search(r'\d',found[2]) else None


def _known_words(text,words):
    return set(re.findall(r'[a-z]+|\d+',text.casefold()))<=set(words.split())


def _coverage(text):
    matches=[]
    for line in text.splitlines():
        if not re.search(DATE,line):continue
        found=re.fullmatch(r'\s*([A-Z0-9&/-]+)\s+([A-Z0-9&/-]+)\s+(?:(?:\d+|\d{1,3}(?:,\d{3})+)\s+){2,4}('+DATE+r')\s+('+DATE+r')\s*',line,re.I)
        if found is None:return None
        try:
            if datetime.strptime(found[3],'%m/%d/%Y')>datetime.strptime(found[4],'%m/%d/%Y'):return None
        except ValueError:return None
        matches.append((found[1].upper(),found[3],found[4]))
    if not matches or len({x[0] for x in matches})!=len(matches) or len({x[1:] for x in matches})!=1:return None
    return {x[0] for x in matches}


def carried_benefit_rows(pages):
    return _safe_rows(pages,False)


def unreconciled_benefit_rows(pages):
    rows=_safe_rows(pages,True)
    if not any(v.validator=='broker_total_reconciliation' and v.status=='ERROR' for r in rows for v in r.validation_results):return []
    # A disputed source with category transfers has no complete classified
    # expected allocation. Never guess a category for the missing difference.
    if any(_money(r.commission_total)!=_money(r.printed_commission_total)
            or _money(r.fee_total)!=_money(r.printed_fee_total) for r in rows):return []
    return rows


def _safe_rows(pages,allow_mismatch):
    try:return _read_rows(pages,allow_mismatch)
    except (ValueError,TypeError,InvalidOperation):return []


def _read_rows(pages,allow_mismatch):
    if len(pages)!=2 or pages[1][0]!=pages[0][0]+1:return []
    page,main=pages[0];_,financial=pages[1];combined=main+'\n'+financial
    if ('$' in combined or re.search(r'\bSchedule\s+C\b|\bAddendum\b|\bBonus\s+Amount\b|\bAdditional\s+(?:payee|compensation)',combined,re.I)
            or not re.search(r'GROUP\s+INSURANCE\s+INFORMATION\s+REPORT',main,re.I)
            or not re.search(r'Form\s+5500\s+Schedule\s+A',main,re.I)):
        return []
    part=_one(r'^\s*PART\s+I\s*$',main)
    policy_label=_one(r'Policies\s+covered\s+by\s+this\s+report\s*:',main)
    section=_one(r'\b2\.\s*Insurance\s+fees\s+and\s+commissions\s+paid\s+to\s+general\s+agents,\s*brokers\s+or\s+other\s+persons\s*:',main)
    recipients=_one(r'\b3\.\s*Persons\s+receiving\s+commissions\s+and\s+fees\s*:',main)
    if any(x is None for x in (part,policy_label,section,recipients)) or not policy_label.end()<part.start()<section.start()<recipients.start():return []
    policy_lines=[x for x in main[policy_label.end():part.start()].splitlines() if x.strip()]
    if len(policy_lines)!=1:return []
    policy=_policy(policy_lines[0]);financial_lines=[x for x in financial.splitlines() if x.strip()]
    if not policy or not financial_lines or _policy(financial_lines[0])!=policy:return []
    ein_pattern=r'\bEIN\s*:\s*(\d{2}-\d{7})\b';naic_pattern=r'\bNAIC(?:\s+Code)?\s*:\s*(\d{5})\b'
    for pattern in (ein_pattern,naic_pattern):
        a,b=_one(pattern,main),_one(pattern,financial)
        if a is None or b is None or a[1]!=b[1]:return []
    coverage=_coverage(main[part.end():section.start()])
    if not coverage:return []
    summaries=[]
    for label in ('commissions','fees'):
        match=_one(r'Total\s+amount\s+of\s+'+label+r'\s+paid\s*:\s*('+SUMMARY+r')(?![\d.])',main[section.end():recipients.start()])
        if match is None:return []
        summaries.append(match[1])
    body=main[recipients.end():];lines=body.splitlines();starts=[(n,ROW.fullmatch(line)) for n,line in enumerate(lines) if ROW.fullmatch(line)]
    if not starts:return []
    heading='\n'.join(lines[:starts[0][0]])
    if not all(re.search(pattern,heading,re.I) for pattern in (r'\(a\)\s*Name\s+and\s+Address',r'\(b\)\s*Amount',
            r'\(c\)\s*Amount',r'\(d\)\s*Purpose',r'\(e\)\s*Organization',r'Comm\s+Paid',r'Fees\s+Paid',r'\bCode\b')):return []
    if not _known_words(heading,'a b c d e 3 name and address of the agents contract number brokers or other persons to whom amount purpose for organization identification commissions fees were paid comm which code'):return []
    blocks=[];expected=list(summaries)
    for number,(index,match) in enumerate(starts):
        stop=starts[number+1][0] if number+1<len(starts) else len(lines)
        following=[x.strip() for x in lines[index+1:stop] if x.strip()]
        if match['contract'].upper() not in coverage:return []
        purpose=re.sub(r'\s+',' ',match['purpose']).strip()
        if purpose.casefold() not in {'writing agent','supp compensation','supplemental compensation','technology fee'}:return []
        name=match['name'].strip()
        if name:
            if len(following)<2 or not re.fullmatch(r"[A-Z][A-Z .,'-]+\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?",following[-1],re.I):return []
            if any(not re.match(r'^(?:\d+\b|P\.?\s*O\.?\s+Box\b|C/O\b|Suite\b|Ste\b|Unit\b|#)',x,re.I) for x in following[:-1]):return []
            name,address=_identity('\n'.join([name,*following]))
            if not name:return []
            blocks.append({'name':name,'address':address,'code':str(int(match['code'])),'raw':[Decimal(0),Decimal(0)],'components':[],'quotes':[]})
        elif not blocks or following:return []
        block=blocks[-1]
        if block['code']!=str(int(match['code'])):return []
        quote=heading+'\n'+'\n'.join(lines[index:stop])
        for key,label in [('commission',purpose if purpose.casefold()!='writing agent' else 'Commission'),('fees','Fees')]:
            value=match[key];block['raw'][0 if key=='commission' else 1]+=_money(value);expected.append(value)
            block['components'].append(ScheduleABrokerPaymentComponent(component_id=f'page-{page}-benefit-row-{number}-{key}',
                source_label=label,amount=value,source_page=page,source_text=quote))
        block['quotes'].append(quote)
    mismatch=any(sum((b['raw'][i] for b in blocks),Decimal(0))!=_money(summaries[i]) for i in (0,1))
    if mismatch and not allow_mismatch:return []
    detail_start=_one(r'\b8\.\s*Contract\s+number',financial);detail_end=_one(r'\b10\.\s*Nonexperience-rated\s+contracts\s*:',financial)
    if detail_start is None or detail_end is None or detail_start.end()>=detail_end.start():return []
    detail=financial[detail_start.end():detail_end.start()];premium=[]
    for line in detail.splitlines():
        if not line.strip():continue
        found=re.fullmatch(r'\s*([A-Z0-9&/-]+)\s+(.*?)\s{2,}('+AMOUNT+r')\s+See\s+Premium\s+Rate\s+Notification\s*',line,re.I)
        if found:
            if found[1].upper() not in coverage or not re.fullmatch(
                    r'(?:(?:Accident|Critical\s+Illness|Hospital\s+Confinement)\s+Voluntary\s+(?:Employee|Dependent)'
                    r'|Supplemental\s+AD&D|Life\s+(?:Basic\s+Employee|Supplemental\s+(?:Employee|Dependent)))',
                    found[2].strip(),re.I):return []
            premium.append(found[3])
        elif not _known_words(line,'or identification type of benefit list gross premium for each contract rate subscription charge'):return []
    total=_one(r'\(a\)\s*Total\s+premiums\s+or\s+subscription\s+charges\s+paid\s+to\s+carrier\.{2,}\s*('+SUMMARY+r')(?![\d.])',financial)
    if not premium or total is None or sum(map(_money,premium),Decimal(0))!=_money(total[1]):return []
    if not re.search(r'Premiums\s+due\s+and\s+unpaid\s+at\s+end\s+of\s+the\s+plan\s+year\s+on\s+Contract\s+Number\s+'+re.escape(policy[1])+r'\b',financial,re.I):return []
    if not re.search(r'CERTIFICATION\s*:',financial,re.I) or not _one(r'^\s*PART\s+III\s*$',financial):return []
    expected.extend([*premium,total[1]])
    monetary_text=re.sub(r'(?<=\d)[ \t]*,[ \t]*(?=\d{3}(?:[,.]))',',',combined)
    if Counter(map(_money,DECIMAL.findall(monetary_text)))!=Counter(map(_money,expected)):return []
    rows=[]
    for b in blocks:
        row=_row(b['name'],b['address'],format(b['raw'][0],'.2f'),format(b['raw'][1],'.2f'),page,
            '\n'.join(b['quotes']),provider='Complete carried-recipient benefit grid')
        if row is None:return []
        row.organization_code=b['code'];row.organization_code_defaulted=False
        row.payment_components=b['components'];rows.append(row)
    rows=apply_payment_policy(rows)
    if any(v.status=='ERROR' for r in rows for v in r.validation_results):return []
    if mismatch:
        for row in rows:
            row.decision='REVIEW_REQUIRED'
            row.validation_results.append(ExtractionValidationResult(validator='broker_total_reconciliation',status='ERROR',
                normalized_value='source_totals:'+':'.join(format(_money(v),'.2f') for v in summaries),
                reason='Printed source category totals do not equal all recipient payment cells. No missing allocation was inferred.'))
        return rows
    return mark_closed_roster(rows,'Every continuation payment retains its literal recipient. Printed commission/fee columns reconcile before purpose-labelled compensation is classified; complete premium detail and all monetary cells are accounted for.')


def corroborated_carried_benefit_grid(content,pages,coverage):
    return _corroborated_rows(content,pages,coverage,carried_benefit_rows)


def corroborated_unreconciled_benefit_grid(content,pages,coverage):
    # The word agreement verifies literal row recovery, not a complete roster.
    # Its temporary word proof is deliberately never exposed to attestation.
    rows,word_agreement=_corroborated_rows(content,pages,coverage,unreconciled_benefit_rows)
    return rows if word_agreement is not None else []


def _corroborated_rows(content,pages,coverage,reader):
    rows=reader(pages)
    if not rows:return [],None
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    with pdfplumber.open(BytesIO(content)) as document:
        image_roles=_certification_images(document)
        if image_roles is None:return [],None
        independent=reader([(i+1,source_page(page).extract_text(layout=True,x_density=2,y_density=3) or '') for i,page in enumerate(document.pages)])
    signature=lambda values:[(_key(r),r.organization_code,r.printed_commission_total,r.printed_fee_total,
        [(p.component_id,p.source_label,p.amount) for p in r.payment_components]) for r in values]
    if signature(rows)!=signature(independent):return [],None
    from app.services.schedule_a_closed_source import _corroborate_numbered_words
    covered={**coverage}
    if image_roles:covered['non_payment_images']=image_roles
    rows,proof=_corroborate_numbered_words(content,rows,covered,reader=reader)
    if proof is not None:coverage.update(covered)
    return rows,proof


def _certification_images(document):
    """Only the issuer's bounded By/date signature field is nonpayment art."""
    from app.services.schedule_a_closed_source import _lines
    if len(document.pages)!=2 or any(p.annots for p in document.pages):return None
    if document.pages[0].images:return None
    page=document.pages[1]
    if not page.images:return []
    if len(page.images)!=1:return None
    words=page.extract_words(x_tolerance=1,y_tolerance=2)
    by=[w for w in words if w['text'].casefold()=='by:']
    cert=[w for w in words if w['text'].upper().startswith('CERTIFICATION:')]
    dates=[line for line in _lines(words) if re.fullmatch(r'(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}',
        ' '.join(w['text'] for w in line),re.I)]
    if len(by)!=1 or len(cert)!=1 or len(dates)!=1:return None
    date=dates[0][0];image=page.images[0]
    if not (cert[0]['bottom']<by[0]['top']<by[0]['bottom']<=image['top']<image['bottom']<=date['top']
            and by[0]['x0']-2<=image['x0']<image['x1']<=by[0]['x0']+page.width/3
            and abs(date['x0']-by[0]['x0'])<=2):return None
    return [{'page':2,'role':'issuer_certification_signature',
        'box':[image[k] for k in ('x0','top','x1','bottom')]}]
