"""Complete optical packets may prove payments; partial/unclear ones may not."""
import hashlib
from io import BytesIO

import pytest

from app.services.schedule_a_payee_blocks import corroborated_scanned_payee_blocks
from test_schedule_a_payee_blocks import statement


def scanned_pdf():
    from PIL import Image
    output = BytesIO()
    # OCR is supplied as a test double; the source must have no native words.
    image = Image.new('RGB', (40, 40), 'white')
    image.save(output, format='PDF', save_all=True, append_images=[image])
    return output.getvalue()


def packets(content):
    digest = hashlib.sha256(content).hexdigest()
    body = statement().replace('–', '-')
    bordered = '\n'.join('| '+line+' |' for line in body.splitlines())
    return [{'page': page, 'psm': mode, 'text': text, 'source_sha256': digest}
        for mode in (4, 6) for page, text in [(1, body if mode == 4 else bordered),
            (2, 'Instructions for policyholders and annual reporting requirements.')]]


def test_layout_borders_do_not_create_a_payment_hold():
    from app.services.schedule_a_closed_source import proof_matches
    content = scanned_pdf()
    answer = corroborated_scanned_payee_blocks(content, packets(content))
    assert answer is not None
    pages, rows, coverage, proof = answer
    assert len(pages) == 2 and len(rows) == 2
    assert [(r.commission_total, r.fee_total) for r in rows] == [('100.00', '20.00'), ('0.00', '10.00')]
    assert proof_matches(proof, rows, coverage, hashlib.sha256(content).hexdigest())


@pytest.mark.parametrize('change', [
    'missing_page', 'missing_mode', 'duplicate_page', 'wrong_hash', 'empty_page',
    'different_recipient', 'different_address', 'different_amount',
    'unallocated_payment', 'incomplete_payee', 'second_contract', 'different_period',
])
def test_ambiguous_incomplete_or_unbound_scans_cannot_authorize_replacement(change):
    content = scanned_pdf()
    reads = packets(content)
    read = reads[2]
    if change == 'missing_page': reads.pop()
    elif change == 'missing_mode': reads = reads[:2]
    elif change == 'duplicate_page': reads.append(dict(reads[0]))
    elif change == 'wrong_hash': read['source_sha256'] = '0' * 64
    elif change == 'empty_page': reads[-1]['text'] = ''
    elif change == 'different_recipient': read['text'] = read['text'].replace('Another Agency', 'Different Agency')
    elif change == 'different_address': read['text'] = read['text'].replace('2 State Highway', '9 State Highway')
    elif change == 'different_amount': read['text'] = read['text'].replace('$100.00', '$101.00').replace('$120.00', '$121.00')
    elif change == 'unallocated_payment': reads[-1]['text'] += '\nUnassigned bonus: $5.00'
    elif change == 'incomplete_payee': read['text'] += '\nPayee Code: 99-9999\nPayee Name: Unread amount'
    elif change == 'second_contract': read['text'] += '\nPolicy Number: OTHER-43'
    elif change == 'different_period': read['text'] = read['text'].replace('03/01/2025', '04/01/2025')
    assert corroborated_scanned_payee_blocks(content, reads) is None


def test_internal_unclear_address_characters_are_not_rewritten():
    content = scanned_pdf()
    reads = packets(content)
    reads[2]['text'] = reads[2]['text'].replace('BLDG II', 'BLDG ||')
    assert corroborated_scanned_payee_blocks(content, reads) is None


@pytest.mark.parametrize('contract,confirmed', [('POLICY-42', False), ('OTHER-42', False), ('POLICY-42', True)])
def test_legacy_scan_recovery_requires_contract_and_preserves_human_work(contract, confirmed):
    import asyncio
    from datetime import datetime
    from unittest.mock import patch
    from app.models import (ExtractedField, ExtractedFieldStatus, Filing, FormType,
        ScheduleABrokerRow, ScheduleABrokerRosterReview, FTWilliamsReview, FTWilliamsUpdateReceipt)
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source

    async def run():
        content = scanned_pdf()
        repo = MemoryRepository()
        filing = await repo.create_filing(Filing(file_name='scan.pdf', content_type='application/pdf',
            file_size=len(content), s3_key='original', package_documents=[{'document_type': 'SCHEDULE_A',
                'file_name': 'scan.pdf', 's3_key': 'original', 'source_sha256': hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='Existing Brokerage', commission_total='1', fee_total='0')],
            schedule_a_broker_roster=ScheduleABrokerRosterReview(
                reviewer_confirmation={'reviewer': 'test'} if confirmed else None)))
        fields = await repo.add_fields([
            ExtractedField(filing_id=filing.id, source_field_name='Contract', normalized_field_name='contract',
                mapped_rule_key='schedule_a_part_i_1d_contract_policy_number', value=contract, form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id, source_field_name='Manual', normalized_field_name='manual',
                value='Human correction', status=ExtractedFieldStatus.EDITED, form_type=FormType.SCHEDULE_A)])
        manual = fields[1].model_dump(mode='json')
        review = await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,
            update_confirmed_count=4, update_attempted_count=4,
            update_receipt=FTWilliamsUpdateReceipt(receipt_id='existing-receipt',
                action='SCHEDULE_A_UPDATED', verified_at=datetime(2026, 11, 30))))
        before_review = review.model_dump(mode='json')

        def optical(data, *, source_reads):
            assert data == content
            source_reads.extend(packets(data))
            return [(r['page'], r['text']) for r in source_reads if r['psm'] == 4]

        with patch('app.services.storage.StorageService.load_pdf', return_value=content), \
                patch('app.services.extractor.extract_image_only_pdf_ocr_pages', side_effect=optical) as reader:
            saved, after = await verify_stored_schedule_a_source(repo, filing, fields)
        if contract == 'POLICY-42' and not confirmed:
            assert [r.name for r in saved.schedule_a_broker_rows] == ['Example Agency LLC', 'Another Agency Inc']
            assert saved.schedule_a_broker_roster.mode == 'REPLACE'
            assert reader.call_count == 1
        else:
            assert [r.name for r in saved.schedule_a_broker_rows] == ['Existing Brokerage']
            if confirmed:
                assert reader.call_count == 0
        assert after[1].model_dump(mode='json') == manual
        assert saved.package_documents == filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json') == before_review
    asyncio.run(run())
