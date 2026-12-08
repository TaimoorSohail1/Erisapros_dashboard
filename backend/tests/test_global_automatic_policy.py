"""Global policy must hold at review/payload seams, regardless of carrier."""
import pytest
from app.models import (ExtractedField, FTWilliamsComparisonField, FormType,
                        ScheduleAWorksheetSummary, ExtractionValidationResult)
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.models import ScheduleABrokerRow, ScheduleABrokerRosterReview

BROKER_KEYS = ['schedule_a_part_i_' + suffix for suffix in (
    '3a_name_of_agent_broker_person', '3b_amount_of_commissions',
    '3c_amount_of_fees', '3d_purpose', '3e_organizational_code')]


def field(key='schedule_a_part_i_1d_contract_policy_number', value='SOURCE-100', **changes):
    data = dict(filing_id='global-policy', source_field_name=key, normalized_field_name=key,
                mapped_rule_key=key, mapped_label=key, form_type='SCHEDULE_A',
                source_document_type='SCHEDULE_A', value=value, proposed_value=value)
    return ExtractedField(**(data | changes))


@pytest.mark.parametrize('current,expected', [('', 'WILL_UPDATE'), ('SOURCE-100', 'NO_CHANGE'), ('FTW-90', 'CONFLICT')])
def test_worksheet_difference_never_overrides_real_ftw_decision(current, expected):
    svc = FTWilliamsReviewService()
    rows = [field(), field('schedule_a_part_i_1a_name_of_insurance_company', 'EXAMPLE LIFE')]
    summary = ScheduleAWorksheetSummary(source='Plan Worksheet fully-insured benefit table',
                                       carrier_name='EXAMPLE LIFE', account_number='WORKSHEET-120')
    comparisons = svc._comparison_fields(rows, {}, {'InsContractNum': current}, update_fields=rows)
    svc._mark_plan_worksheet_conflicts(comparisons, rows, [summary])
    result = next(c for c in comparisons if c.rule_key == rows[0].mapped_rule_key)
    assert result.decision == expected
    assert result.current_value == current
    assert result.processing_warnings and 'WORKSHEET-120' in ' '.join(result.processing_warnings)


@pytest.mark.parametrize('key', BROKER_KEYS)
def test_broker_scalars_are_never_a_second_write_even_without_roster(key):
    svc = FTWilliamsReviewService()
    source = field(key, '3')
    assert not svc._safe_update_fields([source], FormType.SCHEDULE_A, {})
    comparison = FTWilliamsComparisonField(label=key, rule_key=key, decision='BLOCKED',
        update_included=True, validation_blocking=True)
    svc._mark_structured_broker_comparisons([comparison], [], roster=None)
    assert comparison.field_owner == 'BROKERS'
    assert not comparison.validation_blocking and not comparison.update_included
    assert comparison.decision == 'NO_CHANGE'
    counts = svc._review_field_count_updates([source], [source])
    assert counts['review_field_count'] == 0 and counts['found_field_count'] == 0


@pytest.mark.parametrize('current,expected', [('', 'WILL_UPDATE'), ('100', 'NO_CHANGE'), ('90', 'CONFLICT')])
def test_selected_extraction_is_compared_despite_source_warnings(current, expected):
    source = field('schedule_a_part_i_1e_persons_covered_end_of_policy_year', '100',
        proposed_value='', status='LOW_CONFIDENCE', confidence=.2,
        status_reason='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.',
        validation_results=[ExtractionValidationResult(validator='candidate_conflict', status='ERROR',
            reason='Multiple source candidates disagree for this field.')])
    svc = FTWilliamsReviewService()
    safe = svc._safe_update_fields([source], FormType.SCHEDULE_A, {'InsPrsnCoveredEoyCnt': current})
    result = svc._comparison_fields([source], {}, {'InsPrsnCoveredEoyCnt': current}, update_fields=safe)[0]
    assert result.decision == expected
    assert not result.validation_blocking and result.processing_warnings


