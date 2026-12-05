"""Close a complete Allied monthly commission ledger, including cached formulas.

Unknown cells, payment dates, formula results or payment categories remain held.
This reader never uses a filename, current FTW amount or rounded monthly sum.
"""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import hashlib
from io import BytesIO
import json
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile, BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel

NS = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
MONEY_FORMAT = r'_("$"* #,##0.00_);_("$"* \(#,##0.00\);_("$"* "-"??_);_(@_)'


def allied_ledger(content):
    """Return the same source-bound proof contract as closed_workbook_roster."""
    book = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or sum(i.file_size for i in archive.infolist()) > 64 * 1024 * 1024:
                return None
            allowed = {'[Content_Types].xml', '_rels/.rels', 'xl/workbook.xml', 'xl/_rels/workbook.xml.rels',
                'xl/worksheets/sheet1.xml', 'xl/theme/theme1.xml', 'xl/styles.xml', 'xl/sharedStrings.xml',
                'xl/worksheets/_rels/sheet1.xml.rels', 'xl/printerSettings/printerSettings1.bin',
                'xl/calcChain.xml', 'docProps/core.xml', 'docProps/app.xml'}
            if set(names) - allowed:
                return None
            for name in names:
                if name.endswith('.rels') and any(r.get('TargetMode') == 'External' for r in ET.fromstring(archive.read(name))):
                    return None
            shared = []
            if 'xl/sharedStrings.xml' in names:
                strings = ET.fromstring(archive.read('xl/sharedStrings.xml'))
                if strings.findall('.//x:strike', NS): return None
                shared = [''.join(n.itertext()) for n in strings.findall('x:si', NS)]
            sheet_xml = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            if any(n.tag.rsplit('}', 1)[-1] in {'conditionalFormatting', 'autoFilter', 'extLst'} for n in sheet_xml.iter()):
                return None
            if any(n.get('hidden') in {'1', 'true'} for n in sheet_xml.iter()):
                return None
            if any(n.text and n.text.strip() for n in sheet_xml.findall('x:headerFooter/*', NS)):
                return None
            raw = {}; formulas = {}
            for cell in sheet_xml.findall('x:sheetData/x:row/x:c', NS):
                address = cell.get('r'); value = cell.findtext('x:v', namespaces=NS); kind = cell.get('t')
                formula = cell.findtext('x:f', namespaces=NS)
                if formula is not None:
                    if value is None: return None
                    formulas[address] = '=' + formula
                if kind in {'b', 'e'}: return None
                if kind == 's': value = shared[int(value)]
                elif kind == 'inlineStr':
                    inline = cell.find('x:is', NS)
                    value = ''.join(inline.itertext()) if inline is not None else None
                if value is not None:
                    if address in raw: return None
                    raw[address] = value
        book = load_workbook(BytesIO(content), data_only=True)
        if len(book.sheetnames) != 1 or book.active.sheet_state != 'visible': return None
        sheet = book.active
        if sheet.max_row > 51 or sheet.max_column > 9: return None
        values = {c.coordinate: c.value for row in sheet for c in row if c.value is not None}
        if values.keys() != raw.keys(): return None
        for address, value in values.items():
            cell = sheet[address]
            if cell.font.strike or cell.font.color and cell.font.color.type == 'rgb' and cell.font.color.rgb[-6:] == 'FFFFFF':
                return None
            if isinstance(value, datetime):
                if from_excel(float(raw[address]), book.epoch) != value: return None
            elif isinstance(value, bool): return None
            elif isinstance(value, (int, float, Decimal)):
                if not Decimal(str(value)).is_finite() or float(raw[address]) != float(value): return None
            elif value != raw[address]: return None
        labels = {'A1': 'Allied Administrators', 'G1': "preparer's initials", 'G2': 'date prepared',
            'A6': 'Group #', 'A7': 'Broker:', 'A8': 'TIN:', 'A10': 'For the Period of',
            'A12': 'Premium', 'C12': 'Premium', 'E12': 'Commission', 'G12': 'Commission', 'I12': 'Date of',
            'A13': 'Payment', 'C13': 'Received', 'E13': 'Paid', 'G13': 'Month', 'I13': 'Comm.',
            'A14': 'Date', 'I14': 'Check', 'A42': 'Total Amount Paid'}
        if any(str(values.get(k, '')).strip() != label for k, label in labels.items()): return None
        fixed = set(labels) | {'A2', 'A3', 'I1', 'I2', 'B6', 'B7', 'B8', 'B9', 'C10', 'C42', 'E42', 'A44', 'A46', 'C47', 'A49'}
        rows = range(17, 40, 2)
        if set(values) - fixed - {f'{c}{r}' for r in rows for c in 'ACEGI'}: return None
        if str(values.get('B9', '')).strip(): return None
        if not re.fullmatch(r'[A-Za-z ]{1,10}', str(values.get('I1', ''))) or not isinstance(values.get('I2'), datetime): return None
        if not all(isinstance(values.get(k), str) and values[k].strip() for k in ['A2', 'A3', 'B7']): return None
        group = re.fullmatch(r'([A-Za-z0-9]+)\s+(.+)', str(values.get('B6', '')).strip())
        if not group or not re.fullmatch(r'\d{2}-\d{7}', str(values.get('B8', '')).strip()): return None
        period = re.fullmatch(r'(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})', str(values.get('C10', '')).strip())
        if not period: return None
        start, end = (datetime.strptime(v, '%m/%d/%Y') for v in period.groups())
        if start != datetime(start.year, 1, 1) or end != datetime(start.year, 12, 31) or values['I2'] < end: return None
        for key, date, extra in [('A44', start, r'\d+ EE'), ('A46', end, r'\d+ EE \+ \d+ DP')]:
            if not re.fullmatch('Total employees as of ' + date.strftime('%m-%d-%y') + ' = ' + extra, str(values.get(key, ''))): return None
        if not re.fullmatch(r'\(Cobra participants = \d+ EE \+ \d+ DP included above\)', str(values.get('C47', ''))): return None
        carrier = re.fullmatch(r'(.+) - TIN:\s*(\d{2}-\d{7})', str(values.get('A49', '')))
        if not carrier: return None
        expected_formulas = {f'E{r}': f'=+C{r}*0.1' for r in rows}
        expected_formulas.update({'C42': '=SUM(C17:C40)', 'E42': '=SUM(E16:E40)'})
        if formulas != expected_formulas: return None
        premiums = []; commissions = []
        for month, row in enumerate(rows, 1):
            paid, due, check = (values.get(f'{c}{row}') for c in 'AGI')
            next_month = datetime(start.year + (month == 12), month % 12 + 1, 1)
            if (not isinstance(paid, datetime) or paid.year != start.year or paid.month != month
                    or due != next_month or check != next_month.replace(day=15)): return None
            for col in 'CE':
                if sheet[f'{col}{row}'].number_format != MONEY_FORMAT: return None
            premium = Decimal(raw[f'C{row}']); commission = Decimal(raw[f'E{row}'])
            if (not premium.is_finite() or premium < 0 or premium != premium.quantize(Decimal('.01'))
                    or abs(commission - premium * Decimal('.1')) > Decimal('.00000001')): return None
            premiums.append(premium); commissions.append(premium * Decimal('.1'))
        for key, expected in [('C42', sum(premiums)), ('E42', sum(commissions))]:
            cached = Decimal(raw[key])
            if (sheet[key].number_format != MONEY_FORMAT or abs(cached - expected) > Decimal('.00000001')
                    or cached.quantize(Decimal('.01'), rounding=ROUND_HALF_UP) != expected.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)): return None
        total = str(sum(commissions).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))
        from app.services.schedule_a_native_brokers import _row, mark_closed_roster, SECTION_TOTALS
        from app.services.schedule_a_broker_roster import _fingerprint
        from app.services.schedule_a_closed_source import ClosedSourceProof
        from app.models import ExtractionValidationResult
        text = '\n'.join(f'{k}: {v}' for k, v in sorted(values.items()))
        broker = _row(values['B7'].strip(), [], total, '0', 1, text, provider='Complete native Allied ledger and independent formula/cache verification')
        if broker is None: return None
        broker.fee_rows = []; broker.fee_source_text = 'No fees disclosed in this complete commission-only monthly ledger.'
        broker.validation_results.append(ExtractionValidationResult(validator=SECTION_TOTALS, status='PASS', normalized_value=total + ':0',
            reason='Every monthly formula and both source aggregate caches agree. The explicit two-decimal aggregate display controls precision; no fee category is disclosed in the complete ledger.'))
        mark_closed_roster([broker], 'Every populated cell is accounted for in the complete, one-broker commission ledger; no additional payment category is present.')
        sha = hashlib.sha256(content).hexdigest()
        coverage = {'source_sha256': sha, 'page_count': 1, 'pages': [{'page': 1, 'readable': True, 'text_sha256': hashlib.sha256(text.encode()).hexdigest()}],
            'source_period': list(period.groups()), 'carrier_ein': carrier[2], 'carrier_name': carrier[1],
            'premium_received': str(sum(premiums).quantize(Decimal('.01'))), 'group': group[1], 'complete_ledger': True}
        proof = ClosedSourceProof(sha, _fingerprint([broker]), hashlib.sha256(json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
        return group[1], [broker], proof, coverage
    except (OSError, ValueError, TypeError, KeyError, IndexError, ET.ParseError, BadZipFile, ArithmeticError):
        return None
    finally:
        if book is not None: book.close()


def missing_ledger_scalar_updates(fields, coverage):
    """Recover only explicit empty roles; the reporting period is not a policy period."""
    from app.models import DocumentType, ExtractedFieldStatus, ExtractionValidationResult, FormType
    from app.services.schedule_a_source_verification import _reviewer_owned
    roles = {
        'schedule_a_part_i_1a_name_of_insurance_company': ('carrier_name', 'A49: carrier preceding TIN'),
        'schedule_a_part_i_1b_insurance_carrier_ein': ('carrier_ein', 'A49: carrier TIN'),
        'schedule_a_part_i_1d_contract_policy_number': ('group', 'B6: Group #'),
        'schedule_a_part_iii_9a_premiums_1_amount_received': ('premium_received', 'C42: Total Amount Paid / Premium Received'),
    }
    updates = []
    for field in fields:
        if (field.mapped_rule_key not in roles or field.form_type != FormType.SCHEDULE_A
                or field.source_document_type != DocumentType.SCHEDULE_A or _reviewer_owned(field)
                or field.value.strip() or field.proposed_value.strip()
                or field.status != ExtractedFieldStatus.MISSING
                or sum(f.mapped_rule_key == field.mapped_rule_key for f in fields) != 1): continue
        role, label = roles[field.mapped_rule_key]; value = coverage[role]
        validations = list(field.validation_results)
        validations.append(ExtractionValidationResult(validator='complete_allied_ledger_role', status='PASS',
            reason='Complete source ledger, native OOXML cells and workbook values agree on this explicit role.',
            normalized_value=json.dumps({'source_sha256': coverage['source_sha256'], 'cell_role': label, 'value': value}, sort_keys=True)))
        blocked = any(v.status == 'ERROR' for v in validations)
        updates.append((field, field.model_copy(update={'value': value, 'proposed_value': '' if blocked else value,
            'source_text': label + ': ' + value, 'page': 1, 'confidence': .99, 'validation_results': validations,
            'status': ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason': field.status_reason if blocked else 'Recovered an explicit role from the complete original Allied ledger.',
            'updated_at': datetime.utcnow()}, deep=True)))
    return updates
