from io import BytesIO
import pytest
from test_parallel_packet import Canvas,table,text
from app.services.schedule_a_policy_count_cells import policy_count_values,native_policy_count
from app.services.extractor import extract_pdf_layout_text_pages


def cells():
    return [['EIN','NAIC Code','Contract or\nidentification #','Approximate number of persons covered at end of policy or contract year','Policy or contract year',None],
        [None,None,None,None,'From','To'],['13-5581829','65978','5777506','527','04/01/2025','03/31/2026']]


def document(duplicate=False):
    out=BytesIO();canvas=Canvas(out)
    for _ in range(2 if duplicate else 1):
        text(canvas,'Schedule A Insurance Information Part I Coverage Name of insurance carrier: Example Life Insurance Company')
        table(canvas,cells(),[70,50,90,140,75,75],[55,15,20],400,
            [*((((i,0),(i,1)) for i in range(4))),((4,0),(5,0))])
        canvas.showPage()
    canvas.save();return out.getvalue()


def test_exact_numbered_grid_supplies_the_source_count():
    assert policy_count_values(cells())==('13-5581829','65978','5777506','527','04/01/2025','03/31/2026')


@pytest.mark.parametrize('fault',['wrong_role','bad_ein','bad_naic','unreadable_count','fractional_count','invalid_date','reversed_period','extra_row'])
def test_incomplete_or_conflicting_coverage_grid_stays_held(fault):
    data=cells()
    if fault=='wrong_role':data[0][3]='Employees'
    if fault=='bad_ein':data[2][0]='unknown'
    if fault=='bad_naic':data[2][1]='123456'
    if fault=='unreadable_count':data[2][3]='unknown'
    if fault=='fractional_count':data[2][3]='527.5'
    if fault=='invalid_date':data[2][5]='02/30/2026'
    if fault=='reversed_period':data[2][5]='03/31/2024'
    if fault=='extra_row':data.append(data[2])
    assert policy_count_values(data) is None


def test_physical_cell_reader_retains_policy_ownership_and_only_recovers_count():
    content=document();fields=native_policy_count(content,extract_pdf_layout_text_pages(content))
    assert len(fields)==1 and fields[0].value=='527'
    assert fields[0].page==1 and '5777506' in fields[0].source_text
    duplicate=document(True)
    assert native_policy_count(duplicate,extract_pdf_layout_text_pages(duplicate))==[]


def test_disagreeing_independent_cell_read_remains_unapproved(monkeypatch):
    monkeypatch.setattr('app.services.schedule_a_sunlife_period._agree_cells',lambda *args:False)
    content=document()
    assert native_policy_count(content,extract_pdf_layout_text_pages(content))==[]


def test_complete_independent_grid_can_prove_identity_roles_without_a_parser_label_quote():
    from app.models import ExtractedField,ExtractedFieldStatus,FormType,DocumentType,ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content=document();pages=extract_pdf_layout_text_pages(content)
    field=ExtractedField(filing_id='test',source_field_name='1b. Insurance Carrier EIN',normalized_field_name='carrier_ein',
        mapped_rule_key='schedule_a_part_i_1b_insurance_carrier_ein',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,
        value='13-5581829',source_text='MetLife standard Schedule A OCR parser',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        validation_results=[ExtractionValidationResult(validator='source_value_conflict',status='ERROR',reason='Available text disagrees.')])
    before=field.model_dump();updated=benefit_identity_updates(content,pages,[field])[0][1]
    assert updated.status==ExtractedFieldStatus.MATCHED and updated.value==updated.proposed_value=='13-5581829'
    assert 'EIN: 13-5581829' in updated.source_text and field.model_dump()==before
    assert not any(v.status=='ERROR' for v in updated.validation_results)


@pytest.mark.parametrize('protection',['edited','keep_current','business'])
def test_policy_grid_identity_does_not_override_reviewer_or_business_decisions(protection):
    from app.models import ExtractedField,ExtractedFieldStatus,FormType,DocumentType,ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content=document();field=ExtractedField(filing_id='test',source_field_name='1b. Insurance Carrier EIN',normalized_field_name='carrier_ein',
        mapped_rule_key='schedule_a_part_i_1b_insurance_carrier_ein',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,
        value='13-5581829',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        validation_results=[ExtractionValidationResult(validator='source_value_conflict',status='ERROR',reason='Available text disagrees.')])
    if protection=='edited':field.status=ExtractedFieldStatus.EDITED
    if protection=='keep_current':field.keep_current_context='Confirmed by reviewer'
    if protection=='business':field.validation_results.append(ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason='Confirm the target.'))
    result=benefit_identity_updates(content,extract_pdf_layout_text_pages(content),[field])
    if protection!='business':assert result==[]
    else:assert result[0][1].status==ExtractedFieldStatus.LOW_CONFIDENCE and not result[0][1].proposed_value


def test_duplicate_or_disagreeing_grid_cannot_release_any_identity_field(monkeypatch):
    content=document(True)
    assert native_policy_count(content,extract_pdf_layout_text_pages(content),include_identity=True)==[]
    monkeypatch.setattr('app.services.schedule_a_sunlife_period._agree_cells',lambda *args:False)
    content=document()
    assert native_policy_count(content,extract_pdf_layout_text_pages(content),include_identity=True)==[]


def test_combined_old_source_holds_can_be_replaced_only_after_complete_role_proof():
    from app.models import ExtractedField,ExtractedFieldStatus,FormType,DocumentType
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content=document();pages=extract_pdf_layout_text_pages(content)
    field=ExtractedField(filing_id='test',source_field_name='Persons',normalized_field_name='persons',mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value='527',proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.; Enrollment tiers or an explicit covered-lives total do not support this persons-covered value.')
    updates=benefit_identity_updates(content,pages,[field])
    assert len(updates)==1 and updates[0][1].status==ExtractedFieldStatus.MATCHED
    field.status_reason+='; A separate worksheet conflict requires confirmation.'
    assert benefit_identity_updates(content,pages,[field])==[]


def test_detailed_statement_count_precedes_generic_part_i_placeholder(monkeypatch):
    from app.services.schedule_a_benefit_identity import corroborated_benefit_identity
    from app.models import NormalizedExtractionField
    detailed=[NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='536')]
    monkeypatch.setattr('app.services.schedule_a_aflac_population.aflac_population',lambda *args:[])
    monkeypatch.setattr('app.services.schedule_a_nva_population.nva_population',lambda *args:detailed)
    def reject_generic(*args):
        pytest.fail('A generic placeholder must not replace a verified detailed statement')
    monkeypatch.setattr('app.services.schedule_a_policy_count_cells.native_policy_count',reject_generic)
    assert corroborated_benefit_identity(b'original',[(1,'statement')])==detailed


def test_legacy_column_message_keeps_its_internal_semicolon():
    from app.models import ExtractedField,ExtractedFieldStatus,FormType,DocumentType
    from app.services.schedule_a_benefit_identity import benefit_identity_candidate,LEGACY_COLUMN_HOLD,LEGACY_REASON
    field=ExtractedField(filing_id='test',source_field_name='Persons',normalized_field_name='persons',mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value='0',proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,status_reason=LEGACY_COLUMN_HOLD)
    assert benefit_identity_candidate(field)
    prefix='Extraction requires review; automatic proposal withheld. '
    field.status_reason=LEGACY_REASON+'; '+LEGACY_COLUMN_HOLD[len(prefix):]
    assert benefit_identity_candidate(field)
    field.status_reason+='; An unresolved worksheet conflict remains.'
    assert not benefit_identity_candidate(field)
