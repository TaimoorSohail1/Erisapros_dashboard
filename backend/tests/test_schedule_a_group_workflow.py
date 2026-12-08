import asyncio
import hashlib
from unittest.mock import patch
import pytest

from app.models import Filing,ExtractedField,FormType,ExtractedFieldStatus,FTWilliamsReview,FTWAutomationStatus,AutomationValidationRun
from app.repositories import MemoryRepository
from app.services.schedule_a_group_workflow import create_schedule_a_groups,assert_group_current,group_summaries
from test_schedule_a_source_groups import pdf_bytes,packet


@pytest.mark.parametrize('saved_schema',['before_policy_metadata','with_policy_metadata'])
def test_existing_group_bindings_survive_additive_processing_metadata_but_not_parent_choices(saved_schema):
    import json
    from app.models import ScheduleASourceGroupContext
    from app.services.automation_validation import source_binding
    async def run():
        repo=MemoryRepository()
        parent=await repo.create_filing(Filing(file_name='packet.pdf',content_type='application/pdf',file_size=100,s3_key='original',
            schedule_a_grouping_state='READY'))
        fields=await repo.add_fields([ExtractedField(filing_id=parent.id,source_field_name='Plan name',normalized_field_name='plan_name',
            value='Original plan',proposed_value='Original plan',form_type=FormType.FORM_5500)])
        excluded={'id','filing_id','created_at','updated_at','decision_revision','pending_decision_id','applied_decision_id'}
        if saved_schema=='before_policy_metadata':excluded|={'selected_source','selected_source_field_id','processing_warnings'}
        payload=[f.model_dump(mode='json',exclude=excluded) for f in fields]
        payload.sort(key=lambda value:json.dumps(value,sort_keys=True))
        binding=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        child=await repo.create_filing(Filing(file_name='view.pdf',content_type='application/pdf',file_size=80,s3_key='view',
            schedule_a_parent_filing_id=parent.id,schedule_a_source_group=ScheduleASourceGroupContext(
                group_key='life',original_source_key='original',original_source_sha256='a'*64,original_file_name='packet.pdf',
                pages=[1,2],view_sha256='b'*64,parent_source_binding=source_binding(parent),parent_field_binding=binding,ready=True)))
        parent=await repo.update_filing(parent.id,{'schedule_a_group_ids':[child.id]})
        await assert_group_current(child,repo)
        # Compatibility must never make the binding insensitive to a real edit.
        await repo.update_field(parent.id,fields[0].id,'Reviewer choice',status=ExtractedFieldStatus.EDITED)
        with pytest.raises(ValueError,match='source or parent reviewer choices changed'):
            await assert_group_current(child,repo)
    asyncio.run(run())


def test_group_binding_tracks_source_and_choices_instead_of_processing_annotations():
    from app.services.schedule_a_group_workflow import parent_field_binding
    field=ExtractedField(filing_id='parent',source_field_name='Name',normalized_field_name='name',value='Source',proposed_value='Source')
    annotated=field.model_copy(update={'selected_source':'SCHEDULE_A','selected_source_field_id':'source-id',
        'processing_warnings':['Worksheet differs; Schedule A takes priority.'],
        'decision_revision':3,'pending_decision_id':'queued-operation','applied_decision_id':'previous-operation'},deep=True)
    assert parent_field_binding([field])==parent_field_binding([annotated])
    assert parent_field_binding([field])!=parent_field_binding([field.model_copy(update={'keep_current_context':'reviewer-choice'})])


