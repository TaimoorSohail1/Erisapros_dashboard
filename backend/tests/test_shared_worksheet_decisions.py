"""One verified plan choice applies to the same conflict on another schedule."""
import unittest
from app.api.filings import update_field
from app.models import ExtractedField, FieldEditRequest, FormType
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

    async def test_keep_extracted_once_reuses_choice_without_editing_sibling_source(self):
        field,sibling,other=await self.scenario()
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='NEW SPONSOR LLC'))
        review=await self.service.prepare_review(sibling.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==other.id)
        self.assertEqual(row.decision,'WILL_UPDATE')
        self.assertEqual(row.selected_source,'SHARED_REVIEWER')
        stored=next(f for f in await self.repo.list_fields(sibling.id) if f.id==other.id)
        self.assertEqual(stored.status,'MATCHED')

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
