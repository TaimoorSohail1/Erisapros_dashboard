"""A closed Broker Name and Address / Commission / Fees summary grid.

The independent read uses word coordinates for the two category columns.
All currency-bearing rows after the heading must be explained; extra or
unreadable payments and repeated Schedule A headings prevent a proof.
"""
from collections import Counter
from decimal import Decimal
from io import BytesIO
import hashlib,json,re

from app.models import ScheduleABrokerPaymentComponent
from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_broker_roster import _money,_key,_fingerprint
from app.services.schedule_a_native_brokers import _row
from app.services.schedule_a_recipient_contract_tables import _finish

HEADER=re.compile(r'Broker\s+Name\s+and\s+Address\s{2,}Commissions?\s{2,}Fees\b',re.I)
CASH=re.compile(r'\$\s*(-?\d[\d,]*\.\d{2})(?!\d)')
DECIMAL_CELL=re.compile(r'(?<![\d.])-?\d[\d,]*\.\d{2}(?![\d.])')

# Public Ameritas issuer logos and the generic ameritas.com/sign-in QR code.
# These are decoded image pixels, never client, document or payment hashes.
# Both QR encodings were independently decoded to the same public portal URL.
PUBLIC_HEADER_IMAGES = {
    (495, 207, 'a9066d90fec4bfa9eb1fe5b98f8a853c2fbd9e1a2836f82556b5eec5e191fe11'): 'issuer_logo',
    (702, 207, 'abb9bf2ea0bb1ac93043ee7f1cf512dbc8d9ce84a82e023046efbbea5ea4b449'): 'issuer_logo',
    (140, 140, '525adf56a8398387b570dfcbf294dd4f28834f89170be9b62ecbc353b6878459'): 'public_account_access_qr',
    (140, 140, 'a86cfdb745d749eb24f41732ceaa967819b755b6c3a64d36b6e772dd4a0a04d9'): 'public_account_access_qr',
}


def _address_line(value):
    return bool(re.match(r'^(?:P\.?\s*O\.?\s+BOX\b|\d+\b|SUITE\b|STE\b|UNIT\b|BLDG\b|BUILDING\b|FLOOR\b|#)',value,re.I)
        or re.fullmatch(r"[A-Z][A-Z .'-]+\s+[A-Z]{2}\s+\d{5}(?:[ -]\d{4})?",value,re.I))


def _address(lines):
    result=[]
    for line in lines:
        value=re.sub(r'\s+',' ',line).strip()
        if not value:
            if result:break
            continue
        if not _address_line(value):break
        value=re.sub(r'(\b[A-Z]{2})\s+(\d{5})\s+(\d{4})$',r'\1 \2-\3',value,flags=re.I)
        result.append(value)
    return result


def _component_row(name,address,commission,fees,page,quote,key):
    if re.fullmatch(r'(?:Bonus\s+Amount|Additional\s+Compensation|Total(?:\s+Commission|\s+Fees)?|Payment\s+Amount)',name,re.I):return None
    row=_row(name,address,commission,fees,page,quote,provider='Closed compact recipient category cells')
    if row is None:return None
    row.payment_components=[ScheduleABrokerPaymentComponent(component_id=key+'-'+label,source_label=label,
        amount=value,source_page=page,source_text=quote) for label,value in [('Commission',commission),('Fees',fees)]]
    return apply_payment_policy([row])[0]


def _merged(rows):
    return _finish(rows,sum((Decimal(r.commission_total) for r in rows),Decimal(0)),
        sum((Decimal(r.fee_total) for r in rows),Decimal(0)),printed_totals=False) if rows else []


def text_grid_rows(pages):
    combined='\n'.join(t for _,t in pages)
    headers=[(page,text,match) for page,text in pages for match in HEADER.finditer(text)]
    if len(headers)!=1 or re.search(r'Name\s+and\s+Address\s+of\s+(?:Recipient|Agent)|(?im:^\s*Schedule\s+C\s*$)',combined,re.I):return []
    if re.search(r'(?:Bonus\s+Amount|Additional\s+Compensation)\s*:?\s*\$?\s*\d',combined,re.I):return []
    page,text,header=headers[0]
    for line in text[:header.start()].splitlines():
        if '$' not in line and not DECIMAL_CELL.search(line):continue
        premium=re.search(r'Gross\s+Premium\s+Paid\s*:\s*'+CASH.pattern+r'\s*$',line,re.I)
        cells=list(CASH.finditer(line))
        if (premium is None or len(cells)!=1 or line.count('$')!=1
                or len(DECIMAL_CELL.findall(line))!=1 or cells[0][1]!=premium[1]
                or re.search(r'\b(?:commission|fees?|broker|compensation|bonus|paid|payment|amount)\b',line[:premium.start()],re.I)):
            return []
    # This format closes on the same page; another page may be genuinely blank
    # but cannot hide an additional currency payment or recipient caption.
    if any(p!=page and ('$' in t or DECIMAL_CELL.search(t)) for p,t in pages):return []
    body=text[header.end():];lines=body.splitlines();rows=[];closed=False
    for index,line in enumerate(lines):
        cells=list(CASH.finditer(line))
        if not cells:
            if '$' in line or DECIMAL_CELL.search(line):return []
            if rows and line.strip() and not _address_line(re.sub(r'\s+',' ',line).strip()):closed=True
            continue
        if closed or len(cells)!=2 or line.count('$')!=2 or len(DECIMAL_CELL.findall(line))!=2:return []
        name=line[:cells[0].start()].strip()
        if not name or line[cells[0].end():cells[1].start()].strip() or line[cells[1].end():].strip():return []
        address=_address(lines[index+1:])
        quote=header[0]+'\n'+line+'\n'+'\n'.join(address)
        row=_component_row(re.sub(r'\s+',' ',name),address,_money(cells[0][1]),_money(cells[1][1]),page,quote,f'page-{page}-row-{index}')
        if row is None:return []
        rows.append(row)
    return _merged(rows)


