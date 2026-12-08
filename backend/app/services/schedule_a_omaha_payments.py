"""Read complete single-benefit Omaha recipient columns, including wraps."""
from decimal import Decimal
from io import BytesIO
import hashlib,json,re
from pypdf.errors import PdfReadError
from app.services.schedule_a_native_brokers import _row,mark_closed_roster,mark_payment_columns


def _flat(v):return re.sub(r'\s+',' ',v).strip()
def _require(v,reason):
    if not v:raise ValueError(reason)


def _recipient_rows(page,tp,page_number):
    from app.services.schedule_a_closed_source import _lines
    words=page.extract_words();lines=_lines(words)
    starts=[line for line in lines if _flat(' '.join(w['text'] for w in line)).startswith('Name of Each Recipient ')]
    ends=[line for line in lines if _flat(' '.join(w['text'] for w in line))=='INFORMATION FOR COMPLETION OF PART III']
    _require(len(starts)==len(ends)==1,'Missing complete recipient section')
    start,end=starts[0][0]['top'],ends[0][0]['top']
    # This printed template has fixed labelled column bands. Unknown layouts
    # fail instead of allowing a nearby amount to move between categories.
    header=_flat(' '.join(w['text'] for w in starts[0]))
    _require(header=='Name of Each Recipient Paid Fees Which Paid Type','Unknown recipient columns')
    header_words={w['text']:w for w in starts[0]}
    _require(any(w['text']=='Paid' and 230<w['x0']<245 for w in starts[0]) and 320<header_words['Fees']['x0']<350
        and 530<header_words['Type']['x0']<555,'Unknown column geometry')
    body=[line for line in lines if start+5<line[0]['top']<end-3]
    _require(body,'Empty recipient body')
    blocks=[]
    for line in body:
        columns=[[],[],[],[],[]]
        for w in line:
            x=w['x0'];column=0 if x<220 else 1 if x<300 else 2 if x<390 else 3 if x<525 else 4
            _require(w['x1']<([220,300,390,525,page.width][column])+.1,'Crossed payment column')
            columns[column].append(w)
        if columns[3] or columns[4]:
            _require(columns[0] and columns[1] and columns[3] and columns[4],'Partial recipient row')
            blocks.append([])
        _require(blocks,'Unassigned recipient continuation')
        blocks[-1].append(columns)
    rows=[]
    for block in blocks:
        merged=[[w for line in block for w in line[c]] for c in range(5)]
        text=lambda ws:' '.join(w['text'] for w in ws)
        purpose=text(merged[3]);code=text(merged[4])
        # Printed commission/fee column geometry owns the category. Purpose
        # is descriptive, and a service administrator can have org code 5.
        _require(bool(purpose) and bool(re.fullmatch(r'[0-9]',code)),'Missing payment purpose or organization code')
        amounts=[]
        for c in [1,2]:
            value=text(merged[c]);_require(not value or re.fullmatch(r'\d+(?:,\d{3})*(?:\.\d{1,2})?',value),'Competing or invalid money cells')
            amounts.append(value.replace(',','') if value else '0')
        _require(bool(merged[1]),'Missing explicit commission cell')
        _require(purpose!='Other Compensation' or bool(merged[2]),'Unclassified additional compensation')
        names=[text(line[0]) for line in block if line[0]]
        _require(3<=len(names)<=4 and re.fullmatch(r'.+, [A-Z]{2} \d{5}(?:-\d{4})?',names[-1]),'Incomplete recipient address')
        _require(not re.search(r'\d',names[0]),'Recipient name is unclear')
        # Independently read every row cell, preserving the wrapped fee's
        # physical column and recipient ownership rather than adding a row.
        for line in block:
            for ws in line:
                if not ws:continue
                bounded=tp.get_text_bounded(min(w['x0'] for w in ws)-.1,page.height-max(w['bottom'] for w in ws)-.1,
                    max(w['x1'] for w in ws)+.1,page.height-min(w['top'] for w in ws)+.1)
                _require(re.sub(r'\s','',bounded)==re.sub(r'\s','',text(ws)),'Independent recipient cell differs')
        quote='\n'.join(' | '.join(text(ws) for ws in line) for line in block)
        row=_row(names[0],names[1:],*amounts,page_number,quote,provider='Independent Omaha recipient and payment column cells')
        _require(row is not None,'Incomplete source recipient')
        row.organization_code=code;row.organization_code_defaulted=False
        mark_payment_columns(row);rows.append(row)
    _require(rows,'No complete source rows')
    return rows


