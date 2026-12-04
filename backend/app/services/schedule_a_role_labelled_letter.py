"""Corroborate an insurance letter with distinct administrator/insurer roles."""
from datetime import datetime
from decimal import Decimal,ROUND_HALF_UP
import hashlib,json,re
from io import BytesIO

from app.models import ScheduleABrokerPaymentComponent
from app.services.schedule_a_native_brokers import _row,mark_closed_roster

DATE=r'\d{1,2}/\d{1,2}/\d{4}'
NUMBER=r'\d+(?:,\d{3})*'
MONEY=NUMBER+r'\.\d{2}'
IDENTIFIER=r'[A-Za-z0-9][A-Za-z0-9./_-]*(?:\s*,\s*[A-Za-z0-9][A-Za-z0-9./_-]*)*'
BODY=re.compile(
    r'(?P<issued>'+DATE+r') Schedule A Form 5500 '
    r'Name of Plan Sponsor: (?P<sponsor>[^:]{2,160}?) Name of Plan: (?P<plan>[^:]{2,160}?) '
    r'Contracts \(subgroups included\): (?P<contract>'+IDENTIFIER+r') '
    r"(?P<administrator>[A-Za-z0-9 .&()-]{2,80}?)['\u2019]s EIN: (?P<administrator_ein>\d{2}-\d{7}) "
    r'Insurer: (?P<carrier>[^:]{2,120}?) Insurer[\'\u2019]s EIN: (?P<ein>\d{2}-\d{7}) '
    r'Insurer[\'\u2019]s NAIC Code: (?P<naic>\d{5}) '
    r'Number of Persons Covered \(as of (?P<count_date>'+DATE+r')\): Total '
    r'Members (?P<members>'+NUMBER+r') Dependents (?P<dependents>'+NUMBER+r') '
    r'Spouse (?P<spouses>'+NUMBER+r') (?P<persons>'+NUMBER+r') '
    r'Policy/Contract Year: (?P<begin>'+DATE+r')\s*-\s*(?P<end>'+DATE+r') '
    r'Gross Premiums Paid: \$\s*(?P<premium>'+MONEY+r') '
    r'Unpaid Premiums as of (?P<unpaid_date>'+DATE+r'): \$\s*(?P<unpaid>'+MONEY+r') '
    r'Commissions?: (?P<payments>.+)',re.I)
PAYMENT=re.compile(r'(?P<name>[^$%:]{2,120}?)\s+(?P<rate>-?\d+(?:\.\d+)?)%\s+\$\s*(?P<amount>'+MONEY+r')',re.I)


def _flat(text):return re.sub(r'\s+',' ',text).strip()


def _decode(pages):
    if not pages or any(text.strip() for _,text in pages[1:]):raise ValueError('Unknown continuation source')
    match=BODY.fullmatch(_flat(pages[0][1]))
    if match is None:raise ValueError('Incomplete labelled insurer letter')
    metadata=match.groupdict();cash=lambda value:Decimal(value.replace(',',''))
    begin,end=[datetime.strptime(metadata[k],'%m/%d/%Y') for k in ('begin','end')]
    datetime.strptime(metadata['issued'],'%m/%d/%Y')
    if begin>end or any(datetime.strptime(metadata[k],'%m/%d/%Y')!=end for k in ('count_date','unpaid_date')):
        raise ValueError('Competing source periods')
    if sum(int(metadata[k].replace(',','')) for k in ('members','dependents','spouses'))!=int(metadata['persons'].replace(',','')):
        raise ValueError('Unreconciled covered population')
    from app.services.extractor import is_probable_person_or_entity_name
    if not is_probable_person_or_entity_name(metadata['carrier']):raise ValueError('Invalid insurer identity')
    rows=[];cursor=0
    for index,payment in enumerate(PAYMENT.finditer(metadata['payments'])):
        if metadata['payments'][cursor:payment.start()].strip():raise ValueError('Unassigned payment text')
        cursor=payment.end();name=payment['name'].strip();amount=cash(payment['amount'])
        rate=abs(Decimal(payment['rate']))
        if not 0<rate<=100 or (cash(metadata['premium'])*rate/100).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)!=amount:
            raise ValueError('Inconsistent printed percentage and payment')
        # The printed money cell supplies its sign. A separator before a rate
        # is not permission to negate the separately printed positive amount.
        row=_row(name,[],format(amount,'.2f'),'0.00',1,payment[0],provider='Two complete labelled insurance-letter reads')
        if row is None:raise ValueError('Unnamed commission recipient')
        row.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-1-commission-recipient-{index+1}',
            source_label='Commission',amount=format(amount,'.2f'),source_page=1,source_text=payment[0])]
        rows.append(row)
    if not 1<=len(rows)<=20 or metadata['payments'][cursor:].strip():raise ValueError('Incomplete commission section')
    metadata['dates']=[begin.strftime('%m/%d/%Y'),end.strftime('%m/%d/%Y')]
    return metadata,rows


