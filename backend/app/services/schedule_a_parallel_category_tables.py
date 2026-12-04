"""Read recipient-owned parallel commission/fee cells without approving a packet.

Complete packet coverage remains a separate requirement. These primitives never
produce a ClosedSourceProof or use a provider/current FTW value as source data.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import re

from app.models import ScheduleABrokerPaymentComponent, ScheduleABrokerRow
from app.services.broker_payment_policy import payment_category
from app.services.broker_recipient_names import is_missing_recipient_name
from app.services.schedule_a_native_brokers import _row

RECIPIENT_HEADING = '(a) Name and address of the agents, brokers or other persons to whom commissions or fees were paid'
IDENTITY_LABELS = [('Name:', None), ('Address:', 'City:'), ('City:', 'ST:'), ('ST:', 'ZIP:'), ('ZIP:', None)]


def _flat(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def _key(value):
    return re.sub(r'\s+', '', str(value or '')).casefold()


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _amount(value):
    literal = _flat(value)
    negative = literal.startswith('(') and literal.endswith(')')
    if negative:
        literal = literal[1:-1].strip()
    literal = literal.removeprefix('$').strip()
    _require(re.fullmatch(r'-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?', literal)
        and not (negative and literal.startswith('-')), 'Unclear monetary cell')
    try:
        number = Decimal(literal.replace(',', '')) * (-1 if negative else 1)
        _require(number == number.quantize(Decimal('.01')), 'Printed amount cannot be represented exactly in cents')
    except InvalidOperation as error:
        raise ValueError('Unclear monetary precision') from error
    return number


def _payment_label(purpose, column):
    # The physical source column is an explicit category even when Purpose
    # describes a service instead of repeating Commission/Fees.
    if payment_category(purpose) is not None:
        return purpose
    if (payment_category('Commission ' + purpose) is None
            and payment_category('Fees ' + purpose) is None):
        raise ValueError('A source purpose combines commission and fee categories')
    if ('compensation' in purpose.casefold()
            and not re.search(r'\bcommissions?\b', purpose, re.I)):
        return 'Fees: ' + purpose
    return ('Commission' if column == 0 else 'Fees') + (': ' + purpose if purpose else '')


@dataclass(frozen=True)
class RecipientBlock:
    row: ScheduleABrokerRow
    commission: Decimal
    fees: Decimal


def recipient_table(values, identity, *, page, table_number):
    _require(type(page) is int and page > 0 and type(table_number) is int and table_number >= 0,
        'Missing physical payment coordinates')
    _require(len(values) >= 6 and all(len(row) == 8 for row in values), 'Unexpected recipient grid shape')
    _require(_key(values[0][0]) == _key(RECIPIENT_HEADING)
        and all(value is None for value in values[0][1:]), 'Recipient heading is incomplete')
    _require(all(value is None for value in values[1][1:]) and len(identity) == 5,
        'Recipient identity is incomplete')
    _require([_flat(value) for value in values[2]] ==
        ['Commissions Paid', '', '', '', 'Fees Paid', '', '', 'Organization code'], 'Category headings disagree')
    _require([_flat(value) for value in values[3]] ==
        ['Coverage', 'Amount', 'Purpose', '', 'Coverage', 'Amount', 'Purpose', ''], 'Detail headings disagree')
    final = list(map(_flat, values[-1]))
    _require(final[0] == final[3] == final[4] == '' and final[2] == final[6] == 'Sub-total',
        'Both recipient category subtotals are required')
    totals = [_amount(final[1]), _amount(final[5])]
    sums = [Decimal(0), Decimal(0)]
    codes = set()
    components = []
    quote = json.dumps(values, ensure_ascii=False)
    for row_number, cells in enumerate(values[4:], 4):
        cells = list(map(_flat, cells))
        if cells[7]:
            _require(re.fullmatch(r'0?\d', cells[7]), 'Unclear organization code')
            codes.add(str(int(cells[7])))
        if row_number == len(values) - 1:
            continue
        _require(not cells[3], 'Unassigned separator content')
        for category, offset in enumerate((0, 4)):
            coverage, amount, purpose = cells[offset:offset + 3]
            if not any((coverage, amount, purpose)):
                continue
            _require(bool(amount), 'A labelled payment has no amount')
            amount = _amount(amount)
            sums[category] += amount
            components.append(ScheduleABrokerPaymentComponent(
                component_id=f'page-{page}-table-{table_number}-row-{row_number}-column-{offset + 1}',
                source_label=_payment_label(purpose, category), amount=format(amount, '.2f'),
                source_page=page, source_text=quote))
    _require(sums == totals, 'Details do not reconcile to their own recipient subtotals')
    _require(len(codes) == 1, 'Organization codes disagree')
    name, street, city, state, postal = identity
    _require(not is_missing_recipient_name(name), 'A named payment recipient is required')
    row = _row(name, [], format(totals[0], '.2f'), format(totals[1], '.2f'), page,
        quote, provider='Physical parallel commission/fee recipient cells')
    _require(row is not None, 'A named payment recipient is required')
    row.address_line_1, row.city, row.state, row.zip_code = (value or None for value in (street, city, state, postal))
    row.organization_code = next(iter(codes))
    row.organization_code_defaulted = False
    row.printed_commission_total, row.printed_fee_total = (format(value, '.2f') for value in totals)
    row.payment_components = components
    return RecipientBlock(row, *totals)


def identity_columns(page, bounds, textpage, height):
    words = page.crop(bounds).extract_words(x_tolerance=1, y_tolerance=2)
    labels = {}
    for label, _ in IDENTITY_LABELS:
        matches = [(index, word) for index, word in enumerate(words) if word['text'].casefold() == label.casefold()]
        _require(len(matches) == 1, 'A physical identity label is missing or repeated')
        labels[label] = matches[0]
    _require(labels['Address:'][1]['x0'] < labels['City:'][1]['x0']
        < labels['ST:'][1]['x0'] < labels['ZIP:'][1]['x0'], 'Identity columns are reordered')
    label_indexes = {index for index, _ in labels.values()}
    owned, values = [], []
    for label, right_label in IDENTITY_LABELS:
        _, anchor = labels[label]
        if label == 'Name:':
            selected = [(index, word) for index, word in enumerate(words) if index not in label_indexes
                and word['top'] >= anchor['top'] - .5 and word['bottom'] <= labels['Address:'][1]['top'] + .5]
        else:
            right = labels[right_label][1]['x0'] if right_label else bounds[2]
            selected = [(index, word) for index, word in enumerate(words) if index not in label_indexes
                and word['top'] >= anchor['top'] - .5
                and word['x0'] >= (anchor['x0'] - .1 if word['top'] >= anchor['bottom'] - .1 else anchor['x1'] - .1)
                and word['x1'] <= right + .1]
        owned.extend(index for index, _ in selected)
        values.append(' '.join(word['text'] for _, word in sorted(selected,
            key=lambda item: (item[1]['top'], item[1]['x0']))))
    _require(len(owned) == len(set(owned)) and set(owned) | label_indexes == set(range(len(words))),
        'Unassigned or multiply assigned identity words')
    for value, (label, right_label) in zip(values, IDENTITY_LABELS):
        _require(not re.search(r'\b(?:unassigned|unallocated)\s+(?:payments?|fees?|commissions?|compensation)\s*:?\s*\$?\d',
            value, re.I), 'Unassigned payment text cannot become an address or name')
        anchor = labels[label][1]
        right = labels[right_label][1]['x0'] - .05 if right_label else bounds[2] - .05
        bottom = labels['Address:'][1]['top'] - .1 if label == 'Name:' else bounds[3] - .05
        actual = textpage.get_text_bounded(anchor['x0'] + .05, height - bottom, right, height - anchor['top'] + .1)
        _require(_key(actual) == _key(label + ' ' + value), 'Independent identity column disagrees')
    return values
