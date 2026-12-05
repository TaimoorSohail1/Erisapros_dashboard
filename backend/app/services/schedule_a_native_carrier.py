"""Recover the primary insurer role without approving policy or payment groups.

A cover-letter brand, employer, address or plan-year line cannot attest this
role. Independent physical cells and complete native words must agree.
"""
from io import BytesIO
import hashlib
import re
from pypdf.errors import PdfReadError

from app.models import NormalizedExtractionField,SourceEvidence


def _flat(value):return re.sub(r'\s+',' ',str(value or '')).strip()
def _key(value):return re.sub(r'\s+','',str(value or '')).casefold()


def _aflac(document,independent,pages):
    packet=' '.join(p.extract_text(layout=True) or '' for p in document.pages)
    if (len(re.findall(r'SCHEDULE\s+A\s+EARNINGS\s+REPORT',packet,re.I))!=1
            or len(re.findall(r'Name\s+of\s+Insurance\s+Carrier',packet,re.I))!=1):return None
    selected=[]
    for n,page in enumerate(document.pages):
        words=page.extract_words()
        for word in words:
            if word['text']!='Name':continue
            line=[w for w in words if abs(w['top']-word['top'])<1]
            line.sort(key=lambda w:w['x0'])
            if ' '.join(w['text'] for w in line)!='Group Address Name of Insurance Carrier':continue
            left=word['x0']-1
            # The insurer is the first physical data row in the right column.
            below=[w for w in words if w['x0']>=left and w['top']>word['bottom']+1]
            if not below:continue
            top=min(w['top'] for w in below)
            row=sorted([w for w in below if abs(w['top']-top)<1],key=lambda w:w['x0'])
            if top-word['bottom']>35 or ' '.join(w['text'] for w in row)!='AFLAC':continue
            if abs(row[0]['x0']-word['x0'])>8:continue
            tp=independent[n].get_textpage()
            try:
                header=tp.get_text_bounded(left,page.height-word['bottom']-.1,page.width,page.height-word['top']+.1)
                value=tp.get_text_bounded(left,page.height-max(w['bottom'] for w in row)-.1,page.width,page.height-top+.1)
                if _key(header)!='nameofinsurancecarrier' or _key(value)!='aflac':continue
            finally:tp.close()
            selected.append((n+1,'AFLAC','Name of Insurance Carrier\nAFLAC'))
    return selected[0] if len(selected)==1 else None


def _hartford(document,independent,pages):
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_sunlife_period import _agree_cells
    from app.services.schedule_a_hartford_native_packet import _key as column_key
    pages=[(n+1,source_page(p).extract_text(layout=True) or '') for n,p in enumerate(document.pages)]
    marker='Annual Statement of Premiums and Producer Compensation'
    if len(pages)!=3 or not all(marker.casefold() in _flat(text).casefold() for _,text in pages[1:]):return None
    owners=[re.findall(r'(?m)^\s*For:\s*([^\n]+)',text) for _,text in pages[1:]]
    if not all(len(v)==1 for v in owners) or _flat(owners[0][0])!=_flat(owners[1][0]):return None
    if len(re.findall(r'Name\s+of\s+Insurance\s+Carrier',' '.join(t for _,t in pages),re.I))!=1:return None
    page=source_page(document.pages[1]);tables=page.find_tables()
    headers=['Name of Insurance Carrier','EIN','NAIC Code','Policy Number']
    matches=[t for t in tables if t.extract() and list(map(column_key,t.extract()[0]))==list(map(column_key,headers))]
    if len(matches)!=1:return None
    table=matches[0];cells=table.extract()
    if len(cells)!=2 or len(cells[1])!=4:return None
    name,ein,naic,contracts=cells[1]
    name=_flat(name);policies=str(contracts or '').splitlines()
    if (name!='HARTFORD LIFE AND ACCIDENT' or not re.fullmatch(r'\d{2}-\d{7}',str(ein or ''))
            or not re.fullmatch(r'\d{5}',str(naic or '')) or not policies
            or len(set(policies))!=len(policies) or not all(re.fullmatch(r'[A-Z0-9]+',p) for p in policies)):return None
    tp=independent[1].get_textpage()
    try:
        if not _agree_cells(table,tp,page.height):return None
    finally:tp.close()
    # Multiple contracts remain distinct; this proves only their shared insurer.
    return 2,name,'Name of Insurance Carrier | EIN | NAIC Code | Policy Number\n'+' | '.join(map(_flat,cells[1]))


def native_primary_carrier(content,pages):
    packet=' '.join(text for _,text in pages)
    aflac=bool(re.search(r'SCHEDULE\s+A\s+EARNINGS\s+REPORT',packet,re.I))
    hartford='Annual Statement of Premiums and Producer Compensation' in _flat(packet)
    if (not (aflac or hartford) or not pages or len(pages)>30
            or [n for n,_ in pages]!=list(range(1,len(pages)+1))):return []
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import native_source_words_agree,_PDFIUM_LOCK
        from app.services.schedule_a_pdf_annotations import has_unaccounted_annotations
        reader=PdfReader(BytesIO(content))
        if (len(reader.pages)!=len(pages) or reader.trailer['/Root'].get('/AcroForm')
                or has_unaccounted_annotations(reader.pages)):return []
        if not native_source_words_agree(content,len(pages)):return []
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
            if aflac:
                if any(p.images for p in reader.pages):return []
                selected=_aflac(doc,independent,pages)
            else:
                from app.services.schedule_a_hartford_native_packet import PUBLIC_LOGO,ISSUER_SIGNATURE
                for n,p in enumerate(reader.pages):
                    for picture in p.images:
                        image=picture.image.convert('RGB')
                        key=(*image.size,hashlib.sha256(image.tobytes()).hexdigest())
                        if key!=PUBLIC_LOGO and not (n==0 and key==ISSUER_SIGNATURE):return []
                if any(not all(box['bottom']<180 or (n==0 and box['top']>400 and box['bottom']<700)
                    for box in p.images) for n,p in enumerate(doc.pages)):return []
                selected=_hartford(doc,independent,pages)
        if selected is None:return []
        page,value,quote=selected
        return [NormalizedExtractionField(field_name='1a. Name of Insurance Company',value=value,
            candidate_values=[value],confidence=.99,page=page,source_text=quote,
            evidence=[SourceEvidence(provider='Independent physical primary carrier role',page=page,source_text=quote)])]
    except (ValueError,TypeError,KeyError,IndexError,OSError,PdfReadError):return []
