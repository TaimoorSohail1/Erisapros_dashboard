"""A source-backed spelling correction is narrower than carrier-name matching."""
import re
from app.models import ExtractedFieldStatus


def _one_edit(a,b):
    if a==b or abs(len(a)-len(b))>1:return False
    if len(a)==len(b):return sum(x!=y for x,y in zip(a,b))==1
    short,long=(a,b) if len(a)<len(b) else (b,a)
    return any(long[:i]+long[i+1:]==short for i in range(len(long)))


def _source_identifiers_verified(fields,current):
    from app.services.schedule_a_extraction_pipeline import _source_text_supports_value
    from app.services.single_value_policy import scalar_issues
    for key,tag,normalize in [
        ('schedule_a_part_i_1b_insurance_carrier_ein','InsCarrierEIN',lambda v:re.sub(r'\D','',v)),
        ('schedule_a_part_i_1d_contract_policy_number','InsContractNum',lambda v:re.sub(r'[^a-z0-9]','',v.casefold())),
    ]:
        matches=[f for f in fields if f.mapped_rule_key==key]
        if len(matches)!=1:return False
        identity=matches[0]
        value=str(identity.proposed_value or identity.value or '')
        if (identity.status==ExtractedFieldStatus.LOW_CONFIDENCE or scalar_issues(identity)[0]
                or not identity.page or not _source_text_supports_value(identity.value,identity.source_text or '')
                or not normalize(value) or normalize(value)!=normalize(str(identity.value or ''))
                or normalize(value)!=normalize(str(current.get(tag) or ''))):return False
        if tag=='InsCarrierEIN' and len(normalize(value))!=9:return False
    return True


def _source_identity_verified(field,fields,current):
    from app.services.schedule_a_extraction_pipeline import _source_text_supports_value
    from app.services.single_value_policy import scalar_issues
    return bool(field.page and _source_text_supports_value(field.value,field.source_text or '')
        and field.status!=ExtractedFieldStatus.LOW_CONFIDENCE and not scalar_issues(field)[0]
        and _source_identifiers_verified(fields,current))


def source_verified_carrier_spelling(field,fields,current):
    source=re.findall(r'[a-z0-9]+',str(field.proposed_value or field.value).casefold())
    stored=re.findall(r'[a-z0-9]+',str(current.get('InsCarrierName') or '').casefold())
    if len(source)!=len(stored):return False
    different=[(a,b) for a,b in zip(source,stored) if a!=b]
    return (len(different)==1 and min(map(len,different[0]))>=6 and _one_edit(*different[0])
        and _source_identity_verified(field,fields,current))


def source_verified_carrier_shorthand(field,fields,current):
    # Keep geographic/affiliate/brand words. Only generic legal descriptors may
    # be omitted, and both printed identifiers must establish the same carrier.
    from app.services.single_value_policy import scalar_issues
    if (field.status in {ExtractedFieldStatus.EDITED, ExtractedFieldStatus.IGNORED}
            or field.keep_current_context
            or re.search(r'reviewer|manual|client[- ]approved', field.status_reason or '', re.I)
            or any(v.status == 'PASS' and re.search(r'client[- ]approved|the client approved', v.reason or '', re.I)
                   for v in field.validation_results)):
        return False
    generic={'the','life','insurance','company','co','corporation','corp','inc','incorporated','of','america'}
    words=lambda value:tuple(w for w in re.findall(r'[a-z0-9]+',str(value or '').casefold()) if w not in generic)
    source=words(field.proposed_value or field.value);stored=words(current.get('InsCarrierName'))
    if not source or source!=stored:return False
    if _source_identity_verified(field,fields,current):return True
    # This fallback retains an existing name; it does not approve the unquoted
    # extraction, manufacture evidence, or authorize a carrier-name write.
    # A real quote/reference or a changed proposal must keep its source review.
    return bool(not str(field.source_text or '').strip()
        and field.status in {ExtractedFieldStatus.MATCHED, ExtractedFieldStatus.LOW_CONFIDENCE}
        and str(field.proposed_value or '').strip() in {'', str(field.value or '').strip()}
        and not scalar_issues(field)[0] and _source_identifiers_verified(fields,current))


def source_verified_carrier_reporter(field, fields, current):
    """Keep an existing report-compiler name only for an explicitly linked policy.

    This does not equate the compiler and insurer as legal entities, create an
    alias, or update either name. The source must state the relationship, and
    both printed policy identifiers must match the selected FTW record.
    """
    if (field.status in {ExtractedFieldStatus.EDITED, ExtractedFieldStatus.IGNORED}
            or field.keep_current_context
            or re.search(r'reviewer|manual|client[- ]approved', field.status_reason or '', re.I)
            or any(v.status == 'PASS' and re.search(r'client[- ]approved|the client approved', v.reason or '', re.I)
                   for v in field.validation_results)):
        return False
    match = re.fullmatch(
        r'Information\s+Compiled\s+By\s*:\s*([A-Za-z][A-Za-z &.,\'-]{2,100}?)'
        r'\s+on\s+behalf\s+of\s+(?:the\s+)?([A-Za-z][A-Za-z &.,\'-]{2,120})',
        str(field.source_text or '').strip(), re.I,
    )
    if not match:
        return False
    def name(value):
        value = re.sub(r'^the\s+', '', str(value or '').strip(), flags=re.I)
        return re.sub(r'[^a-z0-9]', '', value.casefold())
    return bool(name(current.get('InsCarrierName')) == name(match[1])
        and name(field.proposed_value or field.value) == name(match[2])
        and _source_identity_verified(field, fields, current))
