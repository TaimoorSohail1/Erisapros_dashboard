"""Dashboard pages contain companies, not a truncated set of filing rows."""
from datetime import datetime, timedelta
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.models import Filing
from app.services.dashboard import dashboard_page, dashboard_company_filings


def filing(company, index, **kwargs):
    return Filing(id=f"{index:024x}", file_name=f"Policy {index}.pdf",
        content_type="application/pdf", file_size=1, s3_key=f"package-{index}",
        intake_source="SHAREFILE", dashboard_client_name=company,
        dashboard_client_group_key=company, created_at=datetime(2026, 12, 1) + timedelta(minutes=index),
        **kwargs)


def test_company_pages_do_not_download_filing_rows_or_split_companies():
    rows = [filing(f"Company {i}", i) for i in range(60)]
    rows.append(filing("Company 59", 100))
    first = dashboard_page(rows, page=1, page_size=25)
    second = dashboard_page(rows, page=2, page_size=25)
    assert first["total_companies"] == 60
    assert first["total_filings"] == 61
    assert len(first["companies"]) == len(second["companies"]) == 25
    assert not {g["key"] for g in first["companies"]} & {g["key"] for g in second["companies"]}
    assert first["companies"][0]["summary"]["filing_count"] == 2
    assert all("filings" not in group for group in first["companies"])
    detail = dashboard_company_filings(rows, "Company 59")
    assert len(detail) == 2
    assert all("proposed_xml" not in f and "package_documents" not in f for f in detail)


def test_search_before_pagination_and_global_kpis_ignore_filters():
    rows = [filing(f"Company {i}", i) for i in range(60)]
    result = dashboard_page(rows, page=1, page_size=25, search="Policy 0.pdf")
    assert result["total_companies"] == result["total_filings"] == 1
    assert result["companies"][0]["key"] == "Company 0"
    assert result["totals"]["filings"] == 60


def test_hidden_sources_excluded_and_ties_are_stable():
    a = filing("B", 1)
    b = filing("A", 2).model_copy(update={"created_at": a.created_at})
    hidden = [filing("Manual", 3).model_copy(update={"intake_source": "MANUAL"}),
        filing("Deleted", 4).model_copy(update={"status": "DELETED"}),
        filing("Child", 5).model_copy(update={"schedule_a_parent_filing_id": a.id})]
    result = dashboard_page([a, *hidden, b], page=1, page_size=25)
    assert [g["key"] for g in result["companies"]] == ["A", "B"]
    assert result["totals"]["filings"] == 2


def test_lifecycle_and_status_filter_and_empty_page():
    rows = [filing("Done", 1, automation_status="COMPLETED"),
        filing("Review", 2, status="NEEDS_REVIEW", automation_status="ACTION_NEEDED")]
    result = dashboard_page(rows, lifecycle="ACTIVE", status="NEEDS_REVIEW")
    assert [g["key"] for g in result["companies"]] == ["Review"]
    assert result["totals"]["needs_review"] == 1
    assert dashboard_page(rows, page=9)["companies"] == []


def test_invalid_page_inputs_rejected():
    with pytest.raises(ValueError):
        dashboard_page([], page=0)
    with pytest.raises(ValueError):
        dashboard_page([], page_size=432)


def test_duplicate_packages_keep_latest_record_before_filtering_and_counting():
    old = filing("Company", 1, status="NEEDS_REVIEW").model_copy(update={"s3_key": "sharefile-package/same"})
    new = filing("Company", 2, status="APPROVED").model_copy(update={"s3_key": old.s3_key,
        "updated_at": old.updated_at + timedelta(seconds=1)})
    page = dashboard_page([old, new])
    assert page["total_filings"] == page["totals"]["filings"] == 1
    assert page["totals"]["ready_to_send"] == 1
    assert dashboard_page([old, new], status="NEEDS_REVIEW")["total_filings"] == 0
    assert [f["id"] for f in dashboard_company_filings([old, new], "Company")] == [new.id]


def test_http_routes_validate_filters_and_resolve_before_filing_id(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import filings
    from app.repositories import MemoryRepository
    rows = [filing(f"Company {i}", i) for i in range(60)]
    repo = MemoryRepository()
    repo.filings = {row.id: row for row in rows}
    monkeypatch.setattr(filings, "get_repository", lambda: repo)
    monkeypatch.setattr("app.repositories.get_repository", lambda: repo)
    app = FastAPI()
    app.include_router(filings.router)
    with TestClient(app) as client:
        response = client.get("/filings/dashboard?page_size=50")
        assert response.status_code == 200
        assert len(response.json()["companies"]) == 50
        response = client.get("/filings/dashboard/company", params={"company_key": "Company 0"})
        assert response.status_code == 200
        assert len(response.json()["filings"]) == 1
        assert client.get("/filings/dashboard?page_size=432").status_code == 422
        assert client.get("/filings/dashboard?page=0").status_code == 422
        assert client.get("/filings/dashboard?lifecycle=INVALID").status_code == 422


def test_measurements_and_explicit_source_context_stay_out_of_summary_payload():
    f = filing("Company", 1, status="NEEDS_REVIEW", review_field_count=35,
        found_field_count=34, decision_required_count=2, blocked_field_count=1,
        dashboard_ein="12-3456789", dashboard_plan_number="501")
    s = dashboard_page([f])["companies"][0]["summary"]
    assert (s["measured"], s["found"], s["field_total"]) == (1, 34, 35)
    assert (s["decisions"], s["blocked"]) == (2, 1)
    assert s["plans"] == ["12-3456789 / 501"]
    assert "source_text" not in str(s) and "proposed_xml" not in str(s)


def test_concurrent_expansions_share_one_compact_read_and_invalidate():
    import asyncio
    from app.services.dashboard import dashboard_snapshot, invalidate_dashboard_snapshot
    from app.repositories import MemoryRepository
    async def scenario():
        repo = MemoryRepository()
        reads = 0
        async def load():
            nonlocal reads
            reads += 1
            await asyncio.sleep(0)
            return [filing("Company", reads)]
        results = await asyncio.gather(*(dashboard_snapshot(repo, load) for _ in range(50)))
        assert reads == 1
        assert all(result[0].id == results[0][0].id for result in results)
        await dashboard_snapshot(repo, load)
        assert reads == 1
        invalidate_dashboard_snapshot(repo)
        await dashboard_snapshot(repo, load)
        assert reads == 2
    asyncio.run(scenario())
