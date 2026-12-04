"""Read separate contract and lives counts on a labelled NVA report."""
from datetime import datetime
import hashlib
from io import BytesIO
import re
from app.models import NormalizedExtractionField,SourceEvidence

# Public NVA logo inspected independently of customer data.
PUBLIC_LOGO=(651,291,'0dc159699a089b3289c8190b3a250f71c2b0385e9def15b71ba07678b5632059')


def labelled_counts(pages):
    if len(pages)!=1 or pages[0][0]!=1:return None
    text=re.sub(r'\s+',' ',pages[0][1])
    if any(len(re.findall(r'\b'+role+r'\b',text,re.I))!=1 for role in ['Counts','Contracts','Lives']):return None
    patterns=[r'National Vision Administrators, L\.L\.C\.',r'FORM 5500 DATA',
        r'NVA Group #:\s*(\d+)(?!\d)',r'Heartland EIN#:\s*(\d{2}-\d{7})(?!\d)',
        r'NAIC Code:\s*(\d{5})(?!\d)',r'For the Period:\s*(\d{4}-\d{2}-\d{2})\s+to\s+(\d{4}-\d{2}-\d{2})',
        r'Counts\s+Contracts\s+(\d+(?:,\d{3})*)\s+Lives\s+(\d+(?:,\d{3})*)\s+Rates']
    matches=[list(re.finditer(pattern,text,re.I)) for pattern in patterns]
    if any(len(items)!=1 for items in matches):return None
    carriers=[]
    for line in pages[0][1].splitlines():
        role=re.match(r'^\s*Carrier:\s*(.+)$',line,re.I)
        if role:carriers.append(re.split(r'\s{2,}',role[1].strip(),maxsplit=1)[0])
    if len(carriers)!=1 or not re.fullmatch(r'[A-Za-z][A-Za-z &.,\'-]{2,69}',carriers[0]):return None
    contract=matches[2][0][1];ein=matches[3][0][1];naic=matches[4][0][1]
    start,end=matches[5][0].groups();contracts,lives=matches[6][0].groups()
    if int(lives.replace(',',''))<int(contracts.replace(',','')):return None
    try:
        if datetime.fromisoformat(start)>datetime.fromisoformat(end):return None
    except ValueError:return None
    return contract,ein,naic,start,end,contracts.replace(',',''),lives.replace(',',''),carriers[0]


def nva_population(content,pages):
    selected=labelled_counts(pages)
    if selected is None:return []
    from pypdf import PdfReader
    from PIL import Image
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_closed_source import native_source_words_agree
    reader=PdfReader(BytesIO(content))
    if len(reader.pages)!=1 or reader.trailer['/Root'].get('/AcroForm') or reader.pages[0].get('/Annots'):return []
    for picture in reader.pages[0].images:
        with Image.open(BytesIO(picture.data)) as image:
            pixels=image.convert('RGB')
            if (*pixels.size,hashlib.sha256(pixels.tobytes()).hexdigest())!=PUBLIC_LOGO:return []
    if not native_source_words_agree(content,1):return []
    with pdfplumber.open(BytesIO(content)) as pdf:
        physical=[(1,source_page(pdf.pages[0]).extract_text(layout=True) or '')]
    if labelled_counts(physical)!=selected:return []
    contract,ein,naic,start,end,contracts,lives,carrier=selected
    quote=('Counts in covered-lives column: '+lives+'\nNVA Group #: '+contract
        +'\nHeartland EIN#: '+ein+'\nNAIC Code: '+naic+'\nFor the Period: '+start+' to '+end
        +'\nContracts: '+contracts+'\nLives: '+lives+'\nCarrier: '+carrier)
    labels=['1a. Name of Insurance Company','1b. Insurance Carrier EIN','1c. NAIC Code','1d. Contract/Policy Number',
        '1e. Persons Covered (End of Policy Year)','1f. Policy Year Beginning Date','1g. Policy Year Ending Date']
    values=[carrier,ein,naic,contract,lives,datetime.fromisoformat(start).strftime('%m/%d/%Y'),datetime.fromisoformat(end).strftime('%m/%d/%Y')]
    return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,page=1,source_text=quote,
        evidence=[SourceEvidence(provider='Schedule A covered-lives column' if label.startswith('1e.') else 'Two independent labelled NVA policy-role reads',page=1,source_text=quote)]) for label,value in zip(labels,values)]
