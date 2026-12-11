"""Shared ownership and version for the cross-carrier automatic update policy.

Definitions and historical scalar extraction remain readable. These recipient
attributes have exactly one writer, the structured broker merge.
"""

POLICY_VERSION = 'schedule-a-priority-2026-12-07'
AUTOMATIC_ADDRESS_RULES = frozenset({'form_5500_part_i_1f_plan_sponsor_address'})


def usable_automatic_address(value, current_values):
    """Do not guess missing postal digits or borrow an absent source locality."""
    import re
    from app.services.xml_builder import _split_form_5500_sponsor_address
    text = re.sub(r'\s+', ' ', str(value or '')).strip(' ,')
    if not re.search(r'\b[A-Z]{2}\s+\d{5}(?:[- ]?\d{4})?$', text, re.I):
        return False
    parts = _split_form_5500_sponsor_address(text, current_values)
    return all(str(parts.get(key) or '').strip() for key in ('street', 'city', 'state', 'zip'))
BROKER_RULE_KEYS = frozenset('schedule_a_part_i_' + suffix for suffix in (
    '3a_name_of_agent_broker_person', '3b_amount_of_commissions',
    '3c_amount_of_fees', '3d_purpose', '3e_organizational_code',
))


def field_owner(field):
    key = (getattr(field, 'rule_key', None) or getattr(field, 'mapped_rule_key', None)
           or getattr(field, 'key', None))
    return 'BROKERS' if key in BROKER_RULE_KEYS else 'ORDINARY'


SCHEDULE_IDENTITY_KEYS = frozenset('schedule_a_part_i_' + suffix for suffix in (
    '1a_name_of_insurance_company', '1b_insurance_carrier_ein', '1d_contract_policy_number'))
COUPLED_YEAR_KEYS = frozenset({
    'form_5500_part_i_6_plan_year_beginning_date', 'form_5500_part_i_7_plan_year_ending_date',
    'schedule_a_part_iv_4d_plan_year_beginning_date', 'schedule_a_part_iv_4e_plan_year_ending_date',
})


def schedule_target_error(review):
    """A Schedule A target prerequisite must not hold unrelated Form 5500 data."""
    selected = review.schedule_a_match or {}
    if not selected:
        return 'A Schedule A has not been safely matched or confirmed as new.'
    if selected.get('create_new'):
        from app.services.ftwilliams_review import FTWilliamsReviewService
        error = FTWilliamsReviewService._padded_contract_review_error(selected, review.schedule_a_records)
        if error:
            return error
        if not selected.get('new_target_confirmed') and not str(selected.get('contract') or '').strip():
            return 'A source-supported contract/policy number is missing for the proposed new Schedule A.'
        return None
    score = int(selected.get('score') or 0)
    strong_matches = int(selected.get('strong_matches') or 0)
    reasons = [str(reason or '') for reason in selected.get('match_reasons') or []]
    trusted_carrier_dates = 'Carrier name' in reasons and reasons.count('Policy date') >= 2 and score >= 6
    if (score < 12 or strong_matches < 1) and not trusted_carrier_dates:
        return 'The selected Schedule A match is not strong enough for automatic sending.'
    seq = str(selected.get('ftw_seq_no') or '').strip()
    other_scores = [int(candidate.get('score') or 0) for candidate in review.schedule_a_candidates
                    if str(candidate.get('ftw_seq_no') or '').strip() != seq]
    if other_scores and score - max(other_scores) < 4:
        return 'The Schedule A match is too close to another candidate.'
    return None


def contract_type_mismatch_requires_decision(review):
    if not review.schedule_a_contract_type_mismatch:
        return False
    evidence = {str(item or '').strip().upper() for item in review.schedule_a_contract_type_evidence}
    ftw_used_default = 'default rule' in str(review.ftw_schedule_a_contract_type_reason or '').lower()
    return not (review.schedule_a_contract_type == 'EXPERIENCE_RATED'
                and float(review.schedule_a_contract_type_confidence or 0) >= .95
                and evidence.intersection({'LINE_9A_AMOUNT_PRESENT', 'EXPLICIT_EXPERIENCE_RATED'})
                and ftw_used_default)


