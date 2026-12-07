"""Reduce dashboard records inside Mongo before crossing the Atlas connection.

No $out/$merge, source payloads, vendor operations, or persistent rollups.
"""
import re
from datetime import datetime, timezone
from pymongo.read_preferences import ReadPreference

from app.services.dashboard import SUMMARY_FIELDS, PROCESSING, ACTIVE


async def unicode_identity_overrides(collection):
    """Preserve Python casefold identity for the uncommon non-ASCII metadata.

    Mongo $toLower is not Python Unicode casefold (for example, Straße).
    Fetch only those compact identity records, never the full dashboard list.
    """
    from app.repositories import dashboard_sharefile_company_identity, from_mongo
    from app.models import Filing
    from app.services.dashboard import _key
    paths = ["dashboard_client_name", "dashboard_ein", "workspace_id"] + ["package_documents." + key
        for key in ["client_name", "client", "sharefile_path", "package_root_key", "sharefile_client_folder_id"]]
    query = {"status": {"$nin": ["DELETED", "SUPERSEDED"]}, "schedule_a_parent_filing_id": None,
        "intake_source": {"$exists": True, "$ne": "MANUAL"}, "$or": [{key: {"$regex": r"[^\x00-\x7F]"}} for key in paths]}
    projection = {key: 1 for key in paths + ["file_name", "content_type", "file_size", "s3_key", "intake_source"]}
    rows = await collection.find(query, projection).to_list(length=None)
    overrides = []
    for row in rows:
        row.update(dashboard_sharefile_company_identity(row))
        model = from_mongo(row, Filing)
        overrides.append({"id": row["_id"], "key": _key(model), "name": model.dashboard_client_name or "Client pending"})
    return overrides


def with_identity_overrides(pipeline, overrides):
    if overrides:
        pipeline = pipeline + [{"$set": {key: {"$switch": {"branches": [
            {"case": {"$eq": ["$_id", item["id"]]}, "then": {"$literal": item[value]}}
            for item in overrides], "default": "$" + key}}
            for key, value in [("dashboard_client_group_key", "key"), ("dashboard_client_name", "name")]}}]
    return pipeline


def text(value):
    return {"$trim": {"input": {"$convert": {"input": value, "to": "string", "onError": "", "onNull": ""}}}}


def first(*values):
    result = ""
    for value in reversed(values):
        converted = text(value)
        result = {"$cond": [{"$ne": [converted, ""]}, converted, result]}
    return result


def join(values, separator):
    return {"$reduce": {"input": values, "initialValue": "", "in": {"$concat": ["$$value",
        {"$cond": [{"$eq": ["$$value", ""]}, "", separator]}, "$$this"]}}}


def candidate():
    parts = {"$filter": {"input": {"$map": {"input": {"$split": [first("$$d.sharefile_path", "$$d.package_root_key"), " > "]},
        "as": "p", "in": text("$$p")}}, "as": "p", "cond": {"$ne": ["$$p", ""]}}}
    index = {"$indexOfArray": [{"$map": {"input": "$$parts", "as": "p", "in": {"$toLower": "$$p"}}}, {"$toLower": "$$name"}]}
    prefix = {"$and": [{"$gte": ["$$index", 2]}, {"$eq": [
        {"$map": {"input": {"$slice": ["$$parts", 2]}, "as": "p", "in": {"$toLower": "$$p"}}}, ["folders", "erisa pros"]]}]}
    client_parts = {"$cond": [prefix, {"$slice": ["$$parts", 2, {"$subtract": ["$$index", 1]}]},
        {"$slice": ["$$parts", {"$add": ["$$index", 1]}]}]}
    identity = {"$cond": [{"$ne": ["$$folder", ""]}, {"$concat": ["folder:", "$$folder"]},
        {"$cond": [{"$gte": ["$$index", 0]}, {"$concat": ["path:", {"$toLower": join(client_parts, " > ")}]},
            {"$concat": ["name:", {"$toLower": "$$name"}]}]}]}
    return {"$let": {"vars": {"name": first("$$d.client_name", "$$d.client"), "parts": parts,
        "folder": text("$$d.sharefile_client_folder_id")}, "in": {"$let": {"vars": {"index": index},
            "in": {"name": "$$name", "identity": identity}}}}}


