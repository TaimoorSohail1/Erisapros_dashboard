"""Business/source guards around mocked local OCR; real PDFs have runtime probes."""
import asyncio
import copy
import hashlib
from io import BytesIO
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from test_kaiser_native_cover import packet
from app.services.schedule_a_kaiser_optical import _cover_boxes, _lines, _barcode, _ink_accounted
from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement


def capture():
    image = Image.new('RGB', (40, 40), 'white')
    output = BytesIO()
    image.save(output, format='PDF', save_all=True, append_images=[image] * 5)
    content = output.getvalue()
    digest = hashlib.sha256(content).hexdigest()
    records = []
    for mode in (4, 6):
        for page, text in packet():
            if page == 1:
                text = 'KAISER PERMANENTE\n' + text
            if page == 3:
                text = text.replace('KAISER PERMANENTE', '6% KAISER PERMANENTE')
            words = []
            for index, line in enumerate(text.splitlines()):
                left, top = 400, 100 + index * 70
                for token in line.split():
                    right = left + max(8, len(token) * 8)
                    words.append({'text': token, 'box': [left, top, right, top + 20]})
                    left = right + 9
            base = {'page': page, 'psm': mode, 'page_pixels': [4000, 6000], 'text': text, 'words': words}
            records.append({**copy.deepcopy(base), 'variant': 'full', 'box': [0, 0, 4000, 6000]})
            records.append({**copy.deepcopy(base), 'variant': 'horizontal_core', 'box': [280, 0, 3720, 6000]})
    bundle = {'source_sha256': digest, 'records': records}
    for mode in (4, 6):
        full = get(bundle, 1, mode, 'full')
        for variant, box in _cover_boxes(full).items():
            words = [w for w in full['words'] if box[0] <= w['box'][0] and w['box'][2] <= box[2]
                     and box[1] <= w['box'][1] and w['box'][3] <= box[3]]
            text = '\n'.join(line for line, _ in _lines(words))
            records.append({'page': 1, 'psm': mode, 'variant': variant, 'page_pixels': [4000, 6000],
                            'box': box, 'text': text, 'words': copy.deepcopy(words)})
    reads = [{'page': r['page'], 'psm': r['psm'], 'text': r['text'], 'source_sha256': digest}
             for r in records if r['variant'] == 'full']
    return content, bundle, reads


def get(bundle, page, mode, variant):
    return next(r for r in bundle['records'] if (r['page'], r['psm'], r['variant']) == (page, mode, variant))


def read(content, bundle, reads):
    with patch('app.services.schedule_a_kaiser_statement._read_kaiser_regions', return_value=bundle), \
         patch('app.services.schedule_a_kaiser_optical._raster', side_effect=lambda data, page, size: Image.new('RGB', tuple(size), 'white')):
        return corroborated_kaiser_statement(content, reads)


def test_region_retry_keeps_all_slots_money_and_bonus_detail():
    content, bundle, reads = capture()
    answer = read(content, bundle, reads)
    assert answer is not None
    pages, rows, coverage, proof = answer
    assert [page for page, _ in pages] == list(range(1, 7))
    assert [(r.name, r.commission_total, r.fee_total) for r in rows] == [('EXAMPLE BROKER LLC', '100.00', '25.00')]
    assert len(coverage['recipient_cells']) == 7 and coverage['physical_money_cells'] == 31
    assert coverage['source_premium'] == '1000.00'
    assert coverage['nonpayment_pages'][0]['role'] == 'issuer_cover_bound_to_sponsor_period_and_date'
    assert proof.source_sha256 == hashlib.sha256(content).hexdigest()


def test_short_punctuation_and_descenders_share_their_physical_line():
    words = [
        {'text': 'Heading', 'box': [10, 100, 60, 155]},
        {'text': '-', 'box': [70, 124, 76, 130]},
        {'text': 'value', 'box': [90, 99, 140, 144]},
        {'text': 'below', 'box': [10, 154, 60, 199]},
    ]
    assert [text for text, _ in _lines(words)] == ['Heading - value', 'below']


