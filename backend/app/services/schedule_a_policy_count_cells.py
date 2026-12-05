"""Verify the persons-covered cell in a complete native six-role policy grid."""
from datetime import datetime
import hashlib
from io import BytesIO
import re
from app.models import NormalizedExtractionField,SourceEvidence

# Public MetLife cover logo, visually inspected separately from filing values.
PUBLIC_COVER_LOGOS={(159,31,'c4c18b4f62208a49ba24ce32c524e599a150ecd2e06f205f5d34d7eaa34130b0')}


def _key(value):
    text=re.sub(r'^\s*\([a-g]\)\s*','',str(value or ''),flags=re.I)
    return re.sub(r'[^a-z]','',text.casefold())


def policy_count_values(cells):
    if len(cells)!=3 or any(len(row)!=6 for row in cells):return None
    headers=list(map(_key,cells[0]));sub=list(map(_key,cells[1]))
    if (headers[:2]!=['ein','naiccode'] or headers[2] not in {'contractoridentification','contractoridentificationnumber'}
            or headers[3]!='approximatenumberofpersonscoveredatendofpolicyorcontractyear'
            or headers[4:]!=['policyorcontractyear',''] or sub!=['','','','','from','to']):return None
    values=[re.sub(r'\s+',' ',str(v or '')).strip() for v in cells[2]]
    ein,naic,contract,count,start,end=values
    if (not re.fullmatch(r'\d{2}-\d{7}',ein) or not re.fullmatch(r'\d{5}',naic)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/-]{1,39}',contract)
            or not re.fullmatch(r'\d+(?:,\d{3})*',count)):return None
    try:
        if datetime.strptime(start,'%m/%d/%Y')>datetime.strptime(end,'%m/%d/%Y'):return None
    except ValueError:return None
    return ein,naic,contract,count.replace(',',''),start,end


def native_policy_count(content,pages,*,include_identity=False):
    if (not 1<=len(pages)<=12
            or not any(re.search(r'Name\s+of\s+insurance\s+carrier',text,re.I) for _,text in pages)
            or not any(re.search(r'\bEIN\s+NAIC\s+Code\s+Contract\s+or\b',re.sub(r'\s+',' ',text),re.I) for _,text in pages)):return []
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from PIL import Image
        from app.services.schedule_a_pdf_source import source_page
        from app.services.schedule_a_parallel_packet import LOGOS
        from app.services.schedule_a_closed_source import native_source_words_agree,_PDFIUM_LOCK
        from app.services.schedule_a_sunlife_period import _agree_cells
        reader=PdfReader(BytesIO(content))
        if reader.trailer['/Root'].get('/AcroForm') or any(page.get('/Annots') for page in reader.pages):return []
        for page in reader.pages:
            for picture in page.images:
                with Image.open(BytesIO(picture.data)) as image:
                    pixels=image.convert('RGB')
                    if (*pixels.size,hashlib.sha256(pixels.tobytes()).hexdigest()) not in LOGOS|PUBLIC_COVER_LOGOS:return []
        if not native_source_words_agree(content,len(pages)):return []
        records=[]
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as document,pdfium.PdfDocument(content) as independent:
            if len(document.pages)!=len(pages):return []
            for index,page in enumerate(document.pages):
                page=source_page(page)
                if not re.search(r'Name\s+of\s+insurance\s+carrier',pages[index][1],re.I):continue
                textpage=independent[index].get_textpage()
                try:
                    for table in page.find_tables():
                        values=policy_count_values(table.extract())
                        if values:
                            if not _agree_cells(table,textpage,page.height):return []
                            records.append((index+1,values))
                finally:textpage.close()
        if len(records)!=1:return []
        page,(ein,naic,contract,count,start,end)=records[0]
        quote=('Counts in covered-lives column: '+count+'\nEIN: '+ein+'\nNAIC Code: '+naic+'\nContract or identification number: '+contract
            +'\nApproximate number of persons covered at end of policy or contract year: '+count+'\nFrom: '+start+'\nTo: '+end)
        roles=[('1e. Persons Covered (End of Policy Year)',count)]
        if include_identity:
            roles=[('1b. Insurance Carrier EIN',ein),('1c. NAIC Code',naic),('1d. Contract/Policy Number',contract),*roles,
                ('1f. Policy Year Beginning Date',start),('1g. Policy Year Ending Date',end)]
        return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,page=page,source_text=quote,
            evidence=[SourceEvidence(provider='Schedule A covered-lives column' if label.startswith('1e.') else 'Independent native policy-grid identity cells',page=page,source_text=quote)])
            for label,value in roles]
    except Exception:return []
