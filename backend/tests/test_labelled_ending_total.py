import pytest
from app.services.schedule_a_lives_column import lives_column_selections

TEXT='''Group Number: 009781
Group Name: EXAMPLE EMPLOYER
Schedule A (Form5500) Worksheet
Section 1: Coverage
(A) Name of Insurance Carrier: Example Life Insurance Company
(B) EIN: 99-1234567 (C) NAIC Code: 12345
(D) Contract or 009781 Approx. no. of Persons cov. Total (E) 296
ID Number At End of Policy Year
Combined Numbers Employees
(E) Policy or Contract Year (F) From (F) 2025-04-01 (G) To (G) 2026-03-31
Section 2: Insurance Fee and Commissions Information
Total (from below) 100.00 20.00
'''


def test_explicit_ending_persons_total_is_not_a_generic_employee_tier():
    choices=lives_column_selections([(1,TEXT)])
    assert len(choices)==1 and choices[0].value=='296' and not choices[0].ambiguous
    assert choices[0].contracts==('009781',)


def test_wrapped_contract_label_can_interleave_the_right_column_ending_total():
    text=TEXT.replace('Persons cov. Total (E) 296\nID Number At End',
        'Persons cov. At Total (E) 296\nID Number End')
    choices=lives_column_selections([(1,text)])
    assert len(choices)==1 and choices[0].value=='296' and not choices[0].ambiguous
    assert lives_column_selections([(1,text.replace('ID Number End','ID Number Beginning'))])==[]
    assert lives_column_selections([(1,text.replace('Total (E) 296','Total (E) unclear'))])==[]


@pytest.mark.parametrize('problem',['other_role','other_contract','no_ein','no_naic','no_dates','bad_date','reversed_dates','two_counts','not_schedule_a'])
def test_complete_ending_total_role_and_policy_identity_are_required(problem):
    text=TEXT
    if problem=='other_role':text=text.replace('At End of Policy Year','At Beginning of Policy Year')
    if problem=='other_contract':text=text.replace('(D) Contract or 009781','(D) Contract or 009782')
    if problem=='no_ein':text=text.replace('(B) EIN: 99-1234567','')
    if problem=='no_naic':text=text.replace('(C) NAIC Code: 12345','')
    if problem=='no_dates':text=text.replace('(F) From (F) 2025-04-01 (G) To (G) 2026-03-31','')
    if problem=='bad_date':text=text.replace('2026-03-31','2026-02-30')
    if problem=='reversed_dates':text=text.replace('2026-03-31','2024-03-31')
    if problem=='two_counts':text=text.replace('Combined Numbers','Total (E) 300\nCombined Numbers')
    if problem=='not_schedule_a':text=text.replace('Schedule A','Schedule C')
    assert lives_column_selections([(1,text)])==[]


@pytest.mark.parametrize('legacy',[True,False])
def test_two_original_readers_can_retain_a_printed_zero_despite_reported_premium(legacy):
    from app.models import ExtractionValidationResult,ExtractedFieldStatus
    from app.services.schedule_a_population_recovery import population_updates,ZERO_PREMIUM_HOLD
    from app.services.extractor import extract_pdf_layout_text_pages
    from test_legacy_literal_population import field
    from test_guardian_portal_payments import pdf
    text=TEXT.replace('Total (E) 296','Total (E) 0')
    f=field();f.value='0';f.source_text=text
    if legacy:
        f.status_reason='Extraction requires review; automatic proposal withheld. '+ZERO_PREMIUM_HOLD+'; '+f.status_reason.split('withheld. ',1)[1]
    else:
        f.validation_results=[ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason=ZERO_PREMIUM_HOLD)]
    content=pdf([(1,text)])
    updates=population_updates(content,extract_pdf_layout_text_pages(content),[f])
    assert len(updates)==1
    assert updates[0][1].value==updates[0][1].proposed_value=='0'
    assert updates[0][1].status==ExtractedFieldStatus.MATCHED
    assert not any(v.status=='ERROR' for v in updates[0][1].validation_results)
    # The same premium observation cannot authorize changing a printed zero.
    content=pdf([(1,TEXT)])
    assert population_updates(content,extract_pdf_layout_text_pages(content),[f])==[]


def test_a_different_business_confirmation_survives_the_verified_zero():
    from app.models import ExtractionValidationResult,ExtractedFieldStatus
    from app.services.schedule_a_population_recovery import population_updates,ZERO_PREMIUM_HOLD
    from app.services.extractor import extract_pdf_layout_text_pages
    from test_legacy_literal_population import field
    from test_guardian_portal_payments import pdf
    text=TEXT.replace('Total (E) 296','Total (E) 0')
    f=field();f.value='0';f.validation_results=[
        ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason=ZERO_PREMIUM_HOLD),
        ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason='Unresolved competing source policy')]
    content=pdf([(1,text)]);updates=population_updates(content,extract_pdf_layout_text_pages(content),[f])
    assert len(updates)==1 and updates[0][1].status==ExtractedFieldStatus.LOW_CONFIDENCE
    assert updates[0][1].proposed_value==''
    assert [v.reason for v in updates[0][1].validation_results if v.status=='ERROR']==['Unresolved competing source policy']