def base_pipeline():
    projection = {key: 1 for key in SUMMARY_FIELDS | {"s3_key", "content_type", "file_size", "workspace_id"} if key != "id"}
    for key in ["client_name", "client", "sharefile_path", "package_root_key", "sharefile_client_folder_id"]:
        projection["package_documents." + key] = 1
    # This matches list_dashboard_filings' projection: old persisted group keys
    # never supersede the canonical identity derived from current metadata.
    projection.pop("dashboard_client_group_key", None)
    has_identity = {"$and": [{"$eq": ["$intake_source", "SHAREFILE"]},
        {"$eq": [{"$size": {"$setUnion": ["$_candidates.identity", []]}}, 1]}]}
    tokens = {"$regexFindAll": {"input": {"$replaceAll": {"input": {"$toLower": "$_client"}, "find": "&", "replacement": " and "}},
        "regex": "[a-z0-9]+"}}
    name_key = join({"$map": {"input": tokens, "as": "token", "in": "$$token.match"}}, "-")
    ein = join({"$map": {"input": {"$regexFindAll": {"input": text("$dashboard_ein"), "regex": "[0-9]+"}},
        "as": "token", "in": "$$token.match"}}, "")
    fallback = {"$cond": [{"$and": [{"$ne": ["$_client", "Client pending"]}, {"$ne": [name_key, ""]}]},
        {"$concat": ["name-", name_key]}, {"$cond": [{"$ne": [ein, ""]}, {"$concat": ["ein-", ein]},
            {"$concat": ["filing-", {"$toString": "$_id"}]}]}]}
    return [
        {"$match": {"status": {"$nin": ["SUPERSEDED", "DELETED"]}, "schedule_a_parent_filing_id": None,
                    "intake_source": {"$exists": True, "$ne": "MANUAL"}}},
        {"$project": projection},
        {"$set": {"status": {"$ifNull": ["$status", "UPLOADED"]},
                  "automation_status": {"$ifNull": ["$automation_status", "DISABLED"]},
                  "schedule_a_contract_type": {"$ifNull": ["$schedule_a_contract_type", "UNKNOWN"]}}},
        {"$set": {"_created_date": {"$convert": {"input": "$created_at", "to": "date", "onError": None, "onNull": None}},
                  "_updated_date": {"$convert": {"input": "$updated_at", "to": "date", "onError": None, "onNull": None}}}},
        {"$set": {"_package": {"$cond": [{"$regexMatch": {"input": text("$s3_key"), "regex": "^sharefile-package/"}},
            "$s3_key", {"$toString": "$_id"}]}}},
        {"$sort": {"_updated_date": -1, "updated_at": -1, "_created_date": -1, "created_at": -1, "_id": -1}},
        {"$group": {"_id": "$_package", "record": {"$first": "$$ROOT"}}}, {"$replaceWith": "$record"},
        {"$set": {"_candidates": {"$filter": {"input": {"$map": {"input": {"$ifNull": ["$package_documents", []]}, "as": "d", "in": candidate()}},
            "as": "c", "cond": {"$ne": ["$$c.name", ""]}}}}},
        {"$set": {"_derived": {"$cond": [has_identity, {"$arrayElemAt": ["$_candidates", -1]}, None]}}},
        {"$set": {"_client": first("$_derived.name", "$dashboard_client_name", "Client pending")}},
        {"$set": {"dashboard_client_name": "$_client", "dashboard_client_group_key": {"$cond": [
            {"$ne": [{"$ifNull": ["$_derived", None]}, None]},
            {"$concat": ["sharefile:", first("$workspace_id", "legacy"), ":", "$_derived.identity"]}, fallback]},
            "_priority": {"$switch": {"branches": [
                {"case": {"$eq": ["$automation_status", "ACTION_NEEDED"]}, "then": 0},
                {"case": {"$in": ["$automation_status", sorted(ACTIVE)]}, "then": 1},
                {"case": {"$eq": ["$automation_status", "COMPLETED"]}, "then": 3}], "default": 2}}}},
    ]


def filter_stage(filters):
    query = {}
    for parameter, key in [("status", "status"), ("contract", "schedule_a_contract_type")]:
        value = filters.get(parameter, "ALL")
        if value != "ALL":
            query[key] = value
    lifecycle = filters.get("lifecycle", "ALL")
    if lifecycle != "ALL":
        query["automation_status"] = "COMPLETED" if lifecycle == "COMPLETED" else {"$ne": "COMPLETED"}
    if filters.get("since"):
        query["_created_date"] = {"$gte": filters["since"]}
    search = filters.get("search", "").strip()
    if search:
        query["$expr"] = {"$regexMatch": {"input": {"$concat": [text("$file_name"), " ", text("$dashboard_client_name"), " ",
            text("$dashboard_ein"), " ", text("$dashboard_plan_number"), " ", text("$dashboard_plan_name")]},
            "regex": re.escape(search), "options": "i"}}
    return {"$match": query}


def sum_if(condition):
    return {"$sum": {"$cond": [condition, 1, 0]}}


