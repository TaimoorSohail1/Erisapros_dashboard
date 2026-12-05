import copy
import hashlib
import json
import pytest

from app.models import DocumentType, ExtractedField, ExtractedFieldStatus, ExtractionValidationResult, FormType, ScheduleABrokerRow
from app.services.schedule_a_broker_roster import _fingerprint
from app.services.schedule_a_closed_source import ClosedSourceProof
from app.services.schedule_a_lincoln_primary import CONTRACT, PREMIUM, VALIDATOR, scalar_updates


def example():
    def field(key, value, quote):
        return ExtractedField(id=key, filing_id='test', source_field_name=key, normalized_field_name=key,
            mapped_rule_key=key, form_type=FormType.SCHEDULE_A, source_document_type=DocumentType.SCHEDULE_A,
            status=ExtractedFieldStatus.MATCHED, value=value, proposed_value=value, page=2, source_text=quote)
    fields = [field(CONTRACT, '00001001234500000', '(d) Contract or identification number: 000010012345 00000'),
        field(PREMIUM, '9123.45', '(a) Total premiums or subscription charges paid to carrier: 9123.45'),
        field('schedule_a_part_i_1b_insurance_carrier_ein', '35-0472300', '(b) EIN: 35-0472300')]
    sha = 'a' * 64
    pages = [(1, 'Group Policy Number: 000010012345'),
        (2, '(a) Total premiums or subscription charges paid to carrier: $123.45')]
    rows = [ScheduleABrokerRow(name='Example Brokerage LLC', commission_total='10', fee_total='1')]
    coverage = {'source_sha256':sha, 'source_contract':'00001001234500000', 'source_carrier_ein':'35-0472300',
        'source_read_modes':[4, 6], 'source_money_cell_modes':[6, 7], 'optical_geometry_sha256':'b' * 64,
        'lincoln_primary_roles':{'policy_base':'000010012345', 'reporting_unit':'00000', 'premium_charges':'123.45',
            'contract_reporting_quote':'(d) Contract or identification number: 000010012345 00000'}}
    def scanned():
        proof = ClosedSourceProof(sha, _fingerprint(rows), hashlib.sha256(json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
        return pages, rows, coverage, proof
    return fields, sha, pages, rows, coverage, scanned


def test_complete_source_roles_repair_policy_and_premium_without_current_ftw_values():
    fields, sha, _, _, _, scanned = example(); before = copy.deepcopy(fields)
    repaired = {new.mapped_rule_key:new for old, new in scalar_updates(fields, scanned(), sha)}
    assert repaired[CONTRACT].value == repaired[CONTRACT].proposed_value == '000010012345'
    assert repaired[PREMIUM].value == repaired[PREMIUM].proposed_value == '123.45'
    assert fields == before
    assert all(any(v.validator == VALIDATOR and v.status == 'PASS' for v in f.validation_results) for f in repaired.values())
    assert not scalar_updates([repaired.get(f.mapped_rule_key, f) for f in fields], scanned(), sha)


@pytest.mark.parametrize('fault', ['hash', 'modified_coverage', 'modified_recipient', 'wrong_ein', 'wrong_policy', 'missing_money_modes', 'missing_geometry', 'premium_quote_disagrees'])
def test_wrong_ownership_or_incomplete_proof_cannot_change_scalars(fault):
    fields, sha, pages, rows, coverage, scanned = example(); packet = scanned()
    if fault == 'hash': sha = 'c' * 64
    if fault == 'modified_coverage': coverage['lincoln_primary_roles']['premium_charges'] = '999.99'
    if fault == 'modified_recipient': rows[0].commission_total = '11'
    if fault == 'wrong_ein': fields[2].value = '35-0472301'
    if fault == 'wrong_policy': fields[0].value = 'OTHER'
    if fault == 'missing_money_modes': coverage['source_money_cell_modes'] = [6]; packet = scanned()
    if fault == 'missing_geometry': coverage['optical_geometry_sha256'] = ''; packet = scanned()
    if fault == 'premium_quote_disagrees': pages[1] = (2, '(a) Total premiums or subscription charges paid to carrier: $999.99')
    assert not scalar_updates(fields, packet, sha)


@pytest.mark.parametrize('ownership', ['edited', 'ignored', 'keep_current', 'client_approved'])
def test_reviewer_choices_survive_independent_primary_role_recovery(ownership):
    fields, sha, _, _, _, scanned = example()
    for f in fields[:2]:
        if ownership == 'edited': f.status = ExtractedFieldStatus.EDITED
        if ownership == 'ignored': f.status = ExtractedFieldStatus.IGNORED
        if ownership == 'keep_current': f.keep_current_context = {'current_value':'retained'}
        if ownership == 'client_approved': f.status_reason = 'The client approved this value.'
    assert not scalar_updates(fields, scanned(), sha)


def test_unrelated_validation_still_blocks_the_repaired_value():
    fields, sha, _, _, _, scanned = example()
    fields[1].validation_results = [ExtractionValidationResult(validator='policy_group_isolation', status='ERROR', reason='Another source policy remains unresolved.')]
    repaired = dict((new.mapped_rule_key, new) for _, new in scalar_updates(fields, scanned(), sha))
    assert repaired[PREMIUM].value == '123.45' and repaired[PREMIUM].proposed_value == ''
    assert repaired[PREMIUM].status == ExtractedFieldStatus.LOW_CONFIDENCE


@pytest.mark.parametrize('fault', ['nonzero_unit', 'unseparated_source', 'duplicate_field', 'different_cover'])
def test_ambiguous_policy_numbers_are_never_shortened(fault):
    fields, sha, pages, _, coverage, scanned = example()
    if fault == 'nonzero_unit': coverage['lincoln_primary_roles']['reporting_unit'] = '12345'
    if fault == 'unseparated_source': coverage['lincoln_primary_roles']['contract_reporting_quote'] = '(d) Contract or identification number: 00001001234500000'
    if fault == 'different_cover': pages[0] = (1, 'Group Policy Number: OTHER')
    if fault == 'duplicate_field': fields.append(fields[0].model_copy(update={'id':'duplicate'}))
    assert not any(new.mapped_rule_key == CONTRACT for _, new in scalar_updates(fields, scanned(), sha))


def test_an_absent_premium_is_not_a_zero_and_does_not_erase_the_policy_role():
    fields, sha, _, _, coverage, scanned = example(); coverage['lincoln_primary_roles']['premium_charges'] = None
    updated = [new for _, new in scalar_updates(fields, scanned(), sha)]
    assert [f.mapped_rule_key for f in updated] == [CONTRACT]


def test_missing_old_parser_quote_does_not_replace_complete_new_source_evidence():
    fields, sha, _, _, _, scanned = example(); fields[0].source_text = None
    assert any(new.mapped_rule_key == CONTRACT and new.value == '000010012345'
        for _, new in scalar_updates(fields, scanned(), sha))


def test_source_bound_pass_is_not_reused_for_changed_source_or_changed_value():
    from app.services.schedule_a_lincoln_primary import candidate
    fields, sha, _, _, _, scanned = example()
    updated = scalar_updates(fields, scanned(), sha)[0][1]
    assert not candidate(updated, sha)
    assert candidate(updated, 'c' * 64)
    updated.proposed_value = 'DIFFERENT'
    assert candidate(updated, sha)


def test_printed_dot_leaders_are_a_layout_separator_and_not_part_of_the_amount():
    fields, sha, pages, _, _, scanned = example()
    pages[1] = (2, '(a) Total premiums or subscription charges paid to carrier... $123.45')
    assert any(new.mapped_rule_key == PREMIUM and new.proposed_value == '123.45'
        for _, new in scalar_updates(fields, scanned(), sha))
