"""One verified plan choice applies to the same conflict on another schedule."""
import unittest
from app.api.filings import update_field
from app.models import ExtractedField, FieldEditRequest, FormType, FTWilliamsSendUpdateRequest,FTWilliamsComparisonField
import test_ftw_update_preservation_integration as integration


class SharedWorksheetDecisionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = integration.UpdatePreservationIntegrationTests.asyncSetUp
    asyncTearDown = integration.UpdatePreservationIntegrationTests.asyncTearDown

    async def scenario(self):
        await self.repo.update_filing(self.filing.id, {'workspace_id':'workspace','dashboard_client_group_key':'client-a'})
        self.vendor.parent['SDName'] = 'OLD SPONSOR LLC'
        field = (await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,
            source_field_name='Sponsor name',normalized_field_name='sponsor',
            mapped_rule_key='form_5500_part_i_1d_plan_sponsor_name',form_type=FormType.FORM_5500,
            source_document_type='PLAN_WORKSHEET',value='NEW SPONSOR LLC',proposed_value='NEW SPONSOR LLC')]))[0]
        await self.service.prepare_review(self.filing.id,send_queries=True)
        original = await self.repo.get_filing(self.filing.id)
        sibling = await self.repo.create_filing(original.model_copy(deep=True,update={'id':None,'file_name':'sibling.pdf'}))
        sibling_fields = await self.repo.add_fields([f.model_copy(deep=True,update={'id':None,'filing_id':sibling.id})
            for f in await self.repo.list_fields(self.filing.id)])
        await self.repo.upsert_ftwilliams_review((await self.repo.get_ftwilliams_review(self.filing.id)).model_copy(
            deep=True,update={'id':None,'filing_id':sibling.id}))
        return field,sibling,next(f for f in sibling_fields if f.mapped_rule_key==field.mapped_rule_key)

    async def test_all_seven_scalar_worksheet_groups_share_with_exact_target_and_values(self):
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        from app.services.ftwilliams_tags import FORM_5500_CURRENT_TAGS_BY_RULE
        field,sibling,_=await self.scenario()
        filing=await self.repo.get_filing(self.filing.id)
        review=await self.repo.get_ftwilliams_review(self.filing.id)
        service=SharedWorksheetDecisions(self.repo)
        cases={
          '1a_plan_name':('OLD PLAN','NEW PLAN'),
          '1b_plan_number_pn':('501','502'),
          '1d_plan_sponsor_name':('OLD SPONSOR LLC','NEW SPONSOR LLC'),
          '1e_plan_sponsor_ein':('12-3456789','98-7654321'),
          '1f_plan_sponsor_address':('1 OLD ST, BOSTON MA 02110','2 NEW ST, BOSTON MA 02111'),
          '1g_business_code':('123456','654321'),
          '1h_plan_sponsor_phone_number':('202-555-0100','202-555-0147')}
        fields=[];current={}
        for suffix,(old,new) in cases.items():
            key='form_5500_part_i_'+suffix
            source=field.model_copy(deep=True,update={'id':key,'mapped_rule_key':key,'value':new,'proposed_value':new})
            fields.append(source)
            review.fields=[FTWilliamsComparisonField(field_id=key,label=key,current_value=old,proposed_value=new)]
            snapshot=service.capture(filing,source,review,FieldEditRequest(proposed_value=new))
            self.assertIsNotNone(snapshot,key)
            await service.publish(snapshot)
            current[FORM_5500_CURRENT_TAGS_BY_RULE[key]]=old
        result=await service.apply(sibling,fields,{'ftw_customer_id':review.ftw_customer_id,
            'ftw_plan_id':review.ftw_plan_id,'year':review.year},current,{},current_complete=True)
        self.assertEqual(len(result),7)
        self.assertTrue(all(f.shared_decision_id and f.selected_source=='SHARED_REVIEWER' for f in result))

    async def test_keep_extracted_once_reuses_choice_without_editing_sibling_source(self):
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='NEW SPONSOR LLC'))
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==other.id)
        self.assertEqual(row.decision,'WILL_UPDATE')
        self.assertEqual(row.selected_source,'SHARED_REVIEWER')
        stored=next(f for f in await self.repo.list_fields(sibling.id) if f.id==other.id)
        self.assertEqual(stored.status,'MATCHED')
        result=await self.service.send_approved_update(sibling.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[other.id],include_broker_updates=False))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertEqual(self.vendor.parent['SDName'],'NEW SPONSOR LLC')

    async def test_saved_choice_refreshes_existing_sibling_without_opening_it(self):
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='NEW SPONSOR LLC'))
        worker=SharedWorksheetDecisions(self.repo)
        self.assertTrue(await worker.process_refresh_once(self.service))
        review=await self.repo.get_ftwilliams_review(sibling.id)
        self.assertEqual(next(r for r in review.fields if r.field_id==other.id).decision,'WILL_UPDATE')

    async def test_custom_shared_value_stays_resolved_after_verified_write(self):
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='APPROVED SPONSOR LLC'))
        result=await self.service.send_approved_update(sibling.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[other.id],include_broker_updates=False))
        self.assertTrue(result.update_verification_success,result.error_message)
        sent=len(self.vendor.sent)
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==other.id)
        self.assertEqual(row.decision,'NO_CHANGE')
        self.assertEqual(row.proposed_value,'APPROVED SPONSOR LLC')
        await self.service.send_approved_update(sibling.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[other.id],include_broker_updates=False))
        self.assertEqual(len(self.vendor.sent),sent)

    async def test_revising_a_custom_choice_keeps_the_original_worksheet_binding(self):
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='FIRST APPROVED LLC'))
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='LATEST APPROVED LLC'))
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==other.id)
        self.assertEqual(row.selected_source,'SHARED_REVIEWER')
        self.assertEqual(row.extracted_value,'NEW SPONSOR LLC')
        self.assertEqual(row.proposed_value,'LATEST APPROVED LLC')

    async def test_lost_save_ack_preserves_original_shared_conflict_for_retry(self):
        import json
        from types import SimpleNamespace
        from datetime import datetime,timedelta
        from pymongo.errors import AutoReconnect
        from unittest.mock import patch
        from app.services.field_decisions import FieldDecisionService
        field,sibling,other=await self.scenario()
        request=SimpleNamespace(headers={'prefer':'respond-async'},state=SimpleNamespace(user={'sub':'reviewer'}))
        response=await update_field(self.filing.id,field.id,FieldEditRequest(
            proposed_value='CUSTOM APPROVED LLC',request_id='shared-ack-loss',expected_revision=0),request)
        operation=json.loads(response.body)['operation_id'];worker=FieldDecisionService(self.repo)
        original=self.repo.update_field;lost=False
        async def save_then_lose_ack(*args,**kwargs):
            nonlocal lost
            saved=await original(*args,**kwargs)
            if saved and not lost:
                lost=True
                raise AutoReconnect('Simulated acknowledgement loss')
            return saved
        with patch.object(self.repo,'update_field',side_effect=save_then_lose_ack):
            await worker.process_once()
        await worker.jobs.update(operation,{'retry_at':datetime.utcnow()-timedelta(seconds=1)})
        await worker.process_once();await worker.process_once()
        self.assertEqual((await worker.status(self.filing.id,operation))['state'],'SAVED')
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==other.id)
        self.assertEqual(row.selected_source,'SHARED_REVIEWER')
        self.assertEqual(row.proposed_value,'CUSTOM APPROVED LLC')

    async def test_newer_shared_choice_invalidates_prepared_dispatch(self):
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        from datetime import timedelta
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='NEW SPONSOR LLC'))
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        decisions=SharedWorksheetDecisions(self.repo)
        row=next(r for r in review.fields if r.field_id==other.id)
        record=await decisions.records.get(row.shared_decision_id)
        await decisions.records.update(record['_id'],{'created_at':record['created_at']+timedelta(seconds=1)})
        with self.assertRaisesRegex(ValueError,'shared plan choice changed'):
            await decisions.assert_current(review,'update_5500')
        self.assertEqual(self.vendor.sent,[])

    async def test_choice_cannot_cross_workspace_plan_or_year(self):
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='NEW SPONSOR LLC'))
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        service=SharedWorksheetDecisions(self.repo)
        target={'ftw_customer_id':'11','ftw_plan_id':'22','year':'2025'}
        fields=await self.repo.list_fields(sibling.id)
        for changed in [{'workspace_id':'another'},{}]:
            filing=sibling.model_copy(update=changed)
            for delta in ([{}] if changed else [{'ftw_plan_id':'different'},{'year':'2026'}]):
                result=await service.apply(filing,fields,{**target,**delta},self.vendor.parent,{},current_complete=True)
                self.assertIsNone(next(f for f in result if f.id==other.id).shared_decision_id)

    async def test_schedule_a_mirror_can_share_only_when_it_agrees_with_the_worksheet(self):
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        field,_,_=await self.scenario()
        review=await self.repo.get_ftwilliams_review(self.filing.id)
        row=next(r for r in review.fields if r.field_id==field.id)
        row.selected_source='SCHEDULE_A'
        filing=await self.repo.get_filing(self.filing.id)
        payload=FieldEditRequest(proposed_value='NEW SPONSOR LLC')
        self.assertIsNotNone(SharedWorksheetDecisions.capture(filing,field,review,payload))
        row.proposed_value='CARRIER ONLY VALUE'
        self.assertIsNone(SharedWorksheetDecisions.capture(filing,field,review,payload))

    async def test_keep_current_once_reuses_choice_but_changed_vendor_value_needs_fresh_choice(self):
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='OLD SPONSOR LLC',decision='KEEP_CURRENT'))
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==other.id)
        self.assertEqual(row.decision,'NO_CHANGE')
        self.vendor.parent['SDName']='ANOTHER SPONSOR LLC'
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        self.assertEqual(next(r for r in review.fields if r.field_id==other.id).decision,'CONFLICT')

    async def test_choice_does_not_cross_client_or_changed_worksheet_value(self):
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='NEW SPONSOR LLC'))
        await self.repo.update_filing(sibling.id,{'dashboard_client_group_key':'another-client'})
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        self.assertEqual(next(r for r in review.fields if r.field_id==other.id).decision,'CONFLICT')
        await self.repo.update_filing(sibling.id,{'dashboard_client_group_key':'client-a'})
        fields=await self.repo.list_fields(sibling.id)
        other=next(f for f in fields if f.id==other.id)
        other.value=other.proposed_value='DIFFERENT WORKSHEET VALUE'
        await self.repo.replace_fields(sibling.id,fields)
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        self.assertEqual(next(r for r in review.fields if r.field_id==other.id).decision,'CONFLICT')

    async def test_coupled_plan_year_choice_is_reused_as_one_pair(self):
        _,sibling,_=await self.scenario()
        for filing in [self.filing,sibling]:
            await self.repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='Plan year begin',
                normalized_field_name='begin',mapped_rule_key='form_5500_part_i_6_plan_year_beginning_date',
                form_type=FormType.FORM_5500,source_document_type='PLAN_WORKSHEET',
                value='02/01/2025',proposed_value='02/01/2025')])
        await self.service.prepare_review(self.filing.id,send_queries=True)
        await self.service.resolve_plan_year_conflict(self.filing.id,'USE_WORKSHEET')
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        self.assertEqual(review.plan_year_resolution,'USE_WORKSHEET')
        self.vendor.parent['PlanYearBeginDate']='03/01/2025'
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        self.assertIsNone(review.plan_year_resolution)