def test_invalid_format_remains_technical_without_becoming_a_decision():
    source = field('schedule_a_part_i_1e_persons_covered_end_of_policy_year', '-1')
    result = FTWilliamsReviewService()._comparison_fields([source], {}, {})[0]
    assert result.decision == 'BLOCKED'
    assert result.blocking_category == 'TECHNICAL'


def test_distinct_part_iii_financial_field_keeps_ordinary_ownership():
    svc = FTWilliamsReviewService()
    source = field('schedule_a_part_iii_9c_1_b_administrative_service_or_other_fees', '100')
    safe = svc._safe_update_fields([source], FormType.SCHEDULE_A, {})
    assert safe
    result = svc._comparison_fields([source], {}, {}, update_fields=safe)[0]
    assert result.ftw_tag == 'WlfrRetAdminAmt'
    assert result.field_owner == 'ORDINARY'


def record(brokers):
    return {'ftw_seq_no': '1', 'query_results': {'ScheduleDesc': 'Schedule A-1', 'InsContractNum': 'SOURCE-100'},
            'query_subparts': {'Broker': brokers}}


@pytest.mark.parametrize('corruption',[None,'omit_clear','omit_vendor_field','drop_zero_row','change_preserved_amount'])
def test_merge_preservation_guard_checks_intended_changes_and_each_untouched_row(corruption):
    import xml.etree.ElementTree as ET
    from app.services.xml_builder import build_schedule_a_records_update_xml,schedule_a_replacement_data_gaps
    current=record([
        {'NameXX':'ONE LLC','AddressLine1XX':'123 MAIN ST','AddressLine2XX':'SUITE 100',
         'CommPdAmtXX':'90','FeesPdAmtXX':'5','NewVendorFieldXX':'preserve'},
        {'NameXX':'ZERO LLC','CommPdAmtXX':'0','FeesPdAmtXX':'0','OtherVendorFieldXX':'unchanged'},
    ])
    rows=[ScheduleABrokerRow(name='ONE LLC',address_line_1='123 MAIN ST SUITE 100',address_line_2='',
        city='BOSTON',state='MA',zip_code='02110',commission_total='100',fee_total='5',decision='AUTO_ACCEPTED'),None]
    xml=build_schedule_a_records_update_xml([current],'1',[],year='2025',schedule_a_broker_rows=rows,merge_broker_roster=True)
    root=ET.fromstring(xml);parent=root.find('.//DOLSubPartData');brokers=parent.findall('Broker')
    if corruption=='omit_clear':brokers[0].remove(brokers[0].find('AddressLine2XX'))
    if corruption=='omit_vendor_field':brokers[0].remove(brokers[0].find('NewVendorFieldXX'))
    if corruption=='drop_zero_row':parent.remove(brokers[1])
    if corruption=='change_preserved_amount':brokers[1].find('CommPdAmtXX').text='99'
    gaps=schedule_a_replacement_data_gaps([current],ET.tostring(root,encoding='unicode'),matched_ftw_seq_no='1',
        schedule_a_broker_rows=rows,merge_broker_roster=True)
    assert bool(gaps)==bool(corruption),gaps


