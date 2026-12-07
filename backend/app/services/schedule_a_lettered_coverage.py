"""Completed lettered Coverage headers, independent of carrier or filename.

Some completed statements label Part I itself Coverage, without a numbered
1. Coverage row. Read all labelled roles together and keep identifier suffixes.
A packet boundary proof does not approve its payments or FT Williams target.
"""
from datetime import datetime
from io import BytesIO
import re

from app.models import NormalizedExtractionField, SourceEvidence


def _one(pattern, text):
    matches = list(re.finditer(pattern, text, re.I | re.M))
    return matches[0] if len(matches) == 1 else None


def lettered_coverage_header(text):
    if not _one(r'INSURANCE\s+INFORMATION\s*[-:]?\s*SCHEDULE\s+A\s*\(FORM\s+5500\)', text):
        return None
    start = _one(r'^\s*PART\s+I\s*:\s*Coverage\s*$', text)
    end = _one(r'^\s*2[.)]\s*Insurance\s+Fees\s+and\s+Commissions\s+Paid\s+to\s+Agents,?\s+Brokers', text)
    financial = _one(r'^\s*PART\s+III\s*:\s*Welfare\s+Benefit\s+Contract\s+Information\s*$', text)
    if not start or not end or not financial or not start.end() < end.start() < financial.start():
        return None
    header = text[start.end():end.start()]
    patterns = [
        r'^\s*\(a\)\s*Name\s+of\s+Insurance\s+Carrier\s*:\s*(?P<value>[^\r\n]+?)\s*$',
        r'\(b\)\s*EIN\s*:?\s*(?P<value>\d{2}-\d{7})(?!\d)\s*\(c\)',
        r'\(c\)\s*NAIC\s+Code\s*:?\s*(?P<value>\d{5})(?!\d)\s*$',
        r'^\s*\(d\)\s*Contract\s+or\s+Identification\s+Number\s*:?\s*(?P<value>[A-Z0-9][A-Z0-9/_.-]{0,39})\s*$',
        r'^\s*\(e\)\s*Approximate\s+Number\s+of\s+Persons\s+Covered\s+at\s+End\s+of\s+Policy\s+Year\s*:?\s*(?P<value>\d+)(?![\d,.])\s*$',
    ]
    matches = [_one(pattern, header) for pattern in patterns]
    period = _one(r'^\s*Policy\s+or\s+Contract\s+Year\s*\(f\)\s*From\s+(\d{2}/\d{2}/\d{4})\s*\(g\)\s*To\s+(\d{2}/\d{2}/\d{4})\s*$', header)
    if not all(matches) or not period:
        return None
    values = [re.sub(r'\s+', ' ', m['value']).strip() for m in matches]
    from app.services.extractor import is_probable_person_or_entity_name
    if len(values[0]) > 70 or not is_probable_person_or_entity_name(values[0]):
        return None
    try:
        if datetime.strptime(period[1], '%m/%d/%Y') > datetime.strptime(period[2], '%m/%d/%Y'):
            return None
    except ValueError:
        return None
    # Extra roles may not be silently ignored merely because one narrow match
    # succeeded. Every lettered header label must occur exactly once.
    if any(len(re.findall(r'\('+letter+r'\)', header, re.I)) != 1 for letter in 'abcdefg'):
        return None
    return {'values': values + [period[1], period[2]],
            'quotes': [m[0].strip() for m in matches] + [period[0].strip()] * 2}


def _nonexperience_premium(text):
    boundary = _one(r'^\s*PART\s+III\s*:\s*Welfare\s+Benefit\s+Contract\s+Information\s*$', text)
    if boundary is None:
        return None
    # The whole financial section must have one explicit nonexperience role.
    # Unknown continuations and duplicate amounts cannot corroborate it.
    return re.fullmatch(r'\s*7[.)]\s*\(b\)\s*(?:X\s+)?Dental\s+(?:X\s+)?Vision\s*'
        r'9[.)]\s*Nonexperience-Rated\s+Contracts\s*\(a\)\s*Total\s+Premiums\s+or\s+Subscription\s+Charges\s+Paid\s+'
        r'\$\s*(\d+(?:,\d{3})*(?:\.\d{2})?)\s*', text[boundary.end():], re.I)


def lettered_coverage_identity(content, pages):
    # A whole packet cannot supply one scalar set. Group it first.
    if len(pages) != 1 or pages[0][0] != 1:
        return []
    selected = lettered_coverage_header(pages[0][1])
    if selected is None:
        return []
    from pypdf import PdfReader
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_closed_source import native_source_words_agree
    reader = PdfReader(BytesIO(content))
    if len(reader.pages) != 1 or reader.trailer['/Root'].get('/AcroForm') or any(p.get('/Annots') or p.images for p in reader.pages):
        return []
    if not native_source_words_agree(content, 1):
        return []
    with pdfplumber.open(BytesIO(content)) as document:
        other = source_page(document.pages[0]).extract_text(layout=True, x_density=2, y_density=3) or ''
    peer = lettered_coverage_header(other)
    if peer is None or selected['values'] != peer['values']:
        return []
    labels = ['1a. Name of Insurance Company', '1b. Insurance Carrier EIN', '1c. NAIC Code',
              '1d. Contract/Policy Number', '1e. Persons Covered (End of Policy Year)',
              '1f. Policy Year Beginning Date', '1g. Policy Year Ending Date']
    fields = [NormalizedExtractionField(field_name=label, value=value, candidate_values=[value],
                confidence=.99, page=1, source_text=quote,
                evidence=[SourceEvidence(provider='Independent complete lettered Coverage roles', page=1, source_text=quote)])
            for label, value, quote in zip(labels, selected['values'], selected['quotes'])]
    premium, peer_premium = _nonexperience_premium(pages[0][1]), _nonexperience_premium(other)
    if premium is not None and peer_premium is not None and premium[1] == peer_premium[1]:
        quote = premium[0].strip()
        fields.append(NormalizedExtractionField(
            field_name='10a. Total premiums or subscription charges paid to carrier',
            value=premium[1], candidate_values=[premium[1]], confidence=.99, page=1, source_text=quote,
            evidence=[SourceEvidence(provider='Independent complete lettered nonexperience premium role',page=1,source_text=quote)]))
    return fields


