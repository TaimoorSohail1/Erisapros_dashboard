"""Compact read-only progress; never changes eligibility or sends vendor data."""
from datetime import datetime,timezone

ACTIVE = {'QUEUED','SENT_TO_GROUNDX','EXTRACTING','RAW_EXTRACTION_SAVED','MAPPING'}


def _time(value):
    if not value:return datetime.min
    if isinstance(value,str):value=datetime.fromisoformat(value.replace('Z','+00:00'))
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def processing_summary(filing,jobs,review=None):
    jobs=sorted(jobs,key=lambda j:_time(j.created_at),reverse=True)
    job=jobs[0] if jobs else None
    retry=next((j for j in jobs if j.id==filing.retry_job_id),None)
    if retry and (not job or _time(job.created_at)<=_time(filing.last_retry_requested_at)):
        job=retry
    active=bool(job and job.status in ACTIVE)
    reason=None
    if filing.status in {'DELETED','SUPERSEDED'}:reason='This filing is no longer active.'
    elif filing.schedule_a_grouping_state:reason='Open the individual Schedule A to retry.'
    elif active or filing.import_reprocessing_job_id:reason='An extraction is already active.'
    elif filing.automation_lease_expires_at and _time(filing.automation_lease_expires_at)>datetime.utcnow():
        reason='An FT Williams operation is still active.'
    elif review and review.status=='UPDATE_UNKNOWN':reason='Verify the prior FT Williams outcome before retrying.'
    stage=str(job.status.value if hasattr(job.status,'value') else job.status) if active else (
        'FAILED' if job and job.status=='FAILED' else str(filing.automation_status.value if hasattr(filing.automation_status,'value') else filing.automation_status))
    skipped=filing.skipped_broker_count
    if review:
        skipped=sum(a.get('action')=='SKIPPED' for a in getattr(review.schedule_a_broker_roster,'merge_actions',[]) or [])
    completed=next((j.completed_at for j in jobs if j.status=='COMPLETED' and j.completed_at),None)
    return {'job_id':job.id if job else None,'extraction_status':job.status if job else None,
        'requested_at':filing.last_retry_requested_at if job and job.id==filing.retry_job_id else (job.created_at if job else None),
        'started_at':job.started_at if job else None,'completed_at':job.completed_at if job and job.status=='COMPLETED' else None,
        'last_processed_at':completed,'last_verified_at':filing.verified_update_at,
        'is_reprocessing':bool(job and job.id==filing.retry_job_id),'stage':stage,
        'retry_available':reason is None,'retry_unavailable_reason':reason,
        'last_duplicate_detected_at':filing.last_duplicate_detected_at,
        'last_duplicate_file_name':filing.last_duplicate_file_name,'skipped_broker_count':skipped}


async def attach_processing_summaries(repo,rows):
    """One compact indexed job read per expanded company, not one per row."""
    from app.models import Filing,ExtractionJob
    from app.repositories import from_mongo
    models=[r if isinstance(r,Filing) else Filing.model_validate(
        {'content_type':'application/octet-stream','file_size':0,'s3_key':'',**r}) for r in rows]
    await attach_duplicate_history(repo,models)
    by_id={f.id:[] for f in models}
    if hasattr(repo,'db') and by_id:
        from pymongo.read_preferences import ReadPreference
        projection={k:1 for k in ['filing_id','status','created_at','started_at','completed_at']}
        pipeline=[{'$match':{'filing_id':{'$in':list(by_id)}}},{'$sort':{'filing_id':1,'created_at':-1}},
            {'$group':{'_id':'$filing_id','latest':{'$first':{'_id':'$_id',**{k:'$'+k for k in projection}}},
                'last_completed_at':{'$max':{'$cond':[{'$eq':['$status','COMPLETED']},'$completed_at',None]}}}}]
        coll=repo.db.get_collection('extraction_jobs',read_preference=ReadPreference.PRIMARY)
        for row in await coll.aggregate(pipeline).to_list(length=None):
            job=from_mongo(row['latest'],ExtractionJob);by_id[row['_id']]=[job]
            if row.get('last_completed_at') and job.status!='COMPLETED':
                by_id[row['_id']].append(ExtractionJob(filing_id=row['_id'],status='COMPLETED',completed_at=row['last_completed_at'],created_at=row['last_completed_at']))
    else:
        for f in models:by_id[f.id]=await repo.list_extraction_jobs(f.id)
    for raw,f in zip(rows,models):
        summary=processing_summary(f,by_id.get(f.id,[]))
        if isinstance(raw,dict):raw['processing_summary']=summary
        else:raw.processing_summary=summary
    return rows


async def attach_duplicate_history(repo,filings):
    """Read historical alias detections without inventing or rewriting dates."""
    missing={f.id:f for f in filings if f.id and not f.last_duplicate_detected_at}
    if not missing or not hasattr(repo,'db'):return
    from pymongo.read_preferences import ReadPreference
    coll=repo.db.get_collection('sharefile_file_index',read_preference=ReadPreference.PRIMARY)
    pipeline=[{'$match':{'filing_id':{'$in':list(missing)},'change_type':'CONTENT_ALIAS'}},
        {'$sort':{'last_seen_at':-1}},
        {'$group':{'_id':'$filing_id','at':{'$first':'$last_seen_at'},'path':{'$first':'$path'}}}]
    for row in await coll.aggregate(pipeline).to_list(length=None):
        if row.get('at'):
            missing[row['_id']].last_duplicate_detected_at=row['at']
            missing[row['_id']].last_duplicate_file_name=str(row.get('path') or '').rsplit(' > ',1)[-1] or None
