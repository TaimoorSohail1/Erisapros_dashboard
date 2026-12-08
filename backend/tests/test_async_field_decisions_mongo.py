"""Run the identical external behavior suite against real isolated MongoDB CAS."""
import os,unittest
import test_async_field_decisions as behavior

@unittest.skipUnless(os.getenv('CODEX_TEST_MONGO')=='1','Opt in to an isolated localhost Mongo test database.')
class MongoAsyncDecisionTests(behavior.AsyncDecisionTests):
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
