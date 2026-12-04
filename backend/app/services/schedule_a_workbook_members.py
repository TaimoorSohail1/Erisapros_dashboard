"""Verify one labelled member total independently of broker-list completeness."""
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import PurePosixPath
import math
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile
from openpyxl import load_workbook

NS={'x':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
def _label(value):return re.sub(r'[^a-z0-9]','',str(value or '').casefold())


def labelled_member_total(content,fields):
    """All workbook cells must agree; a unique policy must own the total."""
    contracts={_label(f.value) for f in fields if f.mapped_rule_key=='schedule_a_part_i_1d_contract_policy_number' and f.value}
    if len(contracts)!=1:return None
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
            cells={};formulas=set()
            for cell in ET.fromstring(archive.read(path)).findall('.//x:sheetData/x:row/x:c',NS):
                value=cell.findtext('x:v',namespaces=NS);kind=cell.attrib.get('t')
                if cell.find('x:f',NS) is not None:
                    formulas.add(cell.attrib['r'])
                    if value is None:return None
                if kind in {'e','b'}:return None
                if kind=='s':value=shared[int(value)]
                elif kind=='inlineStr':value=''.join(cell.find('x:is',NS).itertext())
                if value is not None:cells[cell.attrib['r']]=value
            source.append((sheet.attrib['name'],cells,formulas))
    book=load_workbook(BytesIO(content),read_only=True,data_only=True)
    try:
        if book.sheetnames!=[name for name,_,_ in source]:return None
        groups=[];counts=[]
        for page,(sheet,(_,xml_cells,formulas)) in enumerate(zip(book,source),1):
            values={cell.coordinate:cell.value for row in sheet for cell in row if cell.value is not None}
            if set(values)!=set(xml_cells):return None
            for coordinate,value in values.items():
                other=xml_cells[coordinate]
                if isinstance(value,bool):return None
                if isinstance(value,(int,float,Decimal)):
                    # Excel stores floating numeric cells as decimal text, while
                    # openpyxl uses its IEEE-754 value. Compare the same numeric
                    # representation; never round or rewrite a source amount.
                    if Decimal(str(value))!=Decimal(other) and not (
                            isinstance(value,float) and math.isfinite(value) and value==float(other)):return None
                elif str(value)!=other:return None
            labels={}
            for row in sheet:
                populated=[cell for cell in row if cell.value is not None and str(cell.value).strip()]
                if not populated:continue
                key=_label(populated[0].value)
                if key not in {'groupnumber','numberofsubscribers','numberofmembers'}:continue
                if key in labels or len(populated)!=2 or populated[1].coordinate in formulas:return None
                labels[key]=(str(populated[1].value),populated[1].coordinate)
            if 'groupnumber' in labels:groups.append(labels['groupnumber'][0])
            if 'numberofmembers' not in labels:continue
            if set(labels)!={'groupnumber','numberofsubscribers','numberofmembers'}:return None
            if not any(_label(v)=='form5500insuranceinformation' for v in values.values()):return None
            contract=labels['groupnumber'][0]
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,39}',contract):return None
            if _label(contract) not in contracts:return None
            subscribers,members=[labels[k][0] for k in ['numberofsubscribers','numberofmembers']]
            if not all(re.fullmatch(r'\d+',v) for v in [subscribers,members]) or int(members)<int(subscribers):return None
            counts.append((page,members,'Group Number: '+contract+'\nNumber of Subscribers: '+subscribers+'\nNumber of Members: '+members))
        return counts[0] if len(counts)==len(groups)==1 else None
    except (InvalidOperation,ValueError):return None
    finally:book.close()
