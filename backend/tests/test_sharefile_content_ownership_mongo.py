"""Identical intake/rescan behavior with real primary MongoDB CAS and IDs."""
import os
import unittest
from uuid import uuid4
from unittest.mock import patch

import test_sharefile_content_ownership as behavior
from app.repositories import MongoRepository


@unittest.skipUnless(os.getenv('CODEX_TEST_MONGO') == '1', 'Opt in to an isolated localhost Mongo test database.')
class MongoContentOwnershipTests(behavior.ContentOwnershipTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        name = 'codex_test_content_imports_' + uuid4().hex
        assert name.startswith('codex_test_content_imports_')
        mongo = MongoRepository('mongodb://127.0.0.1:27017/' + name)
        async def cleanup():
            assert mongo.db.name == name and name.startswith('codex_test_content_imports_')
            await mongo.client.drop_database(name)
            mongo.client.close()
        self.addAsyncCleanup(cleanup)
        await mongo.ensure_indexes()
        await mongo.upsert_sharefile_token(await self.repo.get_sharefile_token())
        self.repo_patch.stop()
        self.repo = mongo
        self.repo_patch = patch('app.services.sharefile.get_repository', return_value=mongo)
        self.repo_patch.start()
