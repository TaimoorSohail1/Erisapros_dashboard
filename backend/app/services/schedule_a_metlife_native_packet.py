"""Complete native MetLife packets with separate three-column payment grids."""
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import hashlib,json,re
from pypdf.errors import PdfReadError
from app.models import ScheduleABrokerPaymentComponent
from app.services.schedule_a_native_brokers import _row,mark_closed_roster,mark_section_totals
from app.services.schedule_a_parallel_category_tables import _amount,_flat,_key,_require,_payment_label

PUBLIC_PATH=Path(__file__).with_name('schedule_a_metlife_native_public.json')
PUBLIC=json.loads(PUBLIC_PATH.read_text()) if PUBLIC_PATH.exists() else {}
LOGO=(159,31,'c4c18b4f62208a49ba24ce32c524e599a150ecd2e06f205f5d34d7eaa34130b0')
HEADING='Name and address of the agents, brokers or other persons to whom commissions or fees were paid'


def front_roles(outside,values):
    ein,naic,contract,count,start,end=values
    year=re.findall(r'For calendar plan year (\d{4}) or fiscal',outside)
    sponsor=re.findall(r"Plan sponsor's name as shown on line (.+?) Employer Identification#: 2a of Form 5500:",outside)
    carrier=re.findall(r'Name of insurance carrier: (.+?) 2\. Insurance fees and commissions',outside)
    totals=re.findall(r'Total Amount of commissions paid: ([\d,.]+) Total fees paid/amount: ([\d,.]+)$',outside)
    _require(len(year)==len(sponsor)==len(carrier)==len(totals)==1,'Competing primary roles')
    _require(outside.count('Total Amount of commissions paid:')==outside.count('Total fees paid/amount:')==1,'Competing section totals')
    name='METROPOLITAN LIFE INSURANCE COMPANY'
    _require(carrier[0]==name+' '+name,'Unknown primary insurer role')
    canonical=outside
    replacements=[(start,'{FROM}'),(end,'{TO}'),(sponsor[0],'{SPONSOR}'),(name+' '+name,'{CARRIER}'),
        ('Total Amount of commissions paid: '+totals[0][0]+' Total fees paid/amount: '+totals[0][1],
         'Total Amount of commissions paid: {COMMISSION} Total fees paid/amount: {FEES}')]
    for value,placeholder in replacements:
        _require(canonical.count(value)==1,'Unclear primary role boundary');canonical=canonical.replace(value,placeholder)
    _require(len(re.findall(r'\b'+year[0]+r'\b',canonical))==2,'Inconsistent printed form years')
    canonical=re.sub(r'\b'+year[0]+r'\b','{YEAR}',canonical)
    return {'ein':ein,'naic':naic,'contract':contract,'count':count,'start':start,'end':end,'year':year[0],
        'sponsor':sponsor[0],'totals':tuple(_amount(v) for v in totals[0]),'canonical':canonical}


def cover_roles(cover,contact,sponsor):
    marker='The Employee Retirement'
    _require(cover.count(marker)==1,'Unclear cover boundary')
    prefix,body=cover.split(marker)
    issuer='Metropolitan Life Insurance Company Sales & Broker Compensation Services 501 U.S. Highway 22, 2nd Floor - West Bridgewater, NJ 08807 '
    _require(prefix.startswith(issuer),'Unknown cover issuer')
    match=re.fullmatch(r'Date: (\d{2}/\d{2}/\d{4}) Attention: ([A-Za-z .,-]{1,100}) Customer Name: (.+?) Address Line 1: ([A-Za-z0-9 #.,/-]{1,150}) Address Line 2: ([A-Za-z0-9 #.,/-]{0,100})City: ([A-Za-z .-]{1,80}) State: ([A-Z]{2}) Zip Code: (\d{5}(?:-\d{4})?) ?',prefix[len(issuer):])
    _require(match and match[3]==sponsor,'Unbound cover customer')
    datetime.strptime(match[1],'%m/%d/%Y')
    # Contact details cannot hide an additional payment paragraph.
    match_contact=re.fullmatch(r'(.+?) MetLife Account Representative Name : ([A-Za-z .,-]{1,100}) Phone Number : ([+()\d -]{7,35}) or 800-ASK-4-MET and MetLife will assist you in obtaining this information\. MetLife appreciates your business\.',contact)
    _require(match_contact,'Unaccounted contact continuation')
    return marker+body,match_contact[1]


def identity_blocks(outside):
    pieces=outside.split(HEADING)
    _require(len(pieces)==3 and not pieces[0].strip(),'Incomplete recipient blocks')
    result=[]
    for body in pieces[1:]:
        match=re.fullmatch(r' Name: (.{2,100}?) Address Line 1: (.{2,120}?) Address Line 2: (.{0,100}?)City: (.{2,80}?) State: ([A-Z]{2}) Organization Zip Code: (\d{5}(?:-\d{4})?) (0?\d) code: ?',body)
        _require(match,'Unaccounted recipient identity content')
        name,street,second,city,state,postal,code=match.groups()
        _require(not second.strip(),'Unverified secondary address line')
        result.append((name,street,city,state,postal,str(int(code))))
    return result


