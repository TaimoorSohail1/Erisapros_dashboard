import copy
import pytest
from app.services.schedule_a_principal_packet import PUBLIC, HEADINGS, primary_roles, recipient_grid


def identities():
    return [['(a) Name of Insurance Carrier Principal Life Insurance Company', '(b) EIN 42-0127290', '(c) NAIC Code 61271']]


def population():
    return [['(d) Contract or ID Number', 'EXAMPLE123', 'Approximate Number of\nPersons Covered at End\nof Policy Year', 'Total (e)', '111'],
        ['Combined Numbers', '', None, 'Employees', '92'], ['', '', None, 'Dependents', '19']]


def outside():
    return PUBLIC['worksheet'].format(CONTRACT='EXAMPLE123', SPONSOR='EXAMPLE EMPLOYER', START='April 01, 2025',
        END='March 31, 2026', PREPARED='May 15, 2026', CONTACT='EXAMPLE PERSON', REPRESENTATIVE='EXAMPLE AGENT',
        EMAIL='Example.Agent@principal.com', BROKER_COPY='EXAMPLE BROKER LLC', PREMIUM='9,715')


def grid():
    return [HEADINGS, ['FIRST BROKER LLC\n100 MAIN ST STE 1\nBOSTON, MA 02110', '942', '415 *Bonus', '3 - Ins Agent\nOr\nBroker'],
        ['SECOND BROKER LLC\n200 MAIN ST\nHOLDEN, MA 01520-1290', '97', '', '03 - Ins Agent Or Broker']]


def test_source_roles_preserve_contract_period_and_population():
    assert primary_roles(outside(), identities(), population()) == PUBLIC['worksheet']


@pytest.mark.parametrize('fault', ['wrong_contract', 'bad_date', 'reversed', 'count', 'missing_employee', 'wrong_issuer', 'bad_ein', 'bad_naic'])
def test_unclear_primary_roles_stay_held(fault):
    text, ids, pop = outside(), identities(), population()
    if fault == 'wrong_contract': pop[0][1] = 'OTHER123'
    if fault == 'bad_date': text = text.replace('March 31, 2026', 'April 31, 2026')
    if fault == 'reversed': text = text.replace('March 31, 2026', 'March 31, 2024')
    if fault == 'count': pop[0][4] = '112'
    if fault == 'missing_employee': pop[1][4] = ''
    if fault == 'wrong_issuer': ids[0][0] = '(a) Name of Insurance Carrier OTHER COMPANY'
    if fault == 'bad_ein': ids[0][1] = '(b) EIN unknown'
    if fault == 'bad_naic': ids[0][2] = '(c) NAIC Code 612710'
    with pytest.raises(ValueError): primary_roles(text, ids, pop)


def test_extra_worksheet_content_is_not_part_of_public_template():
    assert primary_roles(outside().replace('Section 8:', 'UNASSIGNED FEE 99 Section 8:'), identities(), population()) != PUBLIC['worksheet']


def test_physical_recipients_keep_bonus_in_fees_and_blank_cell_separate():
    values = grid(); before = copy.deepcopy(values); rows = recipient_grid(values)
    assert [(r.commission_total, r.fee_total) for r in rows] == [('942.00', '415.00'), ('97.00', '0.00')]
    assert all(r.organization_code == '3' and not r.organization_code_defaulted for r in rows)
    assert [r.payment_components[1].source_label for r in rows] == ['Bonus', 'Fees']
    assert values == before and rows[0].name != rows[1].name


@pytest.mark.parametrize('fault', ['missing_name', 'missing_address', 'unknown_fee', 'mixed_category', 'precision', 'unknown_code', 'duplicate', 'extra_column', 'missing_commission'])
def test_unclear_recipient_cells_fail_closed(fault):
    values = grid()
    if fault == 'missing_name': values[1][0] = '\n100 MAIN ST\nBOSTON, MA 02110'
    if fault == 'missing_address': values[1][0] = 'FIRST BROKER LLC\nBOSTON, MA 02110'
    if fault == 'unknown_fee': values[1][2] = '415 Unconfirmed'
    if fault == 'mixed_category': values[1][2] = '415 Commissions and fees'
    if fault == 'precision': values[1][1] = '942.001'
    if fault == 'unknown_code': values[1][3] = '9'
    if fault == 'duplicate': values.append(values[1][:])
    if fault == 'extra_column': values[1].append('99')
    if fault == 'missing_commission': values[1][1] = ''
    with pytest.raises(ValueError): recipient_grid(values)


@pytest.mark.parametrize('label', ['Bonus', 'Fees', 'Administrative fees', 'Additional compensation'])
def test_client_approved_noncommission_categories_stay_fees(label):
    from app.services.broker_payment_policy import payment_category
    values = grid(); values[1][2] = '415 ' + label
    row = recipient_grid(values)[0]
    assert row.fee_total == '415.00' and payment_category(row.payment_components[1].source_label) == 'FEE'