def test_legacy_group_year_lookup_uses_bound_parent_without_rewriting_source_or_choices():
    from app.services.ftwilliams_review import FTWilliamsReviewService
    from types import SimpleNamespace
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),
            s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf',
            's3_key':'original','source_sha256':hashlib.sha256(content).hexdigest(),'filing_year':'2025'}]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            children=await create_schedule_a_groups(repo,parent.id)
        child=children[0]
        legacy=[{k:v for k,v in document.items() if k!='filing_year'} for document in child.package_documents]
        child=await repo.update_filing(child.id,{'package_documents':legacy})
        before=child.model_dump(mode='json')
        service=FTWilliamsReviewService(SimpleNamespace())
        with patch('app.services.ftwilliams_review.get_repository',return_value=repo),\
             patch('app.services.ftwilliams_review.get_settings',return_value=SimpleNamespace(ftwlink_sandbox_year='2026')):
            assert service._extract_plan_lookup_identifiers([],child)['year']=='2026'
            await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=child.id,year='2026'))
            assert (await service._plan_lookup_identifiers([],child))['year']=='2025'
            lookup=await service._prepare_plan_lookup(child,[],send_queries=False,configured=False)
            assert lookup.year=='2025'
            assert (await repo.get_filing(child.id)).model_dump(mode='json')==before
            assert (await repo.get_ftwilliams_review(child.id)).year=='2026', 'Lookup must not itself modify the stored review'
            await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=child.id,year='2026',schedule_a_match={'source':'MANUAL'}))
            with pytest.raises(ValueError,match='preserve its choices'):
                await service._plan_lookup_identifiers([],child)
            await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=child.id,year='2026',update_attempted_count=1))
            with pytest.raises(ValueError,match='preserve its choices'):
                await service._plan_lookup_identifiers([],child)
            await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=child.id,year='2026'))
            edited=ExtractedField(filing_id=child.id,source_field_name='Reviewed',normalized_field_name='reviewed',
                value='User choice',proposed_value='User choice',status=ExtractedFieldStatus.EDITED)
            with pytest.raises(ValueError,match='preserve its choices'):
                await service._plan_lookup_identifiers([edited],child)
            changed=[{**d,'source_sha256':'0'*64} for d in parent.package_documents]
            await repo.update_filing(parent.id,{'package_documents':changed})
            with pytest.raises(ValueError,match='original source or parent reviewer choices changed'):
                await service._plan_lookup_identifiers([],child)
    asyncio.run(run())


