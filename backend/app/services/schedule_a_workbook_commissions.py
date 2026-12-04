"""Close the complete, commission-only Form 5500 recipient appendix."""
from decimal import Decimal
import hashlib
from io import BytesIO
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile
from PIL import Image

PUBLIC_LOGO=(184,45,'55738d601b3c36f69f2eb7a5aa4a7700d974a0e3fe23fab6cc9df1093e210248')
PUBLIC_LINES={
 'thisstatementcontainsonlythedatanecessarytocompleteyourform5500',
 'itdoesnotrepresenttheactualformforfurtherinformationaboutfiling',
 'pleasecontactyourattorneyortaxconsultant',
}
LABELS={'form5500insuranceinformation','groupname','groupnumber','divisionnumber',
 'numberofsubscribers','numberofmembers','commissionspaid','planyear','premiumpaid',
 'carrier','deltaein','deltanaic','appendix','brokercommissions'}


def _public_artwork_only(content):
    with ZipFile(BytesIO(content)) as archive:
        if any(any(marker in name.casefold() for marker in ['comment','external','vbaproject','embedding','chart']) for name in archive.namelist()):return False
        for name in archive.namelist():
            if name.startswith('xl/media/'):
                with Image.open(BytesIO(archive.read(name))) as image:
                    pixels=image.convert('RGB')
                    if (*pixels.size,hashlib.sha256(pixels.tobytes()).hexdigest())!=PUBLIC_LOGO:return False
            if name.startswith('xl/drawings/') and name.endswith('.xml'):
                root=ET.fromstring(archive.read(name))
                if any(node.tag.endswith('}t') or node.tag.rsplit('}',1)[-1] in {'sp','graphicFrame','cxnSp','grpSp'} for node in root.iter()):return False
    return True


def commission_appendix(sheet,page,text,content):
    """Unknown labels, other payments and incomplete recipients remain held."""
    from app.services.schedule_a_workbook_source import _label
    from app.services.schedule_a_broker_roster import _money
    from app.services.schedule_a_native_brokers import _row,mark_closed_roster,SECTION_TOTALS
    from app.models import ExtractionValidationResult
    data=[[cell.value for cell in row] for row in sheet]
    headings=[(i,row) for i,row in enumerate(data) if any(_label(v)=='brokername' for v in row)]
    if len(headings)!=1 or not _public_artwork_only(content):return None
    start,header=headings[0]
    indexes=[]
    for label in ['brokername','commissionspaid']:
        positions=[i for i,v in enumerate(header) if _label(v)==label]
        if len(positions)!=1:return None
        indexes.append(positions[0])
    if any(v is not None and str(v).strip() and i not in indexes for i,v in enumerate(header)):return None
    summary={};public=set();labels=set()
    for row in data[:start]:
        cells=[v for v in row if v is not None and str(v).strip()]
        if not cells:continue
        key=_label(cells[0]);labels.add(key)
        if key in PUBLIC_LINES:
            if len(cells)!=1:return None
            public.add(key);continue
        if key not in LABELS or len(cells)>2:return None
        if key in {'groupnumber','commissionspaid'}:
            if key in summary or len(cells)!=2:return None
            summary[key]=str(cells[1])
    if (public!=PUBLIC_LINES or not {'form5500insuranceinformation','appendix','brokercommissions'}<=labels
            or set(summary)!={'groupnumber','commissionspaid'}):return None
    total=_money(summary['commissionspaid'])
    if total is None:return None
    rows=[]
    for row in data[start+1:]:
        if not any(v is not None and str(v).strip() for v in row):continue
        if any(v is not None and str(v).strip() and i not in indexes for i,v in enumerate(row)):return None
        name,amount=[row[i] if i<len(row) else None for i in indexes]
        amount=_money(amount)
        if not isinstance(name,str) or _label(name) in {'commissionspaid','brokername','feespaid'} or amount is None:return None
        if Decimal(amount)!=Decimal(amount).quantize(Decimal('.01')):return None
        parsed=_row(name,[],amount,'0',page,text,provider='Complete commission-only appendix checked against every workbook and OOXML cell')
        if parsed is None:return None
        parsed.fee_rows=[]
        parsed.fee_source_text='No fee components are disclosed in this complete commission-only appendix.'
        parsed.printed_commission_total=amount
        rows.append(parsed)
    if not rows or sum(Decimal(r.commission_total) for r in rows)!=Decimal(total):return None
    for row in rows:
        row.validation_results.append(ExtractionValidationResult(validator=SECTION_TOTALS,status='PASS',normalized_value=total+':0',
            reason='All appendix commissions reconcile to the printed commission total; this complete commission-only statement discloses no fee components. Zero fees are derived, not a printed fee total.'))
    mark_closed_roster(rows,'Every source cell is accounted for in the complete Form 5500 commission-only appendix; recipient commissions reconcile and no additional payment category is present.')
    return summary['groupnumber'],rows
