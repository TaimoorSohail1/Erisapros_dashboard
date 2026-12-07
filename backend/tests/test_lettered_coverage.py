from test_guardian_portal_payments import pdf
import pytest
from app.services.extractor import extract_pdf_layout_text_pages, local_schedule_a_pdf_result
from app.services.schedule_a_group_workflow import _independent_pages
from app.services.schedule_a_source_groups import corroborated_partition


def packet(*contracts, replace=None):
    pages = []
    for index, contract in enumerate(contracts):
        lines = [
            'INSURANCE INFORMATION - SCHEDULE A (FORM 5500)',
            'EXAMPLE EMPLOYER',
            'PART I: Coverage',
            '(a) Name of Insurance Carrier: Example Insurance Company',
            '(b) EIN 05-0296998 (c) NAIC Code 55301',
            '(d) Contract or Identification Number '+contract,
            '(e) Approximate Number of Persons Covered at End of Policy Year '+str(index+1),
            'Policy or Contract Year (f) From 03/01/2025 (g) To 02/28/2026',
            '2. Insurance Fees and Commissions Paid to Agents, Brokers, and Other Persons:',
            'Total Amount of Commissions Paid $30',
            'Name and Address of the Agent, Broker, or Other Persons Paid:',
            '(a) Example Brokerage',
            '160 Federal Street',
            'Boston MA, 02110',
            'Amount of Commissions Paid $30',
            'PART III: Welfare Benefit Contract Information',
            '7. (b) X Dental Vision',
            '9. Nonexperience-Rated Contracts',
            '(a) Total Premiums or Subscription Charges Paid $577',
        ]
        text = '\n'.join(lines)
        for old, new in (replace or {}).items():
            text = text.replace(old, new)
        pages.append((index+1, text))
    return pdf(pages)


def test_separate_lettered_coverage_headers_preserve_full_contracts():
    content = packet('5892_200', '5892_100')
    groups = corroborated_partition(extract_pdf_layout_text_pages(content), _independent_pages(content))
    assert [(g.pages, g.contract_number) for g in groups] == [((1,), '5892_200'), ((2,), '5892_100')]


def test_single_lettered_schedule_uses_carrier_and_contract_roles():
    result = local_schedule_a_pdf_result(packet('5892_200'), 'source.pdf')
    actual = {f.field_name: f.value for f in result.fields}
    assert actual['1a. Name of Insurance Company'] == 'Example Insurance Company'
    assert actual['1d. Contract/Policy Number'] == '5892_200'
    assert actual['1e. Persons Covered (End of Policy Year)'] == '1'
    assert actual['10a. Total premiums or subscription charges paid to carrier'] == '577'


def test_independent_contract_disagreement_prevents_grouping():
    content = packet('5892_200', '5892_100')
    primary = extract_pdf_layout_text_pages(content)
    peer = [(n, t.replace('5892_100', '5892_300')) for n, t in _independent_pages(content)]
    assert corroborated_partition(primary, peer) == []


def read_roster(content):
    from app.services.extractor import extract_schedule_a_broker_rows_from_document
    from app.services.schedule_a_closed_source import closed_native_roster
    coverage = {}
    extract_schedule_a_broker_rows_from_document(content, 'source.pdf', page_coverage=coverage)
    rows, proof = closed_native_roster(content, extract_pdf_layout_text_pages(content), coverage)
    return rows, proof, coverage


def test_complete_commission_only_block_reconciles_printed_total():
    rows, proof, coverage = read_roster(packet('5892_200'))
    assert proof is not None
    assert [(r.name, r.commission_total, r.fee_total) for r in rows] == [('Example Brokerage', '30', '0')]
    assert rows[0].zip_code == '02110'
    assert coverage['source_contract'] == '5892_200'


def test_packet_does_not_get_one_combined_broker_proof():
    assert read_roster(packet('5892_200', '5892_100'))[1] is None


@pytest.mark.parametrize('old,new', [
    ('Amount of Commissions Paid $30\nPART', 'Amount of Commissions Paid $31\nPART'),
    ('Amount of Commissions Paid $30\nPART', 'Amount of Commissions Paid $30\nBonus $20\nPART'),
    ('Amount of Commissions Paid $30\nPART', 'Amount of Commissions Paid $30\nFees $20\nPART'),
    ('Boston MA, 02110', 'Boston MA'),
    ('Name and Address of the Agent', 'Unclassified recipient'),
    ('(a) Example Brokerage', '(a) Example Brokerage\n(b) Other Brokerage'),
    ('(a) Total Premiums', 'Unclassified additional compensation $10\n(a) Total Premiums'),
    ('Nonexperience-Rated', 'Experience-Rated'),
])
def test_unreconciled_or_incomplete_payment_block_still_requires_review(old, new):
    assert read_roster(packet('5892_200', replace={old:new}))[1] is None


