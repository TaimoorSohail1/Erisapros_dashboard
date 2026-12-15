"""Read-only company pagination. Full filing/review payloads never leave this seam."""
from datetime import datetime, timezone
import asyncio
import re
import time
from weakref import WeakKeyDictionary

# Reuse only read-only compact dashboard data. Never cache source verification,
# current FTW values, account authorization, or send eligibility here.
_snapshots = WeakKeyDictionary()
_inflight = WeakKeyDictionary()


async def dashboard_snapshot(repo, loader):
    cached = _snapshots.get(repo)
    if cached and time.monotonic() - cached[0] < 5:
        return cached[1]
    task = _inflight.get(repo)
    if task is None:
        async def load():
            rows = await loader()
            _snapshots[repo] = (time.monotonic(), rows)
            return rows
        task = asyncio.create_task(load())
        _inflight[repo] = task
    try:
        return await asyncio.shield(task)
    finally:
        if task.done() and _inflight.get(repo) is task:
            _inflight.pop(repo, None)


def invalidate_dashboard_snapshot(repo):
    _snapshots.pop(repo, None)

PROCESSING = {"WAITING_FOR_WORKSHEET", "WAITING_FOR_SCHEDULE_A", "QUEUED", "UPLOADED",
              "EXTRACTING", "EXTRACTED", "MAPPED", "QUERYING_FTW_CURRENT"}
ACTIVE = {"PROCESSING", "BRING_FORWARD_REQUIRED", "SAFE_TO_SEND"}
SUMMARY_FIELDS = {
    "last_duplicate_detected_at", "last_duplicate_file_name", "last_retry_requested_at", "retry_job_id", "skipped_broker_count",
    "id", "file_name", "created_at", "updated_at", "status", "intake_source", "document_type",
    "package_document_count", "dashboard_client_name", "dashboard_client_group_key", "dashboard_ein",
    "dashboard_plan_number", "dashboard_plan_name", "automation_status", "automation_reasons",
    "automation_next_action", "automation_completed_at", "review_field_count", "found_field_count",
    "missing_high_priority_count", "missing_medium_priority_count", "missing_low_priority_count",
    "low_confidence_count", "unmapped_count", "decision_required_count", "blocked_field_count",
    "will_update_count", "kept_current_count", "skipped_empty_count", "unchanged_count",
    "excluded_field_count", "schedule_a_contract_type", "verified_update_count", "verified_update_at",
    "verified_update_action", "verified_receipt_id", "error_message", "rejection_reason",
}


def _key(filing):
    if filing.dashboard_client_group_key and filing.dashboard_client_group_key.strip():
        return filing.dashboard_client_group_key.strip()
    name = (filing.dashboard_client_name or "Client pending").strip()
    if name != "Client pending":
        return "name-" + re.sub(r"[^a-z0-9]+", "-", name.lower().replace("&", " and ")).strip("-")
    ein = re.sub(r"\D", "", filing.dashboard_ein or "")
    return f"ein-{ein}" if ein else f"filing-{filing.id}"


def _timestamp(value):
    return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()


def _order(filing):
    status = filing.automation_status
    priority = 0 if status == "ACTION_NEEDED" else 1 if status in ACTIVE else 3 if status == "COMPLETED" else 2
    return priority, -_timestamp(filing.created_at), str(filing.id)


def _visible(rows):
    visible = [f for f in rows if f.intake_source != "MANUAL"
               and f.status not in {"DELETED", "SUPERSEDED"} and not f.schedule_a_parent_filing_id]
    latest = {}
    for filing in visible:
        key = next((str(d["package_key"]) for d in filing.package_documents if d.get("package_key")), None)
        if key is None and filing.s3_key.startswith("sharefile-package/"):
            key = filing.s3_key.removeprefix("sharefile-package/")
        key = ("package", key) if key is not None else ("filing", filing.id)
        previous = latest.get(key)
        order = lambda item: (_timestamp(item.updated_at), _timestamp(item.created_at), item.id or "")
        if previous is None or order(filing) > order(previous):
            latest[key] = filing
    return list(latest.values())


