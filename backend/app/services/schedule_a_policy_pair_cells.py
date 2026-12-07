"""Read a combined policy From/To row within one labelled coverage grid.

This proves scalar date roles only. It does not attest recipients, payments or
the destination, and never derives policy dates from the current FTW record.
"""
from datetime import datetime
from io import BytesIO
import re
from pypdf.errors import PdfReadError

from app.models import NormalizedExtractionField, SourceEvidence


def _roles(lines):
    patterns = [
        (r'a Insurance Carrier', r'[A-Za-z][A-Za-z0-9 .,&()/-]{1,119}'),
        (r'b EIN', r'\d{2}-?\d{7}'),
        (r'c NAIC', r'\d{5}'),
        (r'd Contract ID Number', r'[A-Za-z0-9][A-Za-z0-9/-]{0,39}'),
        (r'e Number of persons covered', r'\d+(?:,\d{3})*'),
        (r'f Policy from/to', r'\d{2}/\d{2}/\d{4}\s*-\s*\d{2}/\d{2}/\d{4}'),
    ]
    selected=[]
    for label,value in patterns:
        candidates=[(i,line) for i,line in enumerate(lines) if re.match(label+r'\b',line,re.I)]
        if len(candidates)!=1:return None
        index,line=candidates[0]
        match=re.fullmatch(label+r'\s+('+value+r')',line,re.I)
        if not match:return None
        selected.append((index,match[1],line))
    if [r[0] for r in selected]!=sorted(r[0] for r in selected):return None
    start,end=[datetime.strptime(token.strip(),'%m/%d/%Y') for token in selected[-1][1].split('-')]
    from app.services.schedule_a_policy_period import _maximum_inclusive_period_end
    if start>end or end>_maximum_inclusive_period_end(start):return None
    return {'period':[start.strftime('%m/%d/%Y'),end.strftime('%m/%d/%Y')],
        'quote':selected[-1][2],'carrier':selected[0][1],'ein':selected[1][1],
        'naic':selected[2][1],'contract':selected[3][1],'persons':selected[4][1]}


def native_policy_pair_roles(content,pages):
    if len(pages)!=1 or pages[0][0]!=1 or not re.search(r'Policy\s+from/to',pages[0][1],re.I):return []
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import _lines,_PDFIUM_LOCK
        from app.services.schedule_a_native_word_geometry import character_geometry_agrees
        reader=PdfReader(BytesIO(content))
        if (len(reader.pages)!=1 or reader.trailer['/Root'].get('/AcroForm')
                or reader.pages[0].get('/Annots') or reader.pages[0].images):return []
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as other:
            if len(doc.pages)!=1 or len(other)!=1:return []
            page=doc.pages[0]
            flat=re.sub(r'\s+',' ',page.extract_text() or '')
            if (len(re.findall(r'Schedule A\s*\(Form 5500\) Insurance Information',flat,re.I))!=1
                    or len(re.findall(r'Part I:\s*Information Concerning Insurance Contract Coverage',flat,re.I))!=1
                    or len(re.findall(r'Policy\s+from/to',flat,re.I))!=1):return []
            rows=[' '.join(w['text'] for w in line) for line in _lines(page.extract_words(x_tolerance=1,y_tolerance=2))]
            answer=_roles(rows)
            if not answer:return []
            peer=other[0];tp=peer.get_textpage()
            try:
                # Full character ownership also rejects extra PDFium-only text;
                # the displayed labels and values cannot qualify by a vote.
                if not character_geometry_agrees(page,tp,peer.get_height()):return []
            finally:tp.close();peer.close()
        return answer
    except (ValueError,TypeError,KeyError,IndexError,OSError,RuntimeError,PdfReadError):return None


def native_policy_pair_dates(content,pages):
    answer=native_policy_pair_roles(content,pages)
    if not answer:return []
    values,quote=answer['period'],answer['quote']
    return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,
            page=1,source_text=quote,evidence=[SourceEvidence(provider='Independent physical policy From/To row',
                page=1,source_text=quote)]) for label,value in zip(
                    ['1f. Policy Year Beginning Date','1g. Policy Year Ending Date'],values)]
