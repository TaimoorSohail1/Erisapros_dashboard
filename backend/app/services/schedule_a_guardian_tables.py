"""Close Guardian's labelled payment tables, including physically empty cells.

An empty fee or reimbursement table is a verified zero only when its complete
recipient, amount and total cells agree across PDFplumber and PDFium. Missing
tables and populated Schedule C disclosures never receive that treatment.
"""
from collections import Counter
from decimal import Decimal
from io import BytesIO
import hashlib
import json
import re

from app.models import SourceEvidence, ExtractionValidationResult
from app.services.schedule_a_broker_roster import _fingerprint, _money
from app.services.schedule_a_recipient_contract_tables import _row, _cell, _finish


def _flat(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def _decimal(value):
    value=_flat(value)
    if not re.fullmatch(r'\$?-?\d[\d,]*\.\d{2}',value):
        return None
    parsed=_money(value)
    return Decimal(parsed) if parsed is not None else None


def _commission(table,page,index):
    """Every benefit amount belongs to the named recipient above its columns."""
    if len(table)<5:return None
    name_col=next((i for i,c in enumerate(table[0]) if re.fullmatch(
        r'Name and Address of Recipient of Commissions',_flat(c),re.I)),None)
    if name_col is None or not table[1][name_col]:return None
    identity=str(table[1][name_col]).splitlines()
    if (not re.fullmatch(r'000[A-Z0-9]+',_flat(table[1][0]),re.I)
            or any('$' in line or re.search(r'\d+\.\d{2}',line) for line in identity)):return None
    amount_col=next((i for i,c in enumerate(table[2]) if _flat(c).casefold()=='commissions paid'),None)
    if amount_col is None:return None
    if any(_flat(c) for i,c in enumerate(table[1]) if i not in {0,name_col}):return None
    subtotal=[];plan=[];detail=[]
    for ri,cells in enumerate(table[3:],start=3):
        if len(cells)<=amount_col:return None
        label=_flat(' '.join(str(c or '') for c in cells[:amount_col]))
        value=_decimal(cells[amount_col])
        if any(_flat(c) for c in cells[amount_col+1:]):return None
        if re.fullmatch(r'Total Commissions Paid On Plan:',label,re.I):plan.append(value)
        elif re.fullmatch(r'Total For Contract:',label,re.I):subtotal.append(value)
        elif label and value is not None:detail.append((ri,label,value))
        else:return None
    if (len(subtotal)!=1 or subtotal[0] is None or not detail or len(plan)>1
            or None in plan or sum((v for _,_,v in detail),Decimal(0))!=subtotal[0]):return None
    row=_row(identity[0],identity[1:],format(subtotal[0],'.2f'),'0.00',page,json.dumps(table),
             provider='Independent Guardian recipient commission cells')
    if row is None:return None
    for ri,label,value in detail:
        _cell(row,'Commission',format(value,'.2f'),f'page-{page}-table-{index}-row-{ri}-column-{amount_col}')
    return row,plan


def _fees(table,page,index,*,reimbursement=False):
    header=[_flat(c) for c in table[0]]
    expected='Recipient of One Time Reimbursement' if reimbursement else 'Name of Recipient of Fees'
    name_col=next((i for i,c in enumerate(header) if c.casefold()==expected.casefold()),None)
    amount_col=next((i for i,c in enumerate(header) if c.casefold()==('amount paid' if reimbursement else 'amount')),None)
    if name_col is None or amount_col is None or len(table)<3:return None
    rows=[];totals=[];blank_rows=0
    for ri,cells in enumerate(table[1:],start=1):
        if len(cells)!=len(header):return None
        label=_flat(cells[name_col])
        total_label=_flat(' '.join(str(c or '') for c in cells[:amount_col]))
        if re.fullmatch(r'Total Fees Paid:?',total_label,re.I):
            totals.append((_decimal(cells[amount_col]),not _flat(cells[amount_col])))
            continue
        if not any(_flat(c) for c in cells):blank_rows+=1;continue
        value=_decimal(cells[amount_col])
        if not label or value is None:return None
        if name_col!=0 and _flat(cells[0]) and not re.fullmatch(r'000[A-Z0-9]+',_flat(cells[0]),re.I):return None
        if any(_flat(c) for i,c in enumerate(cells) if i not in {0,name_col,amount_col}):return None
        identity=str(cells[name_col]).splitlines()
        row=_row(identity[0],identity[1:],'0.00',format(value,'.2f'),page,json.dumps([table[0],cells]),
                 provider='Independent Guardian recipient fee cells')
        if row is None:return None
        _cell(row,'One Time Reimbursement' if reimbursement else 'Fees',row.fee_total,
              f'page-{page}-table-{index}-row-{ri}-column-{amount_col}')
        rows.append(row)
    if len(totals)!=1:return None
    total,empty=totals[0]
    if empty:
        if rows or not blank_rows:return None
        total=Decimal(0)
    if total is None or sum((Decimal(r.fee_total) for r in rows),Decimal(0))!=total:return None
    return rows,total,empty


def _empty_schedule_c(table):
    heading=' '.join(_flat(c) for c in table[0])
    if not (re.search(r'Name and Address of Recipient of Indirect Compensation',heading,re.I)
            or re.search(r'Service Code \(b\).*Name and Address \(d\).*Indirect Compensation \(e\)',heading,re.I)):
        return False
    return len(table)>1 and all(not _flat(c) or re.fullmatch(r'Total Indirect Compensation Paid:',_flat(c),re.I)
                                for cells in table[1:] for c in cells)


def _decode(page_tables,page_texts):
    rows=[];commission_totals=[];fee_totals=[];empty=[];owned=[];fee_sections=0;reimburse_sections=0
    c_tables=0
    for page,tables in page_tables:
        schedule_c=bool(re.search(r'Schedule\s+C\b',page_texts[page],re.I))
        for index,table,box in tables:
            if not table:continue
            heading=' '.join(_flat(c) for c in table[0])
            if schedule_c:
                if not _empty_schedule_c(table):return None
                c_tables+=1;owned.append((page,box));continue
            if re.search(r'Name and Address of Recipient of Commissions',heading,re.I):
                decoded=_commission(table,page,index)
                if decoded is None:return None
                row,totals=decoded;rows.append(row);commission_totals.extend(totals)
            elif re.search(r'Name of Recipient of Fees|Recipient of One Time Reimbursement',heading,re.I):
                reimbursement=bool(re.search(r'Recipient of One Time Reimbursement',heading,re.I))
                decoded=_fees(table,page,index,reimbursement=reimbursement)
                if decoded is None:return None
                entries,total,derived=decoded;rows.extend(entries);fee_totals.append(total)
                fee_sections+=not reimbursement;reimburse_sections+=reimbursement
                if derived:empty.append((page,heading))
            elif re.search(r'Gross Premium Paid',heading,re.I):
                # A separately labelled premium table is never broker compensation.
                pass
            else:
                if re.search(r'commissions?|fees?|compensation|reimbursement|recipient',json.dumps(table),re.I):return None
                continue
            owned.append((page,box))
    if (not rows or len(commission_totals)!=1 or fee_sections!=1 or reimburse_sections!=1
            or any(re.search(r'Schedule\s+C\b',text,re.I) for text in page_texts.values()) and c_tables!=2):return None
    commission=commission_totals[0]
    fees=sum(fee_totals,Decimal(0))
    # Fees and reimbursements have separate printed subtotals. Their outbound
    # sum is corroborated arithmetic, not a newly invented printed grand total.
    finished=_finish(rows,commission,fees,printed_totals=False)
    if not finished:return None
    for row in finished:
        for page,heading in empty:
            row.evidence.append(SourceEvidence(provider='Two-engine empty payment table',page=page,
                source_text='Derived zero from independently verified empty recipient, amount and total cells: '+heading))
        row.validation_results.append(ExtractionValidationResult(validator='complete_guardian_payment_tables',status='PASS',
            reason='Every recipient payment reconciles; physically empty fee tables are derived zeros, not printed zeros.'))
    return finished,owned


def corroborated_guardian_tables(content,pages,coverage):
    """Original-byte proof for complete ruled tables; no provider answer reused."""
    combined='\n'.join(text for _,text in pages)
    if not re.search(r'Guardian Life Insurance Company',combined,re.I):return [],None
    policies=set(re.findall(r'Plan\s+Number\s*:\s*([A-Z0-9-]+)',combined,re.I))
    if len(policies)!=1 or not re.search(r'Schedule\s+A\b',combined,re.I):return [],None
    if (len(pages)!=coverage.get('page_count') or not coverage.get('pages')
            or len(coverage['pages'])!=len(pages) or not all(p.get('readable') for p in coverage['pages'])):return [],None
    import pdfplumber
    import pypdfium2 as pdfium
    from app.services.schedule_a_closed_source import _PDFIUM_LOCK,ClosedSourceProof
    from app.services.schedule_a_pdf_source import source_page
    normalize=lambda value:re.sub(r'\s+','',str(value or '')).casefold()
    try:
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as geometry:
            if len(geometry.pages)!=len(pages):return [],None
            table_pages=[];texts={};physical_tables={};physical_words={}
            for index,page in enumerate(geometry.pages,start=1):
                source=source_page(page);texts[index]=source.extract_text() or ''
                physical_tables[index]=source.find_tables();physical_words[index]=source.extract_words()
                table_pages.append((index,[(j,t.extract(),t.bbox) for j,t in enumerate(physical_tables[index])]))
                # This native proof cannot establish payments hidden in scan images.
                if any(image['top']>100 or (image['x1']-image['x0'])*(image['bottom']-image['top'])>
                       page.width*page.height*.03 for image in page.images):return [],None
            decoded=_decode(table_pages,texts)
            if decoded is None:return [],None
            rows,owned=decoded
            # A payment outside a decoded table cannot disappear behind a zero.
            for index,words in physical_words.items():
                amounts=[w for w in words if '$' in w['text'] or re.fullmatch(r'-?[\d,]+\.\d{2}',w['text'])]
                if any(not any(page==index and box[0]-.1<=w['x0']<=w['x1']<=box[2]+.1
                    and box[1]-.1<=w['top']<=w['bottom']<=box[3]+.1 for page,box in owned) for w in amounts):return [],None
            primary_cash=Counter(_money(w['text']) for words in physical_words.values() for w in words
                                 if re.fullmatch(r'\$?-?[\d,]+\.\d{2}',w['text']))
            native_cash=Counter(_money(v) for v in re.findall(r'(?<![\d.])\$?-?[\d,]+\.\d{2}(?!\d)',combined))
            if primary_cash!=native_cash:return [],None
            document=pdfium.PdfDocument(content)
            try:
                if len(document)!=len(pages):return [],None
                for index,tables in physical_tables.items():
                    p=document[index-1];textpage=p.get_textpage()
                    try:
                        for table in tables:
                            heading=' '.join(_flat(c) for c in table.extract()[0])
                            if ((index,table.bbox) not in owned
                                    and not re.match(r'Plan Number\b',heading,re.I)):
                                continue
                            for boxes,cells in zip(table.rows,table.extract()):
                                for box,value in zip(boxes.cells,cells):
                                    if box is None:
                                        if value:return [],None
                                        continue
                                    x0,top,x1,bottom=box
                                    independent=textpage.get_text_bounded(x0,p.get_height()-bottom,x1,p.get_height()-top)
                                    if normalize(value)!=normalize(independent):return [],None
                    finally:textpage.close();p.close()
            finally:document.close()
    except Exception:
        return [],None
    return rows,ClosedSourceProof(hashlib.sha256(content).hexdigest(),_fingerprint(rows),
        hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
