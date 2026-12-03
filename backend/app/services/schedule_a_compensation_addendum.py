"""Close one Schedule A recipient block plus its named compensation addendum.

The addendum must repeat the same plan and contract. Its Schedule C fields
must be blank. Each positive bonus keeps its own literal recipient, address
and physical component; no similar-name affiliate merge is inferred.
"""
import re

from app.models import ScheduleABrokerPaymentComponent
from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_recipient_contract_tables import _row
from app.services.schedule_a_broker_roster import _money

CASH=re.compile(r'\$\s*(-?\d[\d,]*\.\d{2})(?![\d.])')
DECIMAL=re.compile(r'(?<![\d.])-?\d[\d,]*\.\d{2}(?![\d.])')
CONTRACT=re.compile(r'Contract\s+or\s+Identification\s+number\s*:\s*([A-Z0-9][A-Z0-9/-]*)',re.I)
RECIPIENT=re.compile(r'\(?a[.)]\s*Name\s+and\s+address\s+of\s+(?:the\s+)?agents?\s*,\s*brokers?\s*,?\s*(?:and|or)\s+other\s+persons\s+to\s+whom\s+(?:commissions\s+or\s+)?fees\s+were\s+paid\s*:\s*',re.I)


def _plan(text):
    matches=re.findall(r'Name\s+of\s+Plan\s*:\s*(.+?)(?=\bPart\s+I\b|\bSchedule\s+A\b)',text,re.I|re.S)
    return re.sub(r'\s+',' ',matches[0]).strip().casefold() if len(matches)==1 else None


def _identity(text):
    parts=[re.sub(r'\s+',' ',line).strip() for line in text.splitlines() if line.strip()]
    numeric_address = bool(parts and re.match(r'^\d+\s+\S', parts[0])
        and not re.search(r'\b(?:LLC|LLP|LP|INC|CORP|CORPORATION|COMPANY|LIMITED|PARTNERSHIP|ADVISORS|AGENCY|INSURANCE|BROKERAGE|SERVICES)\b', parts[0], re.I))
    if parts and (numeric_address
            or re.fullmatch(r'\d+\s+[A-Z0-9 .\x27-]+\s+(?:STREET|ST|ROAD|RD|AVENUE|AVE|BOULEVARD|BLVD|DRIVE|DR|PARKWAY|PKWY|LANE|LN|HIGHWAY|HWY|COURT|CT|WAY)\.?',parts[0],re.I)
            or re.fullmatch(r'P\.?\s*O\.?\s+BOX\s+\S+',parts[0],re.I)
            or re.fullmatch(r'[A-Z .\x27-]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?',parts[0],re.I)
            or re.fullmatch(r'(?:SUITE|STE|UNIT|BLDG|BUILDING)\s+[A-Z0-9-]+',parts[0],re.I)):
        # A missing payee name must not promote its street, postal line or
        # unit into a recipient. The source still needs a confirmed identity.
        return '',[]
    return (parts[0],parts[1:]) if parts else ('',[])


def _blank_schedule_c(text):
    if '$' in text or DECIMAL.search(text):return False
    body=re.split(r'\*\s*The\s+amounts\s+shown',text,maxsplit=1,flags=re.I)[0]
    labels=(r'\(?a[.)]\s*Name',r'\(?b[.)]\s*Employer\s+Identification\s+Number',
        r'\(?e[.)]\s*Fees\s+and\s+Commissions\s+paid\s+by\s+plan',
        r'\(?f[.)]\s*Nature\s+of\s+service\s+code',r'Bonus\s+Amount\s*:',
        r'Manual\s+Payment\s*:',r'Total\s*\(f\)\s*:')
    for line in body.splitlines():
        value=line.strip()
        if not value:continue
        if re.fullmatch(r'Part\s+I\s+Service\s+Provider\s+Information',value,re.I):continue
        if re.fullmatch(r'2[.]\s*List\s+service\s+providers\b.*',value,re.I):continue
        if any(re.fullmatch(label,value,re.I) for label in labels):continue
        return False
    return True


