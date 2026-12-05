"""Close Principal's native worksheet using every physical recipient cell.

The public guidance page uses five zero-width Symbol bullets. Its entire
decoded text must agree independently and match the known public letter;
policy and payment pages still require full character-coordinate agreement.
"""
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import hashlib
import json
import re

from pypdf.errors import PdfReadError
from app.models import ScheduleABrokerPaymentComponent
from app.services.schedule_a_native_brokers import _row, mark_closed_roster, mark_section_totals
from app.services.schedule_a_parallel_category_tables import _amount, _flat, _key, _require

PUBLIC_PATH = Path(__file__).with_name('schedule_a_principal_public.json')
PUBLIC = json.loads(PUBLIC_PATH.read_text(encoding='utf-8')) if PUBLIC_PATH.exists() else {}
LOGO = (450, 133, 'd4b9062832f1cb54ca736f67eb4dec7bbad83a0ccf7e66c3ffcacffffea2519d')
DATE = r'[A-Z][a-z]+ \d{2}, \d{4}'
HEADINGS = ['(a) Name & Address of Agents or Brokers to whom Commissions or Fees Paid',
    '(b) Amount of Commissions Paid', 'Fees Paid (c) Amount / (d) Purpose', '(e) Org Code']


def primary_roles(outside, identity, population):
    _require(len(identity) == 1 and len(identity[0]) == 3, 'Unknown insurer grid')
    _require(identity[0][0] == '(a) Name of Insurance Carrier Principal Life Insurance Company', 'Unclear insurer role')
    _require(re.fullmatch(r'\(b\) EIN \d{2}-\d{7}', identity[0][1])
        and re.fullmatch(r'\(c\) NAIC Code \d{5}', identity[0][2]), 'Invalid insurer identifiers')
    _require(len(population) == 3 and all(len(r) == 5 for r in population), 'Unknown population grid')
    _require(population[0][0] == '(d) Contract or ID Number' and population[0][2] ==
        'Approximate Number of\nPersons Covered at End\nof Policy Year'
        and [r[3] for r in population] == ['Total (e)', 'Employees', 'Dependents']
        and population[1][:3] == ['Combined Numbers', '', None] and population[2][:3] == ['', '', None], 'Competing coverage roles')
    contract = population[0][1]
    _require(re.fullmatch(r'[A-Z0-9-]{1,40}', contract)
        and all(re.fullmatch(r'\d+', r[4]) for r in population), 'Unclear policy or population')
    _require(int(population[0][4]) == int(population[1][4]) + int(population[2][4]), 'Population does not reconcile')
    match = re.match(r'Contract # (\S+) Name of Plan (.+?) Principal Life Insurance Company Data Period ('+DATE+r') to ('+DATE+r') ', outside)
    _require(match and match[1] == contract, 'Competing primary contracts')
    start, end = match[3], match[4]
    _require(datetime.strptime(start, '%B %d, %Y') <= datetime.strptime(end, '%B %d, %Y'), 'Reversed policy period')
    _require('Policy or Contract Year From ( f) '+start+' To ( g) '+end in outside, 'Printed policy periods disagree')
    canonical = outside
    for value, placeholder, count in [(contract, '{CONTRACT}', 1), (match[2], '{SPONSOR}', 2),
            (start, '{START}', 2), (end, '{END}', 2)]:
        _require(canonical.count(value) == count, 'Unclear primary role boundary')
        canonical = canonical.replace(value, placeholder)
    prepared = re.search(r'Prepared on ('+DATE+r') CC: ([A-Za-z .,-]{2,100}) \| \{SPONSOR\}', canonical)
    _require(prepared, 'Unclear preparation role')
    datetime.strptime(prepared[1], '%B %d, %Y')
    canonical = canonical.replace(prepared[0], 'Prepared on {PREPARED} CC: {CONTACT} | {SPONSOR}')
    contact = re.search(r'Questions\? Contact ([A-Za-z -]{2,100}) at ([A-Za-z .-]+@principal\.com) CC ([A-Za-z ,.&-]{2,120}) Customer Confidential$', canonical)
    _require(contact, 'Unaccounted contact continuation')
    canonical = canonical.replace(contact[0], 'Questions? Contact {REPRESENTATIVE} at {EMAIL} CC {BROKER_COPY} Customer Confidential')
    premium = re.search(r'\(a\) Total Premiums Paid to Carrier ([\d,]+(?:\.\d{2})?) Prepared on', canonical)
    _require(premium, 'Unclear premium role')
    _amount(premium[1])
    canonical = canonical.replace(premium[0], '(a) Total Premiums Paid to Carrier {PREMIUM} Prepared on')
    return canonical


def recipient_grid(values):
    _require(len(values) >= 2 and all(len(r) == 4 for r in values)
        and list(map(_flat, values[0])) == HEADINGS, 'Incomplete recipient grid')
    rows = []
    for number, cells in enumerate(values[1:], 1):
        name_lines = str(cells[0] or '').splitlines()
        _require(len(name_lines) == 3 and all(line.strip() for line in name_lines), 'Incomplete recipient identity')
        commission = _amount(_flat(cells[1]))
        fee = _flat(cells[2]); components = []
        if fee:
            match = re.fullmatch(r'([\d,]+(?:\.\d{2})?) (\*?Bonus|Fees|Administrative fees|Additional compensation)', fee, re.I)
            _require(match, 'Unclassified recipient fee')
            fees = _amount(match[1]); label = match[2].lstrip('*')
        else:
            # A physical blank is zero only inside the independently decoded
            # complete grid, with both printed category totals reconciled.
            fees, label = Decimal(0), 'Fees'
        code = _flat(cells[3])
        _require(re.fullmatch(r'0?3 - Ins Agent Or Broker', code), 'Unknown organization code')
        row = _row(name_lines[0], name_lines[1:], format(commission, '.2f'), format(fees, '.2f'), 3,
            json.dumps(cells), provider='Independent complete Principal recipient cells')
        _require(row and row.city and row.state and row.zip_code, 'Incomplete recipient address')
        row.organization_code = '3'; row.organization_code_defaulted = False
        for category, value in [('Commissions', commission), (label, fees)]:
            components.append(ScheduleABrokerPaymentComponent(component_id=f'page-3-recipient-{number}-{category}',
                source_label=category, amount=format(value, '.2f'), source_page=3, source_text=json.dumps(cells)))
        row.payment_components = components; rows.append(row)
    _require(len({(r.name, r.address_line_1, r.city, r.zip_code) for r in rows}) == len(rows), 'Duplicate recipient block')
    return rows


