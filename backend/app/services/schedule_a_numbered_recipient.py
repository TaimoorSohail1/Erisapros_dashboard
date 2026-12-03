"""Closed single-recipient Schedule A blocks with explicit numbered roles."""
import re
from decimal import Decimal

from app.services.schedule_a_native_brokers import _row, _amount, mark_closed_roster, mark_section_totals
from app.models import SourceEvidence

MONEY = r'\$\s*([\d,]+\.\d{2})'


def numbered_recipient(pages):
    if sum(len(re.findall(r'(?im)^\s*(?:Part\s+I,\s*)?3[.\s]+Persons\s+receiving\s+commissions\b',text)) for _,text in pages)>1:
        from app.services.schedule_a_repeated_recipient_letters import repeated_recipient_letters
        return repeated_recipient_letters(pages)
    return _single_numbered_recipient(pages)


def _single_numbered_recipient(pages,*,reconcile=True):
    joined = '\n'.join(text for _, text in pages)
    # Unclassified disclosures, repeated schedules, and combined-category
    # statements need their own readers and cannot certify this closed block.
    if re.search(r'Schedule\s+C\b|\bbonus\b|additional\s+compensation|commission\s*/\s*fees\s+paid', joined, re.I):
        return []
    heading = re.compile(r'(?im)^\s*(?:Part\s+I,\s*)?3[.\s]+(?:Persons\s+(?:receiving|Receiving)\s+commissions|Persons\s+Receiving\s+Commissions)\b')
    starts = [(page, text, match) for page, text in pages for match in heading.finditer(text)]
    if len(starts) != 1:
        return []
    page, text, start = starts[0]
    body = re.split(r'\bPart\s+III\b', text[start.end():], maxsplit=1, flags=re.I)[0]
    lines = body.splitlines()
    name_pattern = re.compile(r'^\s*(?:3\.\s*)?\(?a[.)]\s+(?:Name\s+and\s+Address\s+of\s+(?:the\s+)?Agent\s*,\s*Broker\s*,\s*or|Persons\s+receiving\s+commissions)\s{2,}(\S.*)$', re.I)
    matches = [(i, match) for i, line in enumerate(lines) if (match := name_pattern.match(line))]
    if len(matches) != 1:
        return []
    index, name = matches[0]
    column = name.start(1)
    commission_pattern = re.compile(r'^\s*(?:3\.\s*)?\(?b[.)]\s+(?:Amount\s+of\s+|Sales\s+and\s+base\s+)?commissions\s+paid\s*:?\s*' + MONEY + r'\s*$', re.I)
    commission = [(i, m) for i, line in enumerate(lines) if (m := commission_pattern.match(line))]
    fee_label = re.compile(r'^\s*(?:3\.\s*)?\(?c[.)]\s+Fees\s+Paid\b', re.I)
    fees = [(i, line) for i, line in enumerate(lines) if fee_label.match(line)]
    code = re.findall(r'(?im)^\s*(?:3\.\s*)?\(?e[.)]\s+Organi[sz]ation(?:al)?\s+Code\s*:?\s+(0?\d)\s*$', body)
    if len(commission) != 1 or len(fees) != 1 or len(code) != 1:
        return []
    commission_index, commission_match = commission[0]
    fee_index, fee_line = fees[0]
    if not index < commission_index < fee_index:
        return []
    fee_cells = re.findall(MONEY, fee_line)
    if not fee_cells and fee_index + 1 < len(lines):
        following = next((line for line in lines[fee_index + 1:] if line.strip()), '')
        fee_cells = re.findall(MONEY, following)
    amounts = re.findall(MONEY, body)
    if len(fee_cells) != 1 or len(amounts) != 2:
        return []
    address = []
    for line in lines[index + 1:commission_index]:
        gaps = [m for m in re.finditer(r'\s{2,}', line) if abs(m.end() - column) <= 4]
        if gaps:
            cell = line[min(gaps, key=lambda m: abs(m.end() - column)).end():].strip()
            if cell:
                address.append(re.sub(r'\s+', ' ', cell))
    row = _row(re.sub(r'\s+', ' ', name[1].strip()), address, _amount(commission_match[1]), _amount(fee_cells[0]), page,
        body.strip(), provider='Explicit numbered recipient and separate payment labels')
    if row is None:
        return []
    row.organization_code = code[0]
    row.organization_code_defaulted = False
    header = text[:start.start()]
    totals = [re.findall(pattern + r'\s*:?\s*' + MONEY, header, re.I) for pattern in
        [r'Total\s+Amount\s+of\s+Commissions\s+Paid', r'(?:Total\s+)?Amount\s+of\s+Fees\s+Paid']]
    if any(len(values) != 1 for values in totals):
        return []
    if not reconcile:
        return row,tuple(_amount(values[0]) for values in totals),header
    if (Decimal(_amount(totals[0][0])) != Decimal(row.commission_total)
            or Decimal(_amount(totals[1][0])) != Decimal(row.fee_total)):
        return []
    mark_section_totals([row], totals[0][0], totals[1][0], [SourceEvidence(page=page, source_text=header)])
    mark_closed_roster([row], 'One numbered recipient block accounts for both category totals and every payment cell.')
    return [row]