def corroborated_insurance_letter(content,pages,coverage=None):
    if not pages or not re.search(r'Contracts\s*\(subgroups included\)',pages[0][1],re.I):return None
    try:
        if [n for n,_ in pages]!=list(range(1,len(pages)+1)) or not 1<=len(pages)<=3:return None
        answer=_decode(pages)
        import pdfplumber
        from app.services.schedule_a_pdf_source import source_page
        art=[]
        with pdfplumber.open(BytesIO(content)) as doc:
            if len(doc.pages)!=len(pages) or any(p.annots for p in doc.pages):return None
            for index,p in enumerate(doc.pages):
                if not p.images:continue
                words=source_page(p).extract_words()
                if index or not words or any(image['bottom']>=min(w['top'] for w in words) for image in p.images):return None
                art.extend({'page':index+1,'role':'header_artwork_above_source_text','box':[image[k] for k in ('x0','top','x1','bottom')]} for image in p.images)
            independent=[(i+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '') for i,p in enumerate(doc.pages)]
        other=_decode(independent)
        signature=lambda a:(_flat(json.dumps(a[0],sort_keys=True)).casefold(),[(r.name.casefold(),r.commission_total,r.fee_total) for r in a[1]])
        if signature(answer)!=signature(other):return None
        from app.services.schedule_a_closed_source import native_source_words_agree,ClosedSourceProof
        if not native_source_words_agree(content,len(pages)):return None
        from app.services.extractor import _broker_page_coverage
        from app.services.schedule_a_blank_pages import attest_blank_pages
        from app.services.schedule_a_broker_roster import _fingerprint
        metadata,rows=answer;digest=hashlib.sha256(content).hexdigest()
        if coverage is None:coverage={'source_sha256':digest,'page_count':len(pages),'pages':_broker_page_coverage(pages)}
        attest_blank_pages(content,pages,coverage)
        if any(not p.get('readable') for p in coverage.get('pages',[])):return None
        coverage.update(source_contract=metadata['contract'],source_carrier_ein=metadata['ein'],source_policy_period=metadata['dates'],
            source_layout='Labelled administrator and insurer letter',physical_money_cells=len(rows)+2)
        if art:coverage['non_payment_images']=art
        mark_closed_roster(rows,'Both complete original reads agree on the labelled insurer and contract. Every named positive commission cell is retained once; premiums and unpaid premiums are separate. No aggregate total is claimed as printed, and blank continuation pages are physically verified.')
        coverage_hash=hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        return metadata,rows,coverage,ClosedSourceProof(digest,_fingerprint(rows),coverage_hash)
    except (ValueError,TypeError,KeyError,IndexError):return None


def insurance_letter_identity(content,pages):
    answer=corroborated_insurance_letter(content,pages)
    if answer is None:return []
    from app.models import NormalizedExtractionField,SourceEvidence
    metadata=answer[0]
    pairs=[('1a. Name of Insurance Company',metadata['carrier'],'Insurer: '+metadata['carrier']),
        ('1b. Insurance Carrier EIN',metadata['ein'],"Insurer's EIN: "+metadata['ein']),
        ('1c. NAIC Code',metadata['naic'],"Insurer's NAIC Code: "+metadata['naic']),
        ('1d. Contract/Policy Number',metadata['contract'],'Contracts (subgroups included): '+metadata['contract'])]
    return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,page=1,source_text=quote,
        evidence=[SourceEvidence(provider='Two complete labelled insurer-role reads',page=1,source_text=quote)]) for label,value,quote in pairs]