def test_group_creation_is_nested_retryable_and_never_overwrites_parent_or_reviewer_edits():
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()]);sha=hashlib.sha256(content).hexdigest()
        document={'document_type':'SCHEDULE_A','file_name':'packet.pdf','s3_key':'original','source_sha256':sha,
            'sharefile_item_id':'intake-original','package_key':'original-package','filing_year':'2025'}
        parent=await repo.create_filing(Filing(file_name='packet.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[document],dashboard_client_name='Example client'))
        fields=await repo.add_fields([ExtractedField(filing_id=parent.id,source_field_name='Employer name',normalized_field_name='employer',form_type=FormType.FORM_5500,value='Example sponsor',proposed_value='Example sponsor',status=ExtractedFieldStatus.EDITED)])
        before_fields=[f.model_dump() for f in fields];before_documents=list(parent.package_documents)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            children=await create_schedule_a_groups(repo,parent.id)
        assert len(children)==3
        assert len(await repo.list_dashboard_filings())==1
        assert len(await repo.list_filing_package_summaries())==1
        assert (await repo.get_filing(parent.id)).package_documents==before_documents
        assert [f.model_dump() for f in await repo.list_fields(parent.id)]==before_fields
        assert all(c.schedule_a_parent_filing_id==parent.id and c.schedule_a_source_group.ready for c in children)
        from app.services.ftwilliams_review import FTWilliamsReviewService
        assert all(FTWilliamsReviewService()._filing_year_from_filing(c, []) == '2025' for c in children)
        assert [c.schedule_a_source_group.pages for c in children]==[[1,2],[3,4],[5,6]]
        first=children[0];old=await repo.list_fields(first.id)
        chosen=next(f for f in old if f.form_type==FormType.SCHEDULE_A)
        await repo.update_field(first.id,chosen.id,'Reviewer value',status=ExtractedFieldStatus.EDITED)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            again=await create_schedule_a_groups(repo,parent.id)
        assert [c.id for c in again]==[c.id for c in children]
        assert next(f for f in await repo.list_fields(first.id) if f.id==chosen.id).proposed_value=='Reviewer value'
        assert all(not c.sharefile_item_id and c.intake_source=='SOURCE_GROUP' for c in children)
        assert all(not d.get('sharefile_item_id') and not d.get('package_key') for c in children for d in c.package_documents)
        assert [f.id for f in await repo.list_filings_by_sharefile_item_ids({'intake-original'})]==[parent.id]
    asyncio.run(run())


def test_parent_validation_hold_also_blocks_descendants_created_before_reservation():
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        await repo.create_validation_run(AutomationValidationRun(run_id='scope-run',filing_ids=[parent.id],created_by='test',state='ACTIVE'))
        from app.services.automation_validation import assert_filing_mutations_allowed,ValidationWriteBlocked
        for child in children:
            assert await repo.validation_hold_for_filing(child.id)=='scope-run'
            with pytest.raises(ValidationWriteBlocked):await assert_filing_mutations_allowed(child.id,repo)
    asyncio.run(run())


def test_stale_parent_source_cannot_authorize_group_updates():
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        await assert_group_current(children[0],repo)
        await repo.update_filing(parent.id,{'package_documents':[{'document_type':'SCHEDULE_A','file_name':'replacement.pdf','s3_key':'different','source_sha256':'f'*64}]})
        with pytest.raises(ValueError,match='source'):await assert_group_current(children[0],repo)
    asyncio.run(run())


def test_eligible_sibling_is_not_hidden_by_another_groups_conflict():
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        await repo.update_filing(children[0].id,{'automation_status':FTWAutomationStatus.SAFE_TO_SEND,'decision_required_count':0})
        await repo.update_filing(children[1].id,{'automation_status':FTWAutomationStatus.ACTION_NEEDED,'decision_required_count':1,'automation_reasons':['A genuine date conflict.']})
        summaries=await group_summaries(repo,await repo.get_filing(parent.id))
        assert summaries[0].automation_status==FTWAutomationStatus.SAFE_TO_SEND
        assert summaries[1].automation_status==FTWAutomationStatus.ACTION_NEEDED
        assert summaries[1].decision_required_count==1
    asyncio.run(run())


def test_actual_automation_continues_both_eligible_siblings_around_a_conflict():
    from test_ftwilliams_automation import FTWAutomationPolicyTests,FakeAutomationReviewService
    from app.services.ftwilliams_automation import FTWAutomationService
    from app.models import FTWFieldDecision
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        archived=FTWilliamsReview(filing_id=parent.id,error_message='Original comparison preserved')
        await repo.upsert_ftwilliams_review(archived)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        reviews={};settings=None
        for i,child in enumerate(children):
            _,review,field,settings=FTWAutomationPolicyTests.safe_case()
            field.filing_id=child.id;field.id=f'field-{i}'
            field.value=field.proposed_value=f'OWN-CONTRACT-{i}'
            await repo.replace_fields(child.id,[field])
            review.filing_id=child.id;review.fields[0].field_id=field.id
            review.fields[0].extracted_value=review.fields[0].proposed_value=field.value
            review.update_xml_schedule_a=f'<DOLScheduleAData><InsContractNum>{field.value}</InsContractNum></DOLScheduleAData>'
            if i==1:
                review.fields[0].decision=FTWFieldDecision.CONFLICT
                review.fields[0].validation_blocking=True
                review.decision_required_count=1
            reviews[child.id]=review
            await repo.upsert_ftwilliams_review(review)
        class PerGroupReviews(FakeAutomationReviewService):
            async def prepare_review(self,filing_id,**kwargs):
                self.review=reviews[filing_id]
                return await super().prepare_review(filing_id,**kwargs)
            async def approve_and_update(self,filing_id,**kwargs):
                self.review=reviews[filing_id]
                return await super().approve_and_update(filing_id,**kwargs)
        fake=PerGroupReviews(reviews[children[0].id])
        result=await FTWAutomationService(repo=repo,settings=settings,review_service=fake).run(parent.id)
        assert [c['filing_id'] for c in fake.send_calls]==[children[0].id,children[2].id]
        assert [c['filing_id'] for c in fake.query_calls]==[c.id for c in children]
        assert all(c['send_queries'] and c['reuse_current_snapshot'] is False for c in fake.query_calls)
        assert result.status==FTWAutomationStatus.ACTION_NEEDED
        assert (await repo.get_filing(children[0].id)).automation_status==FTWAutomationStatus.COMPLETED
        assert (await repo.get_filing(children[1].id)).automation_status==FTWAutomationStatus.ACTION_NEEDED
        assert (await repo.get_filing(children[2].id)).automation_status==FTWAutomationStatus.COMPLETED
        assert (await repo.get_ftwilliams_review(parent.id)).model_dump()==archived.model_dump()
        for i,child in enumerate(children):
            own=await repo.get_ftwilliams_review(child.id)
            assert f'OWN-CONTRACT-{i}' in own.update_xml_schedule_a
            assert all(f'OWN-CONTRACT-{j}' not in own.update_xml_schedule_a for j in range(3) if i!=j)
    asyncio.run(run())


def test_retained_ocr_pages_remain_bound_to_original_and_selected_view():
    from app.services.schedule_a_group_workflow import group_ocr_reads
    evidence={'local_ocr_source_reads':[
        {'page':p,'psm':mode,'text':f'Original page {p}','source_sha256':'a'*64} for p in range(1,7) for mode in (4,6)]}
    mapped=group_ocr_reads(evidence,'a'*64,'b'*64,[3,4])
    assert len(mapped)==4 and {r['page'] for r in mapped}=={1,2}
    assert all(r['source_sha256']=='b'*64 and r['original_source_sha256']=='a'*64 for r in mapped)
    assert {r['original_page'] for r in mapped}=={3,4}
    assert all(r['source_view_pages']==[3,4] for r in mapped)
    assert not group_ocr_reads(evidence,'c'*64,'b'*64,[3,4])



def test_parent_combined_payload_is_rejected_without_a_validation_run():
    from app.services.automation_validation import assert_filing_mutations_allowed
    async def run():
        repo=MemoryRepository()
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=1,s3_key='p',schedule_a_group_ids=['child']))
        with pytest.raises(ValueError,match='individual Schedule A'):
            await assert_filing_mutations_allowed(parent.id,repo)
    asyncio.run(run())


