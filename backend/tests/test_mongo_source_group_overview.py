"""Use the Mongo projection at the grouped-review call site, not MemoryRepository."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from bson import ObjectId

from app.models import Filing, ScheduleASourceGroupContext, FTWAutomationStatus
from app.repositories import MongoRepository, to_mongo
from app.services.schedule_a_group_workflow import group_summaries, sync_group_overview


def fixture():
    context = ScheduleASourceGroupContext(group_key='group', original_source_key='source',
        original_source_sha256='a'*64, original_file_name='packet.pdf', pages=[1,2],
        view_sha256='b'*64, parent_source_binding='c'*64, parent_field_binding='d'*64,
        benefit='LIFE', contract_number='POLICY-001', ready=True)
    parent = Filing(id=str(ObjectId()), file_name='packet.pdf', content_type='application/pdf',
        file_size=10, s3_key='source', schedule_a_grouping_state='READY')
    children = [Filing(id=str(ObjectId()), file_name=f'child-{i}.pdf', content_type='application/pdf',
        file_size=10, s3_key='source-view', schedule_a_parent_filing_id=parent.id,
        schedule_a_source_group=context, automation_status=status,
        decision_required_count=count, blocked_field_count=count, will_update_count=4,
        automation_reasons=reasons) for i,status,count,reasons in [
            (1,FTWAutomationStatus.ACTION_NEEDED,2,['A genuine date conflict.']),
            (2,FTWAutomationStatus.COMPLETED,0,[])]]
    parent.schedule_a_group_ids=[c.id for c in children]
    docs=[to_mongo(c)|{'_id':ObjectId(c.id)} for c in children]
    class Cursor:
        def __init__(self, rows):self.rows=rows
        async def to_list(self, limit):return self.rows[:limit]
    def find(query, projection):
        return Cursor([{k:v for k,v in d.items() if k=='_id' or projection.get(k)}
            for d in docs if d['_id'] in query['_id']['$in']])
    repo=MongoRepository.__new__(MongoRepository)
    repo.db=SimpleNamespace(filings=SimpleNamespace(find=find))
    repo.get_filing=AsyncMock(return_value=parent)
    repo.update_filing=AsyncMock()
    return repo,parent


def test_mongo_overview_retains_real_child_identity_status_and_decisions():
    repo,parent=fixture()
    summaries=asyncio.run(group_summaries(repo,parent))
    assert all(s.ready and s.pages==[1,2] and s.contract_number=='POLICY-001' for s in summaries)
    assert summaries[0].automation_status==FTWAutomationStatus.ACTION_NEEDED
    assert summaries[0].decision_required_count==2
    assert summaries[0].automation_reasons==['A genuine date conflict.']
    assert summaries[1].automation_status==FTWAutomationStatus.COMPLETED


def test_mongo_parent_counters_aggregate_actual_child_counters():
    repo,parent=fixture()
    asyncio.run(sync_group_overview(repo,parent.id))
    values=repo.update_filing.await_args.args[1]
    assert values['decision_required_count']==2
    assert values['blocked_field_count']==2
    assert values['will_update_count']==8


def test_actually_missing_child_remains_unavailable_with_a_decision():
    repo,parent=fixture()
    parent.schedule_a_group_ids.append(str(ObjectId()))
    summaries=asyncio.run(group_summaries(repo,parent))
    assert summaries[-1].ready is False
    assert summaries[-1].decision_required_count==1
    assert 'unavailable' in summaries[-1].automation_reasons[0]
