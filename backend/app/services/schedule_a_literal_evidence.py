"""Keep parser provenance separate from text actually present in a source page."""
import re
from datetime import datetime

from app.models import ExtractedFieldStatus, NormalizedExtractionField, NormalizedExtractionResult, SourceEvidence

PARSER_REFERENCES = frozenset(text.casefold() for text in (
    'Guardian Schedule A/5500 parser', 'Cigna G2050A Schedule A parser',
    'Delta Dental Schedule A parser', 'First Unum ERISA Schedule A parser',
    'ACE Schedule A parser', 'Mount Sinai membership invoice parser',
    'American Heritage multi-benefit Schedule A parser', 'Sun Life Schedule A parser',
    'Reliance Standard Schedule A parser', 'Vision Service Plan labelled Schedule A report',
))
_IDENTITY_PREFIXES = ('1a.', '1b.', '1c.', '1d.', '1e.', '1f.', '1g.')


def is_parser_reference(text):
    normalized = re.sub(r'\s+', ' ', str(text or '')).strip().casefold()
    return normalized in PARSER_REFERENCES or _is_eyemed_caption(normalized)


def _is_eyemed_caption(text):
    # Summary provenance may include the selected contract, not a source quote.
    # An actual statement containing a value/label must not match this grammar.
    return bool(re.fullmatch(r'eyemed vision worksheet(?: vision)?'
        r'(?: [0-9][0-9/,\-]*(?: [0-9][0-9/,\-]*)*)?',
        re.sub(r'\s+', ' ', str(text or '')).strip().casefold()))


def _quote_field(field_name, reference):
    return field_name.startswith(_IDENTITY_PREFIXES) or (
        field_name.startswith('10a.') and _is_eyemed_caption(reference))


def _literal_supports(field, text):
    # Do not join unrelated digit runs across cells to manufacture support.
    value = str(field.value or '').strip()
    if field.field_name.startswith(('1f.', '1g.')):
        from app.services.schedule_a_extraction_pipeline import _normalized_date
        target = _normalized_date(value)
        return bool(target and any(_normalized_date(candidate) == target
            for candidate in re.findall(r'\b\d{1,4}[/-]\d{1,2}[/-]\d{1,4}\b', text)))
    if field.field_name.startswith('1b.'):
        digits = re.sub(r'\D', '', value)
        return len(digits) == 9 and any(re.sub(r'\D', '', candidate) == digits
            for candidate in re.findall(r'(?<!\d)\d{2}[ -]?\d{7}(?!\d)', text))
    if re.fullmatch(r'[\d,]+', value):
        return bool(re.search(r'(?<![\w.,])' + re.escape(value) + r'(?![\w.,])', text))
    key = lambda v: re.sub(r'[^a-z0-9]+', ' ', v.casefold()).strip()
    return bool(key(value) and (' '+key(value)+' ') in (' '+key(text)+' '))


def bind_parser_source_evidence(fields, pages):
    """Bind native identity fields to literal quotes; an absent quote stays absent.

    This does not establish policy ownership, resolve conflicting candidates,
    validate a broker roster, or turn a derived/default value into printed data.
    """
    for field in fields:
        if not is_parser_reference(field.source_text):
            continue
        reference = field.source_text
        actual = [e for e in field.evidence if e.source_text and not is_parser_reference(e.source_text)]
        if actual:
            # Real evidence owns validation even if a legacy top-level label remains.
            field.source_text = actual[0].source_text
            field.page = actual[0].page
            continue
        field.source_text = None
        field.evidence = [e.model_copy(update={'source_text':None}) for e in field.evidence]
        if not _quote_field(field.field_name, reference):
            continue
        ordered = sorted(pages, key=lambda p: (p[0] != field.page, p[0]))
        quote = None
        for page, text in ordered:
            lines = [re.sub(r'\s+', ' ', line).strip() for line in text.splitlines() if line.strip()]
            for width in (1, 2, 3):
                quote = next(('\n'.join(lines[i:i+width]) for i in range(len(lines))
                              if _literal_supports(field, ' '.join(lines[i:i+width]))), None)
                if quote:
                    break
            if quote:
                field.page = page
                field.source_text = quote
                field.evidence = [SourceEvidence(provider=reference, page=page, source_text=quote)]
                break
    return fields


def recoverable_parser_field(field):
    from app.services.single_value_policy import informational_validation
    return bool(_quote_field(field.mapped_label or field.source_field_name, field.source_text)
        and is_parser_reference(field.source_text) and field.value.strip()
        and field.status not in {ExtractedFieldStatus.EDITED, ExtractedFieldStatus.IGNORED}
        and not field.keep_current_context and field.proposed_value in ('', field.value)
        and not re.search(r'reviewer|manual|marked missing|user|client[- ]approved|the client approved', field.status_reason or '', re.I)
        and not any(v.status == 'PASS' and re.search(r'client[- ]approved|the client approved', v.reason or '', re.I)
                    for v in field.validation_results)
        and not any(v.status == 'ERROR' and v.validator != 'source_value_conflict'
                    and not informational_validation(v) for v in field.validation_results))


def recover_parser_field_quotes(fields, pages):
    from app.services.schedule_a_extraction_pipeline import resolve_schedule_a_result
    updates = []
    for field in fields:
        if not recoverable_parser_field(field):
            continue
        native = NormalizedExtractionField(field_name=field.mapped_label or field.source_field_name,
            value=field.value, candidate_values=[field.value], confidence=field.confidence,
            page=field.page, source_text=field.source_text)
        bind_parser_source_evidence([native], pages)
        if not native.source_text:
            # A caption is not a contradictory quote. Older extracted values
            # still follow the approved missing-evidence scalar policy, but
            # must not acquire a source page or a claim of verification.
            native.page = None
        resolve_schedule_a_result(NormalizedExtractionResult(provider='Stored literal source recovery', fields=[native]))
        if native.decision != 'AUTOMATIC' or any(v.status == 'ERROR' for v in native.validation_results):
            continue
        updates.append((field, field.model_copy(update={'proposed_value':field.value,
            'status':ExtractedFieldStatus.MATCHED if native.source_text else ExtractedFieldStatus.LOW_CONFIDENCE,
            'page':native.page, 'source_text':native.source_text,
            'validation_results':native.validation_results,
            'status_reason':('Replaced parser metadata with literal evidence from the hash-verified stored PDF.'
                if native.source_text else 'Automatic extraction requires a source page and source text that supports the extracted value.'),
            'updated_at':datetime.utcnow()}, deep=True)))
    return updates