def test_existing_broker_reviewer_edits_require_ownership_instead_of_being_discarded():
    from app.models import AuditLog
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        await repo.add_audit(AuditLog(filing_id=parent.id,event='FTWILLIAMS_SCHEDULE_A_BROKER_ROWS_UPDATED',message='Reviewer corrected payment'))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            with pytest.raises(ValueError,match='broker reviewer choices'):await create_schedule_a_groups(repo,parent.id)
        assert len(repo.filings)==1 and (await repo.get_filing(parent.id)).schedule_a_grouping_state is None
    asyncio.run(run())


def test_automatic_structured_summary_exclusion_is_not_a_reviewer_choice():
    from app.services.schedule_a_group_workflow import _has_reviewer_choice
    field=ExtractedField(filing_id='parent',source_field_name='Purpose',normalized_field_name='purpose',
        status=ExtractedFieldStatus.IGNORED,
        status_reason='Represented by the structured Schedule A broker rows and excluded from filing-level scalar review.')
    assert not _has_reviewer_choice(field)
    assert _has_reviewer_choice(field.model_copy(update={'status_reason':'Reviewer excluded this value.'}))
    assert _has_reviewer_choice(field.model_copy(update={'status':ExtractedFieldStatus.MISSING,'status_reason':'Marked missing by reviewer.'}))


def test_complete_broker_proof_does_not_skip_known_multiple_source_groups():
    from app.models import ScheduleABrokerRosterReview,ScheduleAWorksheetSummary
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()]);sha=hashlib.sha256(content).hexdigest()
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':sha}],
            schedule_a_broker_roster=ScheduleABrokerRosterReview(source_sha256=sha),
            schedule_a_worksheet_summaries=[ScheduleAWorksheetSummary(),ScheduleAWorksheetSummary()]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content),\
             patch('app.services.schedule_a_source_verification.broker_roster_is_complete',return_value=True):
            updated,fields=await verify_stored_schedule_a_source(repo,parent,[])
        assert len(updated.schedule_a_group_ids)==3 and not fields
    asyncio.run(run())


