from app.models import NormalizedExtractionField,NormalizedExtractionResult
from app.services.schedule_a_extraction_pipeline import resolve_schedule_a_result
from app.services.schedule_a_final_evidence import attach_final_field_evidence


def test_certification_sentence_is_not_a_competing_carrier_name():
    field=NormalizedExtractionField(field_name='1a. Name of Insurance Company',value='Example Insurance Company',
        candidate_values=['Example Insurance Company','HEREBY CERTIFIES THAT THIS INFORMATION IS COMPLETE AND ACCURATE'],
        page=1,source_text='CARRIER: Example Insurance Company',confidence=.99)
    result=NormalizedExtractionResult(provider='Synthetic source',fields=[field])
    attach_final_field_evidence(result,[(1,'CARRIER: Example Insurance Company')])
    resolve_schedule_a_result(result)
    assert not any(v.validator=='candidate_conflict' and v.status=='ERROR' for v in field.validation_results)


def test_a_different_legal_carrier_still_requires_review():
    field=NormalizedExtractionField(field_name='1a. Name of Insurance Company',value='Example Insurance Company',
        candidate_values=['Other Insurance Company'],page=1,source_text='CARRIER: Example Insurance Company',confidence=.99)
    resolve_schedule_a_result(NormalizedExtractionResult(provider='Synthetic source',fields=[field]))
    assert any(v.validator=='candidate_conflict' and v.status=='ERROR' for v in field.validation_results)