def test_automatic_broker_merge_updates_one_and_preserves_unmentioned_rows_and_vendor_fields():
    svc = FTWilliamsReviewService()
    current = record([{'NameXX': 'ONE LLC', 'CommPdAmtXX': '90', 'FeesPdAmtXX': '4', 'NewVendorFieldXX': 'preserve'},
                      {'NameXX': 'TWO LLC', 'CommPdAmtXX': '0', 'FeesPdAmtXX': '0'},
                      {'NameXX': 'THREE LLC', 'CommPdAmtXX': '30'}])
    source = ScheduleABrokerRow(name='ONE LLC', commission_total='100', fee_total='5',
        decision='REVIEW_REQUIRED', validation_results=[ExtractionValidationResult(
            validator='source_evidence', status='ERROR', reason='Missing independent corroboration')])
    roster = ScheduleABrokerRosterReview(state='NEEDS_REVIEW', mode='PRESERVE', write_strategy='MERGE', acceptance_basis='EXTRACTION_POLICY')
    matches, rows = svc._resolve_schedule_a_brokers([source], [current], '1', [], create_new=False, broker_roster=roster)
    assert all(m.resolved for m in matches)
    assert len(rows) == 3 and rows[1:] == [None, None]
    assert rows[0].commission_total == '100.00'
    xml = svc._build_schedule_a_update_xml([], [current], '1', {'year':'2025'},
        schedule_a_broker_rows=rows, merge_broker_roster=True)
    docs = svc._update_documents(xml, 'DOLScheduleAData')
    brokers = docs[0]['__subparts__']['Broker']
    assert len(brokers) == 3
    by_name = {r['NameXX']: r for r in brokers}
    assert by_name['ONE LLC']['CommPdAmtXX'] == '100'
    assert by_name['ONE LLC']['NewVendorFieldXX'] == 'preserve'
    assert by_name['TWO LLC']['CommPdAmtXX'] == '0'
    assert docs[0]['InsBrokerCommTotAmt'] == '130'
    assert docs[0]['InsBrokerFeesTotAmt'] == '5'
    assert source.decision == 'REVIEW_REQUIRED', 'Accepting a row must not manufacture source verification'


def test_ambiguous_or_unreadable_brokers_are_skipped_while_identifiable_new_row_proceeds():
    svc = FTWilliamsReviewService()
    current = record([{'NameXX':'ONE LLC', 'CommPdAmtXX':'90'}, {'NameXX':'ONE LLC', 'CommPdAmtXX':'80'}])
    source = [ScheduleABrokerRow(name='ONE LLC', commission_total='90', fee_total='0'),
              ScheduleABrokerRow(name='BAD LLC', commission_total='unreadable', fee_total='0'),
              ScheduleABrokerRow(name='NEW LLC', commission_total='20', fee_total='0')]
    roster = ScheduleABrokerRosterReview(state='NEEDS_REVIEW', mode='PRESERVE', write_strategy='MERGE', acceptance_basis='EXTRACTION_POLICY')
    matches, rows = svc._resolve_schedule_a_brokers(source, [current], '1', [], create_new=False, broker_roster=roster)
    assert [m.status for m in matches] == ['SKIPPED', 'SKIPPED', 'AUTO_NEW']
    assert rows[:2] == [None, None] and rows[2].name == 'NEW LLC'
    assert len(roster.merge_actions) == 3


@pytest.mark.parametrize('address',[
    {'address_line_1':'100 MAIN ST'}, {'city':'BOSTON'}, {'state':'MA'}, {'zip_code':'02110'},
    {'address_line_1':'100 MAIN ST','city':'BOSTON','state':'MA'},
])
def test_automatic_broker_partial_addresses_survive_final_payload_and_preservation_checks(address):
    from app.services.xml_builder import build_schedule_a_records_update_xml,schedule_a_replacement_data_gaps
    svc=FTWilliamsReviewService()
    current=record([{'NameXX':'PRESERVED LLC','CommPdAmtXX':'10','VendorOnlyXX':'retain'}])
    source=ScheduleABrokerRow(name='NEW LLC',commission_total='20',fee_total='0',**address)
    roster=ScheduleABrokerRosterReview(write_strategy='MERGE',acceptance_basis='EXTRACTION_POLICY')
    matches,rows=svc._resolve_schedule_a_brokers([source],[current],'1',[],create_new=False,broker_roster=roster)
    assert matches[0].status=='AUTO_NEW'
    assert rows[0] is None and rows[1].name=='NEW LLC'
    xml=build_schedule_a_records_update_xml([current],'1',[],year='2025',
        schedule_a_broker_rows=rows,merge_broker_roster=True)
    assert not schedule_a_replacement_data_gaps([current],xml,matched_ftw_seq_no='1',
        schedule_a_broker_rows=rows,merge_broker_roster=True)
    assert source.decision!='AUTO_ACCEPTED'
    assert not any(v.validator=='reviewer_partial_address_confirmation' for v in source.validation_results)


