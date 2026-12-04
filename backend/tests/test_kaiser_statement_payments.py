"""Kaiser summaries and bonus detail describe the same physical payments."""
import asyncio
import hashlib
from io import BytesIO
from unittest.mock import patch

import pytest


def slot(number, name='None', commission='0.00', fees='0.00', bonus='0.00'):
    address = '\n100 EXAMPLE ROAD\nBOSTON, MA 02110' if name != 'None' else ''
    return f'''{number}) Name and address of the agent, broker, or other person to whom commissions or fees were paid:
{name}{address}
Amount of sales and base commissions paid to {name}: ${commission}
Fees and other compensation paid to {name}: ${fees}
Bonus Amount: ${bonus}
Bonus Purpose: {'Bonus' if bonus != '0.00' else 'None'}
Value of Non-Monetary Compensation: $0.00
Type/Purpose of Non-Monetary Compensation: None
'''


def pages():
    prefix = '''KAISER PERMANENTE
INSURANCE INFORMATION
Insurance companies are required to provide the following information pursuant to section 103 (a)(2) of the
Employee Income Securities Act of 1974 (ERISA) to assist you in completing the Schedule A of your Form 5500.
Part I: Information Concerning Insurance Coverage, Fees, and Commissions
Name of Insurance Carrier: Kaiser Foundation Health Plan, Inc.
Plan Sponsor's Name: EXAMPLE EMPLOYER
Approximate number of persons covered at end of policy contract year: 27
Contract Year from 03/2025 - 02/2026
Information Concerning Insurance Contract Coverage
Kaiser Foundation Health Plan Region: CA
Insurance Carrier: Kaiser Foundation Health Plan, Inc.
Insurance Carrier Employer Identification Number: 99-1234567
Insurance Carrier NAIC Code: 00000
Plan Sponsor Contract or Identification Number: 778899
Information Concerning Insurance Contract Fees and Commissions
Total Amount of Commissions Paid: $100.00
Total Amount of Fees Paid: $25.00
'''
    return [(1, prefix + slot(1, 'EXAMPLE BROKER LLC', '100.00', '25.00', '25.00') + slot(2)),
            (2, ''.join(slot(n) for n in range(3, 8)) + '''
Kaiser Foundation Health Plan, Inc. is not offering you an investment or annuity contract.
Part II: Investment and Annuity Contract Information
'''),
            (3, '''Part III: Welfare Benefit Contract Information
Premium applied by Kaiser Foundation Health Plan, Inc. during your plan's contract year: $1000.00
Part IV: Provision of Information
Kaiser Foundation Health Plan, Inc. hereby certifies that the foregoing statement furnished pursuant to 29
US Code of Federal Regulations 2520.103(c) is complete and accurate.
EXAMPLE CERTIFYING PERSON
Vice President, Commercial Membership Administration
Kaiser Foundation Health Plan, Inc
June 23, 2026
''')]


def scan():
    from PIL import Image
    image = Image.new('RGB', (40, 40), 'white')
    output = BytesIO()
    image.save(output, format='PDF', save_all=True, append_images=[image, image])
    return output.getvalue()


def reads(content):
    return [{'source_sha256': hashlib.sha256(content).hexdigest(), 'page': page,
             'psm': mode, 'text': text} for mode in (4, 6) for page, text in pages()]


def native_pdf():
    from test_guardian_portal_payments import pdf
    return pdf(pages())


def test_native_kaiser_source_closes_the_same_cells_with_two_native_readers():
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    answer = corroborated_kaiser_statement(native_pdf())
    assert answer is not None
    assert answer[2]['source_read_modes'] == ['pypdf', 'pdfplumber']
    assert answer[2]['physical_money_cells'] == 31


def test_disagreeing_later_premium_cannot_attest_all_kaiser_money_cells():
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    content = scan()
    paired = reads(content)
    for read in paired:
        if read['page'] == 3 and read['psm'] == 6:
            read['text'] = read['text'].replace('$1000.00', '$1001.00')
    assert corroborated_kaiser_statement(content, paired) is None


def test_replacement_character_in_recipient_name_requires_review():
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    content = scan()
    paired = reads(content)
    for read in paired:
        read['text'] = read['text'].replace('EXAMPLE BROKER LLC', 'EXAMPLE BROKER LL\ufffd')
    assert corroborated_kaiser_statement(content, paired) is None


def test_replacement_character_in_known_possessive_caption_is_not_a_value_conflict():
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    content = scan()
    paired = reads(content)
    for read in paired:
        read['text'] = read['text'].replace("Plan Sponsor's Name:", 'Plan Sponsor\ufffds Name:')
        read['text'] = read['text'].replace("during your plan's contract year:", 'during your plan\ufffds contract year:')
    assert corroborated_kaiser_statement(content, paired) is not None


