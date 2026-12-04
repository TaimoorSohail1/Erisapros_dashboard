"""Verify explicitly declared current/legacy policy IDs from original roles.

An alias is never inferred from spelling similarity or a matching FTW value.
"""
from datetime import datetime
import hashlib
from io import BytesIO
import json
import re

from app.models import DocumentType,FormType,ExtractionValidationResult,ExtractedFieldStatus,NormalizedExtractionField,SourceEvidence

RULE='schedule_a_part_i_1d_contract_policy_number'
LABEL='1d. Contract/Policy Number'
VALIDATOR='complete_source_policy_aliases'
BENEFIT_TAGS={'HealthInd','DentalInd','VisionInd','LifeInsurInd','LongTermDisabInd','TempDisabInd'}
REPLACED={'candidate_conflict','source_evidence','source_value_conflict','contract_identifier',VALIDATOR}
PUBLIC_COVER_IMAGES={
    (874,235,'e60e04281d73b2fe62f6743ae975c3a3626ca8142dcc6a65e0359343555fd9a9'),
    (327,220,'fbbb149b4d200fcd49c014fa8df78836be0462246abb86d6a4c392e8d26b54ab'),
}


def _id(value):return re.sub(r'[^A-Z0-9]','',str(value or '').upper())


def _roles(pages):
    packet='\n'.join(text for _,text in pages)
    primary=re.findall(r'Group\s+Identification\s+(?:Number:\s*)?([A-Z0-9/-]{4,40})\b',packet)
    legacy=re.findall(r'Legacy\s+Group\s+ID:\s*([A-Z0-9/-]{4,40})\b',packet)
    if len(primary)!=1 or len(legacy)!=1 or _id(primary[0])==_id(legacy[0]):return None
    selected=[(n,t) for n,t in pages if re.search(r'Legacy\s+Group\s+ID:',t)]
    if len(selected)!=1:return None
    page,text=selected[0]
    carrier=re.findall(r'Name\s+of\s+Carrier:\s*([^\n]+?)\s+-\s+NAIC\s+Code\s*:?\s*(\d{5})\b',text)
    eins=re.findall(r'EIN\s+Number:\s*(\d{2}-\d{7})\b',text)
    periods=re.findall(r'Data\s+for\s+Period:\s*(\d{2}-\d{2}-\d{4})\s+to\s+(\d{2}-\d{2}-\d{4})',text)
    cover=re.findall(r'Group\s+Number\(s\):\s*([A-Z0-9/-]{4,40})\b',pages[0][1])
    if not (len(carrier)==len(eins)==len(periods)==len(cover)==1 and _id(cover[0])==_id(legacy[0])):return None
    if not re.search(r'I\s+certify\s+that\s+the\s+attached\s+information',pages[0][1],re.I):return None
    try:
        start,end=(datetime.strptime(v,'%m-%d-%Y') for v in periods[0])
        if start>end:return None
    except ValueError:return None
    benefit=re.findall(r'Benefits\s+Provided\s+Persons\s+Covered\s*\n[ \t]*([^\n]+?)\s+(\d+(?:,\d{3})*)[ \t]*(?:\n|$)',text)
    benefit_map={'life':'LifeInsurInd','lifeadd':'LifeInsurInd','dental':'DentalInd','vision':'VisionInd',
        'medical':'HealthInd','longtermdisability':'LongTermDisabInd','shorttermdisability':'TempDisabInd'}
    benefit_tag=benefit_map.get(_id(benefit[0][0]).casefold()) if len(benefit)==1 else None
    return {'primary':primary[0],'legacy':legacy[0],'carrier':re.sub(r'\s+',' ',carrier[0][0]).strip(),
        'ein':eins[0],'naic':carrier[0][1],'period':[start.strftime('%m/%d/%Y'),end.strftime('%m/%d/%Y')],
        'benefit_tags':[benefit_tag] if benefit_tag else [],'page':page}