def packet_words_agree(physical, independent):
    from app.services.schedule_a_native_word_geometry import character_geometry_agrees
    for index, page in enumerate(physical):
        tp = independent[index].get_textpage()
        try:
            if index == 1:
                _require(_key(page.extract_text()) == _key(tp.get_text_range()), 'Public guidance text disagrees')
                zero = [c for c in page.chars if c['x0'] == c['x1']]
                _require(len(zero) == 5 and all(c['text'] == '\u00b7' and c['fontname'] == 'Symbol'
                    and abs(c['size'] - 10) < .001 and abs(c['x0'] - 54) < .001 for c in zero), 'Unknown zero-width content')
                _require([round(c['top'], 2) for c in zero] == [446.48, 470.48, 494.48, 542.48, 566.48], 'Public bullet positions changed')
            else:
                _require(character_geometry_agrees(page, tp, page.height), 'Independent source glyphs disagree')
        finally:
            tp.close()


def corroborated_principal_packet(content, pages, coverage):
    if len(pages) != 3 or 'Principal Life Insurance Company' not in pages[-1][1] or 'Section 3: Persons receiving commissions and fees' not in pages[-1][1]:
        return [], None
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK, ClosedSourceProof
        from app.services.schedule_a_parallel_packet import _outside_words, _read_cells
        from app.services.schedule_a_broker_roster import _fingerprint
        _require([n for n, _ in pages] == [1, 2, 3] and coverage.get('page_count') == 3
            and len(coverage.get('pages', [])) == 3 and all(p.get('readable') for p in coverage['pages']), 'Incomplete packet coverage')
        native = PdfReader(BytesIO(content)); root = native.trailer['/Root']
        _require(len(native.pages) == 3 and not root.get('/AcroForm') and not root.get('/OCProperties')
            and not (root.get('/Names') or {}).get('/EmbeddedFiles'), 'Unaccounted embedded content')
        for page in native.pages:
            _require(not page.get('/Annots') and len(list(page.images)) == 1, 'Unaccounted annotation or image')
            for image in page.images:
                rgb = image.image.convert('RGB')
                _require((*rgb.size, hashlib.sha256(rgb.tobytes()).hexdigest()) == LOGO, 'Unknown image')
        with _PDFIUM_LOCK, pdfplumber.open(BytesIO(content)) as doc, pdfium.PdfDocument(content) as independent:
            _require(len(doc.pages) == len(independent) == 3, 'Page count changed')
            packet_words_agree(doc.pages, independent)
            tables = [p.find_tables() for p in doc.pages]
            _require(list(map(len, tables)) == [0, 0, 4], 'Unaccounted table')
            _require(all(len(p.images) == 1 and 430 < p.images[0]['x0'] < p.images[0]['x1'] < 590
                and 20 < p.images[0]['top'] < p.images[0]['bottom'] < 80 for p in doc.pages), 'Unknown image placement')
            covers = [_flat(p.extract_text()) for p in doc.pages[:2]]
            _require(covers[1] == PUBLIC.get('guidance'), 'Unaccounted public guidance')
            cover = re.fullmatch(re.escape(PUBLIC.get('cover_prefix', '\x00')) + r' ([A-Za-z ,.&-]{2,120}) (\d[A-Za-z0-9 .#/-]{2,120}) ([A-Za-z ,.-]{2,80} [A-Z]{2} \d{5}(?:-\d{4})?)', covers[0])
            _require(cover, 'Unaccounted cover role')
            values = [t.extract() for t in tables[2]]
            outside = _outside_words(doc.pages[2], tables[2])
            _require(primary_roles(outside, values[0], values[1]) == PUBLIC.get('worksheet'), 'Unaccounted worksheet text')
            summary = values[2]
            _require(len(summary) == 2 and summary[0] == ['', '(a) Commissions Paid', '(b) Fees Paid']
                and summary[1][0] == 'Total (from below)' and len(summary[1]) == 3, 'Incomplete section totals')
            totals = tuple(_amount(v) for v in summary[1][1:])
            tp = independent[2].get_textpage()
            try:
                for table in tables[2]:
                    _read_cells(table, tp, doc.pages[2].height)
            finally:
                tp.close()
            rows = recipient_grid(values[3])
            _require(tuple(sum(Decimal(getattr(r, k)) for r in rows) for k in ['commission_total', 'fee_total']) == totals,
                'Recipient categories do not reconcile to printed totals')
        mark_section_totals(rows, *(format(v, '.2f') for v in totals), [])
        mark_closed_roster(rows, 'Complete Principal packet: every independent physical recipient/category cell agrees and both printed section totals reconcile.')
        return rows, ClosedSourceProof(hashlib.sha256(content).hexdigest(), _fingerprint(rows),
            hashlib.sha256(json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
    except (ValueError, TypeError, KeyError, IndexError, OSError, ArithmeticError, PdfReadError):
        return [], None
