import pytest
from app.models import ExtractedField,ExtractedFieldStatus,FormType,DocumentType
from app.services.schedule_a_population_recovery import population_candidate,population_updates
from app.services.extractor import extract_pdf_layout_text_pages
from test_guardian_portal_payments import pdf

REASON="Extraction requires review; automatic proposal withheld. Enrollment tiers or an explicit covered-lives total do not support this persons-covered value."
TEXT="""INSURANCE INFORMATION
FORM 5500 SCHEDULE A
Insurance Carrier: Example Health
Insurance Carrier Employer Identification Number: 99-1234567
Plan Sponsor Contract or Identification Number: 778899
Approximate number of persons covered at end of policy contract year: 193
Contract Year from 04/2025 - 03/2026
"""
def field():
    return ExtractedField(filing_id="example",source_field_name="1e. Persons Covered (End of Policy Year)",
        mapped_label="1e. Persons Covered (End of Policy Year)",normalized_field_name="persons_covered",
        mapped_rule_key="schedule_a_part_i_1e_persons_covered_end_of_policy_year",form_type=FormType.SCHEDULE_A,
        source_document_type=DocumentType.SCHEDULE_A,value="193",proposed_value="",page=1,
        source_text=TEXT,status=ExtractedFieldStatus.LOW_CONFIDENCE,status_reason=REASON,validation_results=[])

def test_legacy_machine_hold_without_structured_errors_is_recheckable():
    assert population_candidate(field())

def test_two_original_native_reads_refresh_the_unchanged_literal_ending_count():
    content=pdf([(1,TEXT)])
    updates=population_updates(content,extract_pdf_layout_text_pages(content),[field()])
    assert len(updates)==1
    before,after=updates[0]
    assert after.value==before.value==after.proposed_value=="193"
    assert after.status==ExtractedFieldStatus.MATCHED
    assert "covered at end of policy contract year: 193" in after.source_text
    assert not any(v.status=="ERROR" for v in after.validation_results)

@pytest.mark.parametrize("value",["192","194"])
def test_literal_recovery_cannot_change_the_extracted_number(value):
    f=field();f.value=value
    content=pdf([(1,TEXT)])
    assert population_updates(content,extract_pdf_layout_text_pages(content),[f])==[]

@pytest.mark.parametrize("problem",["edited","ignored","current","proposal","client","other_reason"])
def test_legacy_recheck_does_not_override_choices_or_unknown_hold_reasons(problem):
    f=field()
    if problem=="edited":f.status=ExtractedFieldStatus.EDITED
    if problem=="ignored":f.status=ExtractedFieldStatus.IGNORED
    if problem=="current":f.keep_current_context="keep-current"
    if problem=="proposal":f.proposed_value="200"
    if problem=="client":f.status_reason="The client approved this value"
    if problem=="other_reason":f.status_reason="Unknown source mismatch"
    assert not population_candidate(f)

def test_competing_ending_counts_are_not_automatically_chosen():
    content=pdf([(1,TEXT+"\nApproximate number of persons covered at end of policy contract year: 210")])
    assert population_updates(content,extract_pdf_layout_text_pages(content),[field()])==[]

@pytest.mark.parametrize('problem',['form','document','other_error','client_approved','duplicate'])
def test_legacy_population_scope_and_preservation(problem):
    from app.models import ExtractionValidationResult
    f=field();fields=[f]
    if problem=='form':f.form_type=FormType.FORM_5500
    if problem=='document':f.source_document_type=DocumentType.PLAN_WORKSHEET
    if problem=='other_error':f.validation_results=[ExtractionValidationResult(validator='other_source_problem',status='ERROR',reason='Unresolved')]
    if problem=='client_approved':f.validation_results=[ExtractionValidationResult(validator='client',status='PASS',reason='The client approved this value')]
    if problem=='duplicate':fields.append(f.model_copy(deep=True))
    content=pdf([(1,TEXT)])
    assert population_updates(content,extract_pdf_layout_text_pages(content),fields)==[]

def test_conflicting_independent_literal_read_does_not_refresh_the_legacy_status():
    from unittest.mock import patch
    content=pdf([(1,TEXT)])
    with patch('app.services.schedule_a_population_recovery.independent_population_pages',return_value=[(1,TEXT.replace(': 193',': 194'))]):
        assert population_updates(content,extract_pdf_layout_text_pages(content),[field()])==[]

def test_other_validation_errors_survive_a_source_backed_population_refresh():
    from app.models import ExtractionValidationResult
    f=field();f.validation_results=[ExtractionValidationResult(validator='persons_covered_semantics',status='ERROR',reason='Old check'),
        ExtractionValidationResult(validator='policy_group_isolation',status='ERROR',reason='Unresolved policy identity')]
    content=pdf([(1,TEXT)])
    updates=population_updates(content,extract_pdf_layout_text_pages(content),[f])
    assert len(updates)==1
    after=updates[0][1]
    assert after.status==ExtractedFieldStatus.LOW_CONFIDENCE and after.proposed_value==''
    assert any(v.validator=='policy_group_isolation' and v.status=='ERROR' for v in after.validation_results)

