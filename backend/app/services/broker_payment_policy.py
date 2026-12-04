"""Client-approved outbound buckets over labelled, source-bound payment cells.

Readers retain physical labels and cell identities. Applying the same policy
to provider, independent source and final rows cannot merge recipients or
Schedule As, and cannot turn an unknown payment into an approved fee.
"""
from decimal import Decimal
import re

from app.models import ExtractionValidationResult, ScheduleABrokerMoneyRow
from app.services.schedule_a_broker_roster import _money
from app.services.schedule_a_scalar_context import money_proposal

VERSION = 'explicit-commission-other-compensation-fees-v1'
VALIDATOR = 'payment_component_classification'


def payment_category(label):
    text = re.sub(r'\s+', ' ', str(label or '')).strip().casefold()
    if re.fullmatch(r'non[- ]commissions?(?:\s+compensation)?',text):
        return 'FEE'
    commission = bool(re.search(r'\bcommissions?\b', text))
    fee = bool(re.search(r'\b(?:fees?|bonuses?|bonus|administrative|reimbursements?|additional\s+compensation|contingent\s+compensation|supp(?:lemental)?\.?\s+compensation|(?:ga|general\s+agent)\s+overrides?)\b', text))
    if commission and fee:
        return None
    if commission:
        return 'COMMISSION'
    if fee:
        return 'FEE'
    return None


def apply_payment_policy(rows):
    mapped=[]
    for original in rows:
        row=original.model_copy(deep=True)
        mapped.append(row)
        if not row.payment_components or any(v.validator.startswith('reviewer_') and v.status=='PASS' for v in row.validation_results):
            continue
        cells={}
        problem=None
        for component in row.payment_components:
            previous=cells.get(component.component_id)
            if previous is not None and previous != component:
                problem='Independent reads disagree about the same physical payment cell.'
                break
            cells[component.component_id]=component
            amount=_money(component.amount)
            if (amount is None or money_proposal(component.amount) is None or payment_category(component.source_label) is None
                    or component.source_page < 1 or not component.source_text.strip()):
                problem='A payment amount, category or source reference is unclear.'
                break
        row.validation_results=[v for v in row.validation_results if v.validator != VALIDATOR]
        if problem:
            row.decision='REVIEW_REQUIRED'
            row.validation_results.append(ExtractionValidationResult(validator=VALIDATOR,status='ERROR',reason=problem))
            continue
        commission,fees=[],[]
        for component in cells.values():
            money=ScheduleABrokerMoneyRow(amount=money_proposal(component.amount),purpose=component.source_label)
            (commission if payment_category(component.source_label)=='COMMISSION' else fees).append(money)
        if row.printed_commission_total is None:
            row.printed_commission_total=row.commission_total
        if row.printed_fee_total is None:
            row.printed_fee_total=row.fee_total
        row.commission_rows,row.fee_rows=commission,fees
        row.commission_total=format(sum((Decimal(r.amount) for r in commission),Decimal(0)),'.2f')
        row.fee_total=format(sum((Decimal(r.amount) for r in fees),Decimal(0)),'.2f')
        row.purpose=('COMMISSIONS AND FEES' if Decimal(row.commission_total) and Decimal(row.fee_total)
            else 'FEES' if Decimal(row.fee_total) else 'COMMISSIONS')
        row.payment_rule_version=VERSION
        row.validation_results.append(ExtractionValidationResult(validator=VALIDATOR,status='PASS',normalized_value=VERSION,
            reason='Explicit commission is Commission; confirmed other broker compensation is Fees. Printed source cells are retained separately.'))
    return mapped