def _matches(f, *, search="", status="ALL", contract="ALL", lifecycle="ALL", since=None):
    haystack = " ".join(str(v or "") for v in [f.file_name, f.dashboard_client_name,
        f.dashboard_ein, f.dashboard_plan_number, f.dashboard_plan_name]).casefold()
    return ((not search or search.strip().casefold() in haystack)
        and (status == "ALL" or f.status == status)
        and (contract == "ALL" or (f.schedule_a_contract_type or "UNKNOWN") == contract)
        and (lifecycle == "ALL" or (f.automation_status == "COMPLETED") == (lifecycle == "COMPLETED"))
        and (since is None or _timestamp(f.created_at) >= _timestamp(since)))


def compact_filing(filing):
    return filing.model_dump(mode="json", include=SUMMARY_FIELDS)


def _summary(rows):
    measured = [f for f in rows if f.status not in PROCESSING]
    total = sum(f.review_field_count or 61 for f in measured)
    found = sum((f.found_field_count or 0) if f.review_field_count else max(0, 61 - sum(
        getattr(f, key) or 0 for key in ("missing_high_priority_count", "missing_medium_priority_count", "missing_low_priority_count")))
        for f in measured)
    active = [f for f in rows if f.automation_status != "COMPLETED"]
    plans = sorted({f"{f.dashboard_ein} / {f.dashboard_plan_number}" if f.dashboard_ein and f.dashboard_plan_number
        else f.dashboard_ein for f in rows if f.dashboard_ein})
    return {"filing_count": len(rows), "completed": len(rows) - len(active),
        "failed": sum(f.status in {"FAILED", "REJECTED"} for f in active),
        "needs_review": sum(f.status == "NEEDS_REVIEW" for f in active),
        "ready": sum(f.status in {"APPROVED", "READY_FOR_APPROVAL"} for f in active),
        "processing": sum(f.status in PROCESSING for f in active), "measured": len(measured),
        "found": found, "field_total": total, "plans": plans,
        "decisions": sum(f.decision_required_count or 0 for f in rows),
        "blocked": sum(f.blocked_field_count or 0 for f in rows),
        "latest_created_at": rows[0].created_at.isoformat(),
        "automation_active": any(f.automation_status in ACTIVE or f.status in PROCESSING for f in rows)}


def dashboard_page(rows, *, page=1, page_size=25, **filters):
    if page < 1 or page_size not in {10, 25, 50}:
        raise ValueError("Page must be positive and company page size must be 10, 25, or 50.")
    visible = _visible(rows)
    groups = {}
    for f in sorted(visible, key=_order):
        if _matches(f, **filters):
            groups.setdefault(_key(f), []).append(f)
    ordered = sorted(groups.items(), key=lambda item: (*_order(item[1][0])[:2], item[0]))
    offset = (page - 1) * page_size
    return {"companies": [{"key": key, "name": next((f.dashboard_client_name for f in filings if f.dashboard_client_name), "Client pending"),
        "summary": _summary(filings)} for key, filings in ordered[offset:offset + page_size]],
        "page": page, "page_size": page_size, "total_companies": len(groups),
        "total_filings": sum(len(group) for group in groups.values()),
        "totals": {"companies": len({_key(f) for f in visible}), "filings": len(visible),
            "needs_review": sum(f.status == "NEEDS_REVIEW" and f.automation_status != "COMPLETED" for f in visible),
            "ready_to_send": sum(f.status == "APPROVED" for f in visible)},
        "updated_at": datetime.now(timezone.utc).isoformat()}


def dashboard_company_filings(rows, company_key, **filters):
    return [compact_filing(f) for f in sorted(_visible(rows), key=_order)
            if _key(f) == company_key and _matches(f, **filters)]
