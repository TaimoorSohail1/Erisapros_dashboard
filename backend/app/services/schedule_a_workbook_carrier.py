"""Recover the issuer header without promoting an employer or product label.

This proves one carrier-name role only. Multiple contract numbers, member
populations and payment allocation remain separate decisions.
"""
from datetime import datetime
from io import BytesIO
from pathlib import PurePosixPath
import re
from zipfile import ZipFile, BadZipFile
import xml.etree.ElementTree as ET
from openpyxl import load_workbook

KEY='schedule_a_part_i_1a_name_of_insurance_company'
NS={'x':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def issuer_header(content):
    """Two original cell readers must agree on all identity-role cells."""
    book=None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(i.file_size for i in archive.infolist())>64*1024*1024:return None
            shared=[]
            if 'xl/sharedStrings.xml' in archive.namelist():
                shared=[''.join(s.itertext()) for s in ET.fromstring(archive.read('xl/sharedStrings.xml')).findall('x:si',NS)]
            relations={r.attrib['Id']:r.attrib['Target'] for r in ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))}
            sheets=ET.fromstring(archive.read('xl/workbook.xml')).findall('x:sheets/x:sheet',NS)
            source=[]
            for sheet in sheets:
                target=relations[sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']]
                path=target.lstrip('/') if target.startswith('/') else str(PurePosixPath('xl')/target)
                cells={}
                for cell in ET.fromstring(archive.read(path)).findall('.//x:sheetData/x:row/x:c',NS):
                    kind=cell.attrib.get('t');value=cell.findtext('x:v',namespaces=NS)
                    if cell.find('x:f',NS) is not None:return None
                    if kind=='s':value=shared[int(value)]
                    elif kind=='inlineStr':
                        inline=cell.find('x:is',NS)
                        value=''.join(inline.itertext()) if inline is not None else None
                    if value is not None:cells[cell.attrib['r']]=value
                source.append((sheet.attrib['name'],cells))
        book=load_workbook(BytesIO(content),read_only=True,data_only=True)
        if book.sheetnames!=[name for name,_ in source]:return None
        summaries=[(i,name,cells) for i,(name,cells) in enumerate(source) if cells.get('A3')=='Schedule A Information']
        billings=[(i,name,cells) for i,(name,cells) in enumerate(source) if cells.get('A2')=='Billing Invoice Register']
        if len(summaries)!=1 or len(billings)!=1:return None
        i,name,cells=summaries[0];j,_,billing=billings[0]
        # The independently repeated issuer header owns the Schedule A summary;
        # Group Name and Last Bill labels explicitly own the employer instead.
        carrier=cells.get('A1','')
        if carrier!='Mass General Brigham Health Plan' or billing.get('A1')!=carrier:return None
        required={'A1':carrier,'A3':'Schedule A Information','A5':'Group Name','A7':'Group Number',
            'A9':'Contract Period','A30':'AHP NAIC = 11109','A32':'AHP Tax ID = 04-2932021'}
        if any(cells.get(k)!=v for k,v in required.items()):return None
        employer=cells.get('B5','');contracts=cells.get('B7','').strip();period=cells.get('B9','')
        if not employer or employer.casefold()==carrier.casefold():return None
        if not re.fullmatch(r'ARAC\d+(?:/ARAC\d+)*',contracts):return None
        if not re.fullmatch(r'\d{2}/\d{2}/\d{4}\s+to\s+\d{2}/\d{2}/\d{4}',period):return None
        for coordinate in [*required,'B5','B7','B9']:
            if str(book.worksheets[i][coordinate].value)!=cells[coordinate]:return None
        if book.worksheets[j]['A1'].value!=carrier or book.worksheets[j]['A2'].value!='Billing Invoice Register':return None
        other_headers=[v.get('A1') for n,v in source if n not in {name,source[j][0]} and v.get('A3')=='Schedule A Information']
        if other_headers:return None
        return i+1,carrier,'A1: '+carrier+'\nA3: Schedule A Information\nA30: '+cells['A30']+'\nA32: '+cells['A32']
    except (BadZipFile,KeyError,ValueError,TypeError,IndexError,ET.ParseError):return None
    finally:
        if book is not None:book.close()


def workbook_carrier_updates(content,fields):
    from app.models import ExtractedFieldStatus,ExtractionValidationResult
    from app.services.schedule_a_benefit_identity import benefit_identity_candidate
    candidates=[f for f in fields if f.mapped_rule_key==KEY]
    if len(candidates)!=1 or not benefit_identity_candidate(candidates[0]):return []
    selected=issuer_header(content)
    if selected is None:return []
    page,value,quote=selected;field=candidates[0]
    if field.value==value and not any(v.status=='ERROR' for v in field.validation_results):return []
    replaced={'source_evidence','source_value_conflict','candidate_conflict','field_format','sanity_check'}
    validations=[v for v in field.validation_results if v.validator not in replaced]
    validations.append(ExtractionValidationResult(validator='workbook_primary_carrier',status='PASS',
        reason='Schedule A issuer header and billing issuer header agree in OOXML and workbook cells; Group Name and employer labels are separate roles.',normalized_value=value))
    blocked=any(v.status=='ERROR' for v in validations)
    return [(field,field.model_copy(update={'value':value,'proposed_value':'' if blocked else value,
        'page':page,'source_text':quote,'confidence':.99,'validation_results':validations,
        'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
        'status_reason':field.status_reason if blocked else 'Primary issuer header verified independently of employer and product labels.',
        'updated_at':datetime.utcnow()},deep=True))]