def test_native_words_cannot_certify_an_unread_payment_image():
    from test_guardian_portal_payments import pdf
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    assert corroborated_kaiser_statement(pdf(pages(), payment_image=True)) is None


def test_stored_kaiser_source_recovers_the_named_recipient_without_counting_bonus_twice():
    from app.models import Filing, ExtractedField, FormType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source

    async def run():
        content = scan()
        repo = MemoryRepository()
        filing = await repo.create_filing(Filing(file_name='kaiser.pdf', content_type='application/pdf',
            file_size=len(content), s3_key='original', package_documents=[{'file_name': 'kaiser.pdf',
            'document_type': 'SCHEDULE_A', 's3_key': 'original', 'source_sha256': hashlib.sha256(content).hexdigest()}]))
        fields = await repo.add_fields([ExtractedField(filing_id=filing.id, source_field_name=label,
            normalized_field_name=key, mapped_rule_key=key, value=value, form_type=FormType.SCHEDULE_A)
            for label, key, value in [('Contract', 'schedule_a_part_i_1d_contract_policy_number', '778899'),
                                     ('EIN', 'schedule_a_part_i_1b_insurance_carrier_ein', '99-1234567')]])
        async def evidence(*args):
            return {'document_worksheet_summaries': [], 'extraction_stages': [], 'local_ocr_source_reads': reads(content)}
        repo.source_verification_evidence = evidence
        before = [f.model_dump(mode='json') for f in fields]
        with patch('app.services.storage.StorageService.load_pdf', return_value=content):
            saved, after = await verify_stored_schedule_a_source(repo, filing, fields)
        assert saved.schedule_a_broker_roster is not None
        assert saved.schedule_a_broker_roster.mode == 'REPLACE'
        assert [(r.name, r.commission_total, r.fee_total) for r in saved.schedule_a_broker_rows] == [
            ('EXAMPLE BROKER LLC', '100.00', '25.00')]
        assert saved.schedule_a_broker_roster.reviewer_confirmation is None
        assert [f.model_dump(mode='json') for f in after] == before
    asyncio.run(run())


def test_complete_kaiser_packet_proves_all_cells_and_retains_bonus_as_fee_detail():
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    from app.services.schedule_a_closed_source import proof_matches
    content = scan()
    answer = corroborated_kaiser_statement(content, reads(content))
    assert answer is not None
    _, rows, coverage, proof = answer
    assert len(rows) == 1 and len(rows[0].payment_components) == 2
    assert coverage['source_contract'] == '778899'
    assert coverage['source_carrier_ein'] == '99-1234567'
    assert coverage['source_policy_period'] == ['03/01/2025', '02/28/2026']
    assert coverage['physical_money_cells'] == 31
    assert coverage['recipient_cells'][0]['bonus_included_in_fees'] == '25.00'
    assert proof_matches(proof, rows, coverage, hashlib.sha256(content).hexdigest())


def test_separate_paid_slots_keep_their_own_recipients_and_bonus_breakdowns():
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    content = scan()
    source = reads(content)
    for read in source:
        read['text'] = read['text'].replace('Total Amount of Commissions Paid: $100.00', 'Total Amount of Commissions Paid: $130.00')
        read['text'] = read['text'].replace('Total Amount of Fees Paid: $25.00', 'Total Amount of Fees Paid: $35.00')
        read['text'] = read['text'].replace(slot(3), slot(3, 'SECOND BROKER INC', '30.00', '10.00', '10.00'))
    answer = corroborated_kaiser_statement(content, source)
    assert answer is not None
    assert [(r.name, r.source_page, r.commission_total, r.fee_total) for r in answer[1]] == [
        ('EXAMPLE BROKER LLC', 1, '100.00', '25.00'), ('SECOND BROKER INC', 2, '30.00', '10.00')]


@pytest.mark.parametrize('problem', ['untagged', 'wrong_role', 'competing_periods', 'wrong_purpose',
    'missing_page', 'cross_recipient', 'nonmonetary', 'excess_bonus', 'unnamed_payment'])
