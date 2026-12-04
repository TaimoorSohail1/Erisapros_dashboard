"""Prove empty pages without mistaking white backgrounds for source content."""
from io import BytesIO
import hashlib


def _white(color):
    if isinstance(color,(int,float)):
        return color==1
    if isinstance(color,(tuple,list)):
        return (len(color)==3 and all(v==1 for v in color)
                or len(color)==4 and all(v==0 for v in color))
    return False


def _only_whitespace(value):
    if isinstance(value,str):return not value.strip()
    if isinstance(value,bytes):return not value.strip(b' \t\r\n\v\f')
    if isinstance(value,(int,float)):return True  # TJ spacing is not text.
    if isinstance(value,(tuple,list)):return all(_only_whitespace(v) for v in value)
    return False


def _renders_completely_white(page):
    """Independent pixels also check whitespace fonts and graphics states."""
    from pypdf import PdfWriter
    import pypdfium2 as pdfium
    from app.services.schedule_a_closed_source import _PDFIUM_LOCK
    try:
        writer=PdfWriter();writer.add_page(page);output=BytesIO();writer.write(output)
        with _PDFIUM_LOCK:
            document=pdfium.PdfDocument(output.getvalue())
            try:
                physical=document[0]
                try:
                    if not 0<physical.get_width()*physical.get_height()*4<=20_000_000:return False
                    bitmap=physical.render(scale=2,fill_color=(255,255,255,255))
                    try:return bitmap.to_pil().convert('RGB').getextrema()==((255,255),)*3
                    finally:bitmap.close()
                finally:physical.close()
            finally:document.close()
    except Exception:
        return False


def physically_blank_page(page, geometry):
    """An empty text result alone cannot prove a page has no source marks."""
    if page.get('/Annots') or geometry.images or any(str(c.get('text') or '').strip() for c in geometry.chars):return False
    stream=page.get_contents()
    painted=False
    for args,op in stream.operations if stream else []:
        if op in {b'Do',b'sh',b'BI',b'INLINE IMAGE'}:return False
        if op in {b'Tj',b'TJ',b"'",b'"'}:
            if not _only_whitespace(args):return False
            painted=True
        if op in {b'S',b's',b'f',b'F',b'f*',b'B',b'B*',b'b',b'b*'}:painted=True
    marks=geometry.rects+geometry.lines+geometry.curves
    for mark in marks:
        if mark.get('fill') and not _white(mark.get('non_stroking_color')):return False
        if mark.get('stroke') and not _white(mark.get('stroking_color')):return False
    return _renders_completely_white(page) if painted or marks else True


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
            if not physically_blank_page(page,geometry):continue
            item['readable']=True
            item['blank_page_verification']='Native operators and independent geometry contain no source content; white-only painted or whitespace pages additionally render completely white.'
