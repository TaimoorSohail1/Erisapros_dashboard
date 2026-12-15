"""Atomic content ownership shared by every ShareFile import entry point.

The registry owns stable filing/job IDs before any filing is inserted. A crash
between inserts can therefore resume the same owner rather than mint a new row.
Source aliases do not mutate the canonical source packet or reviewer bindings.
"""
import hashlib
import json
import re
from datetime import datetime

from bson import ObjectId

from app.models import DocumentType, ExtractionJob, ExtractionJobStatus, FilingStatus
from app.services.atomic_records import AtomicRecords


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_scope(service, token, primary):
    """Stable client folder identity survives path prefixes and display renames."""
    folders = primary.get('path_parts', [])[:-1]
    year_indexes = [i for i, part in enumerate(folders) if service._is_year_filing_segment(str(part))]
    year_index = year_indexes[-1] if year_indexes else None
    year = re.search(r'\b20\d{2}\b', str(folders[year_index])).group() if year_index is not None else None
    client_index = None
    if year_index is not None:
        client_index = year_index - 2 if year_index > 1 and '5500' in folders[year_index - 1].lower() else year_index - 1
    folder_ids = primary.get('folder_ids_by_depth') or {}
    client_folder_id = (folder_ids.get(client_index) or folder_ids.get(str(client_index))) if client_index is not None else None
    # Missing hierarchy is unresolved scope, not evidence that similarly named
    # folders belong to the same client. Do not merge their different source IDs.
    client_identity = client_folder_id or ('unresolved-source:' + primary['id'])
    return [primary.get('workspace_id') or token.subdomain, token.subdomain, token.apicp, client_identity, year]


class ContentImports:
    def __init__(self, service, repo):
        self.service = service
        self.repo = repo
        self.owners = AtomicRecords(repo, 'filing_import_identities')
        self.outbox = AtomicRecords(repo, 'filing_import_outbox')
        self.runs = AtomicRecords(repo, 'filing_import_runs')

    async def create(self, client, token, package_key, files):
        downloads = {}
        for item in files:
            downloads[item['id']] = await self.service._download_item(client, token, item['id'])
        schedules = [f for f in files if f['document_type'] == DocumentType.SCHEDULE_A]
        if not schedules:
            return await self.service._create_filing_package_unclaimed(
                client, token, package_key, files, downloads=downloads)
        primary = schedules[0]
        scope = source_scope(self.service, token, primary)
        if not scope[-1]:
            scope.append(sorted(f['id'] for f in schedules))
        hashes = sorted(hashlib.sha256(downloads[f['id']]).hexdigest() for f in schedules)
        key = digest([scope, hashes])
        companions = sorted(hashlib.sha256(downloads[f['id']]).hexdigest()
                            for f in files if f['document_type'] != DocumentType.SCHEDULE_A)
        context = digest(companions)
        owner = await self.owners.insert(key, {
            'scope': scope, 'source_hashes': hashes, 'context_hash': context,
            'filing_id': str(ObjectId()), 'job_id': str(ObjectId()),
            'state': 'CREATING', 'created_at': datetime.utcnow(), 'aliases': [],
        })
        await self.owners.add_to_set(key, 'aliases', [
            {'item_id': f['id'], 'package_key': package_key} for f in schedules])
        filing = await self.repo.get_filing(owner['filing_id'])
        if filing and filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
            # A deletion releases ownership. Item-specific suppression is
            # checked by intake before reaching this point.
            replacement = await self.owners.update(key, {
                'filing_id': str(ObjectId()), 'job_id': str(ObjectId()), 'state': 'CREATING',
                'context_hash': context,
            }, {'filing_id': owner['filing_id']})
            if replacement is None:
                return await self.create(client, token, package_key, files)
            owner, filing = replacement, None
        if filing and owner['state'] == 'READY' and owner['context_hash'] != context:
            prepared, _, _ = await self.service._create_filing_package_unclaimed(
                client, token, package_key, files, downloads=downloads, prepare_only=True)
            # A new alias must not replace the canonical Schedule A provenance.
            packet = [d for d in filing.package_documents if d['document_type'] == DocumentType.SCHEDULE_A.value]
            packet += [d for d in prepared.package_documents if d['document_type'] != DocumentType.SCHEDULE_A.value]
            refresh = {'package_documents': packet, 'package_document_count': len(packet),
                       'file_size': sum(d['file_size'] for d in packet)}
            request = 'context:' + context + ':' + str(owner.get('context_revision', 0))
            return await self.reprocess(owner, key, filing, request, refresh=refresh, context=context)
        if filing and owner['state'] == 'READY':
            request_id = next((f.get('force_reprocess_request_id') for f in files if f.get('force_reprocess')), None)
            if request_id:
                return await self.reprocess(owner, key, filing, str(request_id))
            canonical={str(d.get('sharefile_item_id')):str(d.get('sharefile_modified_at') or '')
                       for d in filing.package_documents if d.get('document_type')==DocumentType.SCHEDULE_A.value}
            if all(str(f['id']) in canonical and canonical[str(f['id'])]==str(f.get('modified_at') or '')
                   for f in schedules):
                return filing, None, []
            # Record one duplicate-detection event per source item/version. A
            # background scan of the same alias must not look like a new upload.
            marker=digest([key,[(f['id'],f.get('modified_at'),f.get('size')) for f in schedules]])
            from uuid import uuid4
            observer=uuid4().hex
            events=AtomicRecords(self.repo,'filing_import_duplicate_events')
            now=datetime.utcnow()
            seen=await events.insert(marker,{'filing_id':filing.id,'observer':observer,'created_at':now})
            if seen.get('observer')==observer:
                values={'last_duplicate_detected_at':now,'last_duplicate_file_name':primary.get('name')}
                await self.repo.update_filing(filing.id,values)
                filing=filing.model_copy(update=values)
            return filing, None, []
        filing, job, documents = await self.service._create_filing_package_unclaimed(
            client, token, package_key, files, downloads=downloads, owner={**owner, 'key': key})
        # The outbox is durable before reporting readiness. All stored inputs
        # point to the canonical packet, even if a competing alias won creation.
        documents = processing_documents(filing)
        await self.outbox.insert(job.id, {
            'filing_id': filing.id, 'documents': documents, 'state': 'PENDING',
            'created_at': datetime.utcnow(),
        })
        await self.owners.update(key, {'state': 'READY'}, {'filing_id': filing.id})
        return filing, job, documents

    async def reprocess(self, owner, key, filing, request_id, *, refresh=None, context=None):
        run_key = digest([key, filing.id, request_id])
        run = await self.runs.get(run_key)
        if run and run.get('state') == 'READY':
            return filing, None, []
        if not run:
            jobs = await self.repo.list_extraction_jobs(filing.id)
            latest = max(jobs, key=lambda j: j.created_at) if jobs else None
            active = [j for j in jobs
                      if j.status not in {ExtractionJobStatus.COMPLETED, ExtractionJobStatus.FAILED}]
            if active and refresh is None:
                return filing, None, []
            run = await self.runs.insert(run_key, {
                'filing_id': filing.id,
                'job_id': latest.id if latest and latest.status == ExtractionJobStatus.FAILED and refresh is None else str(ObjectId()),
                'state': 'CREATING',
                'created_at': datetime.utcnow(), 'request_id': request_id,
            })
        job = await self.repo.create_import_job(ExtractionJob(filing_id=filing.id), run['job_id'])
        documents = processing_documents(filing.model_copy(update=refresh)) if refresh else processing_documents(filing)
        pending = {
            'filing_id': filing.id, 'documents': documents, 'state': 'PENDING',
            'created_at': datetime.utcnow(), 'rescan': True,
            'source_update': refresh, 'context_hash': context,
            'identity_key': key, 'snapshot_key': run_key,
        }
        await self.outbox.insert(job.id, pending)
        if job.status == ExtractionJobStatus.FAILED:
            # Explicit recovery reuses the same journal/checkpoints. A failed
            # vendor submission must never become a fresh blind upload.
            await self.outbox.update(job.id, pending)
        await self.runs.update(run_key, {'state': 'READY'})
        return filing, job, documents