def test_corroborated_crop_accounts_for_a_glyph_clipped_by_the_full_word_box():
    content, bundle, reads = capture()
    crop_word = get(bundle, 1, 4, 'cover_public_body')['words'][0]
    full_word = next(w for w in get(bundle, 1, 4, 'full')['words']
                     if w == crop_word)
    full_word['box'][0] += 20

    def raster(data, page, size):
        image = Image.new('RGB', tuple(size), 'white')
        if page == 1:
            left, top, _, _ = crop_word['box']
            ImageDraw.Draw(image).rectangle((left + 1, top + 1, left + 5, top + 5), fill='black')
        return image

    with patch('app.services.schedule_a_kaiser_statement._read_kaiser_regions', return_value=bundle), \
         patch('app.services.schedule_a_kaiser_optical._raster', side_effect=raster):
        assert corroborated_kaiser_statement(content, reads) is not None


@pytest.mark.parametrize('problem', [
    'wrong_hash', 'missing_mode', 'duplicate_region', 'top_crop', 'extra_money',
    'missing_slot', 'unclear_name', 'unknown_margin', 'cover_amount', 'cover_words',
    'cover_owner', 'lost_header_word', 'lost_body_word', 'premium_disagreement',
    'unread_header_word', 'unassigned_cover_number', 'unassigned_cover_payment_term', 'certification_disagreement',
])
def test_incomplete_or_conflicting_source_regions_stay_held(problem):
    content, bundle, reads = capture()
    if problem == 'wrong_hash':
        bundle['source_sha256'] = '0' * 64
    elif problem == 'missing_mode':
        bundle['records'] = [r for r in bundle['records'] if r['psm'] != 6]
    elif problem == 'duplicate_region':
        bundle['records'].append(copy.deepcopy(get(bundle, 3, 4, 'full')))
    elif problem == 'top_crop':
        get(bundle, 4, 4, 'horizontal_core')['box'][1] = 1
    elif problem == 'extra_money':
        get(bundle, 4, 4, 'full')['text'] += '\nAdditional commission $5.00'
    elif problem == 'missing_slot':
        r = get(bundle, 4, 6, 'horizontal_core')
        r['text'] = r['text'].replace('7) Name and address', 'Name and address')
    elif problem == 'unclear_name':
        for r in bundle['records']:
            r['text'] = r['text'].replace('EXAMPLE BROKER LLC', 'EXAMPLE BROKER LL\ufffd')
    elif problem == 'unknown_margin':
        get(bundle, 4, 6, 'full')['words'].append({'text': 'UNASSIGNED', 'box': [3900, 300, 3960, 330]})
    elif problem == 'cover_amount':
        get(bundle, 1, 4, 'full')['text'] += '\n$5'
    elif problem == 'cover_words':
        get(bundle, 1, 6, 'cover_public_body')['text'] += '\nAnother broker is paid.'
    elif problem == 'cover_owner':
        get(bundle, 1, 6, 'cover_header')['text'] = get(bundle, 1, 6, 'cover_header')['text'].replace('EXAMPLE EMPLOYER', 'OTHER EMPLOYER')
    elif problem in {'lost_header_word', 'lost_body_word'}:
        variant = 'cover_header' if problem == 'lost_header_word' else 'cover_public_body'
        get(bundle, 1, 6, variant)['words'].pop()
    elif problem == 'premium_disagreement':
        for variant in ('full', 'horizontal_core'):
            get(bundle, 5, 6, variant)['text'] = get(bundle, 5, 6, variant)['text'].replace('$1000.00', '$1001.00')
    elif problem == 'unread_header_word':
        header = get(bundle, 1, 6, 'cover_header')
        get(bundle, 1, 6, 'full')['words'].append({'text': 'UNASSIGNED',
            'box': [2000, header['box'][1] + 30, 2100, header['box'][1] + 50]})
    elif problem in {'unassigned_cover_number', 'unassigned_cover_payment_term'}:
        token = '5000' if problem == 'unassigned_cover_number' else 'bonus'
        body_word = copy.deepcopy(get(bundle, 1, 6, 'cover_public_body')['words'][0])
        body_word['text'] = token
        get(bundle, 1, 6, 'full')['words'].append(body_word)
    elif problem == 'certification_disagreement':
        for record in bundle['records']:
            if record['psm'] != 6:
                continue
            record['text'] = record['text'].replace('June 23, 2026', 'June 24, 2026')
            for word in record['words']:
                if word['text'] == '23,':
                    word['text'] = '24,'
    assert read(content, bundle, reads) is None


