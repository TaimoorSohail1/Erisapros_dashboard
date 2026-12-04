"""Close Kaiser's seven recipient slots, fee detail and later certification.

The printed fee cell includes its bonus breakdown. The issuer's Part IV
certifying person is not a compensated recipient. Neither role uses FTW data.
"""
from calendar import monthrange
from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
from io import BytesIO
import json
import re

from app.models import ScheduleABrokerPaymentComponent, SourceEvidence
from app.services.schedule_a_native_brokers import _row, mark_closed_roster, mark_section_totals

AMOUNT = r'-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}'
CASH = r'\$\s*(' + AMOUNT + r')(?![\d.])'
NUMBER = re.compile(r'(?<![\d.])(?:\$\s*)?(' + AMOUNT + r')(?![\d.])')
CARRIER = r'Kaiser Foundation Health Plan,? Inc\.?'
HEADER = re.compile(r'(\d+)\)\s*Name and address of the agent, broker, or other person to whom commissions or fees were paid\s*:', re.I)
BODY = re.compile(
    r'Amount of sales and base commissions paid to (?P<commission_name>[^$]+?)\s*:?\s*\$\s*(?P<commission>' + AMOUNT + r')\s*'
    r'Fees and other compensation paid to (?P<fee_name>[^$]+?)\s*:?\s*\$\s*(?P<fees>' + AMOUNT + r')\s*'
    r'Bonus Amount:\s*\$\s*(?P<bonus>' + AMOUNT + r')\s*Bonus Purpose:\s*(?P<purpose>[^$]{0,120}?)\s*'
    r'Value of Non-Monetary Compensation:\s*\$\s*(?P<nonmon>' + AMOUNT + r')\s*'
    r'Type/Purpose of Non-Monetary Compensation:\s*(?:None)?\s*', re.I)
SOURCE_ROLE_PROVIDER = 'Complete Kaiser verified source role'
SCALAR_ROLES = {
    'schedule_a_part_i_1f_policy_year_beginning_date': 'beginning',
    'schedule_a_part_i_1g_policy_year_ending_date': 'ending',
    'schedule_a_part_i_3a_name_of_agent_broker_person': 'recipient',
    'schedule_a_part_i_3d_purpose': 'purpose',
}


def _flat(value):
    return re.sub(r'\s+', ' ', value).strip()


def _key(value):
    return re.sub(r'[^a-z0-9]', '', value.casefold())


def _value(value):
    return Decimal(value.replace(',', ''))


def _period_dates(period):
    start, end = re.split(r'\s*-\s*', period)
    first, last = [datetime.strptime(value, '%m/%Y') for value in (start, end)]
    if first > last:
        raise ValueError('Reversed source period')
    return [first.strftime('%m/01/%Y'), last.replace(day=monthrange(last.year, last.month)[1]).strftime('%m/%d/%Y')]


def _one(pattern, text):
    matches = list(pattern.finditer(text) if isinstance(pattern, re.Pattern) else re.finditer(pattern, text, re.I))
    if len(matches) != 1:
        raise ValueError('Missing or competing source caption')
    return matches[0]


