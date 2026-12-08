"""Contract-scoped selections from labelled multi-policy statement tables.

Physical PDF pages remain intact. Group keys select a printed contract, so a
single-page table never becomes a combined invented contract or premium.
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
import re

from app.models import ScheduleABrokerRow, NormalizedExtractionField
from app.services.schedule_a_source_groups import SourceScheduleGroup


@dataclass
class ContractPacket:
    contract: str
    pages: tuple[int, ...]
    carrier: str
    ein: str
    naic: str
    begin: str
    end: str
    premium: str
    persons: str | None = None
    benefit: str | None = None
    brokers: list[ScheduleABrokerRow] = field(default_factory=list)
    source_text: str = ''

    def group(self):
        return SourceScheduleGroup('contract-table-' + self.contract, self.pages, self.contract, self.benefit)


def _money(value):
    return Decimal(value.replace('$', '').replace(',', '').strip())


def _vision_table(page, text, *, payment_selection=None):
    if not all(re.search(label, text, re.I) for label in (
            r'Vision\s+Insurance\s+Information\s+For\s+Form\s+5500', r'Payments\s+Received\s+by\s+carrier\s+from\s+plan\s+or\s+plan\s+sponsor:',
            r'Commissions\s+or\s+fees\s+paid\s+by\s+carrier\s+to\s+agents,\s+brokers\s+or\s+other\s+persons:', r'Enrollment\s+Group',
            r'subscribers', r'dependents', r'\bEIN\b', r'\bNAIC\b')):
        return []
    carrier = re.search(r'Information\s+Compiled\s+By:[^\n]*?on\s+behalf\s+of\s+(?:the\s+)?([^\n]+)', text, re.I)
    dates = re.search(r'Report\s+Start\s+Date\s+Report\s+End\s+Date\s+(\d{1,2}/\d{1,2}/\d{2})\s+(\d{1,2}/\d{1,2}/\d{2})', text, re.I)
    if not carrier or not dates:
        return []
    try:
        begin, end = [datetime.strptime(date, '%m/%d/%y').strftime('%m/%d/%Y') for date in dates.groups()]
    except ValueError:
        return []
    coverage, payments = re.split(r'Commissions\s+or\s+fees\s+paid\s+by\s+carrier\s+to\s+agents,\s+brokers\s+or\s+other\s+persons:', text, maxsplit=1, flags=re.I)
    packets = {}
    for line in coverage.splitlines():
        line = re.sub(r'\s+', ' ', line).strip()
        if '$' not in line:
            continue
        match = re.search(r'(?<!\d)(\d{6,})\s+.+?\s+(\d[\d,]*)\s+(\d[\d,]*)\s+(\d{9})\s+(\d{5})\s+(\$[\d,]+\.\d{2})\s*$', line)
        if not match:
            continue
        contract, subscribers, persons, ein, naic, amount = match.groups()
        if (contract in packets or not re.fullmatch(r'\d[\d,]*', subscribers)
                or not re.fullmatch(r'\d[\d,]*', persons) or not re.fullmatch(r'\d{9}', ein)
                or not re.fullmatch(r'\d{5}', naic) or not re.fullmatch(r'\$[\d,]+\.\d{2}', amount)):
            return []
        packets[contract] = ContractPacket(contract, (page,), re.sub(r'\s+', ' ', carrier[1]).strip(), ein[:2] + '-' + ein[2:],
            naic, begin, end, str(_money(amount)), persons.replace(',', ''), 'VISION', source_text=text)
    if len(packets) < 2:
        return []
    payment_lines = [line for line in payments.splitlines() if line.strip()]
    for i, line in enumerate(payment_lines):
        cells = re.split(r'\s{2,}', line.strip())
        if len(cells) != 7 or not re.fullmatch(r'\d+', cells[1]):
            continue
        name, contract, address, city, state, zipcode, amount = cells
        if contract not in packets or not re.fullmatch(r'\$[\d,]+\.\d{2}', amount):
            return []
        if re.fullmatch(r'\d{4}', zipcode) and i:
            prefix = payment_lines[i - 1].strip()
            if re.fullmatch(r'\d{5}-', prefix):
                zipcode = prefix + zipcode
        packets[contract].brokers.append(ScheduleABrokerRow(name=name, address_line_1=address,
            city=city, state=state, zip_code=zipcode, commission_total='0.00', fee_total=str(_money(amount)),
            purpose='FEES', source_page=page, fee_source_text=line, confidence=.9))
    if payment_selection is not None:
        # The layout-density reader inserts whitespace inside names as well
        # as between columns. Check each selected recipient/payment against
        # its own independent physical line, including the contract column.
        # Never accept a value merely because it occurs elsewhere in the PDF.
        used = set()
        lines = payment_lines
        for packet in packets.values():
            packet.brokers = []
            expected = next((p for p in payment_selection if p.contract == packet.contract), None)
            if expected is None:
                return []
            for broker in expected.brokers:
                matches = []
                for i, line in enumerate(lines):
                    normalized = re.sub(r'\s+', ' ', line).strip()
                    tokens = [broker.name, packet.contract, broker.address_line_1, broker.city,
                        broker.state, '$' + format(Decimal(broker.fee_total), ',.2f')]
                    if i in used or not all(re.sub(r'\s+', ' ', token).strip() in normalized for token in tokens):
                        continue
                    zip_ok = broker.zip_code in normalized
                    if not zip_ok and re.fullmatch(r'\d{5}-\d{4}', broker.zip_code or '') and i:
                        prefix, suffix = broker.zip_code.split('-')
                        zip_ok = lines[i - 1].strip() == prefix + '-' and suffix in normalized
                    if zip_ok:
                        matches.append(i)
                if len(matches) != 1:
                    return []
                used.add(matches[0])
                packet.brokers.append(broker.model_copy(deep=True, update={'fee_source_text': lines[matches[0]]}))
    # Completeness checks validate this parser's partition. They are not extra
    # approval gates over arbitrary extracted broker rows.
    coverage_totals = re.findall(r'Total:\s*\$([\d,]+\.\d{2})', coverage)
    payment_totals = re.findall(r'Total:\s*\$([\d,]+\.\d{2})', payments)
    if (len(coverage_totals) != 1 or len(payment_totals) != 1
            or sum(Decimal(p.premium) for p in packets.values()) != _money(coverage_totals[0])
            or sum(Decimal(b.fee_total) for p in packets.values() for b in p.brokers) != _money(payment_totals[0])):
        return []
    return list(packets.values())


def contract_packets(pages):
    """A complete table owns every selected scalar and payment in its group."""
    if len(pages) == 1:
        return _vision_table(*pages[0])
    return _premium_statement(pages)


def _premium_statement(pages):
    coverage = [(page, text) for page, text in pages if all(label in re.sub(r'\s+', ' ', text)
        for label in ('Annual Statement of Premiums and Producer Compensation', 'Name of Insurance Carrier',
            'Premium Applied', 'Type of Benefit', 'Approximate # of Lives'))]
    if len(coverage) != 1:
        return []
    page, text = coverage[0]
    period = re.search(r'Plan/Policy Year\s*-\s*(\d{2}/\d{2}/\d{4})\s+to\s+(\d{2}/\d{2}/\d{4})', re.sub(r'\s+', ' ', text))
    compact_lines = [re.sub(r'\s+', ' ', line).strip() for line in text.splitlines() if line.strip()]
    identity = next((match for line in compact_lines
        if (match := re.fullmatch(r'(.+?) (\d{2}-\d{7}) (\d{5})(?: [A-Z0-9-]+)?', line))), None)
    if not period or not identity:
        return []
    packets, populations = {}, {}
    for line in compact_lines:
        match = re.fullmatch(r'\s*([A-Z0-9-]+)\s+([A-Z][A-Z0-9-]*)\s+(\$[\d,]+\.\d{2})\s+(\d[\d,]*)\s*', line)
        if not match:
            continue
        contract, benefit, amount, persons = match.groups()
        if contract not in packets:
            packets[contract] = ContractPacket(contract, tuple(p for p, _ in pages), re.sub(r'\s+', ' ', identity[1]).strip(), identity[2], identity[3],
                period[1], period[2], '0.00', source_text='\n'.join(t for _, t in pages))
            populations[contract] = []
        packets[contract].premium = str(Decimal(packets[contract].premium) + _money(amount))
        populations[contract].append(persons.replace(',', ''))
    totals = [match[1] for line in compact_lines if (match := re.fullmatch(r'Total (\$[\d,]+\.\d{2})', line))]
    if (len(packets) < 2 or len(totals) != 1
            or sum(Decimal(p.premium) for p in packets.values()) != _money(totals[0])):
        return []
    for contract, values in populations.items():
        # Even equal benefit counts can describe overlapping populations. One
        # row has a literal population; several rows have no printed total.
        packets[contract].persons = values[0] if len(values) == 1 else None
    payment_pages = [(page, text) for page, text in pages if 'Insurer paid the following compensation during the Plan/Policy Year' in re.sub(r'\s+', ' ', text)]
    if not payment_pages:
        return []
    for source_page, payment_text in payment_pages:
        lines = [line for line in payment_text.splitlines() if line.strip()]
        starts = [i for i, line in enumerate(lines) if re.search(r'Producer\s+and\s+Address', line)
            and re.search(r'Code\s+Number', re.sub(r'\s+', ' ', ' '.join(lines[max(0, i-1):i+2])))]
        if not starts:
            return []
        for start in starts:
            end = next((i for i in range(start + 1, len(lines)) if re.match(r'^\s*Total\s+\$', lines[i])), None)
            if end is None:
                return []
            header = lines[start - 1] if start else ''
            org_x, policy_x = header.find('Org'), header.find('Policy')
            if org_x < 0 or policy_x <= org_x:
                return []
            block = lines[start + 1:end]
            left = [line[:org_x].strip() for line in block if line[:org_x].strip()]
            address_start = next((i for i, value in enumerate(left) if re.match(r'\d|P\.?\s*O\.?\s+BOX', value, re.I)), None)
            if not left or address_start is None or address_start == 0:
                return []
            name = re.sub(r'\s+', ' ', ' '.join(left[:address_start]))
            address = [re.sub(r'\s+', ' ', value) for value in left[address_start:]]
            city_match = re.fullmatch(r'(.+?),?\s+([A-Z]{2})\s+(\d{5}(?:-\d{4})?)', address[-1])
            if not city_match:
                return []
            matches = []
            for line in block:
                match = re.search(r'(?<!\S)([A-Z0-9-]+) (\$[\d,]+\.\d{2}) (\$[\d,]+\.\d{2}) (\$[\d,]+\.\d{2}) (\$[\d,]+\.\d{2})$', re.sub(r'\s+', ' ', line).strip())
                if not match:
                    continue
                reference, commission, fees, bonus, other = match.groups()
                candidates = [key for key in packets if key == reference]
                if not candidates and re.fullmatch(r'\d+-[A-Z]{3}', reference):
                    stem = reference.split('-')[0]
                    candidates = [key for key in packets if re.fullmatch(re.escape(stem) + r'[A-Z]', key)]
                if len(candidates) != 1:
                    return []
                contract = candidates[0]
                org = line[org_x:policy_x].strip()
                row = ScheduleABrokerRow(name=name, address_line_1=address[0],
                    address_line_2=' '.join(address[1:-1]) or None, city=city_match[1].rstrip(','),
                    state=city_match[2], zip_code=city_match[3], organization_code=org if org.isdigit() else None,
                    commission_total=str(_money(commission)), fee_total=str(_money(fees) + _money(bonus) + _money(other)),
                    purpose='COMMISSIONS AND FEES', source_page=source_page,
                    commission_source_text=line, fee_source_text=line, confidence=.9)
                packets[contract].brokers.append(row)
                matches.append([_money(value) for value in (commission, fees, bonus, other)])
            printed = re.findall(r'\$[\d,]+\.\d{2}', lines[end])
            if len(printed) != 4 or not matches or any(sum(row[i] for row in matches) != _money(printed[i]) for i in range(4)):
                return []
    return list(packets.values())


def corroborated_contract_packets(primary, independent):
    first, second = contract_packets(primary), contract_packets(independent)
    if first and not second and len(independent) == 1:
        second = _vision_table(*independent[0], payment_selection=first)
    # Native readers can wrap whitespace differently. Compare selections and
    # all payment/recipient values; quotes themselves need not wrap identically.
    def selection(packets):
        return [(p.contract, p.pages, p.carrier, p.ein, p.naic, p.begin, p.end, p.premium, p.persons,
            [b.model_dump(exclude={'fee_source_text', 'commission_source_text'}) for b in p.brokers]) for p in packets]
    return first if first and selection(first) == selection(second) else []


def select_contract_packet(result, packet, rules, physical_pages):
    from app.services.source_role_recovery import CARRIER, EIN, NAIC, CONTRACT, BEGIN, END, PERSONS
    values = {CARRIER: packet.carrier, EIN: packet.ein, NAIC: packet.naic, CONTRACT: packet.contract,
        BEGIN: packet.begin, END: packet.end,
        'schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier': packet.premium}
    if packet.persons is not None:
        values[PERSONS] = packet.persons
    by_key = {rule.key: rule for rule in rules}
    # The unscoped local extraction may contain synthetic identifiers and
    # combined amounts. None are carried into a contract-table child.
    page = physical_pages.index(packet.pages[0]) + 1
    result.fields = [NormalizedExtractionField(field_name=by_key[key].label, value=value,
        page=page, source_text=packet.source_text, confidence=.9) for key, value in values.items() if key in by_key]
    result.schedule_a_broker_rows = [row.model_copy(deep=True, update={
        'source_page': physical_pages.index(row.source_page) + 1}) for row in packet.brokers]
    result.schedule_a_broker_roster = None
    result.schedule_a_worksheet_summaries = []
    result.classification_signals = []
    result.raw = {**(result.raw or {}), 'contract_table_selection': {
        'version': 'contract-table-selection-v1', 'contract': packet.contract, 'pages': list(packet.pages)}}
    result.raw['unscoped_semantic_resolution'] = result.raw.get('semantic_resolution')
    result.raw['semantic_resolution'] = {'group_count': 1, 'ambiguities': [],
        'selected_contract': packet.contract, 'selection': 'corroborated contract column'}
    return result