@pytest.mark.parametrize('changes',[{'zip_code':'not-a-zip'},{'commission_total':'unreadable'}])
def test_automatic_partial_address_policy_keeps_actual_vendor_format_checks(changes):
    svc=FTWilliamsReviewService()
    row=ScheduleABrokerRow(name='NEW LLC',address_line_1='100 MAIN ST',commission_total='20',fee_total='0')
    row=row.model_copy(update=changes)
    roster=ScheduleABrokerRosterReview(write_strategy='MERGE',acceptance_basis='EXTRACTION_POLICY')
    matches,rows=svc._resolve_schedule_a_brokers([row],[record([])],'1',[],create_new=False,broker_roster=roster)
    assert matches[0].status=='SKIPPED' and not rows


def test_auto_accepted_label_alone_does_not_bypass_manual_partial_address_policy():
    from app.services.xml_builder import schedule_a_broker_update_values
    from app.services.ftwilliams_contract import FTWPayloadValidationError
    row=ScheduleABrokerRow(name='NEW LLC',address_line_1='100 MAIN ST',commission_total='20',
        fee_total='0',decision='AUTO_ACCEPTED')
    with pytest.raises(FTWPayloadValidationError,match='Partial broker address'):
        schedule_a_broker_update_values([row])


def test_unrelated_conflict_does_not_hold_independent_update_or_brokers():
    from test_ftwilliams_automation import FTWAutomationPolicyTests
    from app.services.ftwilliams_automation import FTWAutomationPolicy
    from app.models import FTWilliamsComparisonField
    filing, review, extracted, settings = FTWAutomationPolicyTests().safe_case()
    review.fields.append(FTWilliamsComparisonField(label='Different premium', field_id='conflict',
        rule_key='schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier',
        form_type='SCHEDULE_A', current_value='90', extracted_value='100', proposed_value='100',
        changed=True, decision='CONFLICT', update_included=True))
    result = FTWAutomationPolicy(settings).evaluate(filing, review, [extracted])
    assert result.status == 'SAFE_TO_SEND', result.reasons


def test_partial_receipt_cannot_mark_unresolved_conflicts_completed():
    from test_ftwilliams_automation import FTWAutomationPolicyTests
    from app.services.ftwilliams_automation import FTWAutomationPolicy
    filing, review, extracted, settings = FTWAutomationPolicyTests().safe_case()
    review.status = 'UPDATE_SENT'
    review.update_verification_attempted = review.update_verification_success = True
    review.update_remaining_count = 0
    review.update_progress = 'PARTIAL'
    review.fields[0].decision = 'CONFLICT'
    review.fields[0].update_included = False
    result = FTWAutomationPolicy(settings).evaluate(filing, review, [extracted])
    assert result.status == 'ACTION_NEEDED'


