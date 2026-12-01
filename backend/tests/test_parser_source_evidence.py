import hashlib
from unittest.mock import patch

import pytest

from app.models import (ExtractedField, ExtractedFieldStatus, ExtractionValidationResult,
                        Filing, FormType, NormalizedExtractionField, NormalizedExtractionResult)
from app.services.extractor import extract_guardian_schedule_a_fields
from app.services.schedule_a_extraction_pipeline import resolve_schedule_a_result
from app.services.ftwilliams_review import FTWilliamsReviewService


PAGES = [(1, '''Guardian Schedule A/5500
Certified to be correct
The Guardian Life Insurance Company of America.
EIN: 13-5123390
NAIC: 64246
Plan Number: 00999991
'''), (2, '''Name of Plan: EXAMPLE EMPLOYER
Plan Number: 00999991
Data for Period From: 3/1/25 To: 2/28/26
Total Commissions Paid On Plan: 100.00
Total Fees Paid: 0.00
''')]
LABELS = ('1a.', '1d.', '1f.', '1g.')


def test_guardian_identity_uses_literal_pdf_quotes_and_actual_date_page():
    fields = extract_guardian_schedule_a_fields(PAGES)
    result = resolve_schedule_a_result(NormalizedExtractionResult(provider='Native', fields=fields))
    selected = [f for f in result.fields if f.field_name.startswith(LABELS)]
    assert len(selected) == 4
    assert all(f.decision == 'AUTOMATIC' for f in selected)
    assert all('parser' not in f.source_text.lower() for f in selected)
    assert [f.page for f in selected if f.field_name.startswith(('1f.', '1g.'))] == [2, 2]


@pytest.mark.parametrize('reference', ['Guardian Schedule A/5500 parser',
                                     'Cigna G2050A Schedule A parser',
                                     'Vision Service Plan labelled Schedule A report'])
def test_parser_metadata_is_absent_evidence_not_a_document_contradiction(reference):
    result = resolve_schedule_a_result(NormalizedExtractionResult(provider='Native', fields=[
        NormalizedExtractionField(field_name='1d. Contract/Policy Number', value='00999991',
                                  confidence=.99, page=1, source_text=reference)]))
    assert result.fields[0].decision == 'AUTOMATIC'
    assert not any(v.validator == 'source_value_conflict' and v.status == 'ERROR'
                   for v in result.fields[0].validation_results)


def test_real_source_contradiction_is_still_blocked_even_if_ftw_matches():
    normalized = resolve_schedule_a_result(NormalizedExtractionResult(provider='Native', fields=[
        NormalizedExtractionField(field_name='1d. Contract/Policy Number', value='00999991',
                                  confidence=.99, page=1, source_text='Plan Number: 00123456')]))
    from app.services.mapping import map_extraction_to_rules
    field = next(f for f in map_extraction_to_rules('qa', normalized.fields, form_type=FormType.SCHEDULE_A)['fields']
                 if f.mapped_label == '1d. Contract/Policy Number')
    row = FTWilliamsReviewService()._comparison_fields([field], {}, {'InsContractNum':'00999991'})[0]
    assert row.validation_blocking


def test_real_quote_is_not_hidden_by_a_top_level_parser_reference():
    from app.models import SourceEvidence
    field = NormalizedExtractionField(field_name='1d. Contract/Policy Number', value='00999991',
        page=1, source_text='Guardian Schedule A/5500 parser', evidence=[SourceEvidence(
            page=1, source_text='Plan Number: 00123456')])
    resolved = resolve_schedule_a_result(NormalizedExtractionResult(provider='Native', fields=[field]))
    assert resolved.fields[0].decision == 'REVIEW_REQUIRED'
    assert any(v.validator == 'source_value_conflict' and v.status == 'ERROR'
               for v in field.validation_results)


@pytest.mark.parametrize('protection', ['edited', 'keep_current', 'candidate_conflict', 'changed_value'])
def test_legacy_rebinding_preserves_review_choices_and_other_errors(protection):
    from app.services.schedule_a_literal_evidence import recover_parser_field_quotes
    field = ExtractedField(filing_id='qa', source_field_name='1d. Contract/Policy Number',
        normalized_field_name='contract', value='00999991', source_text='Guardian Schedule A/5500 parser',
        status=ExtractedFieldStatus.LOW_CONFIDENCE)
    if protection == 'edited':
        field.status = ExtractedFieldStatus.EDITED
    elif protection == 'keep_current':
        field.keep_current_context = 'existing selection'
    elif protection == 'candidate_conflict':
        field.validation_results = [ExtractionValidationResult(validator='candidate_conflict', status='ERROR',
            reason='Multiple source candidates disagree for this field.')]
    else:
        field.proposed_value = 'reviewer-selected-value'
    assert recover_parser_field_quotes([field], PAGES) == []