def test_derived_role_validation_requires_typed_literal_evidence(problem):
    from app.models import NormalizedExtractionField, SourceEvidence
    from app.services.schedule_a_extraction_pipeline import _validate_source_evidence
    from app.services.schedule_a_kaiser_statement import SOURCE_ROLE_PROVIDER
    field = NormalizedExtractionField(field_name='1f. Policy Year Beginning Date', value='03/01/2025')
    quote = 'Contract Year from 03/2025 - 02/2026'
    if problem == 'wrong_role': field.value = '02/28/2026'
    elif problem == 'competing_periods': quote += '; Contract Year from 04/2025 - 03/2026'
    elif problem in {'wrong_purpose', 'cross_recipient', 'nonmonetary', 'excess_bonus', 'unnamed_payment'}:
        field.field_name = '3d. Purpose'
        field.value = 'COMMISSIONS ONLY' if problem == 'wrong_purpose' else 'COMMISSIONS & FEES'
        quote = slot(1, 'EXAMPLE BROKER LLC', '100.00', '25.00', '25.00')
        if problem == 'cross_recipient': quote = quote.replace('Fees and other compensation paid to EXAMPLE BROKER LLC', 'Fees and other compensation paid to OTHER BROKER LLC')
        elif problem == 'nonmonetary': quote = quote.replace('Value of Non-Monetary Compensation: $0.00', 'Value of Non-Monetary Compensation: $1.00')
        elif problem == 'excess_bonus': quote = quote.replace('Bonus Amount: $25.00', 'Bonus Amount: $26.00')
        elif problem == 'unnamed_payment': quote = quote.replace('EXAMPLE BROKER LLC', 'None')
    field.source_text = quote
    field.page = 1 if problem != 'missing_page' else None
    field.evidence = [SourceEvidence(provider=SOURCE_ROLE_PROVIDER if problem != 'untagged' else 'Unverified parser',
        page=field.page, source_text=quote)]
    assert _validate_source_evidence(field).status == 'ERROR'


def test_month_period_role_uses_the_actual_leap_year_boundary():
    from app.models import NormalizedExtractionField, SourceEvidence
    from app.services.schedule_a_extraction_pipeline import _validate_source_evidence
    from app.services.schedule_a_kaiser_statement import SOURCE_ROLE_PROVIDER
    field = NormalizedExtractionField(field_name='1g. Policy Year Ending Date', value='02/29/2024',
        page=1, source_text='Contract Year from 03/2023 - 02/2024',
        evidence=[SourceEvidence(provider=SOURCE_ROLE_PROVIDER, page=1, source_text='Contract Year from 03/2023 - 02/2024')])
    check = _validate_source_evidence(field)
    assert check.status == 'PASS' and 'not claimed as printed' in check.reason


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('cached_mode', [None, 6, 'complete'])
@pytest.mark.parametrize('identity', ['matches', 'wrong_contract', 'wrong_ein'])
def test_kaiser_stored_source_checks_identity_and_month_roles_across_native_and_legacy_reads(native, cached_mode, identity):
    from app.models import (DocumentType, ExtractedField, ExtractedFieldStatus, Filing, FormType,
                            ExtractionValidationResult, FTWilliamsReview, FTWilliamsUpdateReceipt)
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    from datetime import datetime

    async def run():
        content = native_pdf() if native else scan()
        repo = MemoryRepository()
        filing = await repo.create_filing(Filing(file_name='kaiser.pdf', content_type='application/pdf',
            file_size=len(content), s3_key='original', package_documents=[{'file_name': 'kaiser.pdf',
            'document_type': 'SCHEDULE_A', 's3_key': 'original', 'source_sha256': hashlib.sha256(content).hexdigest()}]))
        fields = await repo.add_fields([ExtractedField(filing_id=filing.id, source_field_name=label,
            mapped_label=label, normalized_field_name=key, mapped_rule_key=key, value=value,
            form_type=FormType.SCHEDULE_A, source_document_type=DocumentType.SCHEDULE_A)
            for label, key, value in [('Contract', 'schedule_a_part_i_1d_contract_policy_number', '778899' if identity != 'wrong_contract' else 'OTHER'),
                ('EIN', 'schedule_a_part_i_1b_insurance_carrier_ein', '99-1234567' if identity != 'wrong_ein' else '99-1234568'),
                ('1f. Policy Year Beginning Date', 'schedule_a_part_i_1f_policy_year_beginning_date', '03/01/2025'),
                ('1g. Policy Year Ending Date', 'schedule_a_part_i_1g_policy_year_ending_date', '02/28/2026')]])
        for field in fields[2:]:
            field.status = ExtractedFieldStatus.LOW_CONFIDENCE
            field.source_text = 'KAISER PERMANENTE INSURANCE INFORMATION'
            field.status_reason = 'Extraction requires review; automatic proposal withheld. The available source text disagrees with the extracted value.'
            field.validation_results = [ExtractionValidationResult(validator='source_value_conflict', status='ERROR', reason='Wrong quote')]
        archived = await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,
            update_attempted_count=2, update_confirmed_count=2,
            update_receipt=FTWilliamsUpdateReceipt(receipt_id='existing', action='SCHEDULE_A_UPDATED', verified_at=datetime(2026, 1, 1))))
        receipt = archived.model_dump(mode='json')
        async def evidence(*args):
            return {'document_worksheet_summaries': [], 'extraction_stages': [], 'local_ocr_source_reads':
                [r for r in reads(content) if cached_mode == 'complete' or r['psm'] == cached_mode]}
        repo.source_verification_evidence = evidence
        def optical(data, *, source_reads):
            assert data == content
            source_reads.extend(reads(content))
            return [(page, text) for page, text in pages()]
        before = [f.model_dump(mode='json') for f in fields]
        with patch('app.services.storage.StorageService.load_pdf', return_value=content), \
                patch('app.services.extractor.extract_image_only_pdf_ocr_pages', side_effect=optical) as reader:
            saved, after = await verify_stored_schedule_a_source(repo, filing, fields)
        if identity == 'matches':
            assert saved.schedule_a_broker_roster.mode == 'REPLACE'
            assert all(f.status == ExtractedFieldStatus.MATCHED and f.proposed_value == f.value for f in after[2:])
            if cached_mode == 'complete':
                # A previously verified roster must not make scalar recovery
                # return early when an older date quote still needs rebinding.
                stale = [field.model_copy(deep=True) for field in after]
                for field in stale[2:]:
                    field.status = ExtractedFieldStatus.LOW_CONFIDENCE
                    field.proposed_value = ''
                    field.source_text = 'KAISER PERMANENTE INSURANCE INFORMATION'
                    field.validation_results = [ExtractionValidationResult(validator='source_value_conflict', status='ERROR', reason='Wrong quote')]
                    repo.fields[field.id] = field
                with patch('app.services.storage.StorageService.load_pdf', return_value=content):
                    saved, after = await verify_stored_schedule_a_source(repo, saved, stale)
                assert saved.schedule_a_broker_roster.mode == 'REPLACE'
                assert all(f.status == ExtractedFieldStatus.MATCHED and f.proposed_value == f.value for f in after[2:])
        else:
            assert saved.schedule_a_broker_roster is None or saved.schedule_a_broker_roster.mode != 'REPLACE'
            assert [f.model_dump(mode='json') for f in after] == before
        assert reader.call_count == int(not native and cached_mode != 'complete')
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json') == receipt
        assert saved.package_documents == filing.package_documents
    asyncio.run(run())