def declared_policy_aliases(content,pages):
    if not pages or len(pages)>12 or not any(re.search(r'Legacy\s+Group\s+ID:',t) for _,t in pages):return None
    selected=_roles(pages)
    if selected is None:return None
    try:
        import pdfplumber
        from pypdf import PdfReader
        from app.services.schedule_a_closed_source import native_source_words_agree
        from app.services.schedule_a_pdf_source import source_page
        from app.services.schedule_a_pdf_annotations import has_unaccounted_annotations
        reader=PdfReader(BytesIO(content))
        if (len(reader.pages)!=len(pages) or reader.trailer['/Root'].get('/AcroForm')
                or has_unaccounted_annotations(reader.pages)):return None
        for n,page in enumerate(reader.pages):
            for picture in page.images:
                pixels=picture.image.convert('RGB')
                if n!=0 or (*pixels.size,hashlib.sha256(pixels.tobytes()).hexdigest()) not in PUBLIC_COVER_IMAGES:return None
        with pdfplumber.open(BytesIO(content)) as document:
            if any(p.images for p in document.pages[1:]):return None
            if any(not (i['bottom']<100 or 400<i['top']<i['bottom']<650) for i in document.pages[0].images):return None
            physical=[(n+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '') for n,p in enumerate(document.pages)]
        if _roles(physical)!=selected or not native_source_words_agree(content,len(pages)):return None
        quote=next(t for n,t in pages if n==selected['page'])
        return {**selected,'kind':'explicit_current_legacy_identifiers','source_sha256':hashlib.sha256(content).hexdigest(),
            'quote_sha256':hashlib.sha256(quote.encode()).hexdigest(),'quote':quote}
    except (ValueError,TypeError,KeyError,IndexError,OSError):return None


def _native(metadata,value):
    chosen=next((v for v in [metadata['primary'],metadata['legacy']] if _id(v)==_id(value)),None)
    if chosen is None:
        if str(value or '').strip():return None
        chosen=metadata['primary']
    data={k:v for k,v in metadata.items() if k!='quote'}
    return NormalizedExtractionField(field_name=LABEL,value=chosen,candidate_values=[chosen],confidence=.99,
        page=metadata['page'],source_text=metadata['quote'],evidence=[SourceEvidence(provider='Independent original current/legacy policy roles',page=metadata['page'],source_text=metadata['quote'])],
        validation_results=[ExtractionValidationResult(validator=VALIDATOR,status='PASS',
            normalized_value=json.dumps(data,sort_keys=True),reason='The original packet explicitly declares both current and legacy group identifiers for one policy; native roles and independent physical source words agree.')])


def explicit_alias_updates(content,pages,fields):
    from app.services.schedule_a_benefit_identity import benefit_identity_candidate,_checks
    candidates=[f for f in fields if f.mapped_rule_key==RULE and benefit_identity_candidate(f)]
    if len(candidates)!=1:return []
    metadata=declared_policy_aliases(content,pages)
    if metadata is None:return []
    field=candidates[0];native=_native(metadata,field.value)
    if native is None:return []
    proof=native.validation_results[0]
    if (field.status==ExtractedFieldStatus.MATCHED and field.value==native.value and field.proposed_value==native.value
            and field.source_text==native.source_text and proof in field.validation_results):return []
    validations=[v for v in field.validation_results if v.validator not in REPLACED]+native.validation_results+_checks(native)
    blocked=any(v.status=='ERROR' for v in validations)
    return [(field,field.model_copy(update={'value':native.value,'proposed_value':'' if blocked else native.value,
        'source_text':native.source_text,'page':native.page,'confidence':.99,'validation_results':validations,
        'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
        'status_reason':field.status_reason if blocked else 'Explicit current and legacy policy IDs verified against independent original source roles.',
        'updated_at':datetime.utcnow()},deep=True))]


def reconcile_explicit_aliases(result,content,pages):
    fields=[f for f in result.fields if f.field_name==LABEL]
    if len(fields)!=1:return
    original=fields[0]
    if original.decision in {'EDITED','IGNORED','KEEP_CURRENT'} or any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I) for v in original.validation_results):return
    metadata=declared_policy_aliases(content,pages)
    if metadata is None:return
    native=_native(metadata,original.value)
    if native is None:return
    from app.services.schedule_a_benefit_identity import _checks
    native.validation_results=[v for v in original.validation_results if v.validator not in REPLACED]+native.validation_results+_checks(native)
    raw=dict(result.raw or {})
    raw['explicit_policy_alias_recovery']={'source_sha256':metadata['source_sha256'],'previous_field':original.model_dump(mode='json')}
    result.fields=[native if f is original else f for f in result.fields];result.raw=raw


