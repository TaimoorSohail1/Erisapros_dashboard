"""Refresh shared worksheet context without re-extracting independent policies.

The immutable storage journal makes a partial multi-record refresh resumable.
Parent PREPARING blocks child writes until every view has the new context.
"""
import asyncio
import hashlib
from datetime import datetime

from bson import ObjectId

from app.models import DocumentType, ExtractedField, Filing, FormType
from app.services.atomic_records import AtomicRecords
from app.services.automation_validation import source_binding
from app.services.content_imports import retained_import_fields
from app.services.extractor import ExtractionService
from app.services.field_rule_admin import FieldRuleService
from app.services.groundx_checkpoints import job_checkpoint_journal
from app.services.import_history import load_import_history, save_import_history
from app.services.mapping import map_extraction_to_rules
from app.services.schedule_a_group_workflow import assert_group_current, parent_field_binding
from app.services.storage import StorageService


async def refresh_group_worksheet(repo, parent, job_id, documents, run):
    records = AtomicRecords(repo, 'filing_import_snapshots')
    key = job_id + ':group-worksheet-plan'
    record = await records.get(key)
    if record:
        plan = await load_import_history(record)
        if record.get('applied'):
            for child_id in parent.schedule_a_group_ids:
                await assert_group_current(await repo.get_filing(child_id), repo, allow_import_refresh=True)
            return
    else:
        children = [await repo.get_filing(fid) for fid in parent.schedule_a_group_ids]
        if any(child is None for child in children):
            raise ValueError('A source Schedule A view is unavailable; its state was preserved.')
        for child in children:
            await assert_group_current(child, repo, allow_import_refresh=True)
        old_schedules = [d for d in parent.package_documents if d['document_type'] == 'SCHEDULE_A']
        new_schedules = [d for d in run['source_update']['package_documents'] if d['document_type'] == 'SCHEDULE_A']
        if old_schedules != new_schedules:
            raise ValueError('A worksheet refresh cannot replace the original Schedule A source.')
        snapshot = await FieldRuleService(repo).published_snapshot()
        checkpoints, recorder = await job_checkpoint_journal(repo, parent.id, job_id, snapshot.version)
        extractor = ExtractionService(snapshot.rules)
        extractor.groundx_resume_checkpoints = checkpoints
        extractor.groundx_checkpoint_callback = recorder
        shared = []
        for document in documents:
            if document['document_type'] != DocumentType.PLAN_WORKSHEET:
                continue
            content = document.get('file_bytes')
            if content is None:
                content = await asyncio.to_thread(StorageService().load_pdf, document['s3_key'],
                    document.get('s3_bucket'), document.get('storage_path'))
            if document.get('source_sha256') and hashlib.sha256(content).hexdigest() != document['source_sha256']:
                raise ValueError('The queued worksheet source checksum changed.')
            result = await extractor.extract_document(content, document['file_name'], DocumentType.PLAN_WORKSHEET)
            shared.extend(map_extraction_to_rules(parent.id, result.fields, FormType.FORM_5500,
                DocumentType.PLAN_WORKSHEET, snapshot.rules)['fields'])
        entries = []
        new_parent = parent.model_copy(update=run['source_update'], deep=True)
        parent_fields = await repo.list_fields(parent.id)
        proposed_parent = retained_import_fields(parent_fields,
            [f.model_copy(deep=True) for f in parent_fields if f.form_type != FormType.FORM_5500] + shared)
        for field in proposed_parent:
            field.id = field.id or str(ObjectId())
        binding = parent_field_binding(proposed_parent)
        for original in [parent, *children]:
            before = await repo.list_fields(original.id)
            review = await repo.get_ftwilliams_review(original.id)
            if original.id == parent.id:
                updated, after = new_parent, proposed_parent
            else:
                packet = [d for d in original.package_documents if d['document_type'] == 'SCHEDULE_A']
                packet += [d for d in new_parent.package_documents if d['document_type'] != 'SCHEDULE_A']
                context = original.schedule_a_source_group.model_copy(update={
                    'parent_source_binding': source_binding(new_parent), 'parent_field_binding': binding})
                updated = original.model_copy(update={'package_documents': packet,
                    'package_document_count': len(packet), 'schedule_a_source_group': context}, deep=True)
                after = retained_import_fields(before,
                    [f.model_copy(deep=True) for f in before if f.form_type != FormType.FORM_5500] +
                    [f.model_copy(update={'id': None, 'filing_id': original.id}, deep=True) for f in shared])
            for field in after:
                field.id = field.id or str(ObjectId())
            # Carry an audited Keep Current choice only when the old source,
            # field and destination binding is still exact. The fresh review
            # will independently check that the vendor value is still equal.
            from app.services.ftwilliams_review import FTWilliamsReviewService as Review
            old_by_id = {f.id: f for f in before}
            comparisons = {c.field_id: c for c in review.fields} if review else {}
            for field in after:
                old, comparison = old_by_id.get(field.id), comparisons.get(field.id)
                if old and old.keep_current_context and comparison and old.keep_current_context == Review.current_preservation_context(
                        original, old, review, comparison.current_value):
                    field.keep_current_context = Review.current_preservation_context(updated, field, review, comparison.current_value)
            entries.append({'filing_id': original.id, 'before': original.model_dump(mode='json'),
                'fields_before': [f.model_dump(mode='json') for f in before],
                'review': review.model_dump(mode='json') if review else None,
                'after': updated.model_dump(mode='json'), 'fields_after': [f.model_dump(mode='json') for f in after]})
        # Rebound parent choices are part of its persisted field identity.
        binding = parent_field_binding([ExtractedField.model_validate(f) for f in entries[0]['fields_after']])
        for entry in entries[1:]:
            entry['after']['schedule_a_source_group']['parent_field_binding'] = binding
        record = await save_import_history(repo, key, {'filing_id': parent.id, 'entries': entries})
        plan = await load_import_history(record)
    from app.services.field_decisions import FieldDecisionService
    for entry in plan['entries']:
        current = await repo.get_filing(entry['filing_id'])
        if (not current or await FieldDecisionService(repo).pending(current.id)
                or (current.automation_lease_expires_at and current.automation_lease_expires_at > datetime.utcnow())):
            raise ValueError('A saved choice or update is still completing; worksheet refresh will retry.')
    await repo.update_active_filing(parent.id, {'schedule_a_grouping_state': 'PREPARING'})
    for entry in plan['entries']:
        current = await repo.get_filing(entry['filing_id'])
        if not current or current.status in {'DELETED', 'SUPERSEDED'}:
            raise ValueError('A source view was removed during worksheet refresh; no update was sent.')
        fields = await repo.list_fields(current.id)
        allowed = {f['id']: [f] for f in entry['fields_before']}
        for field in entry['fields_after']:
            allowed.setdefault(field['id'], []).append(field)
        payload = lambda f: {k:v for k,v in f.items() if k not in {'created_at','updated_at'}}
        if any(payload(f.model_dump(mode='json')) not in [payload(v) for v in allowed.get(f.id, [])] for f in fields):
            raise ValueError('A reviewer choice changed during worksheet refresh; its saved state was preserved.')
        after = [ExtractedField.model_validate(f) for f in entry['fields_after']]
        # A retry may see any already-applied prefix. Stable field IDs and CAS
        # make the intended replacement idempotent without deleting history.
        await repo.replace_import_fields(current.id, after, fields)
        target = Filing.model_validate(entry['after'])
        updates = {'package_documents': target.package_documents, 'package_document_count': target.package_document_count}
        if target.schedule_a_source_group:
            updates['schedule_a_source_group'] = target.schedule_a_source_group
            from app.config import get_settings
            from app.services.ftwilliams_automation import automation_reset_values
            updates.update(automation_reset_values(get_settings(), 'Worksheet changed; refreshing current FT Williams data.'))
        await repo.update_active_filing(current.id, updates)
    await repo.update_active_filing(parent.id, {'schedule_a_grouping_state': 'READY'})
    await records.update(key, {'applied': True})
