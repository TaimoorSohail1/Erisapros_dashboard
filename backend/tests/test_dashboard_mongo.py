"""Exercise the transport boundary: page summaries, never all filing bodies."""
import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.repositories import MongoRepository
from app.services.dashboard_mongo import page_pipeline, mongo_dashboard_page, mongo_dashboard_company


def walk(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def test_query_is_read_only_and_pages_companies_before_transfer():
    pipeline = page_pipeline(2, 25, {"search": "Company.*", "status": "NEEDS_REVIEW"})
    keys = list(walk(pipeline))
    assert "$out" not in keys and "$merge" not in keys
    assert keys.count("$facet") == 1, "Mongo forbids nested facets"
    facets = pipeline[-1]["$facet"]
    assert facets["companies"][-2:] == [{"$skip": 25}, {"$limit": 25}]
    assert "$match" not in facets["totals"][0], "Global totals must not receive the search/status filter"
    assert facets["companies"][0]["$match"]["status"] == "NEEDS_REVIEW"
    assert facets["counts"][0] == facets["companies"][0]
    assert facets["companies"][0]["$match"]["$expr"]["$regexMatch"]["regex"] == r"Company\.\*"
    projection = pipeline[1]["$project"]
    assert "package_documents" not in projection
    assert "proposed_xml" not in projection and "schedule_a_contract_type_evidence" not in projection


def test_mongo_repository_does_not_materialize_all_filings_to_make_a_page():
    async def run():
        record = {"_id": "company-key", "name": "Company", "priority": 0,
            "latest_created_at": datetime(2026, 12, 7), "plans": ["", "12-3456789 / 501"], "filing_count": 8}
        data = [{"companies": [record], "counts": [{"companies": 60, "filings": 432}],
            "totals": [{"companies": 86, "filings": 500, "needs_review": 20, "ready_to_send": 10}]}]
        pipelines = []
        class Collection:
            def with_options(self, **kwargs): return self
            def aggregate(self, pipeline):
                pipelines.append(pipeline)
                return SimpleNamespace(to_list=AsyncMock(return_value=data))
            def find(self, query, projection):
                assert "$or" in query and all("$regex" in next(iter(item.values())) for item in query["$or"])
                assert "proposed_xml" not in projection
                return SimpleNamespace(to_list=AsyncMock(return_value=[]))
        repo = object.__new__(MongoRepository)
        repo.db = SimpleNamespace(filings=Collection())
        repo.list_dashboard_filings = AsyncMock(side_effect=AssertionError("Legacy full-list path"))
        page = await repo.get_dashboard_page(page=1, page_size=25)
        assert page["total_companies"] == 60 and page["totals"]["companies"] == 86
        assert page["companies"][0] == {"key": "company-key", "name": "Company", "summary": {
            "latest_created_at": "2026-12-07T00:00:00", "plans": ["12-3456789 / 501"], "filing_count": 8}}
        assert len(pipelines) == 1
        repo.list_dashboard_filings.assert_not_awaited()
    asyncio.run(run())


def test_lazy_company_query_filters_before_returning_compact_rows():
    async def run():
        pipelines = []
        class Collection:
            def with_options(self, **kwargs): return self
            def find(self, query, projection): return SimpleNamespace(to_list=AsyncMock(return_value=[]))
            def aggregate(self, pipeline):
                pipelines.append(pipeline)
                return SimpleNamespace(to_list=AsyncMock(return_value=[{"_id": "filing", "file_name": "policy.pdf"}]))
        repo = SimpleNamespace(db=SimpleNamespace(filings=Collection()))
        rows = await mongo_dashboard_company(repo, "company-key", lifecycle="ACTIVE")
        assert rows == [{"id": "filing", "file_name": "policy.pdf"}]
        pipeline = pipelines[0]
        assert {"$match": {"dashboard_client_group_key": "company-key"}} in pipeline
        assert {"$match": {"automation_status": {"$ne": "COMPLETED"}}} in pipeline
        assert "proposed_xml" not in pipeline[-1]["$project"]
    asyncio.run(run())


def test_unicode_company_identity_uses_existing_casefold_rules_without_writes():
    from app.services.dashboard_mongo import unicode_identity_overrides, with_identity_overrides
    async def run():
        class Collection:
            def find(self, query, projection):
                assert "$or" in query
                return SimpleNamespace(to_list=AsyncMock(return_value=[{
                    "_id": "id", "file_name": "policy.pdf", "content_type": "application/pdf", "file_size": 1,
                    "s3_key": "original", "intake_source": "SHAREFILE", "workspace_id": "space",
                    "package_documents": [{"client_name": "Straße GmbH", "sharefile_path": "Folders > ERISA Pros > Straße GmbH > 2025"}]}]))
        overrides = await unicode_identity_overrides(Collection())
        assert overrides == [{"id": "id", "name": "Straße GmbH", "key": "sharefile:space:path:strasse gmbh"}]
        stage = with_identity_overrides([], overrides)[0]
        assert stage["$set"]["dashboard_client_group_key"]["$switch"]["branches"][0]["then"] == {"$literal": "sharefile:space:path:strasse gmbh"}
    asyncio.run(run())
