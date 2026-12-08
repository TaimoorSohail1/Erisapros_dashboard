"""Field-local interpretation, excluding explanatory form text from candidates."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_AGENCY = re.compile(r'Employee Retirement Income Security Act|Employee Benefits Security Administration',re.I)
_FACTORS = re.compile(r'\b(?:uses?\s+the\s+following\s+factors|coverage\s+factors)\s*:',re.I)


def covered_context(field):
    texts=[field.source_text or '',*(e.source_text or '' for e in field.evidence)]
    return '\n'.join(line for text in texts for line in text.splitlines()
                     if not _AGENCY.search(line) and not _FACTORS.search(line))


def covered_candidates(field):
    values=[field.value,*field.candidate_values]
    if not field.field_name.lower().startswith('1e.'):
        return values
    texts=[field.source_text or '',*(e.source_text or '' for e in field.evidence)]
    from app.services.schedule_a_lives_column import beginning_ending_counts
    pairs=set().union(*(beginning_ending_counts(text) for text in texts))
    if len(pairs)==1:
        begin,end=next(iter(pairs))
        if str(field.value).replace(',','').strip()==end and begin!=end:
            values=[v for v in values if str(v).replace(',','').strip()!=begin]
    notes=[text for text in texts if _FACTORS.search(text)]
    if not notes:return values
    # Only an explicitly labelled numeric total can defeat explanatory factors.
    quotes=[text for text in texts if not _FACTORS.search(text)]
    totals={m.group(1).replace(',','') for text in quotes for m in re.finditer(
        r'(?:approximate\s+number\s+of\s+)?persons?\s+covered\s*(?:at\s+end\s+of\s+(?:policy|contract)\s+year\s*)?[:\s]*([\d,]+)',text,re.I)}
    factors={m.group(1) for text in notes for m in re.finditer(r'\b(?:Individual|Family|Composite|Two[- ]Party)\s+(\d+)\b',text,re.I)}
    if totals=={str(field.value).replace(',','').strip()}:
        return [v for v in values if str(v).replace(',','').strip() not in factors or str(v).replace(',','').strip() in totals]
    return values


def money_proposal(value):
    """Round a literal high-precision monetary result to cents; never parse prose."""
    text=str('' if value is None else value).strip()
    negative=text.startswith('(') and text.endswith(')')
    if negative:text=text[1:-1].strip()
    text=text.removeprefix('$').strip()
    if not re.fullmatch(r'-?\s*(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?',text):return None
    if negative and text.startswith('-'):
        if '$' not in str(value):return None
        text=text.removeprefix('-')
    try:
        number=Decimal(text.replace(',','').replace(' ',''))
        if negative:number=-number
        return format(number.quantize(Decimal('.01'),rounding=ROUND_HALF_UP),'f')
    except InvalidOperation:return None


def is_money_field(field):
    from app.services.ftwilliams_tags import resolve_ftw_update_tag
    return str(resolve_ftw_update_tag(field) or getattr(field, 'xml_tag', '') or '').endswith('Amt')


def normalize_money_proposal(field):
    if (str(getattr(field,'status','')).split('.')[-1] in {'EDITED','IGNORED'}
            or getattr(field, 'keep_current_context', None)):return
    if not is_money_field(field):return
    value=str(field.proposed_value or '')
    if re.search(r'\.\d{3,}\)?$',value):
        canonical=money_proposal(value)
        if canonical is not None:field.proposed_value=canonical
