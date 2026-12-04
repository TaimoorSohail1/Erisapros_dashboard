"""Exercise the real independent word check on tightly spaced PDF lines."""
from io import BytesIO
from unittest.mock import patch

import pytest
import pypdfium2 as pdfium
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.services.schedule_a_closed_source import native_source_words_agree


def dense_document(leading=9.5):
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
        DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(f'BT /F1 10 Tf 30 700 Td (Supplemental) Tj '
        f'0 -{leading} Td (Compensation, $6,004.00) Tj ET'.encode('ascii'))
    page[NameObject('/Contents')] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize('leading', [9, 9.5])
def test_adjacent_descenders_do_not_dispute_a_separately_printed_word(leading):
    assert native_source_words_agree(dense_document(leading), 1)


def test_an_unexplained_bounded_reader_difference_still_fails():
    with patch.object(pdfium.PdfTextPage, 'get_text_bounded', return_value='Different source value'):
        assert not native_source_words_agree(dense_document(), 1)


@pytest.mark.parametrize('old,new', [('6', '9'), (',', ''), ('S', 'X'), ('S', 'SE')])
def test_actual_independent_glyph_differences_are_never_repaired(old, new):
    read = pdfium.PdfTextPage.get_text_range

    def changed(self, *args, **kwargs):
        result = read(self, *args, **kwargs)
        return new if result == old else result

    with patch.object(pdfium.PdfTextPage, 'get_text_range', changed):
        assert not native_source_words_agree(dense_document(), 1)


def test_unknown_glyph_positions_do_not_qualify_for_the_geometry_read():
    box = pdfium.PdfTextPage.get_charbox

    def misplaced(self, index, loose=False):
        return (590, 10, 595, 20) if loose and index == 0 else box(self, index, loose=loose)

    with patch.object(pdfium.PdfTextPage, 'get_charbox', misplaced):
        assert not native_source_words_agree(dense_document(), 1)


def test_touching_font_bands_do_not_allow_a_glyph_to_belong_to_two_words():
    import pdfplumber
    original = pdfplumber.page.Page.extract_words

    def duplicate(self, *args, **kwargs):
        words = original(self, *args, **kwargs)
        return words + [dict(words[0])]

    with patch.object(pdfplumber.page.Page, 'extract_words', duplicate):
        assert not native_source_words_agree(dense_document(), 1)
