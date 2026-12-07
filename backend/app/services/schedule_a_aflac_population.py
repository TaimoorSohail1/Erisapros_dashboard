"""Verify the single group-owned covered count on an Aflac earnings report."""
from datetime import datetime
from io import BytesIO
import re
from app.models import NormalizedExtractionField,SourceEvidence


def labelled_group_count(pages):
    if not pages or [n for n,_ in pages]!=list(range(1,len(pages)+1)) or len(pages)>30:return None
    text=re.sub(r'\s+',' ',' '.join(t for _,t in pages))
    patterns=[r'SCHEDULE A EARNINGS REPORT',r'\bAFLAC\b',
        r'Group Number\s+Total Premium Collected\s+Group Covered Count\s+([A-Z0-9][A-Z0-9/-]*)\s+\$([\d,]+\.\d{2})\s+(\d+)(?![\d,.])',
        r'PLAN YEAR\s+(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})']
    matches=[list(re.finditer(p,text,re.I)) for p in patterns]
    if any(len(m)!=1 for m in matches) or len(re.findall('Group Covered Count',text,re.I))!=1:return None
    group,premium,count=matches[2][0].groups();start,end=matches[3][0].groups()
    try:
        if datetime.strptime(start,'%m/%d/%Y')>datetime.strptime(end,'%m/%d/%Y'):return None
    except ValueError:return None
    return group,premium,count,start,end


def aflac_population(content,pages):
    selected=labelled_group_count(pages)
    if selected is None:return []
    import pdfplumber
    from pypdf import PdfReader
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_closed_source import native_source_words_agree
    reader=PdfReader(BytesIO(content))
    if reader.trailer['/Root'].get('/AcroForm') or any(p.get('/Annots') or p.images for p in reader.pages):return []
    if not native_source_words_agree(content,len(pages)):return []
    with pdfplumber.open(BytesIO(content)) as document:
        physical=[(i+1,source_page(p).extract_text(layout=True) or '') for i,p in enumerate(document.pages)]
    if labelled_group_count(physical)!=selected:return []
    group,premium,count,start,end=selected
    page=next(n for n,text in pages if 'Group Covered Count' in re.sub(r'\s+',' ',text))
    quote=('Counts in covered-lives column: '+count+'\nGroup Number: '+group+'\nTotal Premium Collected: $'+premium
        +'\nGroup Covered Count: '+count+'\nPLAN YEAR '+start+'-'+end)
    return [NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value=count,candidate_values=[count],confidence=.99,page=page,source_text=quote,
        evidence=[SourceEvidence(provider='Schedule A covered-lives column',page=page,source_text=quote)])]


def earnings_report_group_roles(content,pages):
    """Recover group and premium from the same independently read labelled row.

    A CONTRACT NUMBER cell on this report is not labelled carrier EIN. This
    proof deliberately establishes no EIN, regardless of current FTW equality.
    """
    fields=aflac_population(content,pages)
    if not fields:return []
    selected=labelled_group_count(pages)
    group,premium,count,start,end=selected
    quote='Group Number | Total Premium Collected | Group Covered Count\n'+group+' | $'+premium+' | '+count
    page=fields[0].page
    fields.extend(NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,page=page,
        source_text=quote,evidence=[SourceEvidence(provider='Independent earnings-report group and premium roles',page=page,source_text=quote)])
        for label,value in [('1d. Contract/Policy Number',group),('10a. Total premiums or subscription charges paid to carrier',premium)])
    return fields