def _commission_block(text):
    """Close the single commission-only recipient block, including its total."""
    from decimal import Decimal
    from app.services.schedule_a_native_brokers import _row
    header = lettered_coverage_header(text)
    if not header:
        return None
    start = _one(r'^\s*2[.)]\s*Insurance\s+Fees\s+and\s+Commissions\s+Paid\s+to\s+Agents,?\s+Brokers,?\s+and\s+Other\s+Persons\s*:', text)
    end = _one(r'^\s*PART\s+III\s*:\s*Welfare\s+Benefit\s+Contract\s+Information\s*$', text)
    if not start or not end:
        return None
    money = r'\$\s*(\d+(?:,\d{3})*(?:\.\d{2})?)'
    block = re.fullmatch(r'\s*Total\s+Amount\s+of\s+Commissions\s+Paid\s+'+money
        +r'\s+Name\s+and\s+Address\s+of\s+the\s+Agent,?\s+Broker,?\s+or\s+Other\s+Persons\s+Paid\s*:'
        +r'\s*\(a\)\s*([^\r\n]+)\s*\n(.+?)\s+Amount\s+of\s+Commissions\s+Paid\s+'+money+r'\s*',
        text[start.end():end.start()], re.I | re.S)
    if not block:
        return None
    total, name, address, payment = block.groups()
    if Decimal(total.replace(',', '')) != Decimal(payment.replace(',', '')):
        return None
    # Only the known bounded checkbox line and labelled nonexperience premium
    # may follow this recipient block. Unknown fees, addenda or other amounts
    # must remain unresolved rather than being silently declared absent.
    financial = _nonexperience_premium(text)
    if not financial:
        return None
    # All original currency tokens belong to the section total, recipient
    # payment or premium. Neither a missing dollar sign nor an extra cell can
    # disappear during reconciliation.
    if text.count('$') != 3 or len(re.findall(money, text)) != 3:
        return None
    lines = [line.strip() for line in address.splitlines() if line.strip()]
    if len(lines) not in {2, 3} or any('$' in line for line in [name, *lines]):
        return None
    locality = re.fullmatch(r"([A-Z][A-Z .'-]+?)\s+([A-Z]{2}),?\s+(\d{5}(?:-\d{4})?)", lines[-1], re.I)
    if not locality or not re.match(r'^(?:\d+|P\.?\s*O\.?\s+BOX)\b', lines[0], re.I):
        return None
    if len(lines) == 3 and not re.fullmatch(r'(?:SUITE|STE|UNIT|APT|FLOOR|FL|#)\s*[A-Z0-9-]+|\d+(?:ST|ND|RD|TH)\s+(?:FLOOR|FL)', lines[1], re.I):
        return None
    row = _row(name.strip(), lines, payment.replace(',', ''), '0', 1,
        start[0]+'\n'+block[0].strip(), provider='Complete lettered commission-only source block')
    from app.services.broker_address_policy import address_state
    if row is None:
        return None
    row.address_line_1, row.address_line_2 = lines[0], lines[1] if len(lines) == 3 else None
    row.city, row.state, row.zip_code = locality[1], locality[2].upper(), locality[3]
    if address_state(row) != 'COMPLETE':
        return None
    return header, row


def corroborated_lettered_commissions(content, pages, coverage):
    if len(pages) != 1 or pages[0][0] != 1:
        return [], None
    selected = _commission_block(pages[0][1])
    if selected is None or not lettered_coverage_identity(content, pages):
        return [], None
    import hashlib
    import json
    import pdfplumber
    from app.models import ExtractionValidationResult
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_broker_roster import _fingerprint, _key
    from app.services.schedule_a_closed_source import ClosedSourceProof
    from app.services.schedule_a_native_brokers import SECTION_TOTALS, mark_closed_roster
    digest = hashlib.sha256(content).hexdigest()
    if (coverage.get('source_sha256') != digest or coverage.get('page_count') != 1
            or len(coverage.get('pages', [])) != 1 or coverage['pages'][0].get('page') != 1
            or coverage['pages'][0].get('readable') is not True):
        return [], None
    with pdfplumber.open(BytesIO(content)) as document:
        peer = _commission_block(source_page(document.pages[0]).extract_text(layout=True, x_density=2, y_density=3) or '')
    header, row = selected
    if peer is None or header['values'] != peer[0]['values'] or _key(row) != _key(peer[1]):
        return [], None
    row.validation_results.append(ExtractionValidationResult(validator=SECTION_TOTALS, status='PASS',
        normalized_value=row.commission_total+':0',
        reason='The printed commission total equals the complete named recipient payment. The closed commission-only disclosure has no fee component; no printed zero fee is claimed.'))
    mark_closed_roster([row], 'Every source payment and premium cell is assigned; independent complete-page native reads and physical words agree.')
    coverage.update(source_contract=header['values'][3], source_carrier_ein=header['values'][1],
        source_layout='Complete lettered Coverage and commission-only block')
    proof = ClosedSourceProof(digest, _fingerprint([row]), hashlib.sha256(json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
    return [row], proof