def test_literal_identifier_does_not_join_unrelated_number_cells():
    from app.services.schedule_a_literal_evidence import bind_parser_source_evidence
    field = NormalizedExtractionField(field_name='1d. Contract/Policy Number', value='00999991',
        page=1, source_text='Guardian Schedule A/5500 parser')
    bind_parser_source_evidence([field], [(1, 'Unrelated cells: 0099 9991')])
    assert field.source_text is None


def test_nonliteral_default_or_purpose_does_not_trigger_repeated_pdf_recovery():
    from app.services.schedule_a_literal_evidence import recoverable_parser_field
    field = ExtractedField(filing_id='qa', source_field_name='3e. Organizational Code',
        normalized_field_name='code', value='3', source_text='Guardian Schedule A/5500 parser')
    assert not recoverable_parser_field(field)


def test_missing_quote_reclassifies_legacy_metadata_without_claiming_verification():
    from app.services.schedule_a_literal_evidence import recover_parser_field_quotes
    field = ExtractedField(filing_id='qa', source_field_name='1d. Contract/Policy Number',
        normalized_field_name='contract', mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',
        form_type=FormType.SCHEDULE_A, value='00999991', page=1,
        source_text='Guardian Schedule A/5500 parser', status=ExtractedFieldStatus.LOW_CONFIDENCE,
        validation_results=[ExtractionValidationResult(validator='source_value_conflict',status='ERROR',
            reason='The available source text disagrees with the extracted value.')])
    updates = recover_parser_field_quotes([field], [(1, 'Unreadable carrier statement')])
    assert len(updates) == 1
    recovered = updates[0][1]
    assert recovered.page is None and recovered.source_text is None
    assert not any(v.status == 'ERROR' for v in recovered.validation_results)
    assert any(v.validator == 'source_evidence' and v.status == 'WARN' for v in recovered.validation_results)
    row = FTWilliamsReviewService()._comparison_fields([recovered], {}, {'InsContractNum':'00999991'})[0]
    assert row.decision.value == 'NO_CHANGE'
    assert row.processing_warnings


def test_existing_placeholder_is_rebound_without_reupload_or_broker_approval():
    import asyncio
    asyncio.run(_existing_placeholder_recovery())


async def _existing_placeholder_recovery():
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    repo = MemoryRepository()
    content = b'hash-bound stored PDF'
    filing = await repo.create_filing(Filing(file_name='existing.pdf', content_type='application/pdf',
        file_size=len(content), s3_key='existing', package_documents=[{'document_type':'SCHEDULE_A',
        'file_name':'existing.pdf','s3_key':'existing','source_sha256':hashlib.sha256(content).hexdigest()}]))
    fields = await repo.add_fields([ExtractedField(filing_id=filing.id,
        source_field_name='1d. Contract/Policy Number', normalized_field_name='contract',
        mapped_rule_key='schedule_a_part_i_1d_contract_policy_number', form_type=FormType.SCHEDULE_A,
        value='00999991', proposed_value='', confidence=.5, page=1,
        source_text='Guardian Schedule A/5500 parser', status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld. The available source text disagrees with the extracted value.',
        validation_results=[ExtractionValidationResult(validator='source_value_conflict',status='ERROR',
            reason='The available source text disagrees with the extracted value.')])])
    with patch('app.services.storage.StorageService.load_pdf', return_value=content), \
         patch('app.services.extractor.extract_pdf_layout_text_pages', return_value=PAGES), \
         patch('app.services.schedule_a_source_verification.broker_roster_is_complete', return_value=True):
        # A matching source hash lets the scalar refresh run independently of roster work.
        from app.models import ScheduleABrokerRosterReview
        filing.schedule_a_broker_roster = ScheduleABrokerRosterReview(source_sha256=hashlib.sha256(content).hexdigest())
        refreshed, fields = await verify_stored_schedule_a_source(repo, filing, fields)
    assert fields[0].source_text == 'Plan Number: 00999991'
    assert fields[0].proposed_value == '00999991'
    assert fields[0].status == ExtractedFieldStatus.MATCHED
    assert not any(v.status == 'ERROR' for v in fields[0].validation_results)
    row = FTWilliamsReviewService()._comparison_fields(fields, {}, {'InsContractNum':'00999991'})[0]
    assert row.decision.value == 'NO_CHANGE'
    assert refreshed.package_documents == filing.package_documents
