"""A physically empty PDF page is complete evidence, not a failed OCR read."""
from io import BytesIO
import hashlib


def attest_blank_pages(content,pages,coverage):
    if coverage.get('source_sha256')!=hashlib.sha256(content).hexdigest():return
    text_by_page=dict(pages)
    candidates=[p for p in coverage.get('pages',[]) if p.get('readable') is not True
        and p.get('page') in text_by_page and not text_by_page[p['page']].strip()
        and p.get('text_sha256')==hashlib.sha256(text_by_page[p['page']].encode()).hexdigest()]
    if not candidates:return
    from pypdf import PdfReader
    import pdfplumber
    native=PdfReader(BytesIO(content))
    with pdfplumber.open(BytesIO(content)) as physical:
        if len(native.pages)!=len(physical.pages) or len(native.pages)!=coverage.get('page_count'):return
        for item in candidates:
            index=item['page']-1
            if index<0 or index>=len(native.pages):continue
            page=native.pages[index];geometry=physical.pages[index]
            stream=page.get_contents()
            # Drawn text/images/paths, annotations and shadings are not blank
            # merely because a text reader failed to return their content.
            drawing={b'Tj',b'TJ',b"'",b'"',b'Do',b'S',b's',b'f',b'F',b'f*',b'B',b'B*',b'b',b'b*',b'sh',b'BI',b'INLINE IMAGE'}
            if page.get('/Annots') or (stream and any(op in drawing for _,op in stream.operations)):continue
            if (any(str(c.get('text') or '').strip() for c in geometry.chars)
                    or geometry.images or geometry.rects or geometry.curves):continue
            item['readable']=True
            item['blank_page_verification']='Both native PDF operators and independent page geometry contain no source marks.'