@pytest.mark.parametrize('prerequisite', ['missing_destination', 'unknown_contract_type'])
def test_schedule_prerequisite_holds_only_schedule_changes(prerequisite):
    from test_ftwilliams_automation import FTWAutomationPolicyTests
    from app.services.ftwilliams_automation import FTWAutomationPolicy
    from app.services.automatic_update_policy import automatic_selection
    filing, review, extracted, settings = FTWAutomationPolicyTests().safe_case()
    form = field('form_5500_part_ii_12_total_participants_end_of_year', '100',
                 id='form', form_type='FORM_5500', source_document_type='PLAN_WORKSHEET')
    review.fields.append(FTWilliamsComparisonField(field_id='form', label='Participants',
        rule_key=form.mapped_rule_key, form_type='FORM_5500', current_value='', proposed_value='100',
        changed=True, update_included=True, decision='WILL_UPDATE'))
    review.update_xml_5500 = '<preview />'
    review.broker_updates_pending = True
    if prerequisite == 'missing_destination':
        review.schedule_a_match = None
    else:
        review.schedule_a_contract_type_confirmed = False
    assert automatic_selection(review) == (['form'], False)
    result = FTWAutomationPolicy(settings).evaluate(filing, review, [extracted, form])
    assert result.status == 'SAFE_TO_SEND', result.reasons
    # After the independent write, the unresolved Schedule A is still pending.
    review.fields[-1].decision = 'NO_CHANGE'
    review.fields[-1].changed = review.fields[-1].update_included = False
    assert FTWAutomationPolicy(settings).evaluate(filing, review, [extracted, form]).status == 'ACTION_NEEDED'


def test_schedule_a_reference_priority_preserves_raw_worksheet_and_reviewer_choices():
    from app.services.automatic_update_policy import apply_schedule_a_source_priority
    source = field('schedule_a_part_iv_4a_plan_name', 'Schedule A plan', id='source')
    worksheet = field('form_5500_part_i_1a_plan_name', 'Worksheet plan', id='worksheet',
                      form_type='FORM_5500', source_document_type='PLAN_WORKSHEET')
    apply_schedule_a_source_priority([source, worksheet])
    assert worksheet.value == 'Worksheet plan'
    assert worksheet.proposed_value == 'Schedule A plan'
    assert worksheet.selected_source == 'SCHEDULE_A'
    assert worksheet.selected_source_field_id == 'source'
    assert worksheet.processing_warnings
    worksheet.status = 'EDITED'
    worksheet.proposed_value = 'Reviewer plan'
    apply_schedule_a_source_priority([source, worksheet])
    assert worksheet.proposed_value == 'Reviewer plan'


@pytest.mark.parametrize('source_key,worksheet_key,source_value,worksheet_value', [
    ('schedule_a_part_iv_4a_plan_name', 'form_5500_part_i_1a_plan_name', 'Source Plan', 'Worksheet Plan'),
    ('schedule_a_part_iv_4b_plan_number_pn', 'form_5500_part_i_1b_plan_number_pn', '501', '502'),
    ('schedule_a_part_iv_4c_sponsor_ein', 'form_5500_part_i_1e_plan_sponsor_ein', '12-3456789', '98-7654321'),
    ('schedule_a_part_iv_4d_plan_year_beginning_date', 'form_5500_part_i_6_plan_year_beginning_date', '01/01/2025', '03/01/2025'),
    ('schedule_a_part_iv_4e_plan_year_ending_date', 'form_5500_part_i_7_plan_year_ending_date', '12/31/2025', '02/28/2026'),
])
@pytest.mark.parametrize('current_kind,decision', [('empty', 'WILL_UPDATE'), ('source', 'NO_CHANGE'), ('worksheet', 'CONFLICT')])
def test_reference_source_priority_is_applied_before_comparing_current_ftw(
        source_key, worksheet_key, source_value, worksheet_value, current_kind, decision):
    svc = FTWilliamsReviewService()
    source = field(source_key, source_value, id='source')
    worksheet = field(worksheet_key, worksheet_value, id='worksheet', form_type='FORM_5500',
                      source_document_type='PLAN_WORKSHEET')
    rows = svc._fields_with_plan_worksheet_identity([source, worksheet], [])
    blank = next(c for c in svc._comparison_fields(rows, {}, {}) if c.field_id == 'worksheet')
    current = {'empty': '', 'source': source_value, 'worksheet': worksheet_value}[current_kind]
    safe = svc._safe_update_fields(rows, FormType.FORM_5500, {blank.ftw_tag: current})
    result = next(c for c in svc._comparison_fields(rows, {blank.ftw_tag: current}, {}, update_fields=safe)
                  if c.field_id == 'worksheet')
    assert result.decision == decision
    assert result.selected_source == 'SCHEDULE_A'
    assert result.extracted_value == source_value
    assert worksheet.value == worksheet_value


