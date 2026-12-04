from unittest.mock import patch
import pytest
from test_parallel_packet import packet
from app.services.extractor import extract_pdf_layout_text_pages
from app.services.schedule_a_parallel_identity import parallel_packet_identity


def test_completed_policy_header_owns_insurer_instead_of_cover_letter_issuer():
    content=packet(safeguard=True);fields=parallel_packet_identity(content,extract_pdf_layout_text_pages(content))
    values={f.field_name:f.value for f in fields}
    assert values['1a. Name of Insurance Company']=='SAFEGUARD HEALTH PLANS, INC., A CALIFORNIA CORPORATION'
    assert values['1e. Persons Covered (End of Policy Year)']=='313'
    assert values['1f. Policy Year Beginning Date']=='03/01/2025'
    assert values['1g. Policy Year Ending Date']=='02/28/2026'
    assert all(f.page==3 and f.evidence for f in fields)


@pytest.mark.parametrize('fault',['wrong_total','extra_payment','unknown_purpose','wrong_footer','missing_payment'])
def test_unproved_packets_do_not_supply_scalar_replacements(fault):
    content=packet(**{fault:True})
    assert parallel_packet_identity(content,extract_pdf_layout_text_pages(content))==[]


def test_typed_scalar_recovery_preserves_reviewer_owned_values_and_unknown_errors():
    from app.models import ExtractedField,ExtractedFieldStatus,FormType,DocumentType,ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates,LEGACY_MISSING_QUOTE
    content=packet(safeguard=True);pages=extract_pdf_layout_text_pages(content)
    def field(key,value,status=ExtractedFieldStatus.LOW_CONFIDENCE,checks=()):
        return ExtractedField(filing_id='test',source_field_name=key,normalized_field_name=key,mapped_rule_key=key,
            value=value,proposed_value=value,status=status,status_reason=LEGACY_MISSING_QUOTE,
            form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,validation_results=list(checks))
    name=field('schedule_a_part_i_1a_name_of_insurance_company','METROPOLITAN LIFE INSURANCE COMPANY')
    count=field('schedule_a_part_i_1e_persons_covered_end_of_policy_year','999')
    edited=field('schedule_a_part_i_1g_policy_year_ending_date','03/31/2026',ExtractedFieldStatus.EDITED)
    guarded=field('schedule_a_part_i_1f_policy_year_beginning_date','01/01/2025',checks=[ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason='An actual source issue still requires confirmation.')])
    before=edited.model_dump(mode='json')
    updates=benefit_identity_updates(content,pages,[name,count,edited,guarded]);by_key={new.mapped_rule_key:new for old,new in updates}
    assert by_key[name.mapped_rule_key].value.startswith('SAFEGUARD')
    assert by_key[count.mapped_rule_key].value=='313' and by_key[count.mapped_rule_key].status==ExtractedFieldStatus.MATCHED
    assert edited.model_dump(mode='json')==before and edited.mapped_rule_key not in by_key
    assert by_key[guarded.mapped_rule_key].status==ExtractedFieldStatus.LOW_CONFIDENCE
    assert not by_key[guarded.mapped_rule_key].proposed_value
