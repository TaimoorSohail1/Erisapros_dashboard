"""Select a policy base only for the recognized, separately printed zero unit.

This is a source-format correction, not arbitrary trailing-zero trimming. Keep
the original extraction and quote, and leave every reviewer-owned value alone.
"""
import re
from app.models import DocumentType, ExtractedFieldStatus

CONTRACT='schedule_a_part_i_1d_contract_policy_number'


def normalize_source_contract_fields(fields):
    from app.services.schedule_a_group_workflow import _has_reviewer_choice
    by_key={f.mapped_rule_key:f for f in fields}
    policy=by_key.get(CONTRACT)
    carrier=by_key.get('schedule_a_part_i_1a_name_of_insurance_company')
    ein=by_key.get('schedule_a_part_i_1b_insurance_carrier_ein')
    if (not policy or any(sum(f.mapped_rule_key==key for f in fields)!=1 for key in (
                CONTRACT,'schedule_a_part_i_1a_name_of_insurance_company','schedule_a_part_i_1b_insurance_carrier_ein'))
            or policy.source_document_type!=DocumentType.SCHEDULE_A or not policy.page
            or policy.status!=ExtractedFieldStatus.MATCHED or _has_reviewer_choice(policy)
            or not carrier or not str(carrier.proposed_value or carrier.value or '').strip()
            or not ein or len(re.sub(r'\D','',ein.proposed_value or ein.value))!=9):
        return fields
    quotes=re.findall(r'^[ \t]*(?:\([ \t]*d[ \t]*\)[ \t]*Contract[ \t]+or[ \t]+identification'
        r'[ \t]+number|(?:Group[ \t]+)?Policy[ \t]+Number|Contract[ \t]+(?:or[ \t]+identification[ \t]+)?Number)'
        r'[ \t]*:[ \t]*([^\r\n]*)',policy.source_text or '',re.I|re.M)
    quotes=list(dict.fromkeys(quotes))
    match=re.fullmatch(r'([A-Za-z0-9]+)[ \t]+00000[ \t]*',quotes[0]) if len(quotes)==1 else None
    if not match:
        return fields
    base=match[1]
    key=lambda v:re.sub(r'[^A-Z0-9]','',str(v or '').upper())
    if (key(policy.value)!=key(base+'00000')
            or key(policy.proposed_value or policy.value) not in {key(policy.value),key(base)}):
        return fields
    warning='The separately printed zero reporting unit is retained in the original reading; the selected contract uses the printed policy base.'
    selected=policy.model_copy(deep=True,update={'proposed_value':base,
        'processing_warnings':list(dict.fromkeys([*policy.processing_warnings,warning]))})
    return [selected if field is policy else field for field in fields]


def refresh_restored_automatic_proposal(review, fields):
    """Correct only a restored, unconfirmed machine proposal, never an uncertain send."""
    match=review.schedule_a_match if review else None
    if (not match or not match.get('create_new') or match.get('source')!='AUTO_NEW_SCHEDULE_A'
            or match.get('new_target_confirmed') or review.schedule_a_restore_success is not True):
        return review
    normalized=normalize_source_contract_fields(fields)
    if normalized is fields:
        return review
    policy=next((f for f in normalized if f.mapped_rule_key==CONTRACT),None)
    ein=next((f for f in fields if f.mapped_rule_key=='schedule_a_part_i_1b_insurance_carrier_ein'),None)
    if (not policy or not ein or policy.proposed_value==policy.value
            or str(match.get('contract') or '')!=policy.value
            or re.sub(r'\D','',str(match.get('carrier_ein') or ''))!=re.sub(r'\D','',ein.proposed_value or ein.value)):
        return review
    return review.model_copy(deep=True,update={'schedule_a_match':{**match,'contract':policy.proposed_value}})