def test_current_value_changed_after_selection_cannot_be_silently_overwritten():
    from app.models import FTWilliamsReview
    source = field(id='field')
    comparison = FTWilliamsComparisonField(field_id='field', label='Policy', rule_key=source.mapped_rule_key,
        form_type='SCHEDULE_A', decision='CONFLICT', current_value='NEW-FTW', proposed_value='SOURCE-100',
        changed=True, update_included=True)
    review = FTWilliamsReview(filing_id='global-policy', fields=[comparison])
    with pytest.raises(ValueError, match='now conflict'):
        FTWilliamsReviewService()._prepare_selected_update(review, [source], ['field'], include_broker_updates=False)


def test_usable_flat_broker_extraction_uses_structured_writer_when_provider_rows_are_absent():
    source = [field(BROKER_KEYS[0], 'SOURCE BROKER LLC'), field(BROKER_KEYS[1], '100'), field(BROKER_KEYS[2], '5')]
    svc = FTWilliamsReviewService()
    rows = svc._apply_legacy_broker_field_edits([], source)
    assert len(rows) == 1 and rows[0].name == 'SOURCE BROKER LLC'
    assert rows[0].commission_total == '100'
    assert not svc._safe_update_fields(source, FormType.SCHEDULE_A, {})
    roster = ScheduleABrokerRosterReview(state='NEEDS_REVIEW', mode='PRESERVE', write_strategy='MERGE', acceptance_basis='EXTRACTION_POLICY')
    matches, accepted = svc._resolve_schedule_a_brokers(rows, [record([])], '1', [], create_new=False, broker_roster=roster)
    assert matches[0].status == 'AUTO_NEW' and accepted[0].commission_total == '100.00'


def test_stale_manual_broker_index_is_preserved_as_a_skipped_choice_on_retries():
    from app.models import ScheduleABrokerMatch
    svc = FTWilliamsReviewService()
    rows = [ScheduleABrokerRow(name='ORIGINAL LLC', commission_total='100')]
    current = record([{'NameXX': 'DIFFERENT LLC', 'CommPdAmtXX': '90'}])
    previous = [ScheduleABrokerMatch(extracted_index=0, ftw_index=0, status='CONFIRMED', resolved=True,
        current_row=ScheduleABrokerRow(name='ORIGINAL LLC', commission_total='90'))]
    roster = ScheduleABrokerRosterReview(write_strategy='MERGE', acceptance_basis='EXTRACTION_POLICY')
    for _ in range(2):
        matches, merged = svc._resolve_schedule_a_brokers(rows, [current], '1', previous,
            create_new=False, broker_roster=roster)
        assert merged == [None]
        assert matches[0].status == 'SKIPPED' and matches[0].reviewer_choice_status == 'CONFIRMED'
        assert matches[0].current_row.name == 'ORIGINAL LLC'
        previous = matches


def test_auto_acceptance_keeps_legacy_proof_enums_and_round_trips_additive_metadata():
    from app.services.schedule_a_broker_roster import bind_roster_review
    source = ScheduleABrokerRow(name='SOURCE LLC', commission_total='100')
    roster = bind_roster_review([source], None, [record([])], {'ftw_seq_no': '1'}, False)
    wire = roster.model_dump(mode='json')
    assert wire['state'] in {'VERIFIED', 'VERIFIED_EMPTY', 'NEEDS_REVIEW'}
    assert wire['mode'] in {'REPLACE', 'PRESERVE'}
    assert wire['write_strategy'] == 'MERGE' and wire['acceptance_basis'] == 'EXTRACTION_POLICY'
    assert ScheduleABrokerRosterReview.model_validate(wire).write_strategy == 'MERGE'
    assert not source.validation_results
