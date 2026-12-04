"""Informational extraction rows must not manufacture an update decision."""
from app.models import DocumentType, ExtractedField, ExtractedFieldStatus, FormType, FTWFieldDecision
from app.services.ftwilliams_review import FTWilliamsReviewService
from test_ftwilliams_review import FakeFTWilliamsService


def test_review_only_field_is_visible_but_does_not_require_approval():
    field = ExtractedField(filing_id='filing', source_field_name='Schedule A Plan Sponsor Name',
        normalized_field_name='schedule_a_plan_sponsor_name', mapped_rule_key='schedule_a_plan_sponsor_name',
        mapped_label='Schedule A Plan Sponsor Name', form_type=FormType.SCHEDULE_A,
        source_document_type=DocumentType.SCHEDULE_A, status=ExtractedFieldStatus.MATCHED,
        value='Example Employer', proposed_value='Example Employer', source_text='Example Employer', page=1)
    row = FTWilliamsReviewService(FakeFTWilliamsService())._comparison_fields([field], {}, {})[0]
    assert row.validation_status == 'UNSUPPORTED'
    assert row.extracted_value == 'Example Employer'
    assert not row.validation_blocking and not row.update_included and not row.changed
    assert row.decision == FTWFieldDecision.NO_CHANGE
