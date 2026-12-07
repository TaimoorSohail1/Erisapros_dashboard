"""Recover a held premium only from an owned, independently read source role."""
from datetime import datetime
from decimal import Decimal,InvalidOperation
from io import BytesIO
import hashlib,json,re

from app.models import (DocumentType,FormType,FieldPriority,ExtractedFieldStatus,
    NormalizedExtractionField,SourceEvidence,ExtractionValidationResult)

RULE='schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier'
LABEL='10a. Total premiums or subscription charges paid to carrier'


def financial_role_candidate(field):
    from app.services.schedule_a_source_verification import _reviewer_owned
    return (field.mapped_rule_key==RULE and field.form_type==FormType.SCHEDULE_A
        and field.source_document_type==DocumentType.SCHEDULE_A and field.priority!=FieldPriority.IGNORE
        and field.status==ExtractedFieldStatus.LOW_CONFIDENCE and field.proposed_value in ('',field.value)
        and not _reviewer_owned(field)
        and any(v.status=='ERROR' and v.validator=='candidate_conflict' for v in field.validation_results))


def _owned_premium(pages):
    from app.services.schedule_a_semantic_layer import SemanticDocument,_premium_candidates,_premium_section_owners
    doc=SemanticDocument.from_page_texts(pages)
    if len(doc.groups)>1:return None
    candidates=_premium_candidates(doc)
    try:values={Decimal(c.value.replace(',','').replace('$','').strip()) for c in candidates}
    except InvalidOperation:return None
    if len(values)!=1:return None
    owners=_premium_section_owners(doc);by_location={(line.page,line.row):owners.get(line) for line in doc.lines}
    owned=[c for c in candidates if by_location.get((c.page,c.row))=='NONEXPERIENCE']
    return (owned[0],next(iter(values))) if owned else None


def financial_role_updates(content,pages,fields):
    targets=[f for f in fields if financial_role_candidate(f)]
    if len(targets)!=1 or sum(f.mapped_rule_key==RULE for f in fields)!=1:return []
    from app.services.schedule_a_policy_pair_cells import native_policy_pair_roles
    header=native_policy_pair_roles(content,pages)
    if not header:return []
    for key,role in [('1a_name_of_insurance_company','carrier'),('1b_insurance_carrier_ein','ein'),
            ('1c_naic_code','naic'),('1d_contract_policy_number','contract')]:
        identity=[f for f in fields if f.mapped_rule_key=='schedule_a_part_i_'+key]
        if len(identity)!=1:return []
        normalize=(lambda v:re.sub(r'[^a-z0-9]','',str(v).casefold())) if role in {'carrier','ein'} else (lambda v:re.sub(r'\s+','',str(v)).casefold())
        if normalize(identity[0].value)!=normalize(header[role]):return []
    first=_owned_premium(pages)
    if not first:return []
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    with pdfplumber.open(BytesIO(content)) as doc:
        independent=[(i+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '') for i,p in enumerate(doc.pages)]
    second=_owned_premium(independent)
    if not second or first[1]!=second[1]:return []
    candidate=first[0];native=NormalizedExtractionField(field_name=LABEL,value=candidate.value,
        candidate_values=[candidate.value],confidence=.99,page=candidate.page,source_text=candidate.source_text,
        evidence=[SourceEvidence(provider='Independent native nonexperience premium role',page=candidate.page,source_text=candidate.source_text)])
    from app.services.schedule_a_extraction_pipeline import (_validate_field,_validate_source_evidence,
        _validate_candidate_consistency,_validate_financial_section_context)
    checks=[*_validate_field(native),_validate_source_evidence(native),_validate_candidate_consistency(native),_validate_financial_section_context(native)]
    if any(v.status=='ERROR' for v in checks):return []
    old=targets[0];validations=[v for v in old.validation_results if v.validator not in {'candidate_conflict','section_context'}]+checks
    validations.append(ExtractionValidationResult(validator='native_financial_section_role',status='PASS',
        reason='Two source readers agree on the policy-owned nonexperience premium; experience amounts remain separate.',
        normalized_value=json.dumps({'source_sha256':hashlib.sha256(content).hexdigest(),'contract':header['contract'],
            'ein':header['ein'],'period':header['period'],'value':native.value,'source_row':candidate.row},sort_keys=True)))
    blocked=any(v.status=='ERROR' for v in validations)
    new=old.model_copy(update={'value':native.value,'proposed_value':'' if blocked else native.value,
        'source_text':native.source_text,'page':native.page,'confidence':.99,'validation_results':validations,
        'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
        'status_reason':old.status_reason if blocked else 'Recovered the independently verified nonexperience premium role; experience-rated amounts remain separate.',
        'updated_at':datetime.utcnow()},deep=True)
    return [(old,new)]