def test_shared_keep_current_is_rebound_only_with_a_verified_same_plan_snapshot():
    from app.services.schedule_a_group_workflow import preserve_shared_current_choices
    from app.services.ftwilliams_review import FTWilliamsReviewService as Review
    from app.models import FTWilliamsComparisonField
    async def run():
        repo=MemoryRepository()
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=1,s3_key='p'))
        child=await repo.create_filing(Filing(file_name='c.pdf',content_type='application/pdf',file_size=1,s3_key='c'))
        source=ExtractedField(filing_id=parent.id,source_field_name='Plan name',normalized_field_name='plan_name',
            form_type=FormType.FORM_5500,mapped_rule_key='form_5500_part_i_1a_plan_name',xml_tag='PLAN_NAME0',value='Source plan',proposed_value='Source plan')
        source=(await repo.add_fields([source]))[0]
        review=FTWilliamsReview(filing_id=parent.id,ftw_customer_id='customer',ftw_plan_id='plan',year='2025',ftw_seq_no='1',
            fields=[FTWilliamsComparisonField(field_id=source.id,label='Plan name',form_type=FormType.FORM_5500,current_value='Existing plan')])
        source.keep_current_context=Review.current_preservation_context(parent,source,review,'Existing plan')
        copied=(await repo.add_fields([source.model_copy(update={'id':None,'filing_id':child.id},deep=True)]))[0]
        child_review=review.model_copy(update={'filing_id':child.id,'ftw_seq_no':'2','form_5500_current_values':{'PlanName':'Existing plan'}},deep=True)
        await preserve_shared_current_choices(repo,parent,review,child,child_review,[source],[copied])
        saved=next(f for f in await repo.list_fields(child.id) if f.id==copied.id)
        assert saved.keep_current_context==Review.current_preservation_context(child,saved,child_review,'Existing plan')
        assert saved.keep_current_context!=source.keep_current_context
        # A changed current value cannot inherit the old authorization.
        before=saved.keep_current_context
        child_review.form_5500_current_values['PlanName']='New vendor value'
        await preserve_shared_current_choices(repo,parent,review,child,child_review,[source],[saved])
        assert saved.keep_current_context==before
        assert saved.keep_current_context!=Review.current_preservation_context(child,saved,child_review,'New vendor value')
    asyncio.run(run())


def test_partial_group_creation_is_write_blocked_and_retry_reuses_group_identity():
    from app.services.extractor import local_schedule_a_pdf_result
    async def run():
        repo=MemoryRepository();content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        calls=0
        def flaky(*args,**kwargs):
            nonlocal calls
            calls+=1
            if calls==2:raise RuntimeError('Parser interrupted')
            return local_schedule_a_pdf_result(*args,**kwargs)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content),patch('app.services.extractor.local_schedule_a_pdf_result',side_effect=flaky):
            with pytest.raises(RuntimeError,match='Parser interrupted'):await create_schedule_a_groups(repo,parent.id)
        first=next(c for c in repo.filings.values() if c.schedule_a_parent_filing_id)
        assert (await repo.get_filing(parent.id)).schedule_a_grouping_state=='PREPARING'
        with pytest.raises(ValueError):await assert_group_current(first,repo)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        assert children[0].id==first.id and len(children)==3
        for child in children:await assert_group_current(child,repo)
    asyncio.run(run())


def test_normal_refresh_can_finish_a_partially_finalized_parent_without_replacing_child_edits(monkeypatch):
    from unittest.mock import AsyncMock
    from app.services.ftwilliams_review import FTWilliamsReviewService
    import app.repositories as repositories
    async def run():
        repo=MemoryRepository();monkeypatch.setattr(repositories,'_repository',repo)
        content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        update=repo.update_filing
        async def fail_finalization(fid,values):
            if fid==parent.id and values.get('schedule_a_grouping_state')=='READY':raise RuntimeError('Finalization interrupted')
            return await update(fid,values)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content),patch.object(repo,'update_filing',side_effect=fail_finalization):
            with pytest.raises(RuntimeError,match='Finalization interrupted'):await create_schedule_a_groups(repo,parent.id)
        pending=await repo.get_filing(parent.id)
        assert pending.schedule_a_grouping_state=='PREPARING' and len(pending.schedule_a_group_ids)==3
        first=pending.schedule_a_group_ids[0];field=(await repo.list_fields(first))[0]
        await repo.update_field(first,field.id,'Verified group choice',status=ExtractedFieldStatus.EDITED)
        proof=AsyncMock(return_value=FTWilliamsReview(filing_id=parent.id))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content),\
             patch('app.services.schedule_a_group_workflow.prepare_group_reviews',new=proof):
            await FTWilliamsReviewService().prepare_review(parent.id,send_queries=False)
        assert (await repo.get_filing(parent.id)).schedule_a_grouping_state=='READY'
        assert next(f for f in await repo.list_fields(first) if f.id==field.id).proposed_value=='Verified group choice'
        assert proof.await_count==1
    asyncio.run(run())