def addendum_roster(pages):
    mains=[(page,text) for page,text in pages if re.search(r'\b1[.]\s+Coverage\b',text,re.I)]
    appendices=[(page,text) for page,text in pages if re.search(r'Addendum\s+to\s+Schedules?\s+A\b',text,re.I)]
    if len(mains)!=1 or len(appendices)!=1:return []
    page,main=mains[0];extra_page,extra=appendices[0]
    if page==extra_page:return []
    if len(CASH.findall(extra))!=1 or len(DECIMAL.findall(extra))!=1 or extra.count('$')!=1:return []
    if re.search(r'(?:Bonus\s+Amount|Manual\s+Payment)\s*:\s*\$?\s*\d',main,re.I):return []
    contracts=[CONTRACT.findall(text) for text in (main,extra)]
    if any(len(values)!=1 for values in contracts) or contracts[0][0].casefold()!=contracts[1][0].casefold():return []
    if not _plan(main) or _plan(main)!=_plan(extra):return []
    if any(p not in {page,extra_page} and ('$' in t or DECIMAL.search(t)
        or RECIPIENT.search(t)) for p,t in pages):return []
    section=re.search(r'\b2[.]\s*Insurance\s+fees\s+and\s+commissions\s+paid\b(.+?)\bPart\s+III\b',main,re.I|re.S)
    if section is None:return []
    headings=list(RECIPIENT.finditer(section[1]))
    if len(headings)!=1:return []
    header,body=section[1][:headings[0].start()],section[1][headings[0].end():]
    total_commission=re.findall(r'Total\s+amount\s+of\s+commissions\s+paid\s*:\s*'+CASH.pattern,header,re.I)
    total_fees=re.findall(r'Total\s+fees\s+paid\s*/\s*amount\s*:\s*'+CASH.pattern,header,re.I)
    commission=re.search(r'\(?b[.)]\s*Amount\s+of\s+commissions\s+paid\s*:\s*'+CASH.pattern,body,re.I)
    fee=re.search(r'\(?c[.)]\s*Fees\s+paid\s*/\s*Amount\s*:\s*'+CASH.pattern,body,re.I)
    code=re.findall(r'Organi[sz]ational\s+Code\s*:\s*(0?\d)\b',body,re.I)
    if len(total_commission)!=1 or len(total_fees)!=1 or commission is None or fee is None or len(code)!=1:return []
    if (len(CASH.findall(header))!=2 or len(DECIMAL.findall(header))!=2
            or len(CASH.findall(body))!=2 or len(DECIMAL.findall(body))!=2):return []
    if _money(total_commission[0])!=_money(commission[1]) or _money(total_fees[0])!=_money(fee[1]):return []
    name,address=_identity(body[:commission.start()])
    main_row=_row(name,address,_money(commission[1]),_money(fee[1]),page,section[0],provider='Closed Schedule A recipient labels')
    if main_row is None:return []
    main_row.organization_code=code[0];main_row.organization_code_defaulted=False
    main_row.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-{page}-{label}',source_label=label,
        amount=value,source_page=page,source_text=section[0]) for label,value in [('Commission',commission[1]),('Fees',fee[1])]]
    parts=re.split(r'(?im)^\s*Schedule\s+C\s*$',extra,maxsplit=1)
    if len(parts)!=2 or not _blank_schedule_c(parts[1]):return []
    headings=list(RECIPIENT.finditer(parts[0]))
    if len(headings)!=1:return []
    detail=parts[0][headings[0].end():]
    bonus=re.search(r'Bonus\s+Amount\s*:\s*'+CASH.pattern,detail,re.I)
    if bonus is None or len(CASH.findall(detail))!=1 or len(DECIMAL.findall(detail))!=1:return []
    # An unlabelled/manual payment has no confirmed category and remains reviewable.
    tail=detail[bonus.end():]
    if not re.fullmatch(r'\s*Manual\s+Payment\s*:\s*Total\s*\(b\)\s*:\s*',tail,re.I):return []
    name,address=_identity(detail[:bonus.start()])
    row=_row(name,address,'0.00','0.00',extra_page,headings[0][0]+detail,provider='Named Schedule A bonus addendum')
    if row is None:return []
    row.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-{extra_page}-bonus',
        source_label='Bonus Amount',amount=bonus[1],source_page=extra_page,source_text=headings[0][0]+detail)]
    return apply_payment_policy([main_row,row])
