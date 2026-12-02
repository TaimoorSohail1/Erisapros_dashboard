"""Re-evaluate known scalar checks against retained evidence, preserving edits.

Only changed validators are replaced. Other source contradictions and policy
grouping holds remain authoritative. No extraction provider or FTW calls occur.
"""
from datetime import datetime
import re
import logging
from app.models import AuditLog, ExtractedFieldStatus, NormalizedExtractionField
from app.services.schedule_a_scalar_context import money_proposal

logger = logging.getLogger(__name__)


def recheck_scalar(field, native=None):
    if (field.status in {ExtractedFieldStatus.EDITED, ExtractedFieldStatus.IGNORED}
            or field.keep_current_context or re.search(r'\b(?:manual|reviewer)\b', field.status_reason or '', re.I)):
        return field
    after = field.model_copy(deep=True)
    replacements = {}
    if any(v.validator == 'organization_code' and v.status == 'ERROR' for v in field.validation_results):
        from app.services.schedule_a_extraction_pipeline import _validate_organization_code
        replacements['organization_code'] = _validate_organization_code(field.value)
    if native and field.value.strip() == str(native.value or '').strip() and native.field_name.lower().startswith('11.'):
        from app.services.schedule_a_extraction_pipeline import _validate_source_evidence
        replacements['source_value_conflict'] = _validate_source_evidence(native)
    if native and field.value.strip() == str(native.value or '').strip() and native.field_name.lower().startswith('1e.'):
        from app.services.schedule_a_extraction_pipeline import _validate_candidate_consistency, _validate_persons_covered_semantics
        for validation in (_validate_candidate_consistency(native), _validate_persons_covered_semantics(native)):
            if validation:
                replacements[validation.validator] = validation
    if (str(field.xml_tag or '').endswith('Amt') and money_proposal(field.value) is not None
            and any(v.validator == 'currency' and v.status == 'ERROR' for v in field.validation_results)):
        from app.services.schedule_a_extraction_pipeline import _validate_currency
        replacements['currency'] = _validate_currency(field.value)
    if not replacements:
        return field
    before_errors = {v.validator for v in after.validation_results if v.status == 'ERROR'}
    after.validation_results = [replacements.get(v.validator, v) for v in after.validation_results]
    if not any(v.status == 'ERROR' for v in after.validation_results) and before_errors & replacements.keys():
        after.status = ExtractedFieldStatus.MATCHED
        after.proposed_value = (money_proposal(field.value) if str(field.xml_tag or '').endswith('Amt') else field.value)
        after.status_reason = 'Stored scalar checks re-evaluated using retained source values and the shared interpretation rules.'
        after.updated_at = datetime.utcnow()
    return after


async def recheck_stored_scalars(repo, filing, fields):
    candidates = [f for f in fields if any(v.status == 'ERROR' and (
        v.validator in {'currency', 'organization_code'}
        or (str(f.mapped_label or f.source_field_name).lower().startswith('1e.')
            and v.validator in {'persons_covered_semantics', 'candidate_conflict'})
        or (str(f.mapped_label or f.source_field_name).lower().startswith('11.')
            and v.validator == 'source_value_conflict')) for v in f.validation_results)]
    if not candidates:
        return filing, fields
    documents = [d for d in filing.package_documents if d.get('document_type') == 'SCHEDULE_A']
    natives = []
    if len(documents) == 1 and any(str(f.mapped_label or f.source_field_name).lower().startswith(('1e.', '11.')) for f in candidates):
        document = documents[0]
        sha = document.get('source_sha256') or getattr(filing.schedule_a_broker_roster, 'source_sha256', None)
        if sha:
            try:
                evidence = await repo.source_verification_evidence(filing.id, document['file_name'], sha)
                final = next((stage for stage in reversed((evidence or {}).get('extraction_stages', []))
                    if stage.get('stage') == 'final_normalized'), {})
                natives = [NormalizedExtractionField.model_validate(f) for f in final.get('fields', [])]
            except Exception as exc:
                logger.warning('Retained scalar evidence unavailable for %s (%s)', filing.id, type(exc).__name__)
    updates = []
    for field in candidates:
        label = field.mapped_label or field.source_field_name
        native = next((n for n in natives if n.field_name == label), None)
        workbook = len(documents) == 1 and str(documents[0].get('file_name', '')).lower().endswith('.xlsx')
        if (native is None and str(field.source_text or '').strip()
                and (label.lower().startswith('11.') or (workbook and label.lower().startswith('1e.')
                    and not any(v.validator == 'candidate_conflict' and v.status == 'ERROR' for v in field.validation_results)))):
            # These are local interpretation checks, not roster/source proof.
            # A workbook's retained enrolment excerpt can establish the label;
            # competing candidates still require the full original evidence.
            native = NormalizedExtractionField(field_name=label, value=field.value,
                page=field.page, source_text=field.source_text)
        after = recheck_scalar(field, native)
        if after != field:
            updates.append((field, after))
    if not updates:
        return filing, fields
    saved = await repo.save_source_verification(filing, updates, {})
    if not saved:
        return (await repo.get_filing(filing.id)) or filing, await repo.list_fields(filing.id)
    await repo.add_audit(AuditLog(filing_id=filing.id, event='stored_scalar_rules_rechecked',
        message='Re-evaluated retained scalar checks with the shared interpretation rules; reviewer decisions preserved.',
        details={'rule_keys': [old.mapped_rule_key for old, new in updates]}))
    by_id = {old.id: new for old, new in updates}
    return saved, [by_id.get(f.id, f) for f in fields]