def _prefix(text):
    title = _one(r'INSURANCE INFORMATION', text)
    brand = text[:title.start()]
    if len(brand) > 80 or (brand and not re.search(r'KAISER PERMANENTE', brand, re.I)):
        raise ValueError('Unknown statement branding')
    decoration = re.sub(r'KAISER PERMANENTE', '', brand, flags=re.I)
    # Three isolated logo glyphs can OCR as e/S/Z. Source captions and data
    # begin at INSURANCE INFORMATION; an extra word is not a logo glyph.
    if len(re.sub(r'[^A-Za-z]', '', decoration)) > 3 or re.search(r'\d|\$', decoration):
        raise ValueError('Unknown text before the statement')
    remaining = text[title.end():]
    metadata = {}

    def consume(pattern, name=None):
        nonlocal remaining
        match = _one(pattern, remaining)
        if name:
            metadata[name] = match[1]
        remaining = remaining[:match.start()] + ' ' + remaining[match.end():]

    consume(r'Insurance companies are required to provide the following information pursuant to section 103 \(a\)\(2\) of the Employee Income Securities Act of 1974 \(ERISA\) to assist you in completing the Schedule A of your Form 5500\.')
    consume(r'Part [Il1|]: Information Concerning Insurance Coverage, Fees, and Commissions')
    consume(r'Name of Insurance Carrier:\s*(' + CARRIER + ')', 'carrier')
    # A damaged apostrophe in this fixed caption is not a damaged source value.
    # Replacement characters remain invalid in sponsor/recipient values.
    consume(r"Plan Sponsor['\u2019\ufffd]s Name:\s*([A-Z0-9][A-Z0-9 ,.&'()/+-]{1,159}?)(?=\s+(?:Approximate number|Information Concerning|Contract Year))", 'sponsor')
    consume(r'Approximate number of persons covered at end of policy contract year:\s*((?:\d{1,3}(?:,\d{3})+|\d+))(?!\d)', 'persons')
    consume(r'Contract Year from\s+(\d{2}/\d{4}\s*-\s*\d{2}/\d{4})', 'period')
    consume(r'Information Concerning Insurance Contract Coverage')
    consume(r'Kaiser Foundation Health Plan Region:\s*([A-Z ]{2,30}?)(?=\s+Insurance Carrier:)', 'region')
    consume(r'Insurance Carrier:\s*(' + CARRIER + ')', 'coverage_carrier')
    consume(r'Insurance Carrier Employer Identification Number:\s*(\d{2}-\d{7})(?!\d)', 'ein')
    consume(r'Insurance Carrier NAIC Code:\s*(\d{5})(?!\d)', 'naic')
    consume(r'Plan Sponsor Contract or Identification Number:\s*([A-Z0-9][A-Z0-9/-]{0,39})(?![A-Z0-9/-])', 'contract')
    consume(r'Information Concerning Insurance Contract Fees and Commissions')
    consume(r'Total Amount of Commissions Paid:\s*' + CASH, 'commission')
    consume(r'Total Amount of Fees Paid:\s*' + CASH, 'fees')
    if remaining.strip() or _key(metadata['carrier']) != _key(metadata['coverage_carrier']):
        raise ValueError('Unconsumed insurance information')
    metadata['dates'] = _period_dates(metadata['period'])
    return metadata


def _suffix(text):
    declaration = CARRIER + r' is not offering you an investment or annuity contract\.'
    annuity = r'Part [Il1|]{2}: Investment and Annuity Contract Information'
    opening = r'(?:' + declaration + r'\s+' + annuity + r'|' + annuity + r'\s+' + declaration + r')'
    pattern = (opening + r'\s+Part [Il1|]{3}: Welfare Benefit Contract Information\s+'
        r'Premium applied by ' + CARRIER + r" during your plan(?:['\u2019\ufffd]s)? contract year:\s*" + CASH +
        r'\s+Part IV: Provision of Information\s+' + CARRIER +
        r' hereby certifies that the foregoing statement furnished pursuant to 29 US Code of Federal Regulations 2520\.103\(c\) is complete and accurate\.'
        r'\s+[^$]{1,180}?\s+Vice President, Commercial Membership Administration\s+' + CARRIER +
        r'\s+(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}')
    match = re.fullmatch(pattern, _flat(text), re.I)
    if match is None:
        raise ValueError('Incomplete later premium/certification sections')
    return _value(match[1])