def corroborated_omaha_payments(content,pages,coverage):
    if len(pages)!=4 or not any('Legacy Group ID:' in text for _,text in pages):return [],None
    try:
        from app.services.schedule_a_policy_aliases import declared_policy_aliases
        metadata=declared_policy_aliases(content,pages)
        _require(metadata and metadata['page']==3 and len(metadata['benefit_tags'])==1,'Ambiguous policy or benefit allocation')
        _require(_flat(pages[1][1])=='This Page Intentionally Left Blank' and not pages[3][1].strip(),'Unaccounted continuation pages')
        _require(not re.search(r'\$|\b(?:commissions?|compensations?|payments?|fees?)\b',pages[0][1],re.I),'Payment material outside recipient page')
        import pdfplumber,pypdfium2 as pdfium
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK,ClosedSourceProof
        from app.services.schedule_a_broker_roster import _fingerprint
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
            page=doc.pages[2];tp=independent[2].get_textpage()
            try:rows=_recipient_rows(page,tp,3)
            finally:tp.close()
            text=page.extract_text(layout=True) or ''
            _require(text.count('Name of Each Recipient')==1 and text.count('INFORMATION FOR COMPLETION OF PART III')==1,'Competing payment sections')
            prefix=_flat(text.split('Name of Each Recipient')[0])
            employer_block=text.split('Name of Carrier:')[0]
            employer_lines=[line.strip() for line in employer_block.splitlines() if line.strip()]
            _require(len(employer_lines)==4 and not re.search(r'\b(?:fees?|commissions?|payments?|compensations?)\b',employer_block,re.I)
                and re.fullmatch(r"[A-Z .'-]+, [A-Z]{2}",employer_lines[-1]),'Unaccounted employer header')
            _require(re.fullmatch(r'SUPPORT FOR FORM 5500, SCHEDULE A, INSURANCE INFORMATION INFORMATION FOR COMPLETION OF PART I '
                r'[A-Z0-9 &,.-]{1,160} Name of Carrier: [A-Za-z &.-]{1,100} - NAIC Code \d{5} EIN Number: \d{2}-\d{7} '
                r'Group Identification [A-Z0-9/-]+ Data for Period: \d{2}-\d{2}-\d{4} to \d{2}-\d{2}-\d{4} Number: '
                r'Legacy Group ID: [A-Z0-9/-]+ Type of Contract: NON-RETENTION Benefits Provided Persons Covered '
                r'(?:Life & AD&D|Life|Dental|Vision|Medical|Long Term Disability|Short Term Disability) \d+(?:,\d{3})* '
                r'Amount of Amount of Service Commission Fees Paid or Other Purpose for Organization',prefix),'Unaccounted recipient-page prefix')
            # Printed Part III memo amounts are not recipient fees.
            tail=text.split('INFORMATION FOR COMPLETION OF PART III')[1]
            _require(re.fullmatch(r'10\. Non-experience Rated Contracts: Premiums [ .]+[\d,]+(?:\.\d{1,2})? Memo Items: Benefit Charges . Claims Paid [ .]+[\d,]+(?:\.\d{1,2})? Administrative Service Fees [ .]+[\d,]+(?:\.\d{1,2})? Group Office: [A-Z ]+',_flat(tail)),'Unaccounted financial continuation')
        mark_closed_roster(rows,'All physical recipient rows and wrapped category cells agree across independent reads; one source policy and benefit owns the entire four-page packet.')
        digest=hashlib.sha256(content).hexdigest()
        return rows,ClosedSourceProof(digest,_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
    except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError,PdfReadError):return [],None
