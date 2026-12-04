from app.models import ScheduleABrokerMoneyRow, ScheduleABrokerRow, ScheduleABrokerPaymentComponent
from app.services.broker_payment_policy import apply_payment_policy, payment_category


def component(key, label, amount):
    return ScheduleABrokerPaymentComponent(component_id=key, source_label=label, amount=amount,
        source_page=2, source_text=f'{label}: ${amount}')


def test_explicit_commission_and_other_compensation_use_client_categories():
    row=ScheduleABrokerRow(name='Verified recipient',commission_total='100',fee_total='5',
        payment_components=[component('c','Sales Commission','100'),component('f','Fees','5'),
            component('b','Bonus','10'),component('a','Administrative fee','2.50'),
            component('x','Additional compensation','3'),component('t','Contingent compensation','4')])
    mapped=apply_payment_policy([row])[0]
    assert mapped.commission_total=='100.00'
    assert mapped.fee_total=='24.50'
    assert mapped.printed_commission_total=='100'
    assert mapped.printed_fee_total=='5'
    assert [p.source_label for p in mapped.payment_components]==[p.source_label for p in row.payment_components]
    assert apply_payment_policy([mapped])==[mapped], 'Repeated reevaluation must never add payments again'


def test_same_component_read_twice_is_deduplicated_but_distinct_physical_cells_are_not():
    a=component('page2-row1-fees','Fees','10')
    b=component('page2-row2-fees','Fees','10')
    row=ScheduleABrokerRow(name='Recipient',payment_components=[a,a.model_copy(),b])
    assert apply_payment_policy([row])[0].fee_total=='20.00'
    assert len(apply_payment_policy([row])[0].fee_rows)==2


def test_unknown_category_or_inconsistent_cell_remains_reviewable():
    for components in [[component('u','Payment','12')],
                       [component('a','Fees','10'),component('a','Fees','20')]]:
        row=ScheduleABrokerRow(name='Recipient',commission_total='12',fee_total='0',payment_components=components)
        mapped=apply_payment_policy([row])[0]
        assert mapped.decision=='REVIEW_REQUIRED'
        assert mapped.commission_total=='12'
        assert any(v.status=='ERROR' and v.validator=='payment_component_classification' for v in mapped.validation_results)


def test_no_components_does_not_invent_payment_evidence_or_override_legacy_rows():
    row=ScheduleABrokerRow(name='Recipient',commission_total='12',fee_total=None,
        commission_rows=[ScheduleABrokerMoneyRow(amount='12',purpose='Unclear payment')])
    assert apply_payment_policy([row])==[row]


def test_rows_and_schedules_remain_separate_and_signed_fees_are_retained():
    rows=[ScheduleABrokerRow(name='Same name',source_page=page,
        payment_components=[component(str(page),'Additional compensation',amount)])
        for page,amount in [(1,'10'),(3,'-2')]]
    mapped=apply_payment_policy(rows)
    assert [r.fee_total for r in mapped]==['10.00','-2.00']
    assert len(mapped)==2
    assert payment_category('Commission or fees') is None
    assert payment_category('Sales commission')=='COMMISSION'
    assert payment_category('Contingent compensation')=='FEE'
    assert payment_category('Non-commission compensation')=='FEE'
    assert payment_category('One Time Reimbursement')=='FEE'
    assert payment_category('Commission or reimbursement') is None
    assert payment_category('Supp Compensation')=='FEE'
    assert payment_category('Supp. Compensation')=='FEE'
    assert payment_category('Commission and Supp Compensation') is None


def test_precision_uses_shared_half_up_rule_without_changing_printed_component():
    row=ScheduleABrokerRow(name='Recipient',payment_components=[component('f','Fees','10.125')])
    mapped=apply_payment_policy([row])[0]
    assert mapped.fee_total=='10.13'
    assert mapped.payment_components[0].amount=='10.125'