def _alias_context_matches(metadata,current_values):
    if not current_values:return False
    ein=current_values.get('InsCarrierEIN') or current_values.get('INS_CARRIER_EIN')
    naic=(current_values.get('InsCarrierNAICCode') or current_values.get('INS_CARRIER_NAIC_CODE')
        or current_values.get('NAICCode') or current_values.get('NAIC_CODE'))
    source_benefits=set(metadata.get('benefit_tags') or [])
    current_benefits={tag for tag in BENEFIT_TAGS if str(current_values.get(tag) or '').strip().casefold() in {'1','true','yes','y','x'}}
    dates_agree=True
    for tag,source_date in zip(['InsPolicyFromDate','InsPolicyToDate'],metadata['period']):
        current_date=str(current_values.get(tag) or '').strip()
        if not current_date:continue
        normalized=None
        for format_ in ['%m/%d/%Y','%Y-%m-%d','%m-%d-%Y']:
            try:normalized=datetime.strptime(current_date,format_).strftime('%m/%d/%Y');break
            except ValueError:pass
        dates_agree=dates_agree and normalized==source_date
    return bool(ein and naic and _id(ein)==_id(metadata['ein']) and _id(naic)==_id(metadata['naic'])
        and source_benefits and source_benefits==current_benefits and dates_agree)


def verified_contract_equivalence(field,current,*,current_values=None):
    from app.services.schedule_a_source_verification import _reviewer_owned
    if (field.mapped_rule_key!=RULE or field.form_type!=FormType.SCHEDULE_A
            or field.source_document_type!=DocumentType.SCHEDULE_A
            or field.status!=ExtractedFieldStatus.MATCHED or _reviewer_owned(field)
            or any(v.status=='ERROR' for v in field.validation_results)):return False
    proofs=[v for v in field.validation_results if v.validator==VALIDATOR and v.status=='PASS']
    if len(proofs)!=1:return False
    try:
        metadata=json.loads(proofs[0].normalized_value or '')
        if (metadata.get('kind')!='explicit_current_legacy_identifiers'
                or not re.fullmatch(r'[0-9a-f]{64}',metadata.get('source_sha256',''))
                or not re.fullmatch(r'\d{2}-\d{7}',metadata.get('ein',''))
                or not re.fullmatch(r'\d{5}',metadata.get('naic',''))
                or not isinstance(metadata.get('period'),list) or len(metadata['period'])!=2
                or not all(datetime.strptime(value,'%m/%d/%Y') for value in metadata['period'])
                or not isinstance(metadata.get('benefit_tags'),list)
                or not set(metadata['benefit_tags']).issubset(BENEFIT_TAGS)
                or metadata.get('quote_sha256')!=hashlib.sha256(str(field.source_text or '').encode()).hexdigest()):return False
        identifiers={_id(metadata['primary']),_id(metadata['legacy'])}
        return (len(identifiers)==2 and all(identifiers) and _id(current) in identifiers
            and _id(field.value) in identifiers and _id(field.proposed_value)==_id(field.value)
            and (_id(current)==_id(field.value) or _alias_context_matches(metadata,current_values)))
    except (ValueError,TypeError,KeyError,AttributeError):return False


def declared_alias_target_match(fields,current_values):
    contracts=[f for f in fields if f.mapped_rule_key==RULE]
    current=current_values.get('InsContractNum') or current_values.get('INS_CONTRACT_NUM')
    if len(contracts)!=1 or not verified_contract_equivalence(contracts[0],current,current_values=current_values):return False
    proof=next(v for v in contracts[0].validation_results if v.validator==VALIDATOR and v.status=='PASS')
    metadata=json.loads(proof.normalized_value)
    return _alias_context_matches(metadata,current_values)


def possible_alias_target(fields,current_values):
    """An unconfirmed existing alias is not permission to create a duplicate."""
    contracts=[f for f in fields if f.mapped_rule_key==RULE]
    if len(contracts)!=1 or not verified_contract_equivalence(contracts[0],contracts[0].value):return False
    proof=next(v for v in contracts[0].validation_results if v.validator==VALIDATOR and v.status=='PASS')
    metadata=json.loads(proof.normalized_value)
    current=_id(current_values.get('InsContractNum') or current_values.get('INS_CONTRACT_NUM'))
    ein=current_values.get('InsCarrierEIN') or current_values.get('INS_CARRIER_EIN')
    naic=current_values.get('InsCarrierNAICCode') or current_values.get('INS_CARRIER_NAIC_CODE') or current_values.get('NAICCode') or current_values.get('NAIC_CODE')
    if (current not in {_id(metadata['primary']),_id(metadata['legacy'])}
            or _id(ein)!=_id(metadata['ein']) or _id(naic)!=_id(metadata['naic'])):return False
    source_benefits=set(metadata.get('benefit_tags') or [])
    current_benefits={tag for tag in BENEFIT_TAGS if str(current_values.get(tag) or '').strip().casefold() in {'1','true','yes','y','x'}}
    # A current group ID can span several clearly different coverages. Its
    # coverage-specific legacy ID cannot be dismissed as a different policy.
    return (current==_id(metadata['legacy']) or not source_benefits or not current_benefits
        or not source_benefits.isdisjoint(current_benefits))
