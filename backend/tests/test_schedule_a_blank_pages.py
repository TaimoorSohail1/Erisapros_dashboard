from io import BytesIO
import hashlib
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject,NameObject
from app.services.schedule_a_blank_pages import attest_blank_pages


def pdf(drawn=False):
    writer=PdfWriter();page=writer.add_blank_page(width=612,height=792)
    if drawn:
        stream=DecodedStreamObject();stream.set_data(b'0 0 100 100 re f')
        page[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);return out.getvalue()


def coverage(content,text=''):
    return {'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':1,
        'pages':[{'page':1,'readable':False,'text_sha256':hashlib.sha256(text.encode()).hexdigest()}]}


def test_two_empty_source_readers_can_attest_a_blank_page():
    content=pdf();proof=coverage(content)
    attest_blank_pages(content,[(1,'')],proof)
    assert proof['pages'][0]['readable'] is True


def test_graphics_unknown_hash_and_conflicting_ocr_cannot_be_treated_as_blank():
    for content,text in [(pdf(True),''),(pdf(),'Uncertain OCR')]:
        proof=coverage(content,text)
        attest_blank_pages(content,[(1,text)],proof)
        assert not proof['pages'][0]['readable']
    content=pdf();proof=coverage(content);proof['source_sha256']='0'*64
    attest_blank_pages(content,[(1,'')],proof)
    assert not proof['pages'][0]['readable']


def test_word_comparison_accepts_a_proven_empty_continuation_page():
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.schedule_a_closed_source import native_source_words_agree
    assert native_source_words_agree(pdf_bytes(['Explicit source words', '']), 2)
    assert not native_source_words_agree(pdf_bytes(['', '']), 2)


def test_word_comparison_does_not_skip_a_page_with_unread_drawn_content():
    from pypdf import PdfReader
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.schedule_a_closed_source import native_source_words_agree
    reader=PdfReader(BytesIO(pdf_bytes(['Explicit source words', ''])))
    writer=PdfWriter();writer.append(reader)
    stream=DecodedStreamObject();stream.set_data(b'20 20 100 100 re f')
    writer.pages[1][NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out)
    assert not native_source_words_agree(out.getvalue(), 2)


def painted_pdf(operators):
    writer=PdfWriter();page=writer.add_blank_page(width=612,height=792)
    stream=DecodedStreamObject();stream.set_data(operators)
    page[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);return out.getvalue()


@pytest.mark.parametrize('operators',[
    b'1 1 1 rg 0 0 612 792 re f',
    b'1 g 0 0 612 792 re f 1 G 1 1 610 790 re S',
    b'0 0 0 0 k 0 0 612 792 re f',
])
def test_white_background_paint_is_not_unread_source_content(operators):
    content=painted_pdf(operators);proof=coverage(content)
    attest_blank_pages(content,[(1,'')],proof)
    assert proof['pages'][0]['readable'] is True


@pytest.mark.parametrize('operators',[
    b'0 0 0 rg 20 20 100 100 re f',
    b'.999 .999 .999 rg 20 20 100 100 re f',
    b'1 1 1 rg 0 0 612 792 re f 0 0 0 RG 20 20 100 100 re S',
    b'0 0 0 rg 20 20 100 100 re f 1 1 1 rg 0 0 612 792 re f',
])
def test_colored_or_overpainted_source_marks_still_require_review(operators):
    content=painted_pdf(operators);proof=coverage(content)
    attest_blank_pages(content,[(1,'')],proof)
    assert proof['pages'][0]['readable'] is False


def test_native_word_check_can_reenter_blank_page_render_verification():
    from pypdf import PdfReader
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.schedule_a_closed_source import native_source_words_agree
    writer=PdfWriter();writer.append(PdfReader(BytesIO(pdf_bytes(['Explicit source words','']))))
    stream=DecodedStreamObject();stream.set_data(b'1 1 1 rg 0 0 612 792 re f')
    writer.pages[1][NameObject('/Contents')]=writer._add_object(stream)
    output=BytesIO();writer.write(output)
    assert native_source_words_agree(output.getvalue(),2)