def category_grid(values,category,page,number):
    _require(len(values)>=3 and all(len(r)==3 for r in values),'Unknown payment grid shape')
    _require([_flat(v) for v in values[0]]==[category,'',''] and values[1]==['Coverage','Amount','Purpose'],'Unknown category headings')
    final=[_flat(v) for v in values[-1]]
    _require(final[0]=='' and final[2]=='Sub Total','Missing explicit category subtotal')
    total=_amount(final[1]);components=[];sum_value=Decimal(0)
    for index,row in enumerate(values[2:-1],2):
        coverage,amount,purpose=map(_flat,row)
        _require(coverage in {'LIFE','AD&D'} and purpose,'Unclassified coverage or payment')
        value=_amount(amount);sum_value+=value
        from app.services.broker_payment_policy import payment_category
        label=_payment_label(purpose,0 if category=='Commissions Paid' else 1)
        _require(payment_category(label)==('COMMISSION' if category=='Commissions Paid' else 'FEE'),'Payment purpose disagrees with its physical category')
        components.append(ScheduleABrokerPaymentComponent(component_id=f'page-{page}-table-{number}-row-{index}',
            source_label=label,amount=format(value,'.2f'),source_page=page,source_text=json.dumps(values)))
    _require(sum_value==total,'Payment details do not match their subtotal')
    return total,components


def corroborated_metlife_native_packet(content,pages,coverage):
    if len(pages)!=6 or pages[0][1].strip() or 'Sales & Broker Compensation Services' not in _flat(pages[1][1]):return [],None
    try:
        import pdfplumber,pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK,ClosedSourceProof,native_source_words_agree
        from app.services.schedule_a_broker_roster import _fingerprint
        from app.services.schedule_a_parallel_packet import _outside_words,_read_cells
        from app.services.schedule_a_policy_count_cells import policy_count_values
        reader=PdfReader(BytesIO(content));root=reader.trailer['/Root']
        from app.services.schedule_a_blank_pages import attest_blank_pages
        attest_blank_pages(content,pages,coverage)
        _require(len(reader.pages)==6 and [n for n,_ in pages]==list(range(1,7)) and coverage.get('page_count')==6
            and len(coverage.get('pages',[]))==6 and all(p.get('readable') for p in coverage['pages']),'Incomplete original coverage')
        _require(not root.get('/AcroForm') and not root.get('/OCProperties') and not (root.get('/Names') or {}).get('/EmbeddedFiles'),'Unaccounted embedded content')
        for n,page in enumerate(reader.pages):
            _require(not page.get('/Annots'),'Unaccounted annotation')
            for picture in page.images:
                rgb=picture.image.convert('RGB');_require(n==1 and (*rgb.size,hashlib.sha256(rgb.tobytes()).hexdigest())==LOGO,'Unaccounted image')
        _require(native_source_words_agree(content,6),'Independent packet words disagree')
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
            _require(len(doc.pages)==6,'Source count changed')
            ts=[p.find_tables() for p in doc.pages]
            _require(list(map(len,ts))==[0,1,0,2,5,2],'Unaccounted packet table')
            _require(not doc.pages[0].extract_words() and not doc.pages[0].images,'Unaccounted initial page')
            for n,label in [(1,'Cover Letter'),(3,'Part I'),(4,'Part I'),(5,'Part III')]:
                _require(ts[n][0].extract()==[[label,'']],'Unknown page role')
            _require(all(400<i['x0']<i['x1']<590 and 80<i['top']<i['bottom']<125 for i in doc.pages[1].images),'Unaccounted image location')
            outside=[_outside_words(p,t) for p,t in zip(doc.pages,ts)]
            values=policy_count_values(ts[3][1].extract());_require(values,'Unclear policy ownership')
            metadata=front_roles(outside[3],values)
            cover,contact=cover_roles(outside[1],outside[2],metadata['sponsor'])
            _require(metadata['canonical']==PUBLIC.get('front') and cover==PUBLIC.get('cover') and contact==PUBLIC.get('contact')
                and outside[5]==PUBLIC.get('closing'),'Unaccounted packet text')
            identities=identity_blocks(outside[4]);rows=[]
            for i in [1,3,4,5]:
                tp=independent[i].get_textpage()
                try:
                    for table in ts[i]:_read_cells(table,tp,doc.pages[i].height)
                finally:tp.close()
            for n,identity in enumerate(identities):
                name,street,city,state,postal,code=identity
                left,right=ts[4][1+2*n:3+2*n]
                _require(abs(left.bbox[1]-right.bbox[1])<.1 and left.bbox[2]<right.bbox[0],'Unbound category pair')
                commission,cc=category_grid(left.extract(),'Commissions Paid',5,1+2*n)
                fees,fc=category_grid(right.extract(),'Fees Paid',5,2+2*n)
                row=_row(name,[street,city+', '+state+' '+postal],format(commission,'.2f'),format(fees,'.2f'),5,
                    outside[4],provider='Independent complete native MetLife category cells')
                _require(row,'Missing named recipient');row.organization_code=code;row.organization_code_defaulted=False
                row.payment_components=cc+fc;rows.append(row)
            _require(tuple(sum(Decimal(getattr(r,k)) for r in rows) for k in ['commission_total','fee_total'])==metadata['totals'],'Recipient totals disagree with printed section totals')
            premium=ts[5][1].extract()
            _require(premium[0]==['Coverage','Amount'] and premium[-1][0]==''
                and {r[0] for r in premium[1:-1]}=={'LIFE','AD&D'}
                and sum(_amount(r[1]) for r in premium[1:-1])==_amount(premium[-1][1]),'Unaccounted premium grid')
        mark_section_totals(rows,*(format(v,'.2f') for v in metadata['totals']),[])
        mark_closed_roster(rows,'Every physical recipient and category detail, subtotal and printed section total agrees independently across the complete native packet.')
        digest=hashlib.sha256(content).hexdigest()
        return rows,ClosedSourceProof(digest,_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
    except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError,PdfReadError):return [],None
