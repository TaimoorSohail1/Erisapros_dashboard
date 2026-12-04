"""Verify a closed, labelled Word Schedule A without flattening its payment roles.

ElementTree and minidom must agree on every paragraph, tab and line break in
every content part. A DOCX body is one logical source unit, like a workbook
sheet; its evidence is native OOXML, not an asserted rendered page number.
"""
import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import hashlib
from io import BytesIO
import json
import re
import xml.etree.ElementTree as ET
from xml.dom import minidom
import zipfile

from app.models import AuditLog, ExtractedFieldStatus, NormalizedExtractionField, NormalizedExtractionResult
from app.services.schedule_a_broker_roster import (
    _fingerprint, attest_source_broker_roster, source_roster_review,
)
from app.services.schedule_a_closed_source import ClosedSourceProof
from app.services.schedule_a_native_brokers import _row, mark_closed_roster, mark_section_totals

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
NS = {'w': W}
MONEY = r'\$\s*(\d[\d,]*\.\d{1,2})(?![\d.])'
BARE_MONEY = re.compile(r'(?<![\w.,])-?\d[\d,]*\.\d+(?![\d.])')
ALL_CASH = re.compile(r'\$\s*(-?\d[\d,]*(?:\.\d+)?)')


@dataclass
class WordSource:
    contract: str
    rows: list
    proof: ClosedSourceProof
    coverage: dict
    persons: str
    beginning: str
    ending: str
    field_quotes: dict


def _paragraphs_et(root):
    result = []
    paragraphs = [root] if root.tag == '{'+W+'}p' else root.findall('.//w:p', NS)
    for paragraph in paragraphs:
        result.append(''.join(
            node.text or '' if node.tag == '{'+W+'}t'
            else '\t' if node.tag == '{'+W+'}tab'
            else '\n' if node.tag in {'{'+W+'}br', '{'+W+'}cr'} else ''
            for node in paragraph.iter()))
    return result


def _paragraphs_dom(content):
    document = minidom.parseString(content)
    try:
        def text(node):
            if node.nodeType != node.ELEMENT_NODE:
                return ''
            if node.namespaceURI == W:
                if node.localName == 't':
                    return ''.join(child.data for child in node.childNodes
                                   if child.nodeType in {child.TEXT_NODE, child.CDATA_SECTION_NODE})
                if node.localName == 'tab':
                    return '\t'
                if node.localName in {'br', 'cr'}:
                    return '\n'
            return ''.join(text(child) for child in node.childNodes)
        return [text(node) for node in document.getElementsByTagNameNS(W, 'p')]
    finally:
        document.unlink()


def _read_parts(content):
    with zipfile.ZipFile(BytesIO(content)) as archive:
        names = archive.namelist()
        if len(set(names)) != len(names) or sum(info.file_size for info in archive.infolist()) > 64*1024*1024:
            return None
        if any(name.startswith(('word/embeddings/', 'word/afchunk')) for name in names):
            return None
        if 'word/styles.xml' in names:
            styles = ET.fromstring(archive.read('word/styles.xml'))
            if styles.find('.//w:vanish', NS) is not None:
                return None
        parts = [name for name in names if re.fullmatch(
            r'word/(?:document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml', name)]
        if 'word/document.xml' not in parts:
            return None
        result = {}
        body = None
        for name in sorted(parts):
            raw = archive.read(name)
            if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
                return None
            root = ET.fromstring(raw)
            # Neither source reader may silently discard a revision, field,
            # textbox, external chunk, hidden run, or embedded object.
            unsupported = {'del', 'ins', 'moveFrom', 'moveTo', 'instrText', 'fldSimple',
                           'txbxContent', 'altChunk', 'vanish', 'object', 'subDoc', 'contentPart'}
            if any(node.tag in {'{'+W+'}'+tag for tag in unsupported} for node in root.iter()):
                return None
            paragraphs = _paragraphs_et(root)
            if paragraphs != _paragraphs_dom(raw):
                return None
            result[name] = paragraphs
            if name == 'word/document.xml':
                body = root.find('w:body', NS)
            elif any(node.tag.rsplit('}', 1)[-1] in {'drawing', 'pict'} for node in root.iter()):
                return None
        if body is None:
            return None
        return body, result


def _one(pattern, text):
    matches = list(re.finditer(pattern, text, re.I | re.M))
    return matches[0] if len(matches) == 1 else None