def _decode(pages):
    from app.services.schedule_a_kaiser_cover import statement_pages,validate_cover,MONTH
    pages,nonpayment,cover=statement_pages(pages)
    text, spans = '', []
    for page, body in pages:
        body = '\n'.join(_flat(line) for line in body.splitlines() if line.strip())
        start = len(text)
        text += body + '\n'
        spans.append((page, start, len(text)))
    headings = list(HEADER.finditer(text))
    if [m[1] for m in headings] != [str(n) for n in range(1,8)]:
        raise ValueError('Incomplete recipient slot inventory')
    metadata = _prefix(_flat(text[:headings[0].start()]))
    endings = list(re.finditer(CARRIER + r' is not offering you an investment or annuity contract\.|Part [Il1|]{2}: Investment and Annuity Contract Information', text, re.I))
    if len(endings) != 2 or headings[-1].end() > endings[0].start():
        raise ValueError('Unclosed payment section')
    payment_end = endings[0].start()
    if cover is not None:
        metadata['certification_date']=_one(MONTH,text[payment_end:])[0]
        validate_cover(cover,metadata)
    if nonpayment:metadata['nonpayment_pages']=nonpayment
    premium = _suffix(text[payment_end:])
    # The two complete reads must agree on this later monetary cell too.
    metadata['premium'] = format(premium, '.2f')
    expected = [_value(metadata['commission']), _value(metadata['fees']), premium]
    rows, cells = [], []
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index < len(headings)-1 else payment_end
        block = text[heading.end():end]
        start = _one(r'Amount of sales and base commissions paid to', block)
        identity = [line.strip() for line in block[:start.start()].splitlines() if line.strip()]
        match = BODY.fullmatch(_flat(block[start.start():]))
        if not identity or match is None:
            raise ValueError('Incomplete recipient-owned payment cells')
        name = identity[0]
        if any('\ufffd' in value for value in identity):
            raise ValueError('Unclear recipient name or address')
        if any(_key(match[key].strip(' :')) != _key(name) for key in ('commission_name', 'fee_name')):
            raise ValueError('Different recipient labels')
        commission, fees, bonus, nonmon = [_value(match[key]) for key in ('commission', 'fees', 'bonus', 'nonmon')]
        if nonmon != 0 or not 0 <= bonus <= fees:
            raise ValueError('Unresolved nonmonetary or bonus treatment')
        expected.extend([commission, fees, bonus, nonmon])
        page = next(page for page, left, right in spans if left <= heading.start() < right)
        cells.append({'slot': index + 1, 'recipient': name, 'page': page,
            'address': identity[1:], 'commission': str(commission), 'fees': str(fees),
            'bonus_included_in_fees': str(bonus), 'bonus_purpose': match['purpose'], 'nonmonetary': str(nonmon)})
        if _key(name) == 'none':
            if any((commission, fees, bonus, nonmon)) or len(identity) != 1:
                raise ValueError('Unnamed compensated recipient')
            continue
        quote = heading[0] + '\n' + block.strip()
        row = _row(name, identity[1:], str(commission), str(fees), page, quote,
            provider='Complete Kaiser recipient slots and labelled payment cells')
        if row is None:
            raise ValueError('Invalid recipient name')
        row.printed_commission_total, row.printed_fee_total = str(commission), str(fees)
        row.payment_components = [ScheduleABrokerPaymentComponent(component_id=f'page-{page}-slot-{index+1}-{kind}',
            source_label=label, amount=str(amount), source_page=page, source_text=quote)
            for kind, label, amount in [('commission', 'Amount of sales and base commissions', commission),
                                        ('fees', 'Fees and other compensation, including the stated bonus detail', fees)]]
        rows.append(row)
    # Reject unknown monetary cells, including whole-dollar amounts and
    # duplicated breakdowns. Equal grand totals alone cannot close a packet.
    if (not rows or Counter(expected) != Counter(_value(m[1]) for m in NUMBER.finditer(text))
            or any(re.fullmatch(AMOUNT, m[1]) is None for m in re.finditer(r'\$\s*(\S+)', text))
            or sum(_value(r.commission_total) for r in rows) != _value(metadata['commission'])
            or sum(_value(r.fee_total) for r in rows) != _value(metadata['fees'])):
        raise ValueError('Unreconciled physical monetary cells')
    mark_section_totals(rows, metadata['commission'], metadata['fees'], [SourceEvidence(
        provider='Complete Kaiser printed category totals', page=pages[0][0], source_text=text[:headings[0].start()])])
    mark_closed_roster(rows, 'All numbered recipient slots, every payment and bonus-detail cell, printed totals, premium and later certification are accounted for. Bonus detail is included in the fee cell, not added again.')
    return metadata, rows, cells, len(expected)


def _statement_signature(metadata, rows, cells):
    from app.services.schedule_a_broker_roster import _key as row_key
    return (tuple((key, _key(str(value))) for key, value in sorted(metadata.items())),
        sorted([row_key(row) for row in rows], key=repr),
        [(c['slot'], _key(c['recipient']), c['page'], [_key(v) for v in c['address']],
          c['commission'], c['fees'], c['bonus_included_in_fees'], _key(c['bonus_purpose']), c['nonmonetary']) for c in cells])


