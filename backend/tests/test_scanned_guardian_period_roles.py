"""Recover labelled source date roles without choosing an FT Williams value."""
import asyncio
import hashlib
from unittest.mock import patch

import pytest

from test_scanned_guardian_portal import packets, scan
from app.models import (
    DocumentType, ExtractedField, ExtractedFieldStatus, ExtractionValidationResult,
    Filing, FormType,
)
from app.repositories import MemoryRepository
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.schedule_a_source_verification import verify_stored_schedule_a_source


ENDING_KEY = "schedule_a_part_i_1g_policy_year_ending_date"
BEGINNING_KEY = "schedule_a_part_i_1f_policy_year_beginning_date"
REASON = "Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field."


async def scenario(problem=None, *, already_verified=False, role="ending"):
    content = scan()
    repo = MemoryRepository()
    reads = packets(content)
    filing = await repo.create_filing(Filing(
        file_name="guardian-scan.pdf", content_type="application/pdf", file_size=len(content),
        s3_key="original", package_documents=[{
            "document_type": "SCHEDULE_A", "file_name": "guardian-scan.pdf",
            "s3_key": "original", "source_sha256": hashlib.sha256(content).hexdigest(),
        }],
    ))
    fields = await repo.add_fields([
        ExtractedField(
            filing_id=filing.id, source_field_name=label, normalized_field_name=key,
            mapped_rule_key=key, value=value, proposed_value=value,
            form_type=FormType.SCHEDULE_A, status=ExtractedFieldStatus.MATCHED,
        )
        for label, key, value in [
            ("Contract", "schedule_a_part_i_1d_contract_policy_number", "00123456"),
            ("EIN", "schedule_a_part_i_1b_insurance_carrier_ein", "13-5123390"),
        ]
    ])

    async def evidence(*args):
        return {"document_worksheet_summaries": [], "extraction_stages": [], "local_ocr_source_reads": reads}

    repo.source_verification_evidence = evidence
    if already_verified:
        with patch("app.services.storage.StorageService.load_pdf", return_value=content):
            filing, fields = await verify_stored_schedule_a_source(repo, filing, fields)
        assert filing.schedule_a_broker_roster.mode == "REPLACE"
    key = ENDING_KEY if role == "ending" else BEGINNING_KEY
    chosen = ExtractedField(
        filing_id=filing.id, source_field_name="Policy Year " + role.title() + " Date",
        normalized_field_name=key, mapped_rule_key=key,
        form_type=FormType.SCHEDULE_A, source_document_type=DocumentType.SCHEDULE_A,
        value="03/01/2025" if role == "ending" else "02/28/2026", proposed_value="", confidence=.5,
        status=ExtractedFieldStatus.LOW_CONFIDENCE, status_reason=REASON, page=1,
        source_text="From To\n03/01/2025 02/28/2026",
    )
    if problem == "edited":
        chosen.status = ExtractedFieldStatus.EDITED
    elif problem == "ignored":
        chosen.status = ExtractedFieldStatus.IGNORED
    elif problem == "keep_current":
        chosen.keep_current_context = "Confirmed current value"
    elif problem == "client_approved":
        chosen.validation_results = [ExtractionValidationResult(validator="date", status="PASS", reason="The client approved this date.")]
    elif problem == "unknown_error":
        chosen.validation_results = [ExtractionValidationResult(validator="date", status="ERROR", reason="Another actual source period is unresolved.")]
    elif problem == "alternative_proposal":
        chosen.proposed_value = "04/30/2026"
    elif problem == "different_quote":
        chosen.source_text = "From To\n04/01/2025 03/31/2026"
    elif problem == "wrong_document":
        chosen.source_document_type = DocumentType.PLAN_WORKSHEET
    elif problem == "wrong_contract":
        fields[0].value = "OTHER"
    elif problem == "wrong_ein":
        fields[1].value = "99-9999999"
    elif problem == "disagreeing_read":
        reads[3]["text"] = reads[3]["text"].replace("02/28/2026", "03/01/2026")
    elif problem == "missing_read":
        reads[:] = reads[:3]
    elif problem == "different_reason":
        chosen.status_reason = "The source policy period has not been confirmed."
    elif problem == "extra_quote_period":
        chosen.source_text += "\nFrom To\n04/01/2025 03/31/2026"
    elif problem == "wrong_page":
        chosen.page = 2
    elif problem == "unprinted_value":
        chosen.value = "01/01/2020"
    fields += await repo.add_fields([chosen])
    if problem == "duplicate_field":
        fields += await repo.add_fields([chosen.model_copy(update={"id": "another-date"}, deep=True)])
    elif problem == "duplicate_matched_field":
        fields += await repo.add_fields([chosen.model_copy(update={
            "id": "another-date", "status": ExtractedFieldStatus.MATCHED, "proposed_value": "02/28/2026",
        }, deep=True)])
    before = chosen.model_dump(mode="json")
    broker_before = filing.schedule_a_broker_roster.model_dump(mode="json") if already_verified else None
    with patch("app.services.storage.StorageService.load_pdf", return_value=content), patch(
        "app.services.extractor.extract_image_only_pdf_ocr_pages", return_value=[],
    ):
        saved, after = await verify_stored_schedule_a_source(repo, filing, fields)
    if already_verified:
        assert saved.schedule_a_broker_roster.model_dump(mode="json") == broker_before
    assert saved.package_documents == filing.package_documents
    return before, next(f for f in after if f.id == chosen.id)


@pytest.mark.parametrize("already_verified", [False, True])
@pytest.mark.parametrize("role,wrong,expected", [
    ("ending", "03/01/2025", "02/28/2026"), ("beginning", "02/28/2026", "03/01/2025"),
])
def test_complete_bound_source_recovers_date_roles_even_after_broker_verification(already_verified, role, wrong, expected):
    before, field = asyncio.run(scenario(already_verified=already_verified, role=role))
    assert before["value"] == wrong
    assert field.value == field.proposed_value == expected
    assert field.status == ExtractedFieldStatus.MATCHED
    assert field.source_text == "From To 03/01/2025 02/28/2026"
    assert field.page == 1


@pytest.mark.parametrize("problem", [
    "edited", "ignored", "keep_current", "client_approved", "unknown_error",
    "alternative_proposal", "different_quote", "wrong_document", "wrong_contract",
    "wrong_ein", "disagreeing_read", "missing_read", "different_reason",
    "extra_quote_period", "wrong_page", "unprinted_value", "duplicate_field", "duplicate_matched_field",
])
def test_date_role_recovery_preserves_choices_errors_and_unbound_sources(problem):
    before, field = asyncio.run(scenario(problem))
    assert field.model_dump(mode="json") == before


@pytest.mark.parametrize("current,expected", [("02/28/2026", "NO_CHANGE"), ("03/31/2026", "CONFLICT")])
def test_source_role_correction_retains_a_real_current_date_conflict(current, expected):
    _, field = asyncio.run(scenario())
    service = FTWilliamsReviewService()
    values = {"InsPolicyToDate": current}
    updates = service._safe_update_fields([field], FormType.SCHEDULE_A, values)
    row = service._comparison_fields([field], {}, values, update_fields=updates)[0]
    assert row.decision == expected and field.value == "02/28/2026"
