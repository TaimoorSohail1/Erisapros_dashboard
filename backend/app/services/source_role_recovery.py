"""Recover literal Schedule A roles before identity matching.

Only labelled, unique source values are selected. The original selected reading
is retained in the audit; a source reading is not a reviewer approval. Workbook
years and native numeric cells are resolved before the comparison/writer paths.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
from io import BytesIO
import logging
import re
from zipfile import ZipFile

from app.models import AuditLog, ExtractedFieldStatus, FTWAutomationStatus, FormType
from app.services.source_value_formats import usable_policy_identifier

logger = logging.getLogger(__name__)
PREFIX = 'schedule_a_part_i_'
CARRIER = PREFIX + '1a_name_of_insurance_company'
EIN = PREFIX + '1b_insurance_carrier_ein'
NAIC = PREFIX + '1c_naic_code'
CONTRACT = PREFIX + '1d_contract_policy_number'
BEGIN = PREFIX + '1f_policy_year_beginning_date'
END = PREFIX + '1g_policy_year_ending_date'
PERSONS = PREFIX + '1e_persons_covered_end_of_policy_year'
PREMIUM = 'schedule_a_part_iii_9a_premiums_1_amount_received'
GENERIC_PREMIUM = 'schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier'
RETENTION = 'schedule_a_part_iii_9c_1_g_other_retention_charges'
VERSION = 'labelled-source-roles-v1'
DATE = r'\d{1,2}/\d{1,2}/\d{4}'


def _date(value):
    for fmt in ('%m/%d/%Y', '%B %d, %Y', '%b %d, %Y'):
        try:
            return datetime.strptime(str(value).strip(), fmt).strftime('%m/%d/%Y')
        except ValueError:
            pass
    return None


def _unique(observations):
    result = {}
    for key, values in observations.items():
        if len({v['value'] for v in values}) == 1:
            result[key] = values[0]
    return result


def observations_from_pages(pages):
    """Explicit labels and the primary Part I coverage grid, never captions."""
    observations = defaultdict(list)

    def add(key, value, page, quote):
        value = str(value).strip()
        if value:
            observations[key].append(dict(value=value, page=page, quote=quote.strip()))

    labels = {
        CARRIER: r'(?:Insurance Carrier(?!\s+(?:NAIC|FEIN))|Name of insurance carrier)',
        EIN: r'(?:Insurance Carrier (?:FEIN|EIN)|Contractor[’\']s Federal Tax ID|EIN)',
        NAIC: r'(?:Insurance Carrier NAIC Code|NAIC (?:Company )?Code)',
        CONTRACT: r'(?:(?:Group|Grp)\s*(?:ID|Number|#)|Customer Number|Contract\s*#|Contract Number)',
    }
    for page, text in pages:
        for line in str(text).splitlines():
            line = line.strip()
            group_number = re.search(r'(?<!\w)(?:Group|Grp)\s*#\s*:?\s*([A-Za-z0-9][A-Za-z0-9_.-]*)', line, re.I)
            if group_number and usable_policy_identifier(group_number[1]):
                add(CONTRACT, group_number[1], page, line)
            issuer_tax = re.fullmatch(r'([^:]+(?:Dental|Vision|Insurance)[^:]*)\s+-\s+(?:TIN|EIN)\s*:\s*(\d{2}-\d{7})', line, re.I)
            if issuer_tax:
                add(CARRIER, issuer_tax[1], page, line)
                add(EIN, issuer_tax[2], page, line)
            for key, label in labels.items():
                # Labels may occupy the right column beside the employer's
                # address. A bare EIN still has to begin its own source line.
                match = re.search(r'(?<!\w)(?:\(a\)\s*)?' + label + r'\s*:+\s*(.+)$', line, re.I)
                if not match:
                    continue
                if key == EIN and re.match(r'EIN\s*:', match[0], re.I) and match.start() != 0:
                    continue
                value = match[1].strip()
                if key == CONTRACT:
                    value = value.split()[0]
                    if not usable_policy_identifier(value):
                        continue
                elif key == EIN:
                    if not re.fullmatch(r'\d{2}-?\d{7}', value):
                        continue
                    digits = re.sub(r'\D', '', value)
                    value = digits[:2] + '-' + digits[2:]
                elif key == NAIC and not re.fullmatch(r'(?:0+-)?\d{5,7}', value):
                    continue
                elif key == CARRIER and (len(value) > 160 or re.search(r'\b(?:NAIC|FEIN|Group ID|Insurance Carrier)\b', value, re.I)):
                    continue
                add(key, value, page, line)
            period = re.search(r'(?:Policy or Contract Year|For the Period of)\s*:\s*(' + DATE + r')\s*[-–]\s*(' + DATE + ')', line, re.I)
            if period:
                for key, raw in zip((BEGIN, END), period.groups()):
                    value = _date(raw)
                    if value:
                        add(key, value, page, line)
        # The grid is bounded before the fees/commissions section, so appendix
        # issuer identities cannot be promoted to the primary coverage policy.
        section = re.search(r'PART I\b.*?1\.\s*Coverage Information(.*?)(?=2\.\s*Insurance fees)', text, re.I | re.S)
        if section:
            body = section[1]
            carrier = re.search(r'\(a\)\s*Name of insurance carrier\s*:\s*([^\n]+)', body, re.I)
            if carrier:
                add(CARRIER, carrier[1], page, carrier[0])
            if re.search(r'\(b\)\s*EIN.*?\(c\)\s*NAIC.*?\(d\)\s*Contract or identification number', body, re.I | re.S):
                for row in body.splitlines():
                    cells = re.search(r'(?<!\d)(\d{2}-\d{7})\s+(\d{5})\s+([A-Za-z0-9][A-Za-z0-9_.-]*)(?=\s|$)', row)
                    if cells and usable_policy_identifier(cells[3]):
                        for key, value in zip((EIN, NAIC, CONTRACT), cells.groups()):
                            add(key, value, page, row)
    return _unique(observations)


def workbook_observations(content, requested_year):
    """Use a uniquely identified report year and native cells, not display text."""
    from openpyxl import load_workbook
    with ZipFile(BytesIO(content)) as archive:
        if sum(info.file_size for info in archive.infolist()) > 64 * 1024 * 1024:
            return {}, []
    book = load_workbook(BytesIO(content), data_only=True, read_only=True)
    try:
        # Empty default worksheet tabs are not additional report years.
        sheets = [s for s in book.worksheets if any(c.value is not None for row in s.iter_rows() for c in row)]
        year_selected = len(sheets) > 1
        if len(sheets) > 1:
            # No latest-sheet guessing: a declared filing year owns this choice.
            sheets = [s for s in sheets if re.fullmatch(r'\d{4}', str(requested_year or '')) and s.title.strip() == str(requested_year)]
            if len(sheets) != 1:
                return {}, []
        result = defaultdict(list)
        selected = []
        for sheet in sheets:
            page = book.sheetnames.index(sheet.title) + 1
            selected.append(page)
            rows = [list(row) for row in sheet.iter_rows()]
            if year_selected:
                periods = []
                for row in rows:
                    for cell in row:
                        match = re.fullmatch(r'Schedule A Information\s*\((.+?)\s+to\s+(.+?)\)', str(cell.value or '').strip(), re.I)
                        if match:
                            periods.append([_date(value) for value in match.groups()])
                if (len(periods) != 1 or not all(periods[0])
                        or str(requested_year) not in {date[-4:] for date in periods[0]}):
                    return {}, []
            def labelled_row(row):
                filled = [str(c.value) for c in row if c.value is not None]
                if len(filled) > 1 and re.fullmatch(r'(?:Group\s*(?:ID|Number|#)|Contract\s*#|EIN|NAIC (?:Company )?Code)\s*:*', filled[0], re.I):
                    filled[0] = filled[0].rstrip(':') + ':'
                return ' '.join(filled)
            text = '\n'.join(labelled_row(row) for row in rows)
            for key, observation in observations_from_pages([(page, text)]).items():
                result[key].append(observation)
            for index, row in enumerate(rows):
                filled = [c for c in row if c.value is not None]
                if not filled:
                    continue
                label = str(filled[0].value).strip().rstrip(':').strip()
                period = re.fullmatch(r'Schedule A Information\s*\((.+?)\s+to\s+(.+?)\)', label, re.I)
                if period:
                    dates = [_date(v) for v in period.groups()]
                    if all(dates):
                        for key, value in zip((BEGIN, END), dates):
                            result[key].append(dict(value=value, page=page, quote=label))
                        if index + 1 < len(rows):
                            names = [str(c.value).strip() for c in rows[index + 1] if isinstance(c.value, str) and c.value.strip()]
                            if len(names) == 1:
                                result[CARRIER].append(dict(value=names[0], page=page, quote=label + '\n' + names[0]))
                # A premium ledger's total is not evidence of experience
                # rating or a populated line 9a. Keep it in the generic/10a
                # premium role; explicit experience sections have other readers.
                money_key = { 'period total': GENERIC_PREMIUM, 'other retention charges': RETENTION }.get(label.lower())
                number_key = PERSONS if re.fullmatch(r'Employee Count at the end of this period', label, re.I) else None
                if money_key or number_key:
                    numbers = [c for c in filled[1:] if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)]
                    if len(numbers) != 1:
                        continue
                    cell = numbers[0]
                    try:
                        numeric = Decimal(str(cell.value))
                        if not numeric.is_finite() or (number_key and (numeric < 0 or numeric != numeric.to_integral_value())):
                            continue
                        value = str(int(numeric)) if number_key else str(numeric.quantize(Decimal('.01'), rounding=ROUND_HALF_UP))
                    except (InvalidOperation, OverflowError, ValueError):
                        continue
                    result[money_key or number_key].append(dict(value=value, page=page, quote=f'{sheet.title}!{filled[0].coordinate}: {label}; {cell.coordinate}: {cell.value}'))
        values = _unique(result)
        if year_selected:
            for value in values.values():
                value['selected_year'] = str(requested_year)
        return values, selected
    finally:
        book.close()


def pdf_role_pages(content):
    from app.services.schedule_a_pdf_source import visible_native_text_pages
    pages = visible_native_text_pages(content)
    if pages:
        return pages
    # Some PDFs omit MediaBox. Pypdf supplies its standard inherited/default
    # page rectangle; use that only for an in-memory reader copy. Original
    # stored bytes, their digest and the displayed document remain unchanged.
    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(BytesIO(content))
    if not reader.pages:
        return []
    writer = PdfWriter()
    for page in reader.pages:
        page.mediabox = page.mediabox
        writer.add_page(page)
    out = BytesIO()
    writer.write(out)
    return visible_native_text_pages(out.getvalue())


def _candidate(field):
    from app.services.schedule_a_source_verification import _reviewer_owned
    return (field.form_type == FormType.SCHEDULE_A and not _reviewer_owned(field)
            and field.mapped_rule_key in {CARRIER, EIN, NAIC, CONTRACT, BEGIN, END, PERSONS, PREMIUM, GENERIC_PREMIUM, RETENTION})


async def recover_stored_source_roles(repo, filing, fields):
    """Persist under the source-verification CAS; never rewrite completed work."""
    if filing.automation_status == FTWAutomationStatus.COMPLETED or filing.schedule_a_group_ids or filing.schedule_a_source_group:
        return filing, fields
    documents = [d for d in filing.package_documents if d.get('document_type') == 'SCHEDULE_A']
    if len(documents) != 1 or not any(_candidate(f) for f in fields):
        return filing, fields
    document = documents[0]
    digest = document.get('source_sha256', '')
    extension = str(document.get('file_name', '')).lower().rsplit('.', 1)[-1]
    if extension not in {'pdf', 'xlsx'} or not re.fullmatch('[a-f0-9]{64}', digest):
        return filing, fields
    filing = filing.model_copy(deep=True)
    fields = [f.model_copy(deep=True) for f in fields]
    from app.services.storage import StorageService
    try:
        content = await asyncio.to_thread(StorageService().load_pdf, document['s3_key'], document.get('s3_bucket') or filing.s3_bucket, document.get('storage_path'))
        if hashlib.sha256(content).hexdigest() != digest:
            return filing, fields
        if extension == 'xlsx':
            observations, selected_pages = await asyncio.to_thread(workbook_observations, content, document.get('filing_year'))
        else:
            observations = observations_from_pages(await asyncio.to_thread(pdf_role_pages, content))
            if not observations and any(_candidate(f) and f.mapped_rule_key == CONTRACT and not f.value.strip() for f in fields):
                observations = await recover_optical_roles(repo, filing, document, content)
            selected_pages = []
    except Exception as exc:
        logger.warning('Source-role recovery unavailable for %s (%s)', filing.id, type(exc).__name__)
        return filing, fields
    updates = []
    from app.services.schedule_a_source_verification import _reviewer_owned
    selected_year = any(value.get('selected_year') for value in observations.values())
    for field in fields:
        # Once a reporting-year tab is established, every automatic Schedule A
        # value explicitly attributed to another tab belongs to the old year.
        # Cleanup must also cover financial roles this reader does not extract.
        stale_workbook_field = (selected_year and field.page is not None
            and field.page not in selected_pages and field.form_type == FormType.SCHEDULE_A
            and field.mapped_rule_key and not _reviewer_owned(field))
        if not (_candidate(field) or stale_workbook_field) or sum(f.mapped_rule_key == field.mapped_rule_key for f in fields) != 1:
            continue
        wrong_year = bool(selected_year and field.page not in selected_pages)
        observation = observations.get(field.mapped_rule_key)
        if not observation:
            if wrong_year:
                # An unavailable value on the selected year is unavailable;
                # an older year's reading must not fill it or become zero.
                after = field.model_copy(update={'value': '', 'proposed_value': '',
                    'page': selected_pages[0], 'source_text': None, 'status': ExtractedFieldStatus.MISSING,
                    'status_reason': 'No value is provided for this field in the selected reporting year.',
                    'updated_at': datetime.utcnow()}, deep=True)
                updates.append((field, after))
            continue
        # Restrict automatic replacements to the diagnosed source-role errors:
        # missing values, overrun names/column captions, a wrong workbook year,
        # or money whose source cell contains precision lost by display formatting.
        malformed_contract = field.mapped_rule_key == CONTRACT and not usable_policy_identifier(field.value)
        overrun_name = field.mapped_rule_key == CARRIER and re.search(r'NAIC|FEIN|InsuranceCarrier|\d{5}', field.value, re.I)
        numeric_cell = field.mapped_rule_key == RETENTION and extension == 'xlsx'
        if not (not field.value.strip() or field.status == ExtractedFieldStatus.MISSING or wrong_year or malformed_contract or overrun_name or numeric_cell):
            continue
        after = field.model_copy(update={'value': observation['value'], 'proposed_value': observation['value'],
            'page': observation['page'], 'source_text': observation['quote'], 'status': ExtractedFieldStatus.MATCHED,
            'status_reason': 'Value read from the corresponding Schedule A field.',
            'updated_at': field.updated_at}, deep=True)
        if observation.get('warning'):
            after.processing_warnings = list(dict.fromkeys([*field.processing_warnings, observation['warning']]))
        if after.model_dump() != field.model_dump():
            after.updated_at = datetime.utcnow()
            updates.append((field, after))
    if not updates:
        return filing, fields
    saved = await repo.save_source_verification(filing, updates, {})
    if not saved:
        return (await repo.get_filing(filing.id)) or filing, await repo.list_fields(filing.id)
    await repo.add_audit(AuditLog(filing_id=filing.id, event='STORED_SOURCE_ROLES_RECOVERED',
        message='Labelled source values recovered before matching; original selected readings retained.',
        details={'version': VERSION, 'source_sha256': digest, 'selected_pages': selected_pages,
                 'changes': [{'field_id': before.id, 'rule_key': before.mapped_rule_key,
                    'before': before.model_dump(mode='json'), 'after': after.model_dump(mode='json')} for before, after in updates]}))
    replacements = {before.id: after for before, after in updates}
    return saved, [replacements.get(f.id, f) for f in fields]


async def recover_optical_roles(repo, filing, document, content):
    """Use retained source reads; corroboration availability is a warning only."""
    from app.services.schedule_a_hybrid_pages import read_missing_source_pages
    from pypdf import PdfReader
    digest = hashlib.sha256(content).hexdigest()
    evidence = await repo.source_verification_evidence(filing.id, document['file_name'], digest)
    reads = (evidence or {}).get('local_ocr_source_reads') or []
    by_mode = {}
    for mode in (4, 6):
        pages = [(read['page'], read['text']) for read in reads if read.get('source_sha256') == digest
            and read.get('psm') == mode and type(read.get('page')) is int and isinstance(read.get('text'), str)]
        by_mode[mode] = observations_from_pages(pages)
    available = [values for values in by_mode.values() if CONTRACT in values]
    if available:
        candidates = defaultdict(list)
        for values in available:
            for key, value in values.items():
                candidates[key].append(value)
        chosen = _unique(candidates)
        if len(available) == 1:
            for value in chosen.values():
                value['warning'] = 'Selected a labelled value from a retained optical source read; independent confirmation is unavailable.'
        return chosen
    if not all(CONTRACT in by_mode[mode] for mode in (4, 6)):
        count = len(PdfReader(BytesIO(content)).pages)
        # Role recovery is deliberately bounded. Large scanned packets retain
        # their existing complete-source/grouping workflow.
        if count > 2:
            return {}
        reads = await asyncio.to_thread(read_missing_source_pages, content, document['s3_key'], list(range(1, count + 1)))
        for mode in (4, 6):
            by_mode[mode] = observations_from_pages([(read['page'], read['text']) for read in reads
                if read.get('source_sha256') == digest and read.get('psm') == mode])
    return {key: value for key, value in by_mode[4].items()
        if by_mode[6].get(key, {}).get('value') == value['value']}
