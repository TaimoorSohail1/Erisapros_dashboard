"""Add the optional phone mapping to older imports using their exact worksheet."""
import asyncio,hashlib,logging,re
from app.models import AuditLog,DocumentType,FormType

RULE='form_5500_part_i_1h_plan_sponsor_phone_number'
logger=logging.getLogger(__name__)


async def recover_missing_phone(repo,filing,fields,rules):
    rule=next((r for r in rules if r.key==RULE and r.priority!='IGNORE'),None)
    docs=[d for d in filing.package_documents if d.get('document_type')=='PLAN_WORKSHEET']
    if (not rule or filing.schedule_a_group_ids or filing.schedule_a_grouping_state
            or any(f.mapped_rule_key==RULE for f in fields) or len(docs)!=1):
        return filing,fields
    doc=docs[0];sha=doc.get('source_sha256')
    if not str(doc.get('file_name','')).lower().endswith('.docx') or not re.fullmatch(r'[a-f0-9]{64}',str(sha or '')):
        return filing,fields
    filing=filing.model_copy(deep=True)
    try:
        from app.services.storage import StorageService
        from app.services.extractor import extract_docx_text,parse_plan_worksheet_text
        from app.services.mapping import map_extraction_to_rules
        from app.services.ftwilliams_contract import normalize_ftw_update_value
        body=await asyncio.to_thread(StorageService().load_pdf,doc['s3_key'],doc.get('s3_bucket') or filing.s3_bucket,doc.get('storage_path'))
        if hashlib.sha256(body).hexdigest()!=sha:return filing,fields
        text=await asyncio.to_thread(extract_docx_text,body)
        source=[f for f in parse_plan_worksheet_text(text,rules=[rule]) if f.field_name==rule.label]
        if len(source)!=1:return filing,fields
        normalize_ftw_update_value(FormType.FORM_5500,'SDPhoneNum',source[0].value)
        mapped=map_extraction_to_rules(filing.id,source,form_type=FormType.FORM_5500,
            source_document_type=DocumentType.PLAN_WORKSHEET,rules=[rule])['fields']
        added=next((f for f in mapped if f.mapped_rule_key==RULE and f.value.strip()),None)
        if not added:return filing,fields
        saved=await repo.save_source_verification(filing,[],{},new_fields=[added])
        if not saved:return (await repo.get_filing(filing.id)) or filing,await repo.list_fields(filing.id)
        await repo.add_audit(AuditLog(filing_id=filing.id,event='WORKSHEET_SPONSOR_PHONE_RECOVERED',
            message='Optional sponsor phone mapped from the original hash-bound worksheet; existing fields and choices retained.',
            details={'source_sha256':sha,'field_id':added.id}))
        return saved,[*fields,added]
    except Exception as exc:
        logger.debug('Optional worksheet phone mapping unavailable (%s)',type(exc).__name__)
        return filing,fields