def test_stored_source_uses_the_content_hash_and_preserves_receipts_and_choices():
    import asyncio,hashlib
    from unittest.mock import patch,AsyncMock
    from app.models import Filing,FTWilliamsReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=pdf([(1,TEXT)]);repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        original=field();original.filing_id=filing.id
        fields=await repo.add_fields([original])
        archived=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2))
        before=archived.model_dump(mode='json')
        async def evidence(*args):return {'document_worksheet_summaries':[],'extraction_stages':[]}
        repo.source_verification_evidence=evidence
        with patch('app.services.storage.StorageService.load_pdf',return_value=b'changed source'):
            _,unchanged=await verify_stored_schedule_a_source(repo,filing,fields)
        assert unchanged[0].status==ExtractedFieldStatus.LOW_CONFIDENCE
        with patch('app.services.storage.StorageService.load_pdf',return_value=content),patch('app.services.ftwilliams.FTWilliamsService._post_xml',new=AsyncMock(side_effect=AssertionError('No FTW transport'))):
            saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert after[0].value==after[0].proposed_value=='193' and after[0].status==ExtractedFieldStatus.MATCHED
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==before
        assert saved.package_documents==filing.package_documents
    asyncio.run(run())

GRID="""Part I Information Concerning Insurance Contract Coverage
1 Coverage
(a) Name of Insurance Carrier
EXAMPLE LIFE INSURANCE COMPANY
                                                   (d) Contract or          (e) Approximate number of persons                 Policy or contract year
       (b) EIN                (c) NAIC code    identification number          covered at end of policy or contract
                                                                                                 year                       (f) From           (g) To
  99-1234567     12345          ABC778899                       196                    03/01/2025   02/28/2026
2 Insurance fees and commissions paid to agents
"""
def test_typed_coverage_row_does_not_require_character_columns_to_be_identical_across_headers():
    from app.services.schedule_a_lives_column import lives_column_selections
    selections=lives_column_selections([(1,GRID)])
    assert len(selections)==1 and selections[0].value=="196" and not selections[0].ambiguous
    assert selections[0].contracts==("abc778899",)

@pytest.mark.parametrize("problem",["no_ein","no_naic","no_contract","no_ending","missing_date","second_policy","wrong_order"])
def test_typed_coverage_row_still_requires_all_roles_and_one_policy(problem):
    from app.services.schedule_a_lives_column import lives_column_selections
    text=GRID
    if problem=="no_ein":text=text.replace("(b) EIN","(b) Other")
    if problem=="no_naic":text=text.replace("(c) NAIC code","(c) Other")
    if problem=="no_contract":text=text.replace("(d) Contract or","(d) Other")
    if problem=="no_ending":text=text.replace("covered at end of policy or contract","covered at beginning of policy or contract")
    if problem=="missing_date":text=text.replace("02/28/2026","")
    if problem=="second_policy":text=text.replace("2 Insurance fees", "  99-1234567 12345 OTHER 250 03/01/2025 02/28/2026\n2 Insurance fees")
    if problem=="wrong_order":text=text.replace("ABC778899                       196","196                       ABC778899")
    selections=lives_column_selections([(1,text)])
    assert not selections or all(s.ambiguous for s in selections)

@pytest.mark.parametrize('date',['02/30/2026','02/28/2024'])
def test_typed_coverage_dates_must_be_valid_and_ordered(date):
    from app.services.schedule_a_lives_column import lives_column_selections
    assert lives_column_selections([(1,GRID.replace('02/28/2026',date))])==[]

def test_independent_coverage_contract_disagreement_stays_held():
    from unittest.mock import patch
    f=field();f.value='196'
    content=pdf([(1,GRID)])
    with patch('app.services.schedule_a_population_recovery.independent_population_pages',return_value=[(1,GRID.replace('ABC778899','OTHER999'))]):
        assert population_updates(content,[(1,GRID)],[f])==[]


WRAPPED_BENEFIT_HEADER = "\n".join([
    ' '*57+'Approximate # of Lives',
    '     Policy Number  Type of Benefit   Premium Applied',
    ' '*57+'Covered',
    '     ABC778899      LTD-ABIL                     $378,597.23                1786',
    '     ABC778899      WD-NST                       $398,115.22                1726',
])


def test_lives_header_wrapped_above_the_other_columns_retains_its_numeric_role():
    from app.services.schedule_a_lives_column import lives_column_selections
    choices = lives_column_selections([(2, WRAPPED_BENEFIT_HEADER)])
    assert len(choices) == 1
    assert choices[0].value == '1786' and choices[0].counts == ('1786', '1726')
    assert choices[0].contracts == ('abc778899',) and not choices[0].ambiguous


def test_blank_before_a_labelled_premium_total_does_not_invent_an_unreadable_lives_row():
    from app.services.schedule_a_lives_column import lives_column_selections
    choices = lives_column_selections([(2, WRAPPED_BENEFIT_HEADER + '\n\n     Total     $776,712.45\n')])
    assert len(choices) == 1 and choices[0].value == '1786' and not choices[0].ambiguous


@pytest.mark.parametrize('problem', ['second_policy', 'unreadable_count', 'adjacent_money', 'unlabelled_columns', 'unaligned_row', 'blank_before_row'])
def test_wrapped_above_header_does_not_resolve_uncertain_rows(problem):
    from app.services.schedule_a_lives_column import lives_column_selections
    text = WRAPPED_BENEFIT_HEADER
    if problem == 'second_policy': text = text.replace('ABC778899      WD-NST', 'OTHER999       WD-NST')
    if problem == 'unreadable_count': text = text.replace('1726', 'N/A')
    if problem == 'adjacent_money': text = text.replace('1726', '$1726')
    if problem == 'unlabelled_columns': text = text.replace('Type of Benefit', 'Unknown Field')
    if problem == 'unaligned_row':
        import re
        rows = text.splitlines(); rows[-1] = re.sub(r' {2,}', ' ', rows[-1]); text = '\n'.join(rows)
    if problem == 'blank_before_row': text = text.replace('     ABC778899      WD-NST', '\n     ABC778899      WD-NST')
    choices = lives_column_selections([(2, text)])
    assert not choices or all(choice.ambiguous for choice in choices)
