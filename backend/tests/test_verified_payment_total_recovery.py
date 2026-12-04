"""Repaired recipient cells must invalidate errors computed from older rows."""
import asyncio, hashlib
from unittest.mock import patch
import pytest
from app.models import DocumentType, ExtractedField, ExtractedFieldStatus, ExtractionValidationResult, Filing, FormType
from app.repositories import MemoryRepository
from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
from test_closed_word_source import source as word_source
from test_carried_benefit_grid import MAIN, FINANCIAL
from test_schedule_a_source_groups import pdf_bytes


@pytest.mark.parametrize('format', ['pdf', 'docx'])
@pytest.mark.parametrize('other_error', [False, True])
def test_recovered_source_totals_replace_stale_dependent_errors_only(format, other_error):
    async def run():
        content = word_source() if format == 'docx' else pdf_bytes([MAIN, FINANCIAL])
        repo = MemoryRepository()
        filing = await repo.create_filing(Filing(file_name='source.'+format, content_type='application/octet-stream',
            file_size=len(content), s3_key='original', package_documents=[{'document_type':'SCHEDULE_A',
                'file_name':'source.'+format, 's3_key':'original', 'source_sha256':hashlib.sha256(content).hexdigest()}]))
        errors = [ExtractionValidationResult(validator=key, status='ERROR', reason='Old recipient rows disagree.')
            for key in ['candidate_conflict', 'broker_commission_components', 'broker_total_reconciliation']]
        if other_error: errors.append(ExtractionValidationResult(validator='policy_group_isolation', status='ERROR', reason='Other unresolved policy.'))
        field = ExtractedField(filing_id=filing.id, source_field_name='3b. Amount of Commissions',
            mapped_label='3b. Amount of Commissions', normalized_field_name='commissions',
            mapped_rule_key='schedule_a_part_i_3b_amount_of_commissions', value='150.00',
            status=ExtractedFieldStatus.LOW_CONFIDENCE, validation_results=errors,
            form_type=FormType.SCHEDULE_A, source_document_type=DocumentType.SCHEDULE_A)
        contract = ExtractedField(filing_id=filing.id, source_field_name='Contract', normalized_field_name='contract',
            mapped_rule_key='schedule_a_part_i_1d_contract_policy_number', value='POLICY-42', form_type=FormType.SCHEDULE_A)
        fields = await repo.add_fields([field, contract])
        with patch('app.services.storage.StorageService.load_pdf', return_value=content):
            saved, after = await verify_stored_schedule_a_source(repo, filing, fields)
        assert saved.schedule_a_broker_roster.mode == 'REPLACE'
        total = next(f for f in after if f.mapped_rule_key == field.mapped_rule_key)
        assert not any(v.status == 'ERROR' and v.validator != 'policy_group_isolation' for v in total.validation_results)
        assert (total.status == ExtractedFieldStatus.LOW_CONFIDENCE) == other_error
        assert bool(total.proposed_value) != other_error
        assert any(v.validator == 'policy_group_isolation' for v in total.validation_results) == other_error
    asyncio.run(run())
