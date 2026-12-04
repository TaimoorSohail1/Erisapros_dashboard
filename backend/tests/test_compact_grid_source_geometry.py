from io import BytesIO
import hashlib
from unittest.mock import patch

import pytest
from pypdf import PdfWriter
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject,
                           NameObject, NumberObject, TextStringObject)

from app.services.extractor import extract_pdf_layout_text_pages, _broker_page_coverage
from app.services.schedule_a_blank_pages import attest_blank_pages
from app.services.schedule_a_compact_recipient_grid import corroborated_compact_grid


def document(*, spacing=0, image=None, annotation=False):
    writer = PdfWriter()
    page = writer.add_blank_page(width=620, height=850)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
        DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
    commands = []

    def text(value, x, y, spaced=False):
        commands.append(f'BT /F1 9 Tf {spacing if spaced else 0} Tc {x} {y} Td ({value}) Tj ET')

    text('Policy #000-123456', 30, 730, True)
    text('Schedule A insurance information', 30, 710)
    text('Gross Premium Paid: $1000.00', 30, 690)
    for label, x in [('Broker Name and Address', 30), ('Commission', 360), ('Fees', 500)]:
        text(label, x, 650, True)
    for value, x in [('EXAMPLE BROKER LLC', 30), ('$100.00', 360), ('$25.00', 500)]:
        text(value, x, 630, x == 30)
    text('10 EXAMPLE ROAD', 30, 615, True)
    text('BOSTON MA 02110', 30, 600, True)
    text('Groups with multiple benefit coverages:', 30, 570)
    if image:
        stream = DecodedStreamObject()
        stream.set_data(bytes([0, 90, 60]))
        stream.update({NameObject('/Type'): NameObject('/XObject'), NameObject('/Subtype'): NameObject('/Image'),
            NameObject('/Width'): NumberObject(1), NameObject('/Height'): NumberObject(1),
            NameObject('/BitsPerComponent'): NumberObject(8), NameObject('/ColorSpace'): NameObject('/DeviceRGB')})
        page['/Resources'][NameObject('/XObject')] = DictionaryObject({NameObject('/Art'): writer._add_object(stream)})
        commands.append('q 20 0 0 20 30 ' + ('800' if image == 'header' else '450') + ' cm /Art Do Q')
    if annotation:
        page[NameObject('/Annots')] = ArrayObject([writer._add_object(DictionaryObject({
            NameObject('/Type'): NameObject('/Annot'), NameObject('/Subtype'): NameObject('/Text'),
            NameObject('/Rect'): ArrayObject([NumberObject(n) for n in [10, 10, 20, 20]]),
            NameObject('/Contents'): TextStringObject('Another payment needs checking')}))])
    stream = DecodedStreamObject()
    stream.set_data('\n'.join(commands).encode('ascii'))
    page[NameObject('/Contents')] = writer._add_object(stream)
    writer.add_blank_page(width=620, height=850)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def read(content):
    pages = extract_pdf_layout_text_pages(content)
    coverage = {'source_sha256': hashlib.sha256(content).hexdigest(),
                'page_count': len(pages), 'pages': _broker_page_coverage(pages)}
    attest_blank_pages(content, pages, coverage)
    rows, proof = corroborated_compact_grid(content, pages, coverage)
    return rows, proof, coverage


def test_visible_letter_spacing_does_not_create_a_broker_review():
    rows, proof, _ = read(document(spacing=1.2))
    assert proof is not None
    assert [(r.name, r.commission_total, r.fee_total) for r in rows] == [('EXAMPLE BROKER LLC', '100.00', '25.00')]


@pytest.mark.parametrize('image', ['header', 'payment'])
def test_an_unread_image_cannot_be_approved_by_a_complete_native_grid(image):
    rows, proof, _ = read(document(image=image))
    assert proof is None and not rows


def test_an_annotation_cannot_bypass_source_verification():
    rows, proof, _ = read(document(annotation=True))
    assert proof is None and not rows


def test_every_native_word_still_needs_its_independent_original_read():
    with patch('app.services.schedule_a_closed_source.native_source_words_agree', return_value=False):
        rows, proof, _ = read(document())
    assert proof is None and not rows


@pytest.mark.parametrize('location', ['header', 'payment'])
def test_a_known_public_image_is_allowed_only_above_the_source_policy(location):
    digest = hashlib.sha256(bytes([0, 90, 60])).hexdigest()
    with patch.dict('app.services.schedule_a_compact_recipient_grid.PUBLIC_HEADER_IMAGES',
                    {(1, 1, digest): 'issuer_logo'}):
        rows, proof, coverage = read(document(image=location))
    assert (proof is not None) is (location == 'header')
    if proof:
        assert len(rows) == 1
        assert coverage['non_payment_images'][0]['role'] == 'issuer_logo'


def test_both_alternate_spacings_must_agree_on_every_payment_and_recipient():
    from app.services.schedule_a_compact_recipient_grid import text_grid_rows
    from app.services.schedule_a_broker_roster import _key
    content = document(spacing=1.2)
    rows = text_grid_rows(extract_pdf_layout_text_pages(content))
    disagreeing = [r.model_copy(deep=True) for r in rows]
    disagreeing[0].commission_total = '999.00'
    assert _key(rows[0]) != _key(disagreeing[0])
    modes = []

    def coordinates(document, *, x_tolerance=1):
        modes.append(x_tolerance)
        return [] if x_tolerance == 1 else rows if x_tolerance == 2 else disagreeing

    with patch('app.services.schedule_a_compact_recipient_grid.coordinate_grid_rows', side_effect=coordinates):
        saved, proof, _ = read(content)
    assert modes == [1, 2, 3] and not saved and proof is None