def test_group_detail_keeps_legacy_comparison_archived_and_inherits_late_send_hold(monkeypatch):
    from app.api.filings import get_filing
    import app.repositories as repositories
    async def run():
        repo=MemoryRepository();monkeypatch.setattr(repositories,'_repository',repo)
        content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        archive=FTWilliamsReview(filing_id=parent.id,decision_required_count=99)
        await repo.upsert_ftwilliams_review(archive)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        await repo.update_filing(children[0].id,{'decision_required_count':2})
        detail=await get_filing(parent.id)
        assert detail.ftw_review is None and detail.decision_required_count==2 and len(detail.schedule_a_groups)==3
        assert (await repo.get_ftwilliams_review(parent.id)).decision_required_count==99
        await repo.create_validation_run(AutomationValidationRun(run_id='late-run',filing_ids=[parent.id],created_by='test',state='ACTIVE'))
        child_detail=await get_filing(children[0].id)
        assert child_detail.automation_validation_run_id=='late-run'
    asyncio.run(run())


def test_validation_reports_each_group_without_issuing_an_update(monkeypatch):
    from unittest.mock import AsyncMock
    from app.services.automation_validation import AutomationValidationService,source_binding
    from test_ftwilliams_automation import FTWAutomationPolicyTests
    import app.repositories as repositories
    async def run():
        repo=MemoryRepository();monkeypatch.setattr(repositories,'_repository',repo)
        content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        for i,child in enumerate(children):
            _,review,field,settings=FTWAutomationPolicyTests.safe_case()
            field.filing_id=child.id;field.id=f'f-{i}'
            await repo.replace_fields(child.id,[field])
            review.filing_id=child.id;review.fields[0].field_id=field.id
            await repo.upsert_ftwilliams_review(review)
        await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=parent.id))
        await repo.create_validation_run(AutomationValidationRun(run_id='group-test',filing_ids=[parent.id],
            source_bindings={parent.id:source_binding(parent)},created_by='test',state='ACTIVE'))
        send=AsyncMock(side_effect=AssertionError('A guarded validation must not send'))
        with patch('app.services.ftwilliams_automation.get_settings',return_value=settings),\
             patch('app.services.ftwilliams_review.FTWilliamsReviewService.prepare_review',new=AsyncMock(return_value=FTWilliamsReview(filing_id=parent.id))),\
             patch('app.services.ftwilliams_review.FTWilliamsReviewService.approve_and_update',new=send):
            result=await AutomationValidationService(repo).evaluate('group-test',parent.id)
        assert result['writes_suppressed'] and result['decision']['eligible'],str([result['decision'],[g['decision'] for g in result['schedule_a_groups']]])
        assert len(result['schedule_a_groups'])==3
        assert [g['original_pages'] for g in result['schedule_a_groups']]==[[1,2],[3,4],[5,6]]
        assert all(g['decision']['eligible'] for g in result['schedule_a_groups'])
        assert send.await_count==0
        assert (await repo.get_validation_run('group-test')).results[parent.id]==result
    asyncio.run(run())