def group_stage():
    active = {"$ne": ["$automation_status", "COMPLETED"]}
    measured = {"$not": [{"$in": ["$status", sorted(PROCESSING)]}]}
    count = lambda key: {"$ifNull": ["$" + key, 0]}
    field_total = {"$cond": [{"$gt": [count("review_field_count"), 0]}, "$review_field_count", 61]}
    found = {"$cond": [{"$gt": [count("review_field_count"), 0]}, count("found_field_count"),
        {"$max": [0, {"$subtract": [61, {"$add": [count("missing_high_priority_count"), count("missing_medium_priority_count"), count("missing_low_priority_count")]}]}]}]}
    ein = text("$dashboard_ein");pn = text("$dashboard_plan_number")
    plan = {"$cond": [{"$eq": [ein, ""]}, "", {"$cond": [{"$eq": [pn, ""]}, ein, {"$concat": [ein, " / ", pn]}]}]}
    return {"$group": {"_id": "$dashboard_client_group_key", "name": {"$first": "$dashboard_client_name"},
        "priority": {"$first": "$_priority"}, "latest_created_at": {"$first": "$created_at"},
        "sort_date": {"$first": "$_created_date"},
        "filing_count": {"$sum": 1}, "completed": sum_if({"$not": [active]}),
        "failed": sum_if({"$and": [active, {"$in": ["$status", ["FAILED", "REJECTED"]]}]}),
        "needs_review": sum_if({"$and": [active, {"$eq": ["$status", "NEEDS_REVIEW"]}]}),
        "ready": sum_if({"$and": [active, {"$in": ["$status", ["APPROVED", "READY_FOR_APPROVAL"]]}]}),
        "processing": sum_if({"$and": [active, {"$in": ["$status", sorted(PROCESSING)]}]}),
        "measured": sum_if(measured), "found": {"$sum": {"$cond": [measured, found, 0]}},
        "field_total": {"$sum": {"$cond": [measured, field_total, 0]}}, "plans": {"$addToSet": plan},
        "decisions": {"$sum": count("decision_required_count")}, "blocked": {"$sum": count("blocked_field_count")},
        "automation_active": {"$max": {"$or": [{"$in": ["$automation_status", sorted(ACTIVE)]}, {"$in": ["$status", sorted(PROCESSING)]}]}}}}


def page_pipeline(page, page_size, filters, overrides=None):
    if page < 1 or page_size not in {10, 25, 50}:
        raise ValueError("Invalid company page")
    total_group = {"$group": {"_id": None, "filings": {"$sum": 1}, "keys": {"$addToSet": "$dashboard_client_group_key"},
        "needs_review": sum_if({"$and": [{"$eq": ["$status", "NEEDS_REVIEW"]}, {"$ne": ["$automation_status", "COMPLETED"]}]}),
        "ready_to_send": sum_if({"$eq": ["$status", "APPROVED"]})}}
    return with_identity_overrides(base_pipeline(), overrides) + [{"$facet": {
        "totals": [total_group, {"$project": {"_id": 0, "filings": 1, "needs_review": 1, "ready_to_send": 1, "companies": {"$size": "$keys"}}}],
        "companies": [filter_stage(filters), {"$sort": {"_priority": 1, "_created_date": -1, "created_at": -1, "_id": 1}}, group_stage(),
            {"$sort": {"priority": 1, "sort_date": -1, "latest_created_at": -1, "_id": 1}},
            {"$skip": (page-1)*page_size}, {"$limit": page_size}],
        "counts": [filter_stage(filters), {"$group": {"_id": "$dashboard_client_group_key", "filing_count": {"$sum": 1}}},
            {"$group": {"_id": None, "companies": {"$sum": 1}, "filings": {"$sum": "$filing_count"}}}]
    }}]


async def mongo_dashboard_page(repo, *, page=1, page_size=25, **filters):
    collection = repo.db.filings.with_options(read_preference=ReadPreference.PRIMARY)
    overrides = await unicode_identity_overrides(collection)
    result = (await collection.aggregate(page_pipeline(page, page_size, filters, overrides)).to_list(length=1))[0]
    counts = next(iter(result["counts"]), {})
    groups = []
    for record in result["companies"]:
        key = record.pop("_id");name = record.pop("name");record.pop("priority", None);record.pop("sort_date", None)
        latest = record["latest_created_at"]
        record["latest_created_at"] = (latest if isinstance(latest, datetime) else datetime.fromisoformat(str(latest).replace("Z", "+00:00"))).isoformat()
        record["plans"] = sorted(p for p in record["plans"] if p)
        groups.append({"key": key, "name": name, "summary": record})
    return {"companies": groups, "page": page, "page_size": page_size,
        "total_companies": counts.get("companies", 0), "total_filings": counts.get("filings", 0),
        "totals": next(iter(result["totals"]), {"companies": 0, "filings": 0, "needs_review": 0, "ready_to_send": 0}),
        "updated_at": datetime.now(timezone.utc).isoformat()}


async def mongo_dashboard_company(repo, company_key, **filters):
    collection = repo.db.filings.with_options(read_preference=ReadPreference.PRIMARY)
    overrides = await unicode_identity_overrides(collection)
    pipeline = with_identity_overrides(base_pipeline(), overrides) + [filter_stage(filters), {"$match": {"dashboard_client_group_key": company_key}},
        {"$sort": {"_priority": 1, "_created_date": -1, "created_at": -1, "_id": 1}}, {"$project": {k: 1 for k in SUMMARY_FIELDS if k != "id"}}]
    result = await collection.aggregate(pipeline).to_list(length=None)
    for row in result:
        row["id"] = str(row.pop("_id"))
    return result
