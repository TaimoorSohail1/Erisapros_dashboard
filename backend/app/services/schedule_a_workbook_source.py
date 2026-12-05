"""Closed labelled Schedule A workbook grids, checked with two source readers.

Openpyxl values must agree with the OOXML cells, including every sheet. Only a
single explicitly totalled recipient grid can establish complete-list proof.
"""
from io import BytesIO
from pathlib import PurePosixPath
from decimal import Decimal
import hashlib
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from openpyxl import load_workbook
from app.services.schedule_a_broker_roster import _fingerprint, _money, attest_source_broker_roster, source_roster_review
from app.services.schedule_a_closed_source import ClosedSourceProof
from app.services.schedule_a_native_brokers import _row

NS = {'x':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

def _label(value):
    return re.sub(r'[^a-z0-9]','',str(value or '').lower())


def _summary_roster(sheet,page,text):
    """Only an entire labelled appendix whose rows reconcile to its summary."""
    data=[[c.value for c in row] for row in sheet]
    headings=[(i,row) for i,row in enumerate(data) if any(_label(c)=='brokername' for c in row)]
    if not headings:return None
    if len(headings)!=1:return False
    start,header=headings[0]
    columns=[]
    for label in ('brokername','commissionspaid','otherfees'):
        matches=[i for i,c in enumerate(header) if _label(c)==label]
        if len(matches)!=1:return False
        columns.append(matches[0])
    if any(c is not None and i not in columns for i,c in enumerate(header)):return False
    summaries={}
    for cells in data[:start]:
        nonempty=[c for c in cells if c is not None and str(c).strip()]
        if not nonempty:continue
        key=_label(nonempty[0])
        if key in {'groupnumber','commissionspaid','otherfees'}:
            if key in summaries or len(nonempty)!=2:return False
            summaries[key]=nonempty[1]
    if set(summaries)!={'groupnumber','commissionspaid','otherfees'}:return False
    rows=[]
    for index,cells in enumerate(data[start+1:],start+2):
        if not any(c is not None and str(c).strip() for c in cells):continue
        if any(c is not None and i not in columns for i,c in enumerate(cells)):return False
        name,commission,fees=[cells[i] if i<len(cells) else None for i in columns]
        amounts=[_money(str(v)) if not isinstance(v,bool) else None for v in (commission,fees)]
        if not isinstance(name,str) or any(v is None for v in amounts):return False
        row=_row(name,[],*amounts,page,text,provider='Complete OOXML and workbook recipient appendix cells')
        if row is None:return False
        rows.append(row)
    totals=[_money(str(summaries[key])) for key in ('commissionspaid','otherfees')]
    if not rows or None in totals:return False
    if any(sum(Decimal(getattr(r,attr)) for r in rows)!=Decimal(total)
        for attr,total in zip(('commission_total','fee_total'),totals)):return False
    from app.services.schedule_a_native_brokers import mark_section_totals
    mark_section_totals(rows,*totals,[])
    return str(summaries['groupnumber']),rows


def closed_workbook_roster(content):
    with zipfile.ZipFile(BytesIO(content)) as z:
        if sum(i.file_size for i in z.infolist()) > 64*1024*1024:
            return None
        shared=[]
        if 'xl/sharedStrings.xml' in z.namelist():
            shared=[''.join(s.itertext()) for s in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('x:si',NS)]
        rel={r.attrib['Id']:r.attrib['Target'] for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
        sheets=ET.fromstring(z.read('xl/workbook.xml')).findall('x:sheets/x:sheet',NS)
        xml_sheets=[]
        for sheet in sheets:
            target=rel[sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']]
            path=target.lstrip('/') if target.startswith('/') else str(PurePosixPath('xl')/target)
            cells={}
            for c in ET.fromstring(z.read(path)).findall('.//x:sheetData/x:row/x:c',NS):
                value=c.findtext('x:v',namespaces=NS)
                if c.find('x:f',NS) is not None and value is None:return None
                kind=c.attrib.get('t')
                if kind=='e':return None
                if kind=='s':value=shared[int(value)]
                elif kind=='inlineStr':value=''.join(c.find('x:is',NS).itertext())
                if value is not None:cells[c.attrib['r']]=value
            xml_sheets.append((sheet.attrib['name'],cells))
    book=load_workbook(BytesIO(content),read_only=True,data_only=True)
    try:
        if book.sheetnames != [s[0] for s in xml_sheets]:return None
        pages=[];grids=[]
        for page,(sheet,(name,xml_cells)) in enumerate(zip(book,xml_sheets),1):
            values={c.coordinate:c.value for row in sheet for c in row if c.value is not None}
            if set(values)!=set(xml_cells):return None
            for cell,value in values.items():
                other=xml_cells[cell]
                if isinstance(value,bool):return None
                if isinstance(value,(int,float,Decimal)):
                    import math
                    if Decimal(str(value))!=Decimal(other) and not (
                            isinstance(value,float) and math.isfinite(value) and value==float(other)):return None
                elif str(value)!=other:return None
            text='\n'.join(f'{cell}: {value}' for cell,value in values.items())
            pages.append((page,text))
            labels={}
            for row in sheet:
                if len(row)<3:continue
                label=re.sub(r'[^a-z0-9]','',str(row[0].value or '').lower())
                if label in {'1d','2a','2b','3a','3b','3c','3d','3e'}:
                    if label in labels:return None
                    labels[label]=row[2].value
            if '3a' in labels:
                if not all(k in labels for k in ['1d','2a','2b','3a','3b','3c']):return None
                if _money(str(labels['2a']))!=_money(str(labels['3b'])) or _money(str(labels['2b']))!=_money(str(labels['3c'])):return None
                amounts=[_money(str(labels[k])) for k in ['3b','3c']]
                if any(v is None or Decimal(v)<0 for v in amounts):return None
                recipient=str(labels['3a'] or '').splitlines()
                if not recipient:return None
                row=_row(recipient[0],recipient[1:],*amounts,page,text,provider='OOXML and openpyxl cell agreement')
                if row is None:return None
                original_code=labels.get('3e')
                code='3' if original_code is None or not str(original_code).strip() else str(original_code).strip()
                if code not in {str(i) for i in range(10)}:return None
                row.organization_code=code
                row.organization_code_defaulted=original_code is None or not str(original_code).strip()
                row.purpose='COMMISSIONS AND FEES' if Decimal(amounts[1]) else 'COMMISSIONS'
                grids.append((str(labels['1d']),[row]))
            else:
                summary=_summary_roster(sheet,page,text)
                if summary is False:
                    from app.services.schedule_a_workbook_commissions import commission_appendix
                    summary=commission_appendix(sheet,page,text,content)
                    if summary is None:return None
                if summary is not None:grids.append(summary)
                elif re.search(r'\b(?:brokers?|commissions?|fees?|bonus(?:es)?|compensations?|payments?)\b',text,re.I):return None
        if len(grids)!=1:return None
        coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':len(pages),
                  'pages':[{'page':p,'readable':True,'text_sha256':hashlib.sha256(t.encode()).hexdigest()} for p,t in pages]}
        rows=grids[0][1]
        proof=ClosedSourceProof(coverage['source_sha256'],_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
        return grids[0][0],rows,proof,coverage
    finally:book.close()


def workbook_population_updates(content,fields,*,verified=None):
    """A subscriber count never substitutes for an explicitly labelled member total."""
    from app.services.schedule_a_population_recovery import population_candidate
    from app.models import ExtractedFieldStatus,ExtractionValidationResult
    from datetime import datetime
    candidates=[f for f in fields if population_candidate(f)]
    if not candidates:return []
    verified=verified or closed_workbook_roster(content)
    if not verified:
        from app.services.schedule_a_workbook_members import labelled_member_total
        selected=labelled_member_total(content,fields)
        if selected is None:return []
        return _member_updates(candidates,[selected])
    book=load_workbook(BytesIO(content),read_only=True,data_only=True)
    counts=[]
    try:
        for page,sheet in enumerate(book,1):
            for row in sheet:
                nonempty=[c for c in row if c.value is not None and str(c.value).strip()]
                if nonempty and _label(nonempty[0].value)=='numberofmembers':
                    if len(nonempty)!=2 or not re.fullmatch(r'\d+',str(nonempty[1].value)):return []
                    counts.append((page,str(nonempty[1].value),'Number of Members: '+str(nonempty[1].value)))
    finally:book.close()
    return _member_updates(candidates,counts)


def _member_updates(candidates,counts):
    from app.models import ExtractedFieldStatus,ExtractionValidationResult
    from datetime import datetime
    if len(counts)!=1:return []
    page,value,quote=counts[0];updates=[]
    for field in candidates:
        replaced={'source_evidence','source_value_conflict','candidate_conflict','persons_covered_semantics'}
        validations=[v for v in field.validation_results if v.validator not in replaced]
        validations.append(ExtractionValidationResult(validator='persons_covered_semantics',status='PASS',
            reason='The explicitly labelled member count agrees across all original workbook cells and OOXML; subscribers are a separate metric.',normalized_value=value))
        blocked=any(v.status=='ERROR' for v in validations)
        updates.append((field,field.model_copy(update={'value':value,'proposed_value':'' if blocked else value,
            'page':page,'source_text':quote,'confidence':.99,'validation_results':validations,
            'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason':field.status_reason if blocked else 'Covered member total verified against original workbook and OOXML cells.',
            'updated_at':datetime.utcnow()},deep=True)))
    return updates


async def verify_stored_workbook_source(repo,filing,fields,document):
    from app.services.storage import StorageService
    from app.models import NormalizedExtractionResult,ExtractedFieldStatus,AuditLog
    from app.services.schedule_a_broker_source_repair import set_corroborated_totals
    import asyncio
    roster=filing.schedule_a_broker_roster
    protected_roster=bool(getattr(roster,'reviewer_confirmation',None) or any(v.validator.startswith('reviewer_') and v.status=='PASS' for r in filing.schedule_a_broker_rows for v in r.validation_results))
    content=await asyncio.to_thread(StorageService().load_pdf,document['s3_key'],document.get('s3_bucket') or filing.s3_bucket,document.get('storage_path'))
    if hashlib.sha256(content).hexdigest()!=document.get('source_sha256'):return filing,fields
    answer=await asyncio.to_thread(closed_workbook_roster,content)
    if not answer:
        from app.services.schedule_a_allied_ledger import allied_ledger
        answer=await asyncio.to_thread(allied_ledger,content)
    if not answer:
        updates=await asyncio.to_thread(workbook_population_updates,content,fields)
        from app.services.schedule_a_workbook_carrier import workbook_carrier_updates
        updates+=await asyncio.to_thread(workbook_carrier_updates,content,fields)
        if not updates:return filing,fields
        saved=await repo.save_source_verification(filing,updates,{})
        if not saved:return (await repo.get_filing(filing.id)) or filing,await repo.list_fields(filing.id)
        await repo.add_audit(AuditLog(filing_id=filing.id,event='stored_workbook_population_verified',message='Independent workbook scalar roles verified; unresolved broker, allocation and source-binding decisions retained.',details={'source_sha256':document['source_sha256'],'recovered_rule_keys':[old.mapped_rule_key for old,new in updates]}))
        by_id={old.id:new for old,new in updates}
        return saved,[by_id.get(f.id,f) for f in fields]
    contract,rows,proof,coverage=answer
    updates=[]
    if coverage.get('complete_ledger'):
        from app.services.schedule_a_allied_ledger import missing_ledger_scalar_updates
        updates=missing_ledger_scalar_updates(fields,coverage)
        recovered={old.id:new for old,new in updates}
        effective=[recovered.get(f.id,f) for f in fields]
        eins={re.sub(r'\D','',f.value) for f in effective if f.mapped_rule_key=='schedule_a_part_i_1b_insurance_carrier_ein' and f.value}
        if eins!={re.sub(r'\D','',coverage['carrier_ein'])}:return filing,fields
    else:effective=fields
    contracts={re.sub(r'[^a-z0-9]','',f.value.lower()) for f in effective if f.mapped_rule_key=='schedule_a_part_i_1d_contract_policy_number' and f.value}
    if contracts!={re.sub(r'[^a-z0-9]','',contract.lower())}:return filing,fields
    updates+=await asyncio.to_thread(workbook_population_updates,content,fields,verified=answer)
    if protected_roster:
        if not updates:return filing,fields
        saved=await repo.save_source_verification(filing,updates,{})
        if not saved:return (await repo.get_filing(filing.id)) or filing,await repo.list_fields(filing.id)
        await repo.add_audit(AuditLog(filing_id=filing.id,event='stored_workbook_population_verified',message='Explicit member count recovered from independently checked workbook cells; confirmed broker list retained.',details={'source_sha256':proof.source_sha256}))
        by_id={old.id:new for old,new in updates}
        return saved,[by_id.get(f.id,f) for f in fields]
    result=NormalizedExtractionResult(provider='Stored OOXML source verification',fields=[],schedule_a_broker_rows=rows,raw={'independent_source_page_coverage':coverage})
    set_corroborated_totals(result,rows,corroboration='complete OOXML cell read and independent workbook reader; printed totals agree')
    attest_source_broker_roster(result,rows,proof.source_sha256,native_proof=proof)
    result.schedule_a_broker_roster=source_roster_review(rows,result.schedule_a_broker_roster)
    if result.schedule_a_broker_roster.mode!='REPLACE':return filing,fields
    for f in fields:
        native=next((v for v in result.fields if v.field_name==(f.mapped_label or f.source_field_name)),None)
        if native and f.status not in {ExtractedFieldStatus.EDITED,ExtractedFieldStatus.IGNORED} and not f.keep_current_context:
            after=f.model_copy(update={'value':native.value,'proposed_value':native.value,'page':native.page,'source_text':native.source_text,'confidence':native.confidence,'status':ExtractedFieldStatus.MATCHED,'status_reason':'Recovered from complete, independently checked workbook cells.','validation_results':[]},deep=True)
            if f.model_dump(exclude={'updated_at'})!=after.model_dump(exclude={'updated_at'}):updates.append((f,after))
    saved=await repo.save_source_verification(filing,updates,{'schedule_a_broker_rows':rows,'schedule_a_broker_roster':result.schedule_a_broker_roster})
    if not saved:return (await repo.get_filing(filing.id)) or filing,await repo.list_fields(filing.id)
    await repo.add_audit(AuditLog(filing_id=filing.id,event='stored_schedule_a_workbook_verified',message='Complete workbook broker grid and both printed payment totals verified without reupload.',details={'source_sha256':proof.source_sha256}))
    by_id={old.id:new for old,new in updates}
    return saved,[by_id.get(f.id,f) for f in fields]