def schedule_prerequisites(review):
    reasons = []
    if contract_type_mismatch_requires_decision(review) or not review.schedule_a_contract_type_confirmed:
        reasons.append('The Schedule A contract type is not safely confirmed.')
    target_error = schedule_target_error(review)
    if target_error:
        reasons.append(target_error)
    return reasons


def automatic_selection(review):
    """Leave conflicts unchanged while selecting independent eligible writes."""
    fields = [f for f in review.fields if field_owner(f) == 'ORDINARY']
    identity_held = any(f.rule_key in SCHEDULE_IDENTITY_KEYS and
                        (f.decision in {'CONFLICT', 'BLOCKED'} or f.validation_blocking) for f in fields)
    schedule_held = identity_held or bool(schedule_prerequisites(review))
    year_held = bool(review.plan_year_conflict and not review.plan_year_resolution)
    eligible = [f for f in fields if f.field_id and f.decision == 'WILL_UPDATE'
                and f.update_included and f.changed and not f.validation_blocking
                and not (schedule_held and f.form_type == 'SCHEDULE_A')
                and not (year_held and f.rule_key in COUPLED_YEAR_KEYS)]
    roster = review.schedule_a_broker_roster
    legacy_new = bool(not roster and review.schedule_a_broker_match_complete
        and any(m.resolved and m.status in {'AUTO_NEW', 'CONFIRMED_NEW'} for m in review.schedule_a_broker_matches))
    brokers = bool(not schedule_held and ((review.broker_updates_pending
        and roster and (roster.mode == 'REPLACE' or roster.write_strategy == 'MERGE') and roster.destination_ready is not False) or legacy_new))
    return [f.field_id for f in eligible], brokers


SCHEDULE_A_REFERENCE_RULE_MAP = {
    'schedule_a_part_iv_4a_plan_name': 'form_5500_part_i_1a_plan_name',
    'schedule_a_part_iv_4b_plan_number_pn': 'form_5500_part_i_1b_plan_number_pn',
    'schedule_a_part_iv_4c_sponsor_ein': 'form_5500_part_i_1e_plan_sponsor_ein',
    'schedule_a_part_iv_4d_plan_year_beginning_date': 'form_5500_part_i_6_plan_year_beginning_date',
    'schedule_a_part_iv_4e_plan_year_ending_date': 'form_5500_part_i_7_plan_year_ending_date',
}


def apply_schedule_a_source_priority(fields):
    """Choose Schedule A for equivalent fields; retain both original readings."""
    by_key = {f.mapped_rule_key: f for f in fields}
    for source_key, worksheet_key in SCHEDULE_A_REFERENCE_RULE_MAP.items():
        source, worksheet = by_key.get(source_key), by_key.get(worksheet_key)
        if not source or not worksheet or source.source_document_type != 'SCHEDULE_A':
            continue
        value = str(source.proposed_value or source.value or '').strip()
        if not value or source.status in {'MISSING', 'UNMAPPED', 'IGNORED'}:
            continue
        if worksheet.status == 'EDITED' or worksheet.keep_current_context:
            continue
        original = str(worksheet.value or '').strip()
        worksheet.proposed_value = value
        worksheet.selected_source = 'SCHEDULE_A'
        worksheet.selected_source_field_id = source.id
        if original != value:
            warning = f'Schedule A value ({value}) takes priority over worksheet value ({original}); original readings retained.'
            worksheet.processing_warnings = list(dict.fromkeys([*worksheet.processing_warnings, warning]))
    return fields


def unresolved_ordinary_fields(review):
    return [f for f in review.fields if field_owner(f) == 'ORDINARY'
            and (f.decision in {'CONFLICT', 'BLOCKED'} or f.validation_blocking)]
