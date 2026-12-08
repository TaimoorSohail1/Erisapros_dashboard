"""Content ownership exercised through public ShareFile intake, not filenames."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import BackgroundTasks

import test_sharefile_multiformat_intake as fixture
from app.services.sharefile import ShareFileService
from app.models import DocumentType, ExtractedFieldStatus, ExtractionJobStatus, NormalizedExtractionField, NormalizedExtractionResult


class ContentOwnershipTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.MultiFormatIntakeTests.asyncSetUp
    asyncTearDown = fixture.MultiFormatIntakeTests.asyncTearDown
    _baseline = fixture.MultiFormatIntakeTests._baseline

    def enable_ownership(self):
        import app.services.sharefile as sharefile
        settings = sharefile.get_settings().model_copy(update={'sharefile_content_dedup_enabled': True})
        return patch('app.services.sharefile.get_settings', return_value=settings)

    async def test_same_bytes_under_different_source_ids_create_one_filing_and_job(self):
        service = ShareFileService()
        await self._baseline(service)
        with self.enable_ownership():
            for item_id, name in [('original', 'Original Schedule A.pdf'), ('new-copy', 'Renamed Schedule A.pdf')]:
                self.tree['f_sa'].append(fixture._file(item_id, name))
                self.payloads[item_id] = b'%PDF-1.4 identical Schedule A insurance information'
                result = await service.sync_changes(BackgroundTasks(), process_new_files=True)
                self.assertEqual(result.get('failed'), 0, result)

        filings = await self.repo.list_filings()
        active = [f for f in filings if f.status.value not in {'DELETED', 'SUPERSEDED'}]
        self.assertEqual(len(active), 1, 'A copied source must reuse its content owner.')
        self.assertEqual(len(await self.repo.list_extraction_jobs(active[0].id)), 1)
        for item_id in ('original', 'new-copy'):
            indexed = await self.repo.get_sharefile_file(item_id)
            self.assertEqual(indexed['filing_id'], active[0].id)

    async def test_concurrent_import_and_worker_restart_do_not_duplicate_extraction(self):
        service = ShareFileService()
        await self._baseline(service)
        self.tree['f_sa'] += [fixture._file('original', 'Original Schedule A.pdf'), fixture._file('copy', 'Copy Schedule A.pdf')]
        self.payloads['original'] = self.payloads['copy'] = b'%PDF-1.4 identical source'
        with self.enable_ownership():
            results = await asyncio.gather(*[
                ShareFileService().sync_changes(BackgroundTasks(), process_new_files=True) for _ in range(2)])
        self.assertTrue(all(r['failed'] == 0 for r in results), results)
        active = await self.repo.list_filings()
        self.assertEqual(len(active), 1)
        self.assertEqual(len(await self.repo.list_extraction_jobs(active[0].id)), 1)

        # Neither HTTP background task executes: a different worker must find
        # the durable extraction, and competing consumers must not upload twice.
        from app.services.import_outbox import process_content_import_once
        entered, finish = asyncio.Event(), asyncio.Event()
        calls = []
        async def extractor(filing_id, job_id, documents):
            calls.append(job_id)
            entered.set()
            await finish.wait()
            await self.repo.update_extraction_job(job_id, {'status': ExtractionJobStatus.COMPLETED})
        with patch('app.services.filing_pipeline._process_package_extraction_job', side_effect=extractor), \
             patch('app.services.filing_pipeline.get_repository', return_value=self.repo):
            first = asyncio.create_task(process_content_import_once(self.repo))
            await asyncio.wait_for(entered.wait(), 2)
            await process_content_import_once(self.repo)
            finish.set()
            await first
            self.assertFalse(await process_content_import_once(self.repo))
        self.assertEqual(len(calls), 1)

    async def test_updated_source_is_a_new_version_without_a_second_active_row(self):
        service = ShareFileService()
        await self._baseline(service)
        item = fixture._file('original', 'Original Schedule A.pdf')
        self.tree['f_sa'].append(item)
        self.payloads['original'] = b'%PDF-1.4 first version'
        with self.enable_ownership():
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
            first = (await self.repo.list_filings())[0]
            item['ClientModifiedDate'] = '2026-08-08T10:00:00Z'
            self.payloads['original'] = b'%PDF-1.4 changed version'
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
        filings = await self.repo.list_filings()
        self.assertEqual(len(filings), 2, 'Previous source/history is retained.')
        self.assertEqual(sum(f.status.value != 'SUPERSEDED' for f in filings), 1)
        self.assertEqual((await self.repo.get_filing(first.id)).status.value, 'SUPERSEDED')

    async def test_delete_suppresses_all_known_aliases_but_a_new_import_can_own_content(self):
        from app.api.filings import delete_filing_from_dashboard
        service = ShareFileService()
        await self._baseline(service)
        for item_id in ('original', 'copy'):
            self.tree['f_sa'].append(fixture._file(item_id, item_id + ' Schedule A.pdf'))
            self.payloads[item_id] = b'%PDF-1.4 same source'
        with self.enable_ownership():
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
            first = (await self.repo.list_filings())[0]
            with patch('app.api.filings.get_repository', return_value=self.repo), \
                 patch('app.api.filings.FTWLocalAgentService') as agent:
                agent.return_value.cancel_undispatched_jobs_for_filing = AsyncMock(return_value=[])
                await delete_filing_from_dashboard(first.id)
            for item_id in ('original', 'copy'):
                self.assertIsNotNone(await self.repo.get_sharefile_suppression(item_id))
            self.tree['f_sa'].append(fixture._file('explicit-new-upload', 'New Schedule A.pdf'))
            self.payloads['explicit-new-upload'] = b'%PDF-1.4 same source'
            result = await service.sync_changes(BackgroundTasks(), process_new_files=True)
            self.assertEqual(result['failed'], 0, result)
        active = [f for f in await self.repo.list_filings() if f.status.value not in {'DELETED', 'SUPERSEDED'}]
        self.assertEqual(len(active), 1)
        self.assertNotEqual(active[0].id, first.id)

    async def test_explicit_rescan_reuses_filing_and_creates_one_new_run_for_all_aliases(self):
        service = ShareFileService()
        await self._baseline(service)
        for item_id in ('original', 'copy'):
            self.tree['f_sa'].append(fixture._file(item_id, item_id + ' Schedule A.pdf'))
            self.payloads[item_id] = b'%PDF-1.4 same source'
        with self.enable_ownership():
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
            first = (await self.repo.list_filings())[0]
            first_job = (await self.repo.list_extraction_jobs(first.id))[0]
            await self.repo.update_extraction_job(first_job.id, {'status': ExtractionJobStatus.COMPLETED})
            with patch.object(ShareFileService, '_get_item', new=AsyncMock(return_value=fixture._folder('f_c', 'The International Group TEST'))), \
                 patch.object(ShareFileService, '_target_folder_path_parts', new=AsyncMock(return_value=['The International Group TEST'])):
                result = await service.sync_changes(BackgroundTasks(), process_new_files=True, target_folder_id='f_c')
            self.assertEqual(result['failed'], 0, result)
        self.assertEqual([f.id for f in await self.repo.list_filings()], [first.id])
        self.assertEqual(len(await self.repo.list_extraction_jobs(first.id)), 2)

    async def test_rescan_retains_existing_choice_field_identity_and_receipt(self):
        from app.services.import_outbox import process_content_import_once
        service = ShareFileService()
        await self._baseline(service)
        self.tree['f_sa'].append(fixture._file('original', 'Original Schedule A.pdf'))
        self.payloads['original'] = b'%PDF-1.4 source carrier'
        async def provider(_bytes, _name, kind):
            return NormalizedExtractionResult(provider='fixture', fields=[
                NormalizedExtractionField(field_name='1a. Name of Insurance Company', value='Source Carrier',
                                          confidence=.98, page=1, source_text='Insurance company Source Carrier')
            ] if kind == DocumentType.SCHEDULE_A else [])
        with self.enable_ownership(), \
             patch('app.services.filing_pipeline.get_repository', return_value=self.repo), \
             patch('app.services.filing_pipeline.ExtractionService.extract_document', side_effect=provider), \
             patch('app.services.filing_pipeline.auto_query_ftw_current', new=AsyncMock()):
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
            filing = (await self.repo.list_filings())[0]
            await process_content_import_once(self.repo)
            field = next(f for f in await self.repo.list_fields(filing.id) if f.value == 'Source Carrier')
            await self.repo.update_field(filing.id, field.id, 'Chosen Carrier',
                                         status=ExtractedFieldStatus.EDITED, status_reason='Reviewer choice')
            await self.repo.update_filing(filing.id, {'verified_receipt_id': 'existing-receipt', 'verified_update_count': 3})
            with patch.object(ShareFileService, '_get_item', new=AsyncMock(return_value=fixture._folder('f_c', 'The International Group TEST'))), \
                 patch.object(ShareFileService, '_target_folder_path_parts', new=AsyncMock(return_value=['The International Group TEST'])):
                await service.sync_changes(BackgroundTasks(), process_new_files=True, target_folder_id='f_c')
            await process_content_import_once(self.repo)
        refreshed = next(f for f in await self.repo.list_fields(filing.id) if f.value == 'Source Carrier')
        self.assertEqual((refreshed.id, refreshed.proposed_value), (field.id, 'Chosen Carrier'))
        # A refresh must not label an old receipt as verification of its new
        # comparison. The receipt survives in the immutable run history.
        from app.services.atomic_records import AtomicRecords
        from app.services.import_history import load_import_history
        records = await AtomicRecords(self.repo, 'filing_import_snapshots').find({'filing_id': filing.id})
        self.assertTrue(all('fields' not in r and 'review' not in r for r in records))
        snapshots = [await load_import_history(r) for r in records]
        self.assertTrue(any(s['filing']['verified_receipt_id'] == 'existing-receipt' and
                            s['filing']['verified_update_count'] == 3 for s in snapshots))
        self.assertIn('<InsCarrierName>CHOSEN CARRIER</InsCarrierName>', (await self.repo.get_filing(filing.id)).proposed_xml)

    async def test_changed_worksheet_refreshes_context_without_duplicating_schedule(self):
        import hashlib
        from app.services.import_outbox import process_content_import_once
        service = ShareFileService()
        await self._baseline(service)
        self.tree['f_sa'].append(fixture._file('original', 'Original Schedule A.pdf'))
        self.payloads['original'] = b'%PDF-1.4 same carrier'
        with self.enable_ownership():
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
            first = (await self.repo.list_filings())[0]
            job = (await self.repo.list_extraction_jobs(first.id))[0]
            await self.repo.update_extraction_job(job.id, {'status': ExtractionJobStatus.COMPLETED})
            self.payloads['d_ws'] = b'PK revised worksheet'
            self.tree['f_2025'][1]['ClientModifiedDate'] = '2026-08-09T10:00:00Z'
            result = await service.sync_changes(BackgroundTasks(), process_new_files=True)
            self.assertEqual(result['failed'], 0, result)
        self.assertEqual([f.id for f in await self.repo.list_filings()], [first.id])
        self.assertEqual(len(await self.repo.list_extraction_jobs(first.id)), 2)
        async def completed(filing_id, job_id, docs):
            await self.repo.update_extraction_job(job_id, {'status': ExtractionJobStatus.COMPLETED})
        with patch('app.services.filing_pipeline.get_repository', return_value=self.repo), \
             patch('app.services.filing_pipeline._process_package_extraction_job', side_effect=completed):
            while await process_content_import_once(self.repo):
                pass
        documents = (await self.repo.get_filing(first.id)).package_documents
        worksheet = next(d for d in documents if d['document_type'] == 'PLAN_WORKSHEET')
        self.assertEqual(worksheet['original_sha256'], hashlib.sha256(b'PK revised worksheet').hexdigest())

    async def test_rescan_reuses_failed_job_so_provider_checkpoints_are_not_lost(self):
        service = ShareFileService()
        await self._baseline(service)
        self.tree['f_sa'].append(fixture._file('original', 'Original Schedule A.pdf'))
        self.payloads['original'] = b'%PDF-1.4 same carrier'
        with self.enable_ownership():
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
            filing = (await self.repo.list_filings())[0]
            first_job = (await self.repo.list_extraction_jobs(filing.id))[0]
            await self.repo.update_extraction_job(first_job.id, {'status': ExtractionJobStatus.FAILED,
                'attempts': 1, 'last_error': 'Submission outcome is uncertain; inspect the provider checkpoint.'})
            with patch.object(ShareFileService, '_get_item', new=AsyncMock(return_value=fixture._folder('f_c', 'The International Group TEST'))), \
                 patch.object(ShareFileService, '_target_folder_path_parts', new=AsyncMock(return_value=['The International Group TEST'])):
                result = await service.sync_changes(BackgroundTasks(), process_new_files=True, target_folder_id='f_c')
            self.assertEqual(result['failed'], 0, result)
        jobs = await self.repo.list_extraction_jobs(filing.id)
        self.assertEqual([j.id for j in jobs], [first_job.id])
        self.assertEqual(jobs[0].attempts, 1)
        from app.services.import_outbox import process_content_import_once
        with patch('app.services.filing_pipeline.get_repository', return_value=self.repo), \
             patch('app.services.filing_pipeline.ExtractionService.extract_document', new=AsyncMock()) as provider:
            await process_content_import_once(self.repo)
        provider.assert_not_awaited()

    async def test_partial_intake_restart_reuses_reserved_ids(self):
        service = ShareFileService()
        await self._baseline(service)
        self.tree['f_sa'].append(fixture._file('original', 'Original Schedule A.pdf'))
        self.payloads['original'] = b'%PDF-1.4 same carrier'
        with self.enable_ownership():
            with patch.object(self.repo, 'create_import_job', new=AsyncMock(side_effect=ConnectionError('simulated database interruption'))):
                result = await service.sync_changes(BackgroundTasks(), process_new_files=True)
                self.assertEqual(result['failed'], 1)
            reserved = (await self.repo.list_filings())[0]
            result = await service.sync_changes(BackgroundTasks(), process_new_files=True)
            self.assertEqual(result['failed'], 0, result)
        self.assertEqual([f.id for f in await self.repo.list_filings()], [reserved.id])
        self.assertEqual(len(await self.repo.list_extraction_jobs(reserved.id)), 1)

    async def test_same_display_name_in_two_client_folders_is_not_one_content_owner(self):
        service = ShareFileService()
        await self._baseline(service)
        self.tree['f_sa'].append(fixture._file('original', 'Original Schedule A.pdf'))
        self.payloads['original'] = b'%PDF-1.4 same carrier'
        self.tree['allshared'].append(fixture._folder('different-client', 'The International Group TEST'))
        self.tree['different-client'] = [fixture._folder('different-5500', '5500 Filing')]
        self.tree['different-5500'] = [fixture._folder('different-year', '2025 Filing')]
        self.tree['different-year'] = [fixture._folder('different-schedules', "Schedule A's"), fixture._file('other-worksheet', '5500 Plan Worksheet.docx')]
        self.tree['different-schedules'] = [fixture._file('other-client-source', 'Original Schedule A.pdf')]
        self.payloads['other-client-source'] = self.payloads['original']
        self.payloads['other-worksheet'] = self.payloads['d_ws']
        with self.enable_ownership():
            result = await service.sync_changes(BackgroundTasks(), process_new_files=True)
            self.assertEqual(result['failed'], 0, result)
        self.assertEqual(len(await self.repo.list_filings()), 2)

    async def test_deleting_during_extraction_does_not_resurrect_the_owner(self):
        from app.api.filings import delete_filing_from_dashboard
        from app.services.import_outbox import process_content_import_once
        service = ShareFileService()
        await self._baseline(service)
        self.tree['f_sa'].append(fixture._file('original', 'Original Schedule A.pdf'))
        self.payloads['original'] = b'%PDF-1.4 same carrier'
        entered, finish = asyncio.Event(), asyncio.Event()
        async def provider(*_args):
            entered.set()
            await finish.wait()
            return NormalizedExtractionResult(provider='fixture', fields=[])
        with self.enable_ownership():
            await service.sync_changes(BackgroundTasks(), process_new_files=True)
        filing = (await self.repo.list_filings())[0]
        with patch('app.services.filing_pipeline.get_repository', return_value=self.repo), \
             patch('app.api.filings.get_repository', return_value=self.repo), \
             patch('app.services.filing_pipeline.ExtractionService.extract_document', side_effect=provider), \
             patch('app.services.filing_pipeline.auto_query_ftw_current', new=AsyncMock()) as query, \
             patch('app.api.filings.FTWLocalAgentService') as agent:
            agent.return_value.cancel_undispatched_jobs_for_filing = AsyncMock(return_value=[])
            processing = asyncio.create_task(process_content_import_once(self.repo))
            await asyncio.wait_for(entered.wait(), 2)
            await delete_filing_from_dashboard(filing.id)
            finish.set()
            await processing
        self.assertEqual((await self.repo.get_filing(filing.id)).status.value, 'DELETED')
        query.assert_not_awaited()
