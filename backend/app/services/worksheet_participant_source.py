"""Recover labelled native intake answer cells, without using current FTW.

This is a field-role proof for the original worksheet, not a complete broker
or payment attestation and not an asserted rendered Word page number.
"""
import asyncio
from datetime import datetime
import hashlib
from io import BytesIO
import json
import logging
import re
import xml.etree.ElementTree as ET
from xml.dom import minidom
import zipfile

from app.models import AuditLog, DocumentType, ExtractedFieldStatus, ExtractionValidationResult, FormType

LOG = logging.getLogger(__name__)
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
NS = {'w':W}
RULES = {
    'form_5500_part_ii_11_total_participants_at_beginning_of_year':
        ('5', 'Total number of participants at the beginning of the plan year'),
    'form_5500_part_ii_13_active_participants_at_beginning':
        ('6', 'Total number of active participants on the first day of the plan year'),
}


def native_answer_cells(content):
    from app.services.schedule_a_word_source import _paragraphs_et, _paragraphs_dom
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            names = archive.namelist()
            if (len(names)!=len(set(names)) or sum(i.file_size for i in archive.infolist())>64*1024*1024
                    or any(n.startswith(('word/embeddings/','word/afchunk')) for n in names)):
                return None
            if 'word/styles.xml' in names and ET.fromstring(archive.read('word/styles.xml')).find('.//w:vanish',NS) is not None:
                return None
            texts = {}; main = None; raw_main = None
            parts = [n for n in names if re.fullmatch(r'word/(?:document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml',n)]
            for name in parts:
                raw = archive.read(name)
                if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper(): return None
                root = ET.fromstring(raw)
                forbidden = {'del','ins','moveFrom','moveTo','txbxContent','altChunk','vanish','object','subDoc','contentPart','commentRangeStart'}
                if name=='word/document.xml': forbidden |= {'instrText','fldSimple','drawing','pict'}
                if any(node.tag in {'{'+W+'}'+tag for tag in forbidden} for node in root.iter()): return None
                paragraphs = _paragraphs_et(root)
                if paragraphs != _paragraphs_dom(raw): return None
                texts[name] = '\n'.join(paragraphs)
                if name=='word/document.xml': main,raw_main = root,raw
            if main is None or not re.search(r'Participant Counts\s*:',texts['word/document.xml'],re.I): return None
            doc = minidom.parseString(raw_main)
            try:
                def direct(node, tag):
                    return [c for c in node.childNodes if c.nodeType==c.ELEMENT_NODE and c.namespaceURI==W and c.localName==tag]
                def dom_text(node):
                    if node.nodeType!=node.ELEMENT_NODE: return ''
                    if node.namespaceURI==W:
                        if node.localName=='t': return ''.join(c.data for c in node.childNodes if c.nodeType in {c.TEXT_NODE,c.CDATA_SECTION_NODE})
                        if node.localName=='tab': return '\t'
                        if node.localName in {'br','cr'}: return '\n'
                    return ''.join(dom_text(c) for c in node.childNodes)
                first = [[['\n'.join(p for p in _paragraphs_et(cell) if p.strip()).strip() for cell in row.findall('./w:tc',NS)]
                    for row in table.findall('./w:tr',NS)] for table in main.findall('.//w:tbl',NS)]
                second = [[['\n'.join(p for p in (dom_text(node) for node in cell.getElementsByTagNameNS(W,'p')) if p.strip()).strip() for cell in direct(row,'tc')]
                    for row in direct(table,'tr')] for table in doc.getElementsByTagNameNS(W,'tbl')]
            finally: doc.unlink()
            if first != second: return None
        packet = '\n'.join(texts.values()); result = {}
        for key,(ordinal,label) in RULES.items():
            if len(re.findall(re.escape(label),packet,re.I))!=1: continue
            for table_no,table in enumerate(first,1):
                for row_no,row in enumerate(table,1):
                    if (len(row)!=3 or row[0].strip() not in {ordinal,'6(a)(1)' if ordinal=='6' else ordinal}
                            or not re.fullmatch(re.escape(label)+r'\s*(?:\[[^\]]*\])?',row[1],re.I)
                            or not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)',row[2])): continue
                    physical_row=main.findall('.//w:tbl',NS)[table_no-1].findall('./w:tr',NS)[row_no-1]
                    if any(node.tag in {'{'+W+'}strike','{'+W+'}dstrike'} and node.get('{'+W+'}val','1') not in {'0','false','off'} for node in physical_row.iter()): continue
                    result[key] = {'value':str(int(row[2].replace(',',''))),'table':table_no,'row':row_no,'answer_cell':3,
                        'quote':' | '.join(row),'source_sha256':hashlib.sha256(content).hexdigest()}
        return result or None
    except (OSError,ValueError,TypeError,KeyError,ET.ParseError,zipfile.BadZipFile):
        return None


