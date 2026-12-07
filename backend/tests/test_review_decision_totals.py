"""A blocked printed identifier is one decision in every overview, not zero."""
from app.models import ExtractedField, ExtractedFieldStatus, FormType, DocumentType, FTWilliamsReview
from app.services.ftwilliams_review import FTWilliamsReviewService


def test_printed_long_naic_counts_as_one_decision_and_never_becomes_an_update():
    field = ExtractedField(filing_id="child", source_field_name="1c. NAIC Code",
        normalized_field_name="naic", mapped_rule_key="schedule_a_part_i_1c_naic_code",
        form_type=FormType.SCHEDULE_A, source_document_type=DocumentType.SCHEDULE_A,
        value="000-69019", proposed_value="", page=1, source_text="NAIC Code 000-69019",
        status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason="Extraction requires review; automatic proposal withheld. Printed NAIC is longer than five digits.")
    service = FTWilliamsReviewService()
    safe = service._safe_update_fields([field], FormType.SCHEDULE_A, {})
    comparisons = service._comparison_fields([field], {}, {}, update_fields=safe)
    assert comparisons[0].decision == "BLOCKED" and not comparisons[0].update_included
    totals = service._review_decision_count_updates(FTWilliamsReview(filing_id="child", fields=comparisons))
    assert totals["decision_required_count"] == 0
    assert totals["blocked_field_count"] == 1
    assert totals["will_update_count"] == 0
    assert field.value == "000-69019"
    assert comparisons[0].blocking_category == 'TECHNICAL'
