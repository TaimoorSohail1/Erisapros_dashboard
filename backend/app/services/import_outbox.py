"""Durable import dispatch and a shared lease for every owned extraction job."""
import asyncio
import logging
from contextlib import suppress
from contextvars import ContextVar
from datetime import datetime, timedelta
from uuid import uuid4

from app.models import ExtractionJobStatus, FilingStatus
from app.services.atomic_records import AtomicRecords

logger = logging.getLogger(__name__)
LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 15
active_import_processing = ContextVar('active_import_processing', default=None)


async def assert_import_not_refreshing(repo, filing_id):
    filing = await repo.get_filing(filing_id)
    if filing and filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
        raise ValueError('This filing is no longer active. No update was sent.')
    token = filing.import_reprocessing_job_id if filing else None
    if token and active_import_processing.get() != (filing_id, token):
        raise ValueError('This filing is being refreshed. Wait until processing finishes before sending.')
    if filing and filing.schedule_a_parent_filing_id:
        from app.services.schedule_a_group_workflow import assert_group_current
        await assert_group_current(filing, repo)


async def run_owned_extraction(repo, job_id, execute):
    leases = AtomicRecords(repo, 'filing_import_extraction_leases')
    now, owner = datetime.utcnow(), uuid4().hex
    await leases.insert(job_id, {'owner': None, 'expires_at': now, 'created_at': now})
    lease = await leases.update(job_id, {'owner': owner, 'expires_at': now + timedelta(seconds=LEASE_SECONDS)},
                                {'expires_at': {'$lte': now}})
    if not lease:
        return False
    processing_task = asyncio.current_task()

    async def renew():
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                renewed = await leases.update(job_id, {'expires_at': datetime.utcnow() + timedelta(seconds=LEASE_SECONDS)},
                                              {'owner': owner})
                if not renewed:
                    raise RuntimeError('Import extraction lease was lost.')
        except asyncio.CancelledError:
            raise
        except Exception:
            processing_task.cancel('import-extraction-lease-lost')
            raise

    heartbeat = asyncio.create_task(renew())
    try:
        return await execute() is not False
    except asyncio.CancelledError as exc:
        if exc.args and exc.args[0] == 'import-extraction-lease-lost':
            processing_task.uncancel()
            return False
        raise
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await heartbeat
        await leases.update(job_id, {'owner': None, 'expires_at': datetime.utcnow()}, {'owner': owner})


async def process_content_import_once(repo):
    outbox = AtomicRecords(repo, 'filing_import_outbox')
    for item in await outbox.find({'state': 'PENDING'}, 100):
        filing = await repo.get_filing(item['filing_id'])
        if not filing or filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
            await outbox.update(item['_id'], {'state': 'SKIPPED'})
            continue
        from app.services.filing_pipeline import process_package_extraction_job
        processed = await process_package_extraction_job(item['filing_id'], item['_id'], item['documents'])
        job = next((j for j in await repo.list_extraction_jobs(filing.id) if j.id == item['_id']), None)
        if job and job.status in {ExtractionJobStatus.COMPLETED, ExtractionJobStatus.FAILED}:
            await outbox.update(item['_id'], {'state': ExtractionJobStatus(job.status).value, 'completed_at': datetime.utcnow()})
            return True
        if not processed:
            continue
        return True
    return False


async def run_content_import_worker():
    from app.config import get_settings
    from app.repositories import get_repository

    async def lane():
        while True:
            try:
                if get_settings().sharefile_content_dedup_enabled:
                    if await process_content_import_once(get_repository()):
                        continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('Durable content import dispatch will retry.')
            await asyncio.sleep(1)

    tasks = [asyncio.create_task(lane()) for _ in range(max(1, get_settings().filing_extraction_concurrency))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