def _corroborated_standard_kaiser_statement(content, source_reads=None):
    """Both complete reads must agree before any source role can be recovered."""
    from pypdf import PdfReader
    from app.services.extractor import _broker_page_coverage, extract_pdf_layout_text_pages
    from app.services.schedule_a_broker_roster import _key as row_key, _fingerprint
    from app.services.schedule_a_closed_source import ClosedSourceProof
    digest = hashlib.sha256(content).hexdigest()
    pdf = PdfReader(BytesIO(content))
    count = len(pdf.pages)
    if not 1 <= count <= 20:
        return None
    native_images=[]
    if any((page.extract_text() or '').strip() for page in pdf.pages):
        import pdfplumber
        from app.services.schedule_a_pdf_source import source_page
        with pdfplumber.open(BytesIO(content)) as document:
            from app.services.schedule_a_kaiser_cover import native_nonpayment_images
            native_images=native_nonpayment_images(document)
            if native_images is None:return None
            independent = [(i + 1, source_page(p).extract_text(layout=True, x_density=2, y_density=3) or '') for i, p in enumerate(document.pages)]
        packets = [extract_pdf_layout_text_pages(content), independent]
        from app.services.schedule_a_closed_source import native_source_words_agree
        if not native_source_words_agree(content,count):return None
        modes = ['pypdf', 'pdfplumber']
    else:
        packets = []
        modes = [4, 6]
        for mode in modes:
            found = [r for r in source_reads or [] if isinstance(r, dict)
                and r.get('source_sha256') == digest and r.get('psm') == mode]
            if len(found) != count or any(type(r.get('page')) is not int or not isinstance(r.get('text'), str) for r in found):
                return None
            packets.append(sorted((r['page'], r['text']) for r in found))
    answers = []
    for packet in packets:
        if ([page for page, _ in packet] != list(range(1, count + 1))
                or not all(text.strip() for _, text in packet)
                or not all(page['readable'] for page in _broker_page_coverage(packet))):
            return None
        try:
            answer = _decode(packet)
        except (ValueError, TypeError, StopIteration):
            return None
        metadata, rows, cells, inventory = answer
        signature = _statement_signature(metadata, rows, cells)
        answers.append((packet, answer, signature))
    if answers[0][2] != answers[1][2]:
        return None
    packet, (metadata, rows, cells, inventory), _ = answers[0]
    coverage = {'source_sha256': digest, 'page_count': count, 'pages': _broker_page_coverage(packet),
        'source_read_modes': modes, 'source_contract': metadata['contract'], 'source_carrier_ein': metadata['ein'],
        'source_policy_period': metadata['dates'], 'source_period_label': metadata['period'],
        'source_premium': metadata['premium'],
        'recipient_cells': cells, 'physical_money_cells': inventory, 'source_layout': 'Kaiser seven-slot statement'}
    if metadata.get('nonpayment_pages'):coverage['nonpayment_pages']=metadata['nonpayment_pages']
    if native_images:coverage['non_payment_images']=native_images
    coverage_hash = hashlib.sha256(json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return packet, rows, coverage, ClosedSourceProof(digest, _fingerprint(rows), coverage_hash)


def _read_kaiser_regions(content):
    from app.services.schedule_a_kaiser_optical import read_kaiser_regions
    return read_kaiser_regions(content)


def corroborated_kaiser_statement(content, source_reads=None):
    answer = _corroborated_standard_kaiser_statement(content, source_reads)
    if answer is not None:
        return answer
    digest = hashlib.sha256(content).hexdigest()
    text = _flat('\n'.join(r.get('text', '') for r in source_reads or [] if isinstance(r, dict)
                     and r.get('source_sha256') == digest and isinstance(r.get('text'), str)))
    if not all(caption.casefold() in text.casefold() for caption in (
            'Kaiser Foundation Health Plan', 'Enclosed is your information', 'Reporting Period:',
            'INSURANCE INFORMATION', 'Name and address of the agent')):
        return None
    from pypdf import PdfReader
    pdf = PdfReader(BytesIO(content))
    # A regional retry cannot bypass an unread image or word discrepancy in a
    # native packet. This path is for complete optical source pages only.
    if any(p.get('/Annots') or (p.extract_text() or '').strip() for p in pdf.pages):
        return None
    bundle = _read_kaiser_regions(content)
    if bundle is None:
        return None
    from app.services.schedule_a_kaiser_optical import validate_kaiser_regions
    try:
        return validate_kaiser_regions(content, bundle)
    except (ValueError, TypeError, KeyError, IndexError, StopIteration):
        return None


def kaiser_needs_second_read(content, source_reads):
    """A complete legacy single mode warrants a fresh pair, never approval."""
    from app.services.schedule_a_guardian_portal import _scan_packets
    inputs = _scan_packets(content, source_reads)
    if inputs is None or len(inputs[2]) != 1:
        return False
    try:
        _decode(next(iter(inputs[2].values())))
    except (ValueError, TypeError, StopIteration):
        return False
    return True


def supported_kaiser_role(field):
    """Explain a derived role without describing a normalized value as printed."""
    from app.services.extractor import derive_schedule_a_purpose
    for evidence in field.evidence:
        if evidence.provider != SOURCE_ROLE_PROVIDER or not evidence.page:
            continue
        quote = _flat(evidence.source_text or '')
        try:
            if field.field_name.startswith(('1f.', '1g.')):
                match = re.fullmatch(r'Contract Year from\s+(\d{2}/\d{4}\s*-\s*\d{2}/\d{4})', quote, re.I)
                if match and _key(field.value) == _key(_period_dates(match[1])[0 if field.field_name.startswith('1f.') else 1]):
                    return 'Calendar boundary is derived from the printed Contract Year month range; a separate day is not claimed as printed.'
            elif field.field_name.startswith('3d.'):
                header = _one(HEADER, quote)
                body = _one(r'Amount of sales and base commissions paid to', quote[header.end():])
                match = BODY.fullmatch(quote[header.end() + body.start():])
                if (match and _key(match['commission_name'].strip(' :')) == _key(match['fee_name'].strip(' :'))
                        and _key(match['commission_name'].strip(' :')) != 'none'
                        and _value(match['nonmon']) == 0 and 0 <= _value(match['bonus']) <= _value(match['fees'])
                        and field.value == derive_schedule_a_purpose(match['commission'], match['fees'])):
                    return 'Purpose is derived from the recipient-owned, explicitly labelled commission and fee cells; bonus detail is included in fees.'
        except (ValueError, TypeError):
            continue
    return None


def kaiser_scalar_candidate(field):
    from app.models import DocumentType, ExtractedFieldStatus, FormType
    from app.services.schedule_a_source_verification import _reviewer_owned
    return bool(field.mapped_rule_key in SCALAR_ROLES and field.form_type == FormType.SCHEDULE_A
        and field.source_document_type == DocumentType.SCHEDULE_A
        and field.status == ExtractedFieldStatus.LOW_CONFIDENCE
        and field.proposed_value in ('', field.value) and not _reviewer_owned(field)
        and not any(v.status == 'ERROR' and v.validator not in
            {'source_evidence', 'source_value_conflict', 'candidate_conflict'} for v in field.validation_results))


def kaiser_scalar_updates(fields, answer, source_sha):
    """Rebind only matching automatic values after complete identity-bound proof."""
    from app.models import ExtractedFieldStatus, NormalizedExtractionField, NormalizedExtractionResult
    from app.services.extractor import derive_schedule_a_purpose
    from app.services.schedule_a_closed_source import proof_matches
    from app.services.schedule_a_extraction_pipeline import resolve_schedule_a_result
    if answer is None:
        return []
    pages, rows, coverage, proof = answer
    if coverage.get('source_layout') != 'Kaiser seven-slot statement' or not proof_matches(proof, rows, coverage, source_sha):
        return []
    periods = [(page, match.group()) for page, text in pages for match in re.finditer(
        r'Contract Year from\s+\d{2}/\d{4}\s*-\s*\d{2}/\d{4}', _flat(text), re.I)]
    if len(periods) != 1:
        return []
    updates = []
    for field in fields:
        if not kaiser_scalar_candidate(field) or sum(f.mapped_rule_key == field.mapped_rule_key for f in fields) != 1:
            continue
        role = SCALAR_ROLES[field.mapped_rule_key]
        if role in {'beginning', 'ending'}:
            expected = coverage['source_policy_period'][0 if role == 'beginning' else 1]
            page, quote = periods[0]
        elif len(rows) == 1:
            expected = rows[0].name if role == 'recipient' else derive_schedule_a_purpose(rows[0].commission_total, rows[0].fee_total)
            page, quote = rows[0].source_page, rows[0].commission_source_text
        else:
            continue
        if expected is None or _key(field.value) != _key(expected):
            continue
        native = NormalizedExtractionField(field_name=field.mapped_label or field.source_field_name,
            value=field.value, candidate_values=[field.value], confidence=.99, page=page, source_text=quote,
            evidence=[SourceEvidence(provider=SOURCE_ROLE_PROVIDER, page=page, source_text=quote)])
        resolve_schedule_a_result(NormalizedExtractionResult(provider=SOURCE_ROLE_PROVIDER, fields=[native]))
        if native.decision != 'AUTOMATIC' or any(v.status == 'ERROR' for v in native.validation_results):
            continue
        checks = {v.validator for v in native.validation_results}
        validations = native.validation_results + [v for v in field.validation_results if v.validator not in checks
            and v.validator not in {'source_evidence', 'source_value_conflict', 'candidate_conflict'}]
        updates.append((field, field.model_copy(update={'proposed_value': field.value, 'status': ExtractedFieldStatus.MATCHED,
            'confidence': .99, 'page': page, 'source_text': quote, 'validation_results': validations,
            'status_reason': 'Rebound the unchanged value to its role in two complete, identity-bound Kaiser source reads; derived calendar and payment roles are not claimed as separately printed values.',
            'updated_at': datetime.utcnow()}, deep=True)))
    return updates