def _candidate(field):
    from app.services.schedule_a_source_verification import _reviewer_owned
    return (field.form_type==FormType.FORM_5500 and field.source_document_type==DocumentType.PLAN_WORKSHEET
        and field.mapped_rule_key in RULES and not field.value.strip() and not field.proposed_value.strip()
        and not _reviewer_owned(field)
        and field.status in {ExtractedFieldStatus.MISSING,ExtractedFieldStatus.LOW_CONFIDENCE})


async def recover_stored_participants(repo,filing,fields):
    targets=[f for f in fields if _candidate(f)]
    documents=[d for d in filing.package_documents if d.get('document_type')=='PLAN_WORKSHEET']
    if not targets or len(documents)!=1: return filing,fields
    document=documents[0];sha=document.get('source_sha256')
    if not str(document.get('file_name','')).lower().endswith('.docx') or not re.fullmatch(r'[a-f0-9]{64}',str(sha or '')): return filing,fields
    filing=filing.model_copy(deep=True);fields=[f.model_copy(deep=True) for f in fields]
    try:
        from app.services.storage import StorageService
        content=await asyncio.to_thread(StorageService().load_pdf,document['s3_key'],document.get('s3_bucket') or filing.s3_bucket,document.get('storage_path'))
        if hashlib.sha256(content).hexdigest()!=sha: return filing,fields
        answers=await asyncio.to_thread(native_answer_cells,content)
        if not answers: return filing,fields
        updates=[]
        for field in fields:
            answer=answers.get(field.mapped_rule_key)
            if (not _candidate(field) or not answer
                    or sum(f.mapped_rule_key==field.mapped_rule_key for f in fields)!=1): continue
            validations=[v for v in field.validation_results if v.validator!='worksheet_participant_source_missing']
            validations.append(ExtractionValidationResult(validator='worksheet_native_answer_cell',status='PASS',
                reason='Two native OOXML readers agree on the labelled participant answer cell; footnote and ordinal cells are separate roles.',normalized_value=json.dumps(answer,sort_keys=True)))
            blocked=any(v.status=='ERROR' for v in validations)
            updates.append((field,field.model_copy(update={'value':answer['value'],'proposed_value':'' if blocked else answer['value'],
                'source_text':answer['quote'],'confidence':.99,'validation_results':validations,
                'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
                'status_reason':field.status_reason if blocked else 'Recovered the original native worksheet participant answer cell; no current FTW count was used.',
                'updated_at':datetime.utcnow()},deep=True)))
        if not updates: return filing,fields
        saved=await repo.save_source_verification(filing,updates,{})
        if not saved: return (await repo.get_filing(filing.id)) or filing,await repo.list_fields(filing.id)
        await repo.add_audit(AuditLog(filing_id=filing.id,event='stored_worksheet_participants_verified',
            message='Original native worksheet participant answer roles verified; reviewer decisions and source package retained.',
            details={'source_sha256':sha,'rule_keys':[old.mapped_rule_key for old,new in updates]}))
        changed={old.id:new for old,new in updates}
        return saved,[changed.get(f.id,f) for f in fields]
    except Exception as exc:
        LOG.warning('Worksheet participant verification unavailable for %s (%s)',filing.id,type(exc).__name__)
        return filing,fields
