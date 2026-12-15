import asyncio
from datetime import datetime
from unittest.mock import patch
import pytest
from fastapi import BackgroundTasks,HTTPException

from app.api.filings import retry_extraction
from app.config import Settings
from app.models import Filing,ExtractionJob,ExtractionJobStatus
from app.repositories import MemoryRepository
from app.services.atomic_records import AtomicRecords


@pytest.mark.asyncio
async def test_completed_filing_retry_is_durable_single_owned_and_keeps_original_date():
    repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=6,
        s3_key='source',import_identity_key='source-owner',automation_status='COMPLETED',
        verified_receipt_id='original-receipt',verified_update_at=datetime(2026,12,1)))
    original=filing.created_at
    await repo.create_extraction_job(ExtractionJob(filing_id=filing.id,status=ExtractionJobStatus.COMPLETED))
    tasks=BackgroundTasks()
    with patch('app.api.filings.get_repository',return_value=repo),patch('app.api.filings.get_settings',return_value=Settings(_env_file=None,sharefile_content_dedup_enabled=True,ftw_automation_enabled=True)),patch('app.api.filings.StorageService.load_pdf',return_value=b'source'):
        outcomes=await asyncio.gather(retry_extraction(filing.id,tasks),retry_extraction(filing.id,BackgroundTasks()),return_exceptions=True)
    success=[o for o in outcomes if isinstance(o,dict)]
    assert len(success)==1
    assert sum(isinstance(o,HTTPException) and o.status_code==409 for o in outcomes)==1
    job_id=success[0]['job_id']
    outbox=await AtomicRecords(repo,'filing_import_outbox').get(job_id)
    assert outbox and outbox['state']=='PENDING' and outbox['filing_id']==filing.id
    assert outbox['documents'][0]['source_sha256']
    assert 'file_bytes' not in outbox['documents'][0]
    latest=await repo.get_filing(filing.id)
    assert latest.created_at==original and latest.verified_receipt_id=='original-receipt'
    assert latest.automation_status=='PROCESSING'
    assert latest.import_reprocessing_job_id==job_id+':queued'
    assert not tasks.tasks


@pytest.mark.asyncio
async def test_unknown_send_outcome_cannot_be_overwritten_by_retry():
    from app.models import FTWilliamsReview
    repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=6,s3_key='source'))
    await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,status='UPDATE_UNKNOWN'))
    with patch('app.api.filings.get_repository',return_value=repo):
        with pytest.raises(HTTPException) as caught:await retry_extraction(filing.id,BackgroundTasks())
    assert caught.value.status_code==409
    assert not await repo.list_extraction_jobs(filing.id)


def test_processing_summary_preserves_completed_and_makes_skips_informational():
    from app.services.filing_processing import processing_summary
    filing=Filing(file_name='source.pdf',content_type='application/pdf',file_size=1,s3_key='source',
        automation_status='COMPLETED',skipped_broker_count=2)
    summary=processing_summary(filing,[])
    assert summary['stage']=='COMPLETED' and summary['skipped_broker_count']==2
    assert summary['retry_available']
    job=ExtractionJob(id='new-job',filing_id='x',status='QUEUED')
    assert processing_summary(filing,[job])['stage']=='QUEUED'
    assert not processing_summary(filing,[job])['retry_available']


def test_a_newer_import_takes_precedence_over_an_old_completed_retry():
    from app.services.filing_processing import processing_summary
    filing=Filing(file_name='source.pdf',content_type='application/pdf',file_size=1,s3_key='source',
        retry_job_id='old-retry',last_retry_requested_at=datetime(2026,12,1))
    old=ExtractionJob(id='old-retry',filing_id='x',status='COMPLETED',created_at=datetime(2026,11,30))
    new=ExtractionJob(id='new-import',filing_id='x',status='EXTRACTING',created_at=datetime(2026,12,2))
    summary=processing_summary(filing,[old,new])
    assert summary['job_id']=='new-import' and summary['stage']=='EXTRACTING'
    assert not summary['is_reprocessing'] and not summary['retry_available']


@pytest.mark.asyncio
async def test_legacy_retry_is_consumed_once_and_clears_queued_guard():
    from app.services.import_outbox import process_content_import_once
    from unittest.mock import AsyncMock
    repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=6,s3_key='source'))
    job=await repo.create_extraction_job(ExtractionJob(filing_id=filing.id))
    await repo.update_filing(filing.id,{'import_reprocessing_job_id':job.id+':queued'})
    outbox=AtomicRecords(repo,'filing_import_outbox')
    await outbox.insert(job.id,{'filing_id':filing.id,'documents':[],'state':'PENDING','explicit_retry':True,'created_at':datetime.utcnow()})
    async def complete(*args):
        await repo.update_extraction_job(job.id,{'status':'COMPLETED','completed_at':datetime.utcnow()})
    with patch('app.services.filing_pipeline.get_repository',return_value=repo),patch('app.services.import_history.save_import_history',new=AsyncMock()),patch('app.services.filing_pipeline._process_package_extraction_job',side_effect=complete) as run:
        assert await process_content_import_once(repo)
        assert not await process_content_import_once(repo)
        assert run.call_count==1
    assert (await outbox.get(job.id))['state']=='COMPLETED'
    assert (await repo.get_filing(filing.id)).import_reprocessing_job_id is None


@pytest.mark.asyncio
async def test_queued_retry_guard_survives_a_pending_field_decision():
    from app.services.import_outbox import process_content_import_once
    from unittest.mock import AsyncMock
    repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=6,s3_key='source'))
    job=await repo.create_extraction_job(ExtractionJob(filing_id=filing.id))
    await repo.update_filing(filing.id,{'import_reprocessing_job_id':job.id+':queued'})
    await AtomicRecords(repo,'filing_import_outbox').insert(job.id,{'filing_id':filing.id,'documents':[],'state':'PENDING','explicit_retry':True,'created_at':datetime.utcnow()})
    with patch('app.services.filing_pipeline.get_repository',return_value=repo),patch('app.services.field_decisions.FieldDecisionService.pending',new=AsyncMock(return_value=True)):
        assert not await process_content_import_once(repo)
    assert (await repo.get_filing(filing.id)).import_reprocessing_job_id==job.id+':queued'