@pytest.mark.parametrize('old,new', [
    ('02/28/2026', '02/30/2026'),
    ('02/28/2026', '02/28/2024'),
    ('(d) Contract or Identification Number 5892_200', '(d) Contract or Identification Number 5892_200\n(d) Contract or Identification Number OTHER'),
    ('(c) NAIC Code 55301', '(c) NAIC Code 000-55301'),
])
def test_unclear_identity_does_not_authorize_scalar_recovery(old, new):
    from app.services.schedule_a_lettered_coverage import lettered_coverage_identity
    content = packet('5892_200', replace={old:new})
    assert lettered_coverage_identity(content, extract_pdf_layout_text_pages(content)) == []


def test_independent_words_required_for_identity_and_roster(monkeypatch):
    from app.services.schedule_a_lettered_coverage import lettered_coverage_identity
    monkeypatch.setattr('app.services.schedule_a_closed_source.native_source_words_agree', lambda *args: False)
    content = packet('5892_200')
    assert lettered_coverage_identity(content, extract_pdf_layout_text_pages(content)) == []
    assert read_roster(content)[1] is None


def test_stored_contract_recovery_preserves_reviewer_choice_and_other_errors():
    from app.models import ExtractedField, ExtractedFieldStatus, FormType, DocumentType, ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    field = ExtractedField(filing_id='test',source_field_name='1d. Contract/Policy Number',normalized_field_name='contract',
        mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value='5892',proposed_value='',
        form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.')
    content = packet('5892_200');pages = extract_pdf_layout_text_pages(content)
    updates = benefit_identity_updates(content,pages,[field])
    assert len(updates) == 1 and updates[0][1].value == '5892_200'
    assert field.value == '5892'
    for changes in [{'status':ExtractedFieldStatus.EDITED}, {'keep_current_context':{'value':'5892'}}]:
        assert benefit_identity_updates(content,pages,[field.model_copy(update=changes)]) == []
    held = field.model_copy(update={'validation_results':[ExtractionValidationResult(validator='unrelated_source_error',status='ERROR',reason='Needs separate evidence')]})
    corrected = benefit_identity_updates(content,pages,[held])[0][1]
    assert corrected.proposed_value == '' and corrected.status == ExtractedFieldStatus.LOW_CONFIDENCE


def test_stored_lettered_premium_replaces_wrong_excerpt_after_grouping():
    from app.models import ExtractedField, ExtractedFieldStatus, FormType, DocumentType, ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    field = ExtractedField(filing_id='test', source_field_name='10a. Total premiums or subscription charges paid to carrier',
        normalized_field_name='premium', mapped_rule_key='schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier',
        value='577', proposed_value='', page=1, source_text='Insurance Fees and Commissions Paid',
        form_type=FormType.SCHEDULE_A, source_document_type=DocumentType.SCHEDULE_A,
        status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld. The available source text disagrees with the extracted value.',
        validation_results=[ExtractionValidationResult(validator='source_value_conflict', status='ERROR', reason='The available source text disagrees with the extracted value.')])
    content = packet('5892_200');pages = extract_pdf_layout_text_pages(content)
    updates = benefit_identity_updates(content, pages, [field])
    assert len(updates) == 1
    recovered = updates[0][1]
    assert recovered.value == recovered.proposed_value == '577'
    assert recovered.status == ExtractedFieldStatus.MATCHED
    assert 'Nonexperience-Rated' in recovered.source_text and '$577' in recovered.source_text
    assert not any(v.status == 'ERROR' for v in recovered.validation_results)
    for change in [{'status':ExtractedFieldStatus.EDITED}, {'keep_current_context':{'value':'577'}}]:
        assert benefit_identity_updates(content,pages,[field.model_copy(update=change)]) == []


@pytest.mark.parametrize('old,new', [
    ('Nonexperience-Rated', 'Experience-Rated'),
    ('$577', '$577\n(a) Total Premiums or Subscription Charges Paid $578'),
    ('$577', '$577\nUnassigned additional premium $100'),
])
def test_lettered_premium_does_not_accept_ambiguous_financial_sections(old,new):
    from app.services.schedule_a_lettered_coverage import lettered_coverage_identity
    content = packet('5892_200',replace={old:new})
    assert not any(f.field_name.startswith('10a.') for f in lettered_coverage_identity(content,extract_pdf_layout_text_pages(content)))
