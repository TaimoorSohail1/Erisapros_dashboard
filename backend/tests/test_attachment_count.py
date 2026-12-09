import asyncio
import unittest
import xml.etree.ElementTree as ET
from types import SimpleNamespace

from app.models import FTWilliamsQueryResponse, FTWilliamsStatusItem
from app.repositories import MemoryRepository
from app.services.ftw_attachment_count import AttachmentCountService
import test_ftwilliams_automation as fixtures


def response(values=None, seq=None, count=1, missing=False):
    return FTWilliamsQueryResponse(operation='query_5500', configured=True, sent=True, request_xml='',
        success=not missing, statuses=[FTWilliamsStatusItem(error_code='59' if missing else '0',
            ftw_seq_no=seq, query_results=values or {}, query_result_record_count=count)])


class Vendor:
    def __init__(self, sequences=(1, 3), count='', locked='Unlocked'):
        self.parent = {'PlanName': 'Preserved plan', 'LockedStatus': locked, 'SchAAttachedInd': '1'}
        if count != '': self.parent['NumSchAAttachedCnt'] = count
        self.records = {str(i): {'InsContractNum': f'Policy {i}', 'InsCarrierName': 'Same carrier'} for i in sequences}
        self.writes = []; self.reject = False; self.lost_ack = False; self.fail_query = False

    async def run_query(self, payload):
        if self.fail_query: raise TimeoutError('Synthetic unavailable query')
        if payload.operation == 'query_5500': return response(dict(self.parent))
        if payload.ftw_seq_no:
            return response(self.records.get(payload.ftw_seq_no), payload.ftw_seq_no, missing=payload.ftw_seq_no not in self.records)
        if not self.records: return response(missing=True)
        return response(next(iter(self.records.values())), str(max(map(int, self.records))), len(self.records))

    async def send_xml(self, operation, xml):
        root = ET.fromstring(xml); node = root.find('./DataBatch/DOL5500Data')
        self.writes.append({c.tag: c.text for c in node})
        assert root.find('.//DOLScheduleAData') is None
        assert set(self.writes[-1]) == {'TransactionType','EditCheck','FTWCustomerID','FTWPlanID','Year','NumSchAAttachedCnt','SchAAttachedInd'}
        if not self.reject:
            for tag in ['NumSchAAttachedCnt','SchAAttachedInd']: self.parent[tag] = node.findtext(tag)
        if self.lost_ack: raise TimeoutError('Lost acknowledgement after save')
        return response(missing=self.reject)


