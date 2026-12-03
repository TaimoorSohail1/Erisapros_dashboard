"""Complete both source page packets before deciding any Schedule A boundary."""
import hashlib
from io import BytesIO

from pypdf import PdfReader


def missing_source_pages(content, primary, independent):
    count = len(PdfReader(BytesIO(content)).pages)
    expected = list(range(1, count + 1))
    if any(type(page) is not int for packet in (primary, independent) for page, _ in packet):
        return None
    if any([page for page, _ in packet] != expected for packet in (primary, independent)):
        return None
    if any(not isinstance(text, str) for packet in (primary, independent) for _, text in packet):
        return None
    if any(bool(first.strip()) != bool(second.strip()) for (_, first), (_, second) in zip(primary, independent)):
        return None
    missing = [page for page, text in primary if not text.strip()]
    if not missing:
        return []
    from app.services.schedule_a_blank_pages import attest_blank_pages
    coverage = {'source_sha256': hashlib.sha256(content).hexdigest(), 'page_count': count,
        'pages': [{'page': page, 'readable': False, 'text_sha256': hashlib.sha256(b'').hexdigest()}
                  for page in missing]}
    attest_blank_pages(content, primary, coverage)
    return [item['page'] for item in coverage['pages'] if not item['readable']]


def complete_hybrid_pages(content, primary, independent, reads):
    missing = missing_source_pages(content, primary, independent)
    if missing is None:
        return None
    digest = hashlib.sha256(content).hexdigest()
    packets = []
    for native, mode in ((primary, 4), (independent, 6)):
        optical = {}
        for page in missing:
            matches = [read for read in reads or [] if isinstance(read, dict)
                and read.get('source_sha256') == digest and read.get('page') == page
                and type(read.get('page')) is int and read.get('psm') == mode]
            if len(matches) != 1 or not isinstance(matches[0].get('text'), str) or not matches[0]['text'].strip():
                return None
            optical[page] = matches[0]['text']
        packets.append([(page, optical.get(page, text)) for page, text in native])
    return tuple(packets)


def read_missing_source_pages(content, key, missing):
    """OCR only a hash-verified view, retaining physical original-page provenance."""
    from app.services.extractor import extract_image_only_pdf_ocr_pages
    from app.services.schedule_a_source_groups import source_view_key, decode_source_view, materialize_source_view

    if not missing or len(missing) > 20:
        return []
    digest = hashlib.sha256(content).hexdigest()
    view = materialize_source_view(content, decode_source_view(source_view_key(key, digest, missing)))
    view_sha = hashlib.sha256(view).hexdigest()
    reads = []
    extract_image_only_pdf_ocr_pages(view, source_reads=reads)
    if any(read.get('source_sha256') != view_sha or type(read.get('page')) is not int
           or not 1 <= read['page'] <= len(missing) or read.get('psm') not in {4, 6} for read in reads):
        return []
    return [{**read, 'source_sha256': digest, 'page': missing[read['page'] - 1],
             'optical_view_sha256': view_sha, 'optical_view_page': read['page'],
             'optical_view_pages': list(missing)} for read in reads]