def closed_word_roster(content):
    """Only one complete numbered contract and exactly reconciled recipient."""
    try:
        packet = _read_parts(content)
        if packet is None:
            return None
        body, parts = packet
        paragraphs = parts['word/document.xml']
        text = '\n'.join(paragraphs)
        headings = list(re.finditer(r'Part\s+(?:I|l)\s*Information\s+Concerning\s+Insurance\s+Contract', text, re.I))
        if len(headings) == 2:
            return _closed_word_addendum(content, body, parts, headings)
        if len(headings) != 1:
            return None
        # A logo before the form is allowed. Images in or after the completed
        # form cannot serve as unread payment or recipient evidence.
        in_form = False
        for element in body:
            element_text = ' '.join(_paragraphs_et(element))
            if re.search(r'Part\s+(?:I|l)\s*Information\s+Concerning\s+Insurance\s+Contract', element_text, re.I):
                in_form = True
            if in_form and any(node.tag.rsplit('}', 1)[-1] in {'drawing', 'pict'} for node in element.iter()):
                return None
        form = text[headings[0].start():]
        welfare = _one(r'Part\s+(?:III|lll)\s+Welfare\s+Benefit\s+Contract\s+Information', form)
        if welfare is None:
            return None
        contract_match = _one(r'\(d\)\s*Contract\s+or\s+identification\s+number\s*:\s*([A-Za-z0-9/-]+)\s*$', form[:welfare.start()])
        section = _one(r'^\s*2\s*\.?\s*Insurance\s+fees\s+and\s+commissions\s+paid\s+to\s+agents,\s*brokers,\s*and\s*other\s+persons\s*$', form)
        if contract_match is None or section is None or section.start() >= welfare.start():
            return None
        header = form[:section.start()]
        ein = _one(r'\(b\)\s*EIN\s*:\s*(\d{2}-\d{7})\b', header)
        naic = _one(r'\(c\)\s*NAIC\s+code\s*:\s*(\d{5})\b', header)
        persons = _one(r'\(e\)\s*Approximate\s+number\s+of\s+persons\s+covered\s+at\s+the\s+end\s+of\s+policy\s+or\s+contract\s+year\s*:\s*\*?\s*(\d+)\s*$', header)
        period = _one(r'\(f\)\s*from\s*:\s*(\d{1,2}/\d{1,2}/\d{4})\s*\(g\)\s*to\s*:\s*(\d{1,2}/\d{1,2}/\d{4})', header)
        if any(match is None for match in (ein, naic, persons, period)):
            return None
        beginning, ending = [datetime.strptime(value, '%m/%d/%Y').strftime('%m/%d/%Y') for value in period.groups()]
        payments = form[section.end():welfare.start()]
        recipient = _one(r'^\s*\(a\)\s*Name\s+and\s+address\s+of\s+the\s+agents,\s*brokers\s+or\s+other\s+persons\s+to\s+whom\s+commissions\s+or\s+fees\s+were\s+paid\s*:\s*$', payments)
        commission = _one(r'^\s*\(b\)\s*Amount\s+of\s+commissions\s+paid\s*:\s*'+MONEY+r'\s*$', payments)
        fees = _one(r'^\s*\(c\)\s*Fees\s+paid\s*/\s*Amount\s*:\s*'+MONEY+r'\s*$', payments)
        purpose = _one(r'^\s*\(d\)\s*Fees\s+paid\s*/\s*Purpose\s*:\s*([^\n]*)$', payments)
        code = _one(r'^\s*\(e\)\s*Organizational\s+Code\s*:\s*(0?\d)\s*$', payments)
        if any(match is None for match in (recipient, commission, fees, purpose, code)):
            return None
        if not recipient.end() < commission.start() < fees.start() < purpose.start() < code.start():
            return None
        summary = payments[:recipient.start()]
        totals = [_one(label+r'\s*:\s*'+MONEY, summary) for label in (
            r'Total\s+amount\s+of\s+commissions\s+paid', r'Total\s+fees\s+paid/amount')]
        if any(match is None for match in totals):
            return None
        amounts = [Decimal(commission[1].replace(',', '')), Decimal(fees[1].replace(',', ''))]
        if amounts != [Decimal(match[1].replace(',', '')) for match in totals]:
            return None
        name_address = [line.strip() for line in payments[recipient.end():commission.start()].splitlines() if line.strip()]
        if len(name_address) < 2 or any(re.search(r'\$|\([a-e]\)|\b(?:Total|Bonus|Commission|Fee)\b', line, re.I) for line in name_address):
            return None
        row = _row(name_address[0], name_address[1:], str(amounts[0]), str(amounts[1]), 1,
                   payments.strip(), provider='Two native OOXML paragraph readers; complete numbered recipient')
        if row is None:
            return None
        row.organization_code = str(int(code[1]))
        row.organization_code_defaulted = False
        # Every monetary token in all content parts must belong to a labelled
        # form cell. Generic cover-letter discussion is not a paid addendum.
        expected = [match[1] for match in totals] + [commission[1], fees[1]]
        following = form[welfare.end():]
        for label in (r'Total\s+premiums\s+or\s+subscription\s+charges\s+paid\s+to\s+carrier',
                      r'Total\s+Fees\s+paid\s+to\s+carrier',
                      r'Organization\s+not\s+reported\s+in\s+Part\s+1,\s*item\s+2\s+above'):
            values = list(re.finditer(label+r'\s*:\s*'+MONEY, following, re.I))
            if len(values) > 1:
                return None
            expected.extend(match[1] for match in values)
        normalized = lambda values: Counter(Decimal(value.replace(',', '')) for value in values)
        all_text = '\n'.join('\n'.join(part) for part in parts.values())
        if normalized(ALL_CASH.findall(all_text)) != normalized(expected):
            return None
        # A CFR citation is not money. Other unexplained decimal cells,
        # including excessive precision, cannot disappear from the inventory.
        monetary_text = re.sub(r'\b\d+\s+CFR\s+\d+\.\d+(?:-\d+\([a-z]\))?', '', all_text, flags=re.I)
        if normalized(BARE_MONEY.findall(monetary_text)) != normalized(expected):
            return None
        mark_section_totals([row], str(amounts[0]), str(amounts[1]), row.evidence)
        mark_closed_roster([row], 'One labelled Word recipient reconciles both category totals; all native content-part monetary cells are accounted for.')
        sha = hashlib.sha256(content).hexdigest()
        coverage = {'source_sha256': sha, 'source_format': 'DOCX_NATIVE_PARAGRAPHS',
                    'page_count': 1, 'pages': [{'page': 1, 'readable': True,
                    'text_sha256': hashlib.sha256(all_text.encode()).hexdigest()}],
                    'parts': sorted(parts), 'source_unit': 'Complete Word body and auxiliary content parts, not rendered pagination'}
        proof = ClosedSourceProof(sha, _fingerprint([row]), hashlib.sha256(
            json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
        return WordSource(contract_match[1], [row], proof, coverage, persons[1], beginning, ending,
                          {'persons': persons[0], 'period': period[0]})
    except (ValueError, TypeError, KeyError, zipfile.BadZipFile, ET.ParseError):
        return None


def _closed_word_addendum(content, body, parts, headings):
    """Close a native main form and its same-plan, same-contract bonus form."""
    from app.services.schedule_a_compensation_addendum import addendum_roster,RECIPIENT
    text='\n'.join(parts['word/document.xml'])
    boundaries=list(re.finditer(r'(?im)^\s*Addendum\s+to\s+Schedules?\s+A\b',text))
    if len(boundaries)!=1 or not headings[0].start()<boundaries[0].start()<headings[1].start():
        return None
    main,extra=text[:boundaries[0].start()],text[boundaries[0].start():]
    in_form=False
    for element in body:
        if re.search(r'Part\s+(?:I|l)\s*Information\s+Concerning\s+Insurance\s+Contract',
                ' '.join(_paragraphs_et(element)),re.I):in_form=True
        if in_form and any(node.tag.rsplit('}',1)[-1] in {'drawing','pict'} for node in element.iter()):
            return None
    rows=addendum_roster([(1,main),(2,extra)])
    if len(rows)!=2 or len(list(RECIPIENT.finditer(text)))!=2:
        return None
    welfare=_one(r'Part\s+(?:III|lll)\s+Welfare\s+Benefit\s+Contract\s+Information',main)
    section=_one(r'^\s*2\s*\.?\s*Insurance\s+fees\s+and\s+commissions\s+paid\s+to\s+agents,\s*brokers,\s*and\s*other\s+persons\s*$',main)
    if welfare is None or section is None or section.start()>=welfare.start():return None
    header=main[headings[0].start():section.start()]
    contract=_one(r'\(d\)\s*Contract\s+or\s+identification\s+number\s*:\s*([A-Za-z0-9/-]+)\s*$',header)
    ein=_one(r'\(b\)\s*EIN\s*:\s*(\d{2}-\d{7})\b',header)
    naic=_one(r'\(c\)\s*NAIC\s+code\s*:\s*(\d{5})\b',header)
    persons=_one(r'\(e\)\s*Approximate\s+number\s+of\s+persons\s+covered\s+at\s+the\s+end\s+of\s+policy\s+or\s+contract\s+year\s*:\s*\*?\s*(\d+)\s*$',header)
    period=_one(r'\(f\)\s*from\s*:\s*(\d{1,2}/\d{1,2}/\d{4})\s*\(g\)\s*to\s*:\s*(\d{1,2}/\d{1,2}/\d{4})',header)
    if any(m is None for m in (contract,ein,naic,persons,period)):return None
    dates=[datetime.strptime(value,'%m/%d/%Y') for value in period.groups()]
    if dates[0]>dates[1]:return None
    # Four main recipient/summary cells, one separate bonus, and the known
    # welfare cells must account for all money in every native content part.
    main_payments=main[section.end():welfare.start()]
    expected=ALL_CASH.findall(main_payments)+ALL_CASH.findall(extra)
    if len(ALL_CASH.findall(main_payments))!=4 or len(ALL_CASH.findall(extra))!=1:return None
    following=main[welfare.end():]
    for label in (r'Total\s+premiums\s+or\s+subscription\s+charges\s+paid\s+to\s+carrier',
                  r'Total\s+Fees\s+paid\s+to\s+carrier',
                  r'Organization\s+not\s+reported\s+in\s+Part\s+1,\s*item\s+2\s+above'):
        values=list(re.finditer(label+r'\s*:\s*'+MONEY,following,re.I))
        if len(values)>1:return None
        expected.extend(m[1] for m in values)
    all_text='\n'.join('\n'.join(part) for part in parts.values())
    normalize=lambda values:Counter(Decimal(value.replace(',','')) for value in values)
    if normalize(ALL_CASH.findall(all_text))!=normalize(expected):return None
    monetary_text=re.sub(r'\b\d+\s+CFR\s+\d+\.\d+(?:-\d+\([a-z]\))?','',all_text,flags=re.I)
    if normalize(BARE_MONEY.findall(monetary_text))!=normalize(expected):return None
    for section_number,row in enumerate(rows,1):
        # Both sections are in the same native body. These are logical source
        # references, never a claim about Word's rendered page breaks.
        row.source_page=1
        if str(row.organization_code or '').isdigit():row.organization_code=str(int(row.organization_code))
        for evidence in row.evidence:evidence.page=1
        for component in row.payment_components:
            component.source_page=1
            component.component_id=f'word-body-section-{section_number}-'+component.component_id
    mark_closed_roster(rows,'The complete native Word main form and same-plan/contract bonus addendum reconcile every recipient and all monetary cells; Schedule C is blank.')
    sha=hashlib.sha256(content).hexdigest()
    coverage={'source_sha256':sha,'source_format':'DOCX_NATIVE_PARAGRAPHS','page_count':1,
        'pages':[{'page':1,'readable':True,'text_sha256':hashlib.sha256(all_text.encode()).hexdigest()}],
        'parts':sorted(parts),'source_unit':'Complete Word body and auxiliary content parts, not rendered pagination',
        'native_body_sections':2}
    proof=ClosedSourceProof(sha,_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
    return WordSource(contract[1],rows,proof,coverage,persons[1],dates[0].strftime('%m/%d/%Y'),dates[1].strftime('%m/%d/%Y'),
        {'persons':persons[0],'period':period[0]})


def _field_updates(fields, source):
    from app.models import ExtractionValidationResult
    role_values = {
        'schedule_a_part_i_1e_persons_covered_end_of_policy_year': (source.persons, source.field_quotes['persons']),
        'schedule_a_part_i_1f_policy_year_beginning_date': (source.beginning, source.field_quotes['period']),
        'schedule_a_part_i_1g_policy_year_ending_date': (source.ending, source.field_quotes['period']),
        'schedule_a_part_i_3b_amount_of_commissions': (source.rows[0].commission_total, source.rows[0].commission_source_text),
        'schedule_a_part_i_3c_amount_of_fees': (source.rows[0].fee_total, source.rows[0].fee_source_text),
    }
    if len(source.rows)>1:
        from app.services.schedule_a_broker_source_repair import set_corroborated_totals
        totals=NormalizedExtractionResult(provider='Complete native Word recipient cells',fields=[])
        set_corroborated_totals(totals,source.rows,corroboration='two complete native Word readers, same-contract main form and named bonus addendum')
        for field in totals.fields:
            key=('schedule_a_part_i_3b_amount_of_commissions' if field.field_name.startswith('3b.') else 'schedule_a_part_i_3c_amount_of_fees')
            role_values[key]=(field.value,field.source_text)
    updates = []
    for field in fields:
        if (field.mapped_rule_key not in role_values
                or field.status in {ExtractedFieldStatus.EDITED, ExtractedFieldStatus.IGNORED}
                or field.keep_current_context
                or field.proposed_value not in {'', field.value}
                or re.search(r'reviewer|manual|marked missing|user|client[- ]approved|the client approved', field.status_reason or '', re.I)
                or any(v.status == 'PASS' and re.search(r'client[- ]approved|the client approved', v.reason or '', re.I)
                       for v in field.validation_results)):
            continue
        value, quote = role_values[field.mapped_rule_key]
        if field.mapped_rule_key in {'schedule_a_part_i_3b_amount_of_commissions', 'schedule_a_part_i_3c_amount_of_fees'}:
            from app.services.schedule_a_broker_source_repair import verified_payment_total_update
            native = NormalizedExtractionField(field_name=field.mapped_label or field.source_field_name,
                value=value, page=1, source_text=quote, confidence=.99)
            after = verified_payment_total_update(field, native)
            if after and field.model_dump(exclude={'updated_at'}) != after.model_dump(exclude={'updated_at'}):
                updates.append((field, after))
            continue
        replaced = {'source_evidence', 'source_value_conflict', 'candidate_conflict',
                    'persons_covered_semantics', 'word_source_role'}
        validations = [v for v in field.validation_results if v.validator not in replaced]
        validations.append(ExtractionValidationResult(validator='word_source_role', status='PASS',
            reason='Explicit numbered role agrees across the complete original Word content parts.', normalized_value=value))
        blocked = any(v.status == 'ERROR' for v in validations)
        after = field.model_copy(update={'value': value, 'proposed_value': '' if blocked else value,
            'source_text': quote, 'page': 1, 'confidence': .99, 'validation_results': validations,
            'status': ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason': field.status_reason if blocked else 'Explicit Word source role verified from original native content.',
            'updated_at': datetime.utcnow()}, deep=True)
        if field.model_dump(exclude={'updated_at'}) != after.model_dump(exclude={'updated_at'}):
            updates.append((field, after))
    return updates


async def verify_stored_word_source(repo, filing, fields, document):
    from app.services.storage import StorageService
    from app.services.schedule_a_broker_source_repair import set_corroborated_totals
    content = await asyncio.to_thread(StorageService().load_pdf, document['s3_key'],
        document.get('s3_bucket') or filing.s3_bucket, document.get('storage_path'))
    if hashlib.sha256(content).hexdigest() != document.get('source_sha256'):
        return filing, fields
    source = await asyncio.to_thread(closed_word_roster, content)
    if source is None:
        return filing, fields
    normalize = lambda value: re.sub(r'[^a-z0-9]', '', value.lower())
    contracts = {normalize(f.value) for f in fields
                 if f.mapped_rule_key == 'schedule_a_part_i_1d_contract_policy_number' and f.value}
    if contracts != {normalize(source.contract)}:
        return filing, fields
    protected = bool(getattr(filing.schedule_a_broker_roster, 'reviewer_confirmation', None) or any(
        v.validator.startswith('reviewer_') and v.status == 'PASS'
        for row in filing.schedule_a_broker_rows for v in row.validation_results))
    updates = _field_updates(fields, source)
    values = {}
    if not protected:
        result = NormalizedExtractionResult(provider='Stored native Word source verification', fields=[],
            schedule_a_broker_rows=source.rows, raw={'independent_source_page_coverage': source.coverage})
        set_corroborated_totals(result, source.rows, corroboration='complete original Word content parts and two native XML readers')
        attest_source_broker_roster(result, source.rows, source.proof.source_sha256, native_proof=source.proof)
        roster = source_roster_review(source.rows, result.schedule_a_broker_roster)
        if roster.mode != 'REPLACE':
            return filing, fields
        values = {'schedule_a_broker_rows': source.rows, 'schedule_a_broker_roster': roster}
    if not updates and not values:
        return filing, fields
    saved = await repo.save_source_verification(filing, updates, values)
    if not saved:
        return (await repo.get_filing(filing.id)) or filing, await repo.list_fields(filing.id)
    await repo.add_audit(AuditLog(filing_id=filing.id, event='stored_schedule_a_word_verified',
        message='Original Word recipient, both category totals and explicit source roles verified without reupload or approval.',
        details={'source_sha256': source.proof.source_sha256, 'source_format': 'DOCX_NATIVE_PARAGRAPHS'}))
    by_id = {old.id: new for old, new in updates}
    return saved, [by_id.get(field.id, field) for field in fields]
