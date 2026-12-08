"""Run the identical external behavior suite against real isolated MongoDB CAS."""
import asyncio,json,os,struct,time,unittest
import test_async_field_decisions as behavior

@unittest.skipUnless(os.getenv('CODEX_TEST_MONGO')=='1','Opt in to an isolated localhost Mongo test database.')
class MongoAsyncDecisionTests(behavior.AsyncDecisionTests):
    async def test_worker_finishing_before_insert_acknowledgement_stays_saved(self):
        """Hold the real Mongo insert response while the native worker finishes."""
        from bson import BSON
        from app import repositories
        from app.models import FieldEditRequest
        from app.api.filings import update_field
        from app.services.field_decisions import FieldDecisionService
        tasks=set();insert_requests=set();worker_finished=False
        async def relay(reader,writer,from_client):
            nonlocal worker_finished
            try:
                while True:
                    header=await reader.readexactly(16)
                    length,request_id,response_to,opcode=struct.unpack('<iiii',header)
                    assert 16<=length<=48_000_000
                    body=await reader.readexactly(length-16)
                    if from_client and opcode==2013 and body[4]==0:
                        document_size=struct.unpack('<i',body[5:9])[0]
                        command=BSON(body[5:5+document_size]).decode()
                        if command.get('findAndModify')=='field_decision_jobs' and command.get('upsert'):
                            insert_requests.add(request_id)
                    if not from_client and response_to in insert_requests:
                        insert_requests.remove(response_to)
                        repositories._repository=self.repo
                        try:
                            await FieldDecisionService(self.repo).process_once()
                            worker_finished=True
                        finally:repositories._repository=slow
                    writer.write(header+body);await writer.drain()
            except (asyncio.IncompleteReadError,ConnectionError):pass
            finally:writer.close()
        async def client(reader,writer):
            remote_reader,remote_writer=await asyncio.open_connection('127.0.0.1',27017)
            await asyncio.gather(relay(reader,remote_writer,True),relay(remote_reader,writer,False))
        def connected(reader,writer):
            task=asyncio.create_task(client(reader,writer));tasks.add(task)
            task.add_done_callback(tasks.discard)
        server=await asyncio.start_server(connected,'127.0.0.1',0)
        slow=repositories.MongoRepository('mongodb://127.0.0.1:'+str(server.sockets[0].getsockname()[1])+'/'+self.repo.db.name+'?directConnection=true')
        try:
            repositories._repository=slow
            field=self.fields['form_5500_part_ii_14_active_participants_at_end']
            response=await update_field(self.filing.id,field.id,FieldEditRequest(
                proposed_value='105',request_id='worker-before-insert-ack',expected_revision=0),self.request())
            self.assertTrue(worker_finished,'The worker must finish before the admission response is released')
            self.assertEqual(response.status_code,202)
            operation=json.loads(response.body)['operation_id']
            saved=await FieldDecisionService(self.repo).status(self.filing.id,operation)
            self.assertEqual(saved['state'],'SAVED',saved)
            self.assertEqual(saved['field'].proposed_value,'105')
            self.assertEqual(saved['field'].decision_revision,1)
            self.assertEqual(self.vendor.sent,[])
        finally:
            repositories._repository=self.repo
            slow.client.close();server.close();await server.wait_closed()
            for task in list(tasks):task.cancel()
            await asyncio.gather(*list(tasks),return_exceptions=True)

    async def test_new_choice_acknowledges_within_one_second_with_database_latency(self):
        """Exercise actual Mongo wire traffic, including a realistic network delay."""
        from app import repositories
        from app.models import FieldEditRequest
        from app.api.filings import update_field
        from app.services.field_decisions import FieldDecisionService
        tasks=set()
        async def relay(reader,writer,delay):
            try:
                while True:
                    header=await reader.readexactly(16)
                    length=struct.unpack('<i',header[:4])[0]
                    assert 16<=length<=48_000_000
                    body=await reader.readexactly(length-16)
                    if delay:await asyncio.sleep(delay)
                    writer.write(header+body);await writer.drain()
            except (asyncio.IncompleteReadError,ConnectionError):pass
            finally:writer.close()
        async def client(reader,writer):
            remote_reader,remote_writer=await asyncio.open_connection('127.0.0.1',27017)
            await asyncio.gather(relay(reader,remote_writer,.12),relay(remote_reader,writer,0))
        def connected(reader,writer):
            task=asyncio.create_task(client(reader,writer));tasks.add(task)
            task.add_done_callback(tasks.discard)
        server=await asyncio.start_server(connected,'127.0.0.1',0)
        slow=repositories.MongoRepository('mongodb://127.0.0.1:'+str(server.sockets[0].getsockname()[1])+'/'+self.repo.db.name+'?directConnection=true')
        try:
            # Warm independent connections before measuring an ordinary save.
            await asyncio.gather(*(slow.db.command('ping') for _ in range(3)))
            repositories._repository=slow
            field=self.fields['form_5500_part_ii_14_active_participants_at_end']
            started=time.perf_counter()
            response=await update_field(self.filing.id,field.id,FieldEditRequest(
                proposed_value='105',request_id='database-network-latency',expected_revision=0),self.request())
            elapsed=time.perf_counter()-started
            self.assertEqual(response.status_code,202)
            ack=json.loads(response.body)
            restarted=FieldDecisionService(slow)
            self.assertEqual((await restarted.status(self.filing.id,ack['operation_id']))['state'],'QUEUED')
            self.assertEqual((await restarted.field(self.filing.id,field.id)).pending_decision_id,ack['operation_id'])
            self.assertEqual(self.vendor.sent,[])
            self.assertLess(elapsed,1,'A durable acknowledgement must not wait for serial full-document database reads')
            await restarted.process_once()
            saved=await restarted.status(self.filing.id,ack['operation_id'])
            self.assertEqual(saved['state'],'SAVED',saved)
            self.assertEqual(saved['field'].proposed_value,'105')
            self.assertIsNone(saved['field'].pending_decision_id)
        finally:
            repositories._repository=self.repo
            slow.client.close();server.close();await server.wait_closed()
            for task in list(tasks):task.cancel()
            await asyncio.gather(*list(tasks),return_exceptions=True)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from uuid import uuid4
        from app import repositories
        from app.models import Filing
        name='codex_test_field_decisions_'+uuid4().hex
        assert name.startswith('codex_test_field_decisions_')
        mongo=repositories.MongoRepository('mongodb://127.0.0.1:27017/'+name)
        async def cleanup():
            assert mongo.db.name==name and name.startswith('codex_test_field_decisions_')
            await mongo.client.drop_database(name);mongo.client.close()
        self.addAsyncCleanup(cleanup)
        await mongo.ensure_indexes()
        old_fields=self.fields
        self.filing=await mongo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=10,s3_key='source-v1',document_type='SCHEDULE_A'))
        self.fields={}
        for key,field in old_fields.items():
            self.fields[key]=(await mongo.add_fields([field.model_copy(update={'id':None,'filing_id':self.filing.id})]))[0]
        self.repo=mongo;repositories._repository=mongo
