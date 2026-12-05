"""Read explicitly labelled carrier names separately from certification/address.

Repeated benefit reports may share a proved insurer without sharing a count,
contract allocation or financial section. Only the insurer name is recovered.
"""
from io import BytesIO
import hashlib,re
from pypdf.errors import PdfReadError
from app.models import NormalizedExtractionField,SourceEvidence

STANDARD_LOGO=(702,454,'e7ff8603d0351b411eaecdb2a80d5012e85d4dcd86a65f74aab23845b2328368')
SHELTERPOINT_LETTERHEAD=(1000,118,'f60bd6e26e05e1664bbfd9c79d3c79540515e2a688b6ea5092c189e719021377')


def _flat(value):return re.sub(r'\s+',' ',str(value or '')).strip()
def _key(value):return re.sub(r'\s+','',str(value or '')).casefold()
def _require(value,reason):
    if not value:raise ValueError(reason)


def _agree(words,tp,height):
    _require(words,'Missing physical cell')
    other=tp.get_text_bounded(min(w['x0'] for w in words)-.1,height-max(w['bottom'] for w in words)-.1,
        max(w['x1'] for w in words)+.1,height-min(w['top'] for w in words)+.1)
    _require(_key(' '.join(w['text'] for w in words))==_key(other),'Independent carrier cell disagrees')


def _standard(doc,independent):
    from app.services.schedule_a_closed_source import _lines
    from app.services.schedule_a_pdf_source import source_page
    _require(len(doc.pages) in {2,4,6,8,10},'Incomplete paired benefit reports')
    names=[];quotes=[]
    for n in range(0,len(doc.pages),2):
        page=source_page(doc.pages[n]);lines=_lines(page.extract_words());selected=[]
        for line in lines:
            text=' '.join(w['text'] for w in line)
            if re.match(r'^a\)\s+CARRIER:',text,re.I):selected.append(line)
        _require(len(selected)==1,'Competing or missing primary carrier role')
        words=selected[0];label=next(i for i,w in enumerate(words) if w['text'].casefold()=='carrier:')
        name=_flat(' '.join(w['text'] for w in words[label+1:]))
        _require(name.casefold()=='standard insurance company','Unknown carrier family')
        flat=_flat(page.extract_text(layout=True))
        _require(len(re.findall(r'\ba\)\s*CARRIER:',flat,re.I))==1
            and len(re.findall(r'\bb\)\s*EIN:\s*\d{2}-\d{7}\b',flat,re.I))==1
            and len(re.findall(r'\bc\)\s*NAIC\s+CODE:\s*[\d-]+\b',flat,re.I))==1
            and len(re.findall(r'\bd\)\s*CONTRACT\s+NUMBER:\s*[A-Z0-9/-]+\b',flat,re.I))==1,'Incomplete primary role grid')
        certification=_flat(source_page(doc.pages[n+1]).extract_text(layout=True))
        _require(len(re.findall(re.escape(name)+r'\s+HEREBY\s+CERTIFIES\s+THAT\s+THIS\s+INFORMATION\s+IS\s+COMPLETE\s+AND\s+ACCURATE',certification,re.I))==1,'Missing paired insurer certification')
        tp=independent[n].get_textpage()
        try:_agree(words[:label+1],tp,page.height);_agree(words[label+1:],tp,page.height)
        finally:tp.close()
        names.append(name);quotes.append('a) CARRIER: '+name)
    _require(len(set(names))==1,'Multiple legal insurers')
    return 1,names[0],quotes[0]