def coordinate_grid_rows(document, *, x_tolerance=1):
    from app.services.schedule_a_closed_source import _lines
    from app.services.schedule_a_pdf_source import source_page
    grids=[]
    for page_index,page in enumerate(document.pages,1):
        lines=_lines(source_page(page).dedupe_chars().extract_words(x_tolerance=x_tolerance,y_tolerance=2))
        for index,words in enumerate(lines):
            text=' '.join(w['text'] for w in words)
            if not re.search(r'Broker\s+Name\s+and\s+Address\s+Commissions?\s+Fees\b',text,re.I):continue
            commission=next((w for w in words if re.fullmatch(r'Commissions?',w['text'],re.I)),None)
            fee=next((w for w in words if w['text'].casefold()=='fees'),None)
            address=next((w for w in words if w['text'].casefold()=='address'),None)
            if not commission or not fee or not address:return []
            left=(address['x1']+commission['x0'])/2
            boundary=((commission['x0']+commission['x1'])/2+(fee['x0']+fee['x1'])/2)/2
            rows=[]
            for number,cells in enumerate(lines[index+1:],index+1):
                if not any('$' in w['text'] for w in cells):continue
                paid=[w for w in cells if re.fullmatch(r'\$-?\d[\d,]*\.\d{2}',w['text'])]
                if len(paid)!=2 or sum('$' in w['text'] for w in cells)!=2:return []
                if not left < paid[0]['x0'] < paid[0]['x1'] < boundary < paid[1]['x0']:return []
                name=' '.join(w['text'] for w in cells if w['x1']<left)
                if any(w not in paid and w['x1']>=left for w in cells):return []
                following=[' '.join(w['text'] for w in line) for line in lines[number+1:]]
                recipient_address=_address(following)
                quote=text+'\n'+' '.join(w['text'] for w in cells)+'\n'+'\n'.join(recipient_address)
                row=_component_row(name,recipient_address,_money(paid[0]['text']),_money(paid[1]['text']),page_index,quote,
                    f'page-{page_index}-y-{paid[0]["top"]}')
                if row is None:return []
                rows.append(row)
            grids.append(rows)
    return _merged(grids[0]) if len(grids)==1 else []


def _header_images(content, document):
    from pypdf import PdfReader
    from app.services.schedule_a_closed_source import _lines
    from app.services.schedule_a_pdf_source import source_page
    roles=[];reader=None
    for number,page in enumerate(document.pages,1):
        if page.annots:
            raise ValueError('Source annotations need review')
        if not page.images:
            continue
        if number!=1:
            raise ValueError('Unread image outside the issuer header')
        lines=_lines(source_page(page).extract_words(x_tolerance=2,y_tolerance=2))
        anchors=[min(w['top'] for w in line) for line in lines
                 if re.search(r'\bPolicy\s*#\s*[A-Z0-9-]+', ' '.join(w['text'] for w in line), re.I)]
        if len(anchors)!=1:
            raise ValueError('Missing or competing policy header')
        if reader is None:
            reader=PdfReader(BytesIO(content))
        for image in page.images:
            x0,top,x1,bottom=[image[k] for k in ('x0','top','x1','bottom')]
            if not (0<=x0<x1<=page.width and 0<=top<bottom<anchors[0]):
                raise ValueError('Image overlaps source policy or payment content')
            decoded=reader.pages[number-1].images['/'+image['name']].image.convert('RGB')
            try:
                digest=hashlib.sha256(decoded.tobytes()).hexdigest()
                role=PUBLIC_HEADER_IMAGES.get((*decoded.size,digest))
            finally:
                decoded.close()
            if not role or any(r['role']==role for r in roles):
                raise ValueError('Unknown or repeated issuer-header image')
            roles.append({'page':number,'role':role,'box':[x0,top,x1,bottom],'pixel_sha256':digest})
    return roles


def corroborated_compact_grid(content,pages,coverage):
    native=text_grid_rows(pages)
    if not native:return [],None
    import pdfplumber
    expected=Counter(_key(r) for r in native)
    try:
        with pdfplumber.open(BytesIO(content)) as document:
            if len(document.pages)!=coverage.get('page_count'):return [],None
            images=_header_images(content,document)
            physical=coordinate_grid_rows(document)
            modes=[1]
            if not physical or Counter(_key(r) for r in physical)!=expected:
                # Actual character gaps can split tightly tracked printed words.
                # Two bounded spacings must independently recover every same
                # name, address, category and amount; no letters are repaired.
                modes=[2,3]
                for tolerance in modes:
                    physical=coordinate_grid_rows(document,x_tolerance=tolerance)
                    if not physical or Counter(_key(r) for r in physical)!=expected:return [],None
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        return [],None
    from app.services.schedule_a_closed_source import ClosedSourceProof,native_source_words_agree
    if not native_source_words_agree(content,len(pages)):return [],None
    coverage['native_compact_coordinate_tolerances']=modes
    if images:coverage['non_payment_images']=images
    return native,ClosedSourceProof(hashlib.sha256(content).hexdigest(),_fingerprint(native),
        hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