def test_native_unread_image_cannot_be_bypassed_by_an_optical_retry():
    from test_guardian_portal_payments import pdf
    content = pdf(packet(), payment_image=True)
    _, _, reads = capture()
    for record in reads:
        record['source_sha256'] = hashlib.sha256(content).hexdigest()
    with patch('app.services.schedule_a_kaiser_statement._read_kaiser_regions',
               side_effect=AssertionError('A native source image needs its original native/image guard')):
        assert corroborated_kaiser_statement(content, reads) is None


def test_missing_optical_runtime_does_not_imply_approval():
    content, _, reads = capture()
    with patch('app.services.schedule_a_kaiser_statement._read_kaiser_regions', return_value=None):
        assert corroborated_kaiser_statement(content, reads) is None


def test_unread_ink_cannot_be_classified_by_a_blank_text_result():
    image = Image.new('RGB', (1000, 2000), 'white')
    ImageDraw.Draw(image).rectangle((300, 600, 450, 700), fill='black')
    with pytest.raises(ValueError, match='ink'):
        _ink_accounted(image, [])


def test_postal_barcode_requires_a_narrow_repeated_bar_pattern():
    image = Image.new('RGB', (1000, 2000), 'white')
    draw = ImageDraw.Draw(image)
    for x in range(100, 460, 6):
        draw.rectangle((x, 100, x + 2, 130), fill='black')
    assert _barcode(image, [80, 80, 500, 150]) == [100, 100, 457, 131]
    draw.rectangle((100, 100, 457, 130), fill='black')
    with pytest.raises(ValueError, match='barcode'):
        _barcode(image, [80, 80, 500, 150])


def test_stored_region_retry_preserves_manual_fields_q11_and_receipts():
    from app.models import Filing, ExtractedField, ExtractedFieldStatus, FormType, FTWilliamsReview, ScheduleABrokerRow
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source

    async def run():
        content, bundle, reads = capture()
        repo = MemoryRepository()
        filing = await repo.create_filing(Filing(file_name='kaiser.pdf', content_type='application/pdf',
            file_size=len(content), s3_key='source', package_documents=[{'file_name': 'kaiser.pdf',
            'document_type': 'SCHEDULE_A', 's3_key': 'source', 'source_sha256': hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='None', commission_total='0', fee_total='0')]))
        fields = await repo.add_fields([
            ExtractedField(filing_id=filing.id, source_field_name='Fees', normalized_field_name='fees',
                mapped_rule_key='schedule_a_part_i_3c_amount_of_fees', value='25.00',
                status=ExtractedFieldStatus.EDITED, form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id, source_field_name='11. Did the insurance company fail to provide any information necessary to complete Schedule A?',
                normalized_field_name='q11', value='No', form_type=FormType.SCHEDULE_A),
            *[ExtractedField(filing_id=filing.id, source_field_name=label, normalized_field_name=key,
                mapped_rule_key=key, value=value, form_type=FormType.SCHEDULE_A) for label, key, value in [
                    ('Contract', 'schedule_a_part_i_1d_contract_policy_number', '778899'),
                    ('EIN', 'schedule_a_part_i_1b_insurance_carrier_ein', '99-1234567')]]])
        protected = [f.model_dump(mode='json') for f in fields[:2]]
        review = await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id, update_attempted_count=2, update_confirmed_count=2))
        receipt = review.model_dump(mode='json')
        async def evidence(*args):
            return {'document_worksheet_summaries': [], 'extraction_stages': [], 'local_ocr_source_reads': reads}
        repo.source_verification_evidence = evidence
        with patch('app.services.storage.StorageService.load_pdf', return_value=content), \
             patch('app.services.schedule_a_kaiser_statement._read_kaiser_regions', return_value=bundle), \
             patch('app.services.schedule_a_kaiser_optical._raster', side_effect=lambda data, page, size: Image.new('RGB', tuple(size), 'white')):
            saved, after = await verify_stored_schedule_a_source(repo, filing, fields)
        assert saved.schedule_a_broker_roster.mode == 'REPLACE' and not saved.schedule_a_broker_roster.reviewer_confirmation
        assert [(r.name, r.commission_total, r.fee_total) for r in saved.schedule_a_broker_rows] == [('EXAMPLE BROKER LLC', '100.00', '25.00')]
        assert [f.model_dump(mode='json') for f in after[:2]] == protected
        assert saved.package_documents == filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json') == receipt
    asyncio.run(run())