def _shelterpoint(doc,independent):
    from app.services.schedule_a_closed_source import _lines
    from app.services.schedule_a_pdf_source import source_page
    _require(len(doc.pages)==1,'Unknown letter format')
    page=source_page(doc.pages[0]);lines=_lines(page.extract_words());selected=[]
    for i,line in enumerate(lines):
        text=_flat(' '.join(w['text'] for w in line))
        if re.fullmatch(r'NAME OF INSURANCE CARRIER\s*:\s*NAIC\s*#\s*:\s*\d{5}\s+EIN\s*#\s*:\s*\d{2}-\d{7}',text,re.I):selected.append(i)
    _require(len(selected)==1,'Missing or competing insurer role')
    i=selected[0];_require(i+3<len(lines),'Incomplete carrier/address block')
    value=lines[i+1];name=' '.join(w['text'] for w in value)
    street=' '.join(w['text'] for w in lines[i+2]);city=' '.join(w['text'] for w in lines[i+3])
    _require(name.casefold()=='shelterpoint life insurance company' and re.match(r'^\d+\s+',street)
        and re.fullmatch(r"[A-Za-z][A-Za-z .'-]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?",city),'Unclear insurer/address roles')
    _require(value[0]['top']>max(w['bottom'] for w in lines[i])
        and min(w['top'] for w in lines[i+2])>max(w['bottom'] for w in value),'Overlapping carrier/address rows')
    tp=independent[0].get_textpage()
    try:
        # Header, insurer and address rows remain separate physical roles.
        for words in lines[i:i+4]:_agree(words,tp,page.height)
    finally:tp.close()
    return 1,name,' '.join(w['text'] for w in lines[i])+'\n'+name


def labelled_primary_carrier(content,pages):
    packet=' '.join(t for _,t in pages)
    standard=bool(re.search(r'\ba\)\s*CARRIER:',_flat(packet),re.I) and re.search(r'\b(?:The Standard|Standard Insurance Company)\b',packet,re.I))
    shelter=bool(re.search(r'ShelterPoint\s+Life\s+Insurance\s+Company',packet,re.I) and re.search(r'NAME\s+OF\s+INSURANCE\s+CARRIER',packet,re.I))
    if not standard and not shelter:return []
    if (standard and len(pages) not in {2,4,6,8,10}) or (shelter and len(pages)!=1):return []
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from pypdf.generic import ArrayObject
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK,native_source_words_agree
        from app.services.schedule_a_pdf_annotations import has_unaccounted_annotations
        _require(standard!=shelter and [n for n,_ in pages]==list(range(1,len(pages)+1)),'Ambiguous source family or pages')
        reader=PdfReader(BytesIO(content))
        form=reader.trailer['/Root'].get('/AcroForm')
        if form:form=form.get_object()
        # Some flattened reports retain an empty /Fields container. This has
        # no widgets or values; unknown form properties and live fields fail.
        empty_form=not form or (set(form)=={'/Fields'} and isinstance(form['/Fields'],ArrayObject) and not form['/Fields'])
        _require(len(reader.pages)==len(pages) and empty_form
            and not has_unaccounted_annotations(reader.pages),'Unaccounted interactive source content')
        agreed=native_source_words_agree(content,len(pages))
        if not agreed and shelter:
            from app.services.schedule_a_overprinted_geometry import overprinted_native_source_agrees
            agreed=overprinted_native_source_agrees(content,len(pages))
        _require(agreed,'Complete native source words disagree')
        asset=STANDARD_LOGO if standard else SHELTERPOINT_LETTERHEAD
        for p in reader.pages:
            for picture in p.images:
                image=picture.image.convert('RGB')
                _require((*image.size,hashlib.sha256(image.tobytes()).hexdigest())==asset,'Unknown image content')
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
            _require(all(all(box['bottom']<110 for box in p.images) for p in doc.pages),'Unknown image placement')
            result=_standard(doc,independent) if standard else _shelterpoint(doc,independent)
        page,name,quote=result
        return [NormalizedExtractionField(field_name='1a. Name of Insurance Company',value=name,candidate_values=[name],
            confidence=.99,page=page,source_text=quote,evidence=[SourceEvidence(provider='Independent labelled carrier cells',page=page,source_text=quote)])]
    except (ValueError,TypeError,KeyError,IndexError,OSError,RuntimeError,PdfReadError):return []
