"""Recover policy-year dates from physically labelled native source cells.

This establishes scalar date roles only. It cannot approve recipients, payments,
the worksheet's dates or an FT Williams destination.
"""
from datetime import datetime
from io import BytesIO
import hashlib
import re

from app.models import NormalizedExtractionField,SourceEvidence

# Decoded public form shading only; neither bitmap contains text or values.
PUBLIC_SHADING={
    (2176,15,'ccb0226a8e57c0e94abadf3e3970f5b2df820fd18103b00947b5e94c44091cb2'),
    (880,66,'8836fd8898bfa6bb0c23773bedee6a5cf05ac485692217acacd6e5f6e071c9ee'),
}


def _key(value):
    return re.sub(r'\s+','',str(value or '')).casefold()


def _agree_cells(table,textpage,height,limit=None):
    for boxes,values in list(zip(table.rows,table.extract()))[:limit]:
        for box,value in zip(boxes.cells,values):
            if box is None:
                if value:return False
                continue
            left,top,right,bottom=box
            other=textpage.get_text_bounded(left+.05,height-bottom+.05,right-.05,height-top-.05)
            if _key(value)!=_key(other):return False
    return True


def sunlife_policy_period(content,pages):
    marker='5500 Schedule A Insurance Information'
    if (not pages or len(pages)>10 or sum(_key(text).count(_key(marker)) for _,text in pages)!=1
            or not any('sunlife' in _key(text) for _,text in pages)):
        return []
    try:
        import pdfplumber
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        from app.services.schedule_a_pdf_source import source_page
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK
        root=PdfReader(BytesIO(content))
        if root.trailer['/Root'].get('/AcroForm') or any(p.get('/Annots') for p in root.pages):return []
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as document,pdfium.PdfDocument(content) as independent:
            selected=[]
            for index,page in enumerate(document.pages):
                page=source_page(page)
                for table in page.find_tables():
                    cells=table.extract()
                    if cells and _key(cells[0][0])==_key('Name of insurance carrier'):
                        selected.append((index,page,table))
            if len(selected)!=1:return []
            index,page,table=selected[0];cells=table.extract()
            if len(cells)!=5 or any(len(row)!=5 for row in cells):return []
            if list(map(_key,cells[0]))!=list(map(_key,['Name of insurance carrier','EIN (Insurance Carrier)','NAIC code','Policy or Contract Year',''])):return []
            if list(map(_key,cells[1]))!=['','','','from','to']:return []
            carrier,ein,naic,start,end=(re.sub(r'\s+',' ',str(v or '')).strip() for v in cells[2])
            if ('sunlife' not in _key(carrier) or not re.fullmatch(r'\d{2}-\d{7}',ein)
                    or not re.fullmatch(r'\d{5}',naic)):return []
            if not all(re.fullmatch(r'\d{2}/\d{2}/\d{4}',value) for value in [start,end]):return []
            if datetime.strptime(start,'%m/%d/%Y')>datetime.strptime(end,'%m/%d/%Y'):return []
            if (_key(cells[3][0])!=_key('Contract or identification number')
                    or _key(cells[3][1])!='seeabove#'
                    or _key(cells[3][2])!=_key('Approximate number of persons covered at end of policy or contract year')
                    or cells[3][3] or not re.fullmatch(r'\d+',str(cells[3][4] or ''))):return []
            accounts=[t for t in page.find_tables() if t.extract() and list(map(_key,t.extract()[0]))==['name','policy/accountnumber','date']]
            if len(accounts)!=1:return []
            account=accounts[0].extract()
            if len(account)!=2 or len(account[1])!=3:return []
            contract=str(account[1][1] or '').strip()
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/-]{0,39}',contract):return []
            covers=re.findall(r'Group\s+Policy\s+Number\s*:\s*([A-Za-z0-9/-]+)',pages[0][1],re.I)
            if covers!=[contract]:return []
            # A separately labelled premium period must corroborate the same roles.
            flat=_key(pages[index][1])
            periods=re.findall(r'totalpremiumreceived(\d{2}/\d{2}/\d{4})to(\d{2}/\d{2}/\d{4})',flat)
            if periods!=[(start,end)]:return []
            for image in root.pages[index].images:
                pixels=image.image.convert('RGB')
                if (*pixels.size,hashlib.sha256(pixels.tobytes()).hexdigest()) not in PUBLIC_SHADING:return []
            other=independent[index];textpage=other.get_textpage()
            try:
                if not _agree_cells(table,textpage,other.get_height(),4) or not _agree_cells(accounts[0],textpage,other.get_height()):return []
                independent_text=_key(textpage.get_text_range())
                if independent_text.count(_key(marker))!=1:return []
                if re.findall(r'totalpremiumreceived(\d{2}/\d{2}/\d{4})to(\d{2}/\d{2}/\d{4})',independent_text)!=[(start,end)]:return []
            finally:textpage.close();other.close()
            cover=independent[0];cover_text=cover.get_textpage()
            try:
                if re.findall(r'Group\s+Policy\s+Number\s*:\s*([A-Za-z0-9/-]+)',cover_text.get_text_range(),re.I)!=[contract]:return []
            finally:cover_text.close();cover.close()
        quote=f'Policy or Contract Year From To {start} {end}; Total Premium received {start} to {end}'
        return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],page=index+1,
            source_text=quote,confidence=.99,evidence=[SourceEvidence(provider='Independent native policy-year cells',page=index+1,source_text=quote)])
            for label,value in [('1f. Policy Year Beginning Date',start),('1g. Policy Year Ending Date',end)]]
    except Exception:
        return []