class AttachmentCountTests(unittest.IsolatedAsyncioTestCase):
    async def setup_case(self, vendor):
        filing, review, field, settings = fixtures.FTWAutomationPolicyTests.safe_case()
        settings.ftw_attachment_count_sync_enabled = True
        repo = MemoryRepository(); filing = await repo.create_filing(filing)
        review.filing_id = filing.id; await repo.upsert_ftwilliams_review(review)
        client = SimpleNamespace(ftwilliams=vendor)
        service = AttachmentCountService(repo, client, settings)
        return service, repo, filing, review

    async def test_blank_count_repaired_without_changing_other_review_data(self):
        vendor=Vendor(); service,repo,f,r=await self.setup_case(vendor)
        original=r.model_dump(exclude={'schedule_a_attachment_count','updated_at'})
        state=await service.sync(f.id)
        self.assertEqual((state.state,state.expected_count),('VERIFIED',2))
        self.assertEqual(vendor.parent['NumSchAAttachedCnt'],'2')
        self.assertEqual((await repo.get_ftwilliams_review(f.id)).model_dump(exclude={'schedule_a_attachment_count','updated_at'}),original)
        await service.sync(f.id); self.assertEqual(len(vendor.writes),1)

    async def test_unique_sequences_not_policy_or_upload_count(self):
        vendor=Vendor((1,4,7),count='8');service,_,f,_=await self.setup_case(vendor)
        self.assertEqual((await service.sync(f.id)).expected_count,3)
        self.assertEqual(vendor.parent['NumSchAAttachedCnt'],'3')

    async def test_confirmed_zero_clears_checkbox(self):
        vendor=Vendor((),count='5');service,_,f,_=await self.setup_case(vendor)
        self.assertEqual((await service.sync(f.id)).state,'VERIFIED')
        self.assertEqual((vendor.parent['NumSchAAttachedCnt'],vendor.parent['SchAAttachedInd']),('0','0'))

    async def test_locked_unknown_or_query_failure_never_writes(self):
        for lock in ['Locked','']:
            vendor=Vendor(locked=lock);service,_,f,_=await self.setup_case(vendor)
            self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE'); self.assertEqual(vendor.writes,[])
        vendor=Vendor();vendor.fail_query=True;service,_,f,_=await self.setup_case(vendor)
        self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE');self.assertEqual(vendor.writes,[])

    async def test_rejected_count_keeps_original_and_does_not_change_automation(self):
        vendor=Vendor(count='9');vendor.reject=True;service,repo,f,_=await self.setup_case(vendor)
        before=(await repo.get_filing(f.id)).automation_status
        self.assertEqual((await service.sync(f.id)).state,'PENDING')
        self.assertEqual(vendor.parent['NumSchAAttachedCnt'],'9')
        self.assertEqual((await repo.get_filing(f.id)).automation_status,before)

    async def test_lost_ack_is_read_back_without_resending(self):
        vendor=Vendor();vendor.lost_ack=True;service,_,f,_=await self.setup_case(vendor)
        self.assertEqual((await service.sync(f.id)).state,'VERIFIED');self.assertEqual(len(vendor.writes),1)

    async def test_busy_plan_and_disabled_flag_do_not_send(self):
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        key=service.plan_key(r);await repo.try_acquire_ftw_plan_lease(key,'another',600)
        self.assertEqual((await service.sync(f.id)).state,'PENDING');self.assertEqual(vendor.writes,[])
        service.settings.ftw_attachment_count_sync_enabled=False
        self.assertIsNone(await service.sync(f.id))

    async def test_incomplete_inventory_does_not_guess_or_clear_count(self):
        vendor=Vendor((1,),count='9');original=vendor.run_query
        async def incomplete(payload):
            if payload.operation=='query_schedule_a' and not payload.ftw_seq_no:
                return response({'InsContractNum':'First'},'3',3)
            return await original(payload)
        vendor.run_query=incomplete;service,_,f,_=await self.setup_case(vendor)
        self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE')
        self.assertEqual(vendor.writes,[]);self.assertEqual(vendor.parent['NumSchAAttachedCnt'],'9')

    async def test_inventory_above_twenty_with_gaps(self):
        vendor=Vendor((1,4,21,25));service,_,f,_=await self.setup_case(vendor)
        self.assertEqual((await service.sync(f.id)).expected_count,4)
        self.assertEqual(vendor.parent['NumSchAAttachedCnt'],'4')

    async def test_new_schedule_during_verification_recounts_before_retry(self):
        vendor=Vendor();original=vendor.send_xml
        async def add_schedule(operation,xml):
            r=await original(operation,xml)
            vendor.records['5']={'InsContractNum':'Newly added policy'}
            return r
        vendor.send_xml=add_schedule;service,_,f,_=await self.setup_case(vendor)
        state=await service.sync(f.id)
        self.assertEqual((state.state,state.expected_count),('VERIFIED',3))
        self.assertEqual([w['NumSchAAttachedCnt'] for w in vendor.writes],['2','3'])

    async def test_shared_plan_serializes_independent_count_updates(self):
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        f2=f.model_copy(update={'id':'filing-2'});await repo.create_filing(f2)
        await repo.upsert_ftwilliams_review(r.model_copy(deep=True,update={'filing_id':f2.id}))
        results=await asyncio.gather(service.sync(f.id),service.sync(f2.id))
        self.assertIn('PENDING',[s.state for s in results])
        await service.sync(f2.id)
        self.assertEqual(len(vendor.writes),1)

    async def test_validation_only_scope_never_queries_or_writes(self):
        vendor=Vendor();service,repo,f,_=await self.setup_case(vendor)
        async def held(_):return 'readonly-run'
        repo.validation_hold_for_filing=held
        vendor.fail_query=True
        self.assertIsNone(await service.sync(f.id));self.assertEqual(vendor.writes,[])

    async def test_expired_lease_never_sends_stale_inventory(self):
        from datetime import datetime,timedelta
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        original=vendor.run_query
        async def expires_after_query(payload):
            result=await original(payload)
            key=service.plan_key(r)
            token,_=repo.ftw_automation_plan_leases[key]
            repo.ftw_automation_plan_leases[key]=(token,datetime.utcnow()-timedelta(seconds=1))
            return result
        vendor.run_query=expires_after_query
        self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE')
        self.assertEqual(vendor.writes,[])

    async def test_destination_changes_during_inventory_never_sends(self):
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        original=vendor.run_query
        async def changes(payload):
            result=await original(payload)
            r.ftw_plan_id='other-plan'
            return result
        vendor.run_query=changes
        self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE')
        self.assertEqual(vendor.writes,[])

    async def test_refreshing_or_deleted_filing_does_not_send_count(self):
        from app.models import FilingStatus
        for action in ['refresh','delete']:
            vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
            original=vendor.run_query
            async def changes(payload):
                result=await original(payload)
                if action=='refresh': f.import_reprocessing_job_id='new-import'
                else: f.status=FilingStatus.DELETED
                return result
            vendor.run_query=changes
            self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE')
            self.assertEqual(vendor.writes,[])

    async def test_qa_bound_sources_never_receive_independent_count_writes(self):
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        f.qa_run_binding={'run_id':'closed-private-qa'}
        self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE')
        self.assertEqual(vendor.writes,[])

    async def test_inactive_sources_never_query_or_write_count(self):
        from app.models import FilingStatus
        for status in [FilingStatus.DELETED,FilingStatus.SUPERSEDED,FilingStatus.REJECTED]:
            vendor=Vendor();vendor.fail_query=True
            service,repo,f,r=await self.setup_case(vendor);f.status=status
            self.assertIsNone(await service.sync(f.id));self.assertEqual(vendor.writes,[])

    async def test_rejection_during_inventory_prevents_count_send(self):
        from app.models import FilingStatus
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        original=vendor.run_query
        async def rejects(payload):
            result=await original(payload);f.status=FilingStatus.REJECTED;return result
        vendor.run_query=rejects
        self.assertEqual((await service.sync(f.id)).state,'UNAVAILABLE')
        self.assertEqual(vendor.writes,[])

    async def test_automation_noop_still_repairs_count_without_resending_fields(self):
        from types import MethodType
        from app.services.ftwilliams_review import FTWilliamsReviewService
        from app.services.ftwilliams_automation import FTWAutomationService
        from app.models import FTWFieldDecision, FTWAutomationStatus
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        _,_,field,_=fixtures.FTWAutomationPolicyTests.safe_case()
        field.filing_id=f.id;await repo.add_fields([field])
        r.fields[0].current_value=r.fields[0].proposed_value
        r.fields[0].changed=r.fields[0].update_included=False
        r.fields[0].decision=FTWFieldDecision.NO_CHANGE
        fake=fixtures.FakeAutomationReviewService(r);fake.ftwilliams=vendor
        fake.maintain_attachment_count=MethodType(FTWilliamsReviewService.maintain_attachment_count,fake)
        result=await FTWAutomationService(repo=repo,review_service=fake,settings=service.settings).run(f.id,review=r)
        self.assertEqual(result.status,FTWAutomationStatus.COMPLETED)
        self.assertEqual(fake.send_calls,[])
        self.assertEqual(vendor.parent['NumSchAAttachedCnt'],'2')
        self.assertEqual((await repo.get_ftwilliams_review(f.id)).schedule_a_attachment_count.state,'VERIFIED')

    async def test_manual_send_runs_count_after_verified_update_under_same_lease(self):
        from unittest.mock import patch,AsyncMock
        from app.models import FTWilliamsSendUpdateRequest
        from app.services import ftwilliams_review as mod
        vendor=Vendor();service,repo,f,r=await self.setup_case(vendor)
        r.update_verification_success=True
        actual=mod.FTWilliamsReviewService(vendor)
        actual.approve_and_update=AsyncMock(return_value=r)
        with patch.object(mod,'get_repository',return_value=repo),patch.object(mod,'get_settings',return_value=service.settings):
            result=await actual.send_approved_update(f.id,FTWilliamsSendUpdateRequest())
        self.assertEqual(result.schedule_a_attachment_count.state,'VERIFIED')
        self.assertEqual(len(vendor.writes),1)
        self.assertTrue(await repo.try_acquire_ftw_plan_lease(service.plan_key(r),'after',600),'The plan lease must be released')


if __name__=='__main__':unittest.main()