@pytest.mark.parametrize('protection', [None, 'edited', 'ignored', 'keep_current', 'client_reason',
    'client_validation', 'other_error', 'proposal', 'different_value', 'duplicate', 'other_form'])
def test_complete_source_rebinds_matching_month_and_payment_roles_without_overwriting_choices(protection):
    from app.models import (DocumentType, ExtractedField, ExtractedFieldStatus, FormType,
                            ExtractionValidationResult)
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement, kaiser_scalar_updates
    content = scan()
    answer = corroborated_kaiser_statement(content, reads(content))
    labels = [('1f. Policy Year Beginning Date', 'schedule_a_part_i_1f_policy_year_beginning_date', '03/01/2025'),
              ('1g. Policy Year Ending Date', 'schedule_a_part_i_1g_policy_year_ending_date', '02/28/2026'),
              ('3a. Name of Agent/Broker/Person', 'schedule_a_part_i_3a_name_of_agent_broker_person', 'EXAMPLE BROKER LLC'),
              ('3d. Purpose', 'schedule_a_part_i_3d_purpose', 'COMMISSIONS & FEES')]
    fields = [ExtractedField(id=str(index), filing_id='test', source_field_name=label, mapped_label=label,
        mapped_rule_key=key, normalized_field_name=key, value=value, proposed_value='', page=1,
        source_document_type=DocumentType.SCHEDULE_A, form_type=FormType.SCHEDULE_A,
        source_text='INSURANCE INFORMATION', status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld. The available source text disagrees with the extracted value.',
        validation_results=[ExtractionValidationResult(validator='source_value_conflict', status='ERROR', reason='Wrong quote')])
        for index, (label, key, value) in enumerate(labels)]
    for field in fields:
        if protection == 'edited': field.status = ExtractedFieldStatus.EDITED
        elif protection == 'ignored': field.status = ExtractedFieldStatus.IGNORED
        elif protection == 'keep_current': field.keep_current_context = 'Chosen current'
        elif protection == 'client_reason': field.status_reason = 'Client-approved value'
        elif protection == 'client_validation': field.validation_results.append(ExtractionValidationResult(validator='client_rule', status='PASS', reason='The client approved this value.'))
        elif protection == 'other_error': field.validation_results.append(ExtractionValidationResult(validator='policy_group_isolation', status='ERROR', reason='Other source policy'))
        elif protection == 'proposal': field.proposed_value = 'ALTERNATIVE'
        elif protection == 'different_value': field.value = 'OTHER VALUE'
        elif protection == 'other_form': field.form_type = FormType.FORM_5500
    if protection == 'duplicate': fields += [field.model_copy(update={'id': 'copy-' + field.id}) for field in fields]
    before = [field.model_dump(mode='json') for field in fields]
    updates = kaiser_scalar_updates(fields, answer, hashlib.sha256(content).hexdigest())
    assert [field.model_dump(mode='json') for field in fields] == before
    if protection:
        assert not updates
    else:
        assert len(updates) == 4
        for old, new in updates:
            assert new.value == old.value == new.proposed_value
            assert new.status == ExtractedFieldStatus.MATCHED
            assert not any(v.status == 'ERROR' for v in new.validation_results)
            if old.mapped_rule_key.endswith(('beginning_date', 'ending_date')):
                assert new.source_text == 'Contract Year from 03/2025 - 02/2026'
                assert old.value not in new.source_text  # No invented printed day.