def test_fresh_comparison_keeps_the_unique_source_benefit_match_and_score(monkeypatch):
    from unittest.mock import AsyncMock
    from app.services.ftwilliams_review import FTWilliamsReviewService
    from app.models import FTWilliamsStatusItem,FTWilliamsPlanLookup,FTWilliamsPlanLookupStatus
    import app.repositories as repositories
    async def run():
        repo=MemoryRepository();monkeypatch.setattr(repositories,'_repository',repo)
        content=pdf_bytes([t for _,t in packet()])
        parent=await repo.create_filing(Filing(file_name='p.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'p.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):children=await create_schedule_a_groups(repo,parent.id)
        class ReadOnlyClient:
            def status(self):return {'configured':True}
        service=FTWilliamsReviewService(ReadOnlyClient())
        statuses=[FTWilliamsStatusItem(ftw_seq_no=str(i+1),query_results={
            'InsCarrierName':'Example Insurance Company','InsCarrierEIN':'12-3456789','InsCarrierNAICCode':'12345',
            'InsContractNum':'POLICY-42','InsPolicyFromDate':'03/01/2025','InsPolicyToDate':'02/28/2026',
            'InsPrsnCoveredEoyCnt':str((i+1)*10),tag:'1'})
            for i,tag in enumerate(['LifeInsurInd','LongTermDisabInd','TempDisabInd'])]
        snapshot={'query_request_xmls':[],'query_response_xmls':[],'form_5500_current':{'PlanName':'Example'},
            'form_5500_error':None,'schedule_statuses':statuses,'schedule_a_error':None,
            'form_5500_query_failed':False,'schedule_a_query_failed':False,'form_5500_missing':False}
        lookup=FTWilliamsPlanLookup(status=FTWilliamsPlanLookupStatus.MATCHED,
            matched_identity={'ftw_customer_id':'demo','ftw_plan_id':'plan'},year='2025')
        async def unchanged(_repo,filing,fields):return filing,fields
        with patch.object(service,'_prepare_plan_lookup',new=AsyncMock(return_value=lookup)),\
             patch.object(service,'_current_data_snapshot',new=AsyncMock(return_value=snapshot)),\
             patch('app.services.schedule_a_source_verification.verify_stored_schedule_a_source',side_effect=unchanged):
            review=await service.prepare_review(children[1].id,send_queries=True)
        assert review.ftw_seq_no=='2',str((review.error_message,review.schedule_a_candidates,review.year,review.ftw_customer_id,review.ftw_plan_id))
        selected=review.schedule_a_match
        other=max(c['score'] for c in review.schedule_a_candidates if c['ftw_seq_no']!='2')
        assert selected['score']-other>=5
        assert 'Benefit type' in selected['match_reasons']
        assert all(f.normalized_field_name!='source_group_benefit' for f in await repo.list_fields(children[1].id))
        assert all(c.label!='Corroborated source group benefit' for c in review.fields)
        # The existing inventory indicators remain present in the safe XML;
        # matching evidence must not create a second value or a new field.
        assert (review.update_xml_schedule_a or '').count('<LongTermDisabInd>1</LongTermDisabInd>')==1
        import xml.etree.ElementTree as ET
        records=ET.fromstring(review.update_xml_schedule_a).findall('.//DOLScheduleAData')
        counts=[r.findtext('InsPrsnCoveredEoyCnt') for r in records]
        assert counts==['10','100','30'],counts
        # A unique record for a different explicit benefit is a genuine
        # mismatch, even when the contract and carrier identifiers coincide.
        wrong_snapshot={**snapshot,'schedule_statuses':[statuses[0]]}
        with patch.object(service,'_prepare_plan_lookup',new=AsyncMock(return_value=lookup)),\
             patch.object(service,'_current_data_snapshot',new=AsyncMock(return_value=wrong_snapshot)),\
             patch('app.services.schedule_a_source_verification.verify_stored_schedule_a_source',side_effect=unchanged):
            mismatched=await service.prepare_review(children[1].id,send_queries=True)
        assert mismatched.ftw_seq_no is None
        assert not (mismatched.schedule_a_match or {}).get('create_new')
        # A different child may have created this same contract while this
        # automatic proposal waited. Missing benefit flags are not ownership.
        proposal=review.model_copy(deep=True,update={'ftw_seq_no':None,'schedule_a_match':{
            'create_new':True,'source':'AUTO_NEW_SCHEDULE_A','schedule_desc':'STANDARD',
            'contract':'POLICY-42','carrier_ein':'12-3456789','carrier':'Example Insurance Company'}})
        await repo.upsert_ftwilliams_review(proposal)
        unknown=statuses[1].model_copy(deep=True)
        unknown.query_results={k:v for k,v in unknown.query_results.items() if k!='LongTermDisabInd'}
        unknown.query_results['ScheduleDesc']='STANDARD'
        with patch.object(service,'_prepare_plan_lookup',new=AsyncMock(return_value=lookup)),\
             patch.object(service,'_current_data_snapshot',new=AsyncMock(return_value={**snapshot,'schedule_statuses':[unknown]})),\
             patch('app.services.schedule_a_source_verification.verify_stored_schedule_a_source',side_effect=unchanged):
            ambiguous=await service.prepare_review(children[1].id,send_queries=True)
        assert ambiguous.schedule_a_match is None,'Neither reuse the sibling nor retain the stale automatic create.'
        assert ambiguous.current_query_complete is True
    asyncio.run(run())