def processing_documents(filing):
    return [{k: d.get(k) for k in ('s3_key', 's3_bucket', 'storage_path', 'source_sha256',
                                 'file_name', 'source_file_name', 'file_size', 'content_type',
                                 'document_type', 'sharefile_item_id', 'sharefile_path')}
            for d in filing.package_documents]


async def preserve_import_fields(repo, filing_id, fields):
    """Keep field identity/choices only when the underlying source value agrees."""
    previous = [f.model_copy(deep=True) for f in await repo.list_fields(filing_id)]
    fields = retained_import_fields(previous, fields)
    return await repo.replace_import_fields(filing_id, fields, previous)


def retained_import_fields(previous, fields):
    """Prepare an identity-preserving replacement without writing it yet."""
    from collections import defaultdict
    from app.services.schedule_a_group_workflow import _has_reviewer_choice
    def identity(f):
        return (f.form_type, f.source_document_type, f.mapped_rule_key, f.xml_tag,
                f.ftw_field, f.source_field_name, f.value)
    old, new = defaultdict(list), defaultdict(list)
    for field in previous:
        old[identity(field)].append(field)
    for field in fields:
        new[identity(field)].append(field)
    for key, candidates in new.items():
        if len(candidates) != 1 or len(old.get(key, [])) != 1:
            continue
        field, before = candidates[0], old[key][0]
        field.id = before.id
        field.decision_revision = before.decision_revision
        field.pending_decision_id = before.pending_decision_id
        field.applied_decision_id = before.applied_decision_id
        if _has_reviewer_choice(before) or before.pending_decision_id:
            field.proposed_value = before.proposed_value
            field.status = before.status
            field.status_reason = before.status_reason
            field.keep_current_context = before.keep_current_context
            field.updated_at = before.updated_at
        from app.services.question_11_policy import apply_question_11_policy
        apply_question_11_policy(field)
    return fields
