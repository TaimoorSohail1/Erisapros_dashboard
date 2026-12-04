"""Close native service-organization payments and their premium-detail pages.

Group suffixes and active-employee counts are not master contracts or ending
covered lives. This reader proves only recipient-owned payment cells.
"""
from collections import Counter
from decimal import Decimal
from io import BytesIO
import re

from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_native_brokers import mark_closed_roster
from app.services.schedule_a_statement_evidence import statement_broker_rows

AMOUNT = r'-?\d[\d,]*\.\d{2}'
CASH = re.compile(r'\$\s*(' + AMOUNT + r')(?![\d.])')
ANY_CASH = re.compile(r'\$\s*(-?\d[\d,]*(?:\.\d+)?)')
DECIMAL = re.compile(r'(?<![\d.])-?\d[\d,]*\.\d{2}(?![\d.])')
FOOTER = ('If you have any questions regarding information contained in this document, '
          'please contact your Health Net Sales Representative')
INTRO = r'The following information is for (?:the U\.S\. Department of Labor )?form 5500, Schedule A'


def _flat(text):
    return re.sub(r'\s+', ' ', text).strip()


def _money(value):
    return Decimal(value.replace(',', '').replace(' ', ''))


def closed_health_net_rows(pages):
    if not pages or [n for n, _ in pages] != list(range(1, len(pages)+1)) or len(pages) not in {1, 2}:
        return []
    text = '\n'.join(t for _, t in pages)
    first = _flat(pages[0][1])
    if re.search(r'\bSchedule\s+C\b', text, re.I) or len(re.findall(INTRO, _flat(text), re.I)) != 1:
        return []
    identity = re.findall(r'Name of Service Organization:\s*Health Net\s*Tax ID #:\s*(\d{2}-\d{7})', first, re.I)
    if len(identity) != 1 or len(set(re.findall(r'\b\d{2}-\d{7}\b', text))) != 1:
        return []
    premium = re.search(r'Premiums received by Health Net\s+Premiums for period indicated above\s+'
        r'Premiums Received:\s*\$\s*(' + AMOUNT + r')\s*\(excludes COBRA premiums\)', first, re.I)
    start = re.search(r'Commission and bonus amounts paid to broker\(s\)', first, re.I)
    if not premium or not start or premium.end() >= start.start():
        return []
    if first[premium.end():start.start()].strip():
        return []
    prefix = first[:premium.start()]
    if (ANY_CASH.search(prefix) or DECIMAL.search(prefix)
            or not re.search(r'Benefits and Coverage\s+Benefit\s*Active Employees', prefix, re.I)
            or not re.search(r'Data for Period', prefix, re.I)):
        return []
    # One labelled footer must consume the end of the payment section. Extra
    # recipients, categories or notes after it cannot silently disappear.
    tail = first[start.end():]
    bonus = re.findall(r'Bonuses and miscellaneous compensation paid to broker for period indicated above\s*\$\s*(' + AMOUNT + r')', tail, re.I)
    total = re.findall(r'Total Compensation Paid to Brokers for period indicated above\s*\$\s*(' + AMOUNT + r')', tail, re.I)
    if len(bonus) != 1 or len(total) != 1 or not re.search(
            r'Total Compensation Paid to Brokers for period indicated above\s*\$\s*' + AMOUNT + r'\s*' + re.escape(FOOTER) + r'$', tail, re.I):
        return []
    bonus_end = re.search(r'Bonuses and miscellaneous compensation paid to broker for period indicated above\s*\$\s*' + AMOUNT, tail, re.I)
    total_start = re.search(r'Total Compensation Paid to Brokers', tail, re.I)
    if not bonus_end or not total_start or tail[bonus_end.end():total_start.start()].strip():
        return []
    # The generic bounded reader rejects leftover recipient text and a shared
    # nonzero bonus with more than one recipient. Retain physical line breaks.
    rows = statement_broker_rows([pages[0]])
    if not rows:
        return []
    expected = [premium[1], *[r.commission_total for r in rows], bonus[0], total[0]]
    if _money(premium[1]) < 0 or _money(bonus[0]) < 0 or any(_money(r.commission_total) < 0 for r in rows):
        return []
    if len(pages) == 2:
        lines = [_flat(line) for line in pages[1][1].splitlines() if line.strip()]
        if len(lines) < 5 or lines[0] != 'Detail of premiums received' or lines[-1] != FOOTER:
            return []
        compact = lambda value: re.sub(r'\s+', '', value).casefold()
        if compact(lines[1]) not in {'groupsuffixmedicaldentalvisionlifepremiumspaid', 'groupsuffixlifemedicaldentalvisionpremiumspaid'}:
            return []
        detail_total = re.fullmatch(r'Total for period indicated above\s*\$\s*(' + AMOUNT + r')', lines[-2], re.I)
        if not detail_total or _money(detail_total[1]) != _money(premium[1]):
            return []
        detail = []
        suffixes = set()
        for line in lines[2:-2]:
            match = re.fullmatch(r'([A-Z0-9]{4,12}\*?)\s+([\d \t]+)\s+\$\s*(' + AMOUNT + r')', line)
            if not match or match[1] in suffixes or _money(match[3]) < 0:
                return []
            suffixes.add(match[1]); detail.append(match[3])
        if not detail or sum(map(_money, detail), Decimal(0)) != _money(premium[1]):
            return []
        expected.extend([*detail, detail_total[1]])
    # Include premium summaries/detail and the compensation subtotal in the
    # physical inventory, but none is another broker payment component.
    values = lambda items: Counter(_money(v) for v in items)
    if (values(ANY_CASH.findall(text)) != values(expected)
            or values(CASH.findall(text)) != values(expected)
            or values(DECIMAL.findall(text)) != values(expected)):
        return []
    return mark_closed_roster(apply_payment_policy(rows),
        'Every named recipient commission and separately labelled bonus cell reconciles to the compensation total; all premium summaries and detail amounts are separately accounted for.')


def corroborated_health_net_statement(content, pages, coverage):
    rows = closed_health_net_rows(pages)
    if not rows:
        return [], None
    import pdfplumber
    from app.services.schedule_a_closed_source import _corroborate_numbered_words
    with pdfplumber.open(BytesIO(content)) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            words = page.extract_words(x_tolerance=1, y_tolerance=2)
            labels = [w for w in words if w['text'].casefold() == ('benefits' if number == 1 else 'detail')]
            if not labels or any(image['bottom'] > min(w['top'] for w in labels) for image in page.images):
                return [], None
    return _corroborate_numbered_words(content, rows, coverage, reader=closed_health_net_rows)