@pytest.mark.parametrize('problem', ['missing_page', 'missing_mode', 'duplicate_page', 'wrong_hash',
    'blank_page', 'contract', 'ein', 'period', 'recipient', 'address', 'wrong_fee', 'same_total_other_cells',
    'extra_money', 'extra_integer_money', 'extra_recipient', 'missing_slot', 'unnamed_payment',
    'bonus_exceeds_fees', 'nonmonetary', 'missing_premium', 'missing_certification', 'unknown_prefix'])
def test_incomplete_or_ambiguous_kaiser_packets_remain_held(problem):
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    content = scan()
    source = reads(content)
    other = source[3]
    if problem == 'missing_page': source.pop()
    elif problem == 'missing_mode': source = source[:3]
    elif problem == 'duplicate_page': source.append(dict(other))
    elif problem == 'wrong_hash': other['source_sha256'] = '0' * 64
    elif problem == 'blank_page': source[-1]['text'] = ''
    elif problem == 'contract': other['text'] = other['text'].replace('778899', '778890')
    elif problem == 'ein': other['text'] = other['text'].replace('99-1234567', '99-1234568')
    elif problem == 'period': other['text'] = other['text'].replace('02/2026', '03/2026')
    elif problem == 'recipient': other['text'] = other['text'].replace('EXAMPLE BROKER LLC', 'OTHER BROKER LLC')
    elif problem == 'address': other['text'] = other['text'].replace('100 EXAMPLE ROAD', '101 EXAMPLE ROAD')
    elif problem == 'wrong_fee': other['text'] = other['text'].replace('$25.00', '$26.00')
    elif problem == 'same_total_other_cells':
        other['text'] = other['text'].replace('Bonus Amount: $25.00', 'Bonus Amount: $24.00')
    elif problem == 'extra_money': source[-1]['text'] += '\nUnassigned fee $7.00'
    elif problem == 'extra_integer_money': source[-1]['text'] += '\nUnassigned fee $7'
    elif problem == 'extra_recipient': source[-1]['text'] += '\nOTHER RECIPIENT'
    elif problem == 'missing_slot': source[4]['text'] = source[4]['text'].replace(slot(7), '')
    elif problem == 'unnamed_payment': source[4]['text'] = source[4]['text'].replace('paid to None: $0.00', 'paid to None: $1.00', 1)
    elif problem == 'bonus_exceeds_fees': other['text'] = other['text'].replace('Bonus Amount: $25.00', 'Bonus Amount: $26.00')
    elif problem == 'nonmonetary': other['text'] = other['text'].replace('Value of Non-Monetary Compensation: $0.00', 'Value of Non-Monetary Compensation: $1.00', 1)
    elif problem == 'missing_premium': source[-1]['text'] = source[-1]['text'].replace('$1000.00', '')
    elif problem == 'missing_certification': source[-1]['text'] = source[-1]['text'].replace('is complete and accurate.', '')
    elif problem == 'unknown_prefix': other['text'] = other['text'].replace('Total Amount of Commissions Paid:', 'Other recipient\nTotal Amount of Commissions Paid:')
    assert corroborated_kaiser_statement(content, source) is None
