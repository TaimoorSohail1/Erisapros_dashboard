"""Decode complete native Sun Life commission, bonus and premium packets.

Every source glyph must agree with a second PDF decoder. Table words are
assigned by their centers only after that check: glyph ink crosses several
printed borders in this form. Every word still has exactly one physical cell
or a checked page-header role. Nested commission grids are parsed separately
and must account for their entire enclosing cell.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import hashlib
import json
import re

from pypdf.errors import PdfReadError
from app.models import ScheduleABrokerPaymentComponent
from app.services.schedule_a_native_brokers import _row, mark_closed_roster, mark_payment_columns
from app.services.schedule_a_parallel_category_tables import _amount, _flat, _key, _require
from app.services.schedule_a_sunlife_cover import cover_metadata
from app.services.schedule_a_sunlife_period import PUBLIC_SHADING

LOGO = (1096, 252, '6d9ba1fed28160497bffd9f5cef3aa9299ec60271339f30bc983eb5973e2eb0b')
SHADING = PUBLIC_SHADING | {
    (2176, 16, 'f56d0288689c5d72de45f6903ad9d54af4a864ae93ee9a0789a5f54da74ed4f8'),
    (1304, 59, 'b88fa260fdb7441f0f28f74e69e8f0fe6225cd6dab8045b37c7b6ec13ac654f1'),
    (864, 59, 'c5603ed895dc0ab6053d01693ebd29501b3ff53bc00da43488bac220117db6fd'),
    (880, 66, '7568f4b0e392d553c713cb8412a4e9f15838fbdb62405412d94ca93840246b79'),
    (864, 59, '0de9b2d96aa7cf3104004b7b28cf26ee9f4cf61b64a063f21337fbcfb257ee5e'),
    (880, 66, 'f3ee80fdd55830bbdd39b5c6281cd7990da557fc34e6d7bef1bf9c93c9c4eadd'),
}
INSURERS = {
    'sunlifeassurancecompanyofcanada': ('Sun Life Assurance Company of Canada', '38-1082080', '80802'),
    'sunlifeandhealthinsurancecompany(u.s.)': ('Sun Life and Health Insurance Company (U.S.)', '06-0893662', '80926'),
}
RECIPIENT = 'Name and address of the agents, brokers or other persons to whom commissions or fees paid'
BENEFITS = {_key(v) for v in (
    'Accident Insurance', 'Critical Illness', 'Dental', 'Dental Prepaid', 'Hospital Indemnity', 'Vision',
    'Stop Loss Specific Only', 'Stop Loss Aggregate Only', 'Employee Critical Illness',
    'Employee Basic Life', 'Employee Voluntary Life', 'LTD', 'STD', 'Life', 'Voluntary Life',
    'Basic Long Term Disability', 'Basic Short Term Disability', 'Employee AD&D',
    'Child Critical Illness', 'Spouse Critical Illness', 'Vision Major', 'Child Voluntary Life',
    'Children Voluntary AD&D', 'Employee Voluntary AD&D', 'Spouse Voluntary AD&D', 'Spouse Voluntary Life',
)}


@dataclass
class SunLifePacket:
    metadata: dict
    rows: list
    coverage: dict
    proof: object


def _date(value):
    _require(re.fullmatch(r'\d{2}/\d{2}/\d{4}', value), 'Unclear printed date')
    return datetime.strptime(value, '%m/%d/%Y')


def _inside(inner, outer):
    return all((inner[0] >= outer[0]-.01, inner[1] >= outer[1]-.01,
                inner[2] <= outer[2]+.01, inner[3] <= outer[3]+.01))


def owned_tables(page):
    """Check all physical table cells, including the otherwise blank cells."""
    tables = page.find_tables()
    top = [t for t in tables if not any(t is not other and t.bbox != other.bbox
        and _inside(t.bbox, other.bbox) for other in tables)]
    words = page.extract_words(x_tolerance=1, y_tolerance=2)
    owners = [0]*len(words)
    for table in tables:
        values = table.extract(x_tolerance=1, y_tolerance=2)
        for cells, row in zip(table.rows, values):
            for box, value in zip(cells.cells, row):
                if box is None:
                    _require(not value, 'Value in an absent cell')
                    continue
                selected = []
                for i, word in enumerate(words):
                    x=(word['x0']+word['x1'])/2; y=(word['top']+word['bottom'])/2
                    if box[0] <= x < box[2] and box[1] <= y < box[3]:
                        if table in top: owners[i]+=1
                        selected.append(word['text'])
                _require(_key(' '.join(selected)) == _key(value), 'Source cell words disagree')
    _require(all(n <= 1 for n in owners), 'Duplicate physical word ownership')
    outside = _flat(' '.join(w['text'] for i,w in enumerate(words) if not owners[i]))
    return top, tables, outside


def primary_values(account, main):
    _require(len(account)==2 and all(len(r)==3 for r in account)
        and list(map(_key, account[0]))==['name','policy/accountnumber','date'], 'Unknown account grid')
    sponsor, contract, prepared = map(_flat, account[1])
    _require(sponsor and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/-]{0,39}', contract), 'Unclear source policy')
    _date(prepared)
    _require(len(main)>=5 and all(len(r)==5 for r in main), 'Incomplete insurance grid')
    _require(list(map(_key,main[0]))==list(map(_key,['Name of insurance carrier','EIN (Insurance Carrier)',
        'NAIC code','Policy or Contract Year',''])) and list(map(_key,main[1]))==['','','','from','to'], 'Unknown insurer headings')
    carrier, ein, naic, start, end = map(_flat, main[2])
    _require(_key(carrier) in INSURERS and (ein,naic)==INSURERS[_key(carrier)][1:], 'Competing legal insurer identifiers')
    _require(_date(start)<=_date(end), 'Reversed source policy period')
    _require(list(map(_key,main[3][:4]))==list(map(_key,['Contract or identification number','SEE ABOVE #',
        'Approximate number of persons covered at end of policy or contract year','']))
        and re.fullmatch(r'\d+',str(main[3][4] or '')), 'Unclear policy population roles')
    summary = re.fullmatch(r'insurancefeesandcommissionspaidtoagents,brokers,andotherpersons:totalamountofcommissionspaid(\$[\d,]+\.\d{2})', _key(main[4][0]))
    _require(summary and not any(main[4][1:]), 'Unclear commission section total')
    return dict(sponsor=sponsor,contract=contract,prepared=prepared,carrier=INSURERS[_key(carrier)][0],ein=ein,
        naic=naic,start=start,end=end,count=str(main[3][4]),commission=format(_amount(summary[1]),'.2f'))


def premium_values(values, metadata):
    _require(len(values)>=6 and all(len(r)==4 for r in values), 'Incomplete premium grid')
    _require(list(map(_key,values[0]))==list(map(_key,[f'Total Premium received {metadata["start"]} to {metadata["end"]}',
        'Type of Benefit','Gross Premium',''])), 'Premium and policy periods disagree')
    total=None; details=[]; tail=None
    for i,row in enumerate(values[1:],1):
        if _key(row[0]).startswith('comments:'):
            tail=values[i:];break
        _require(not row[0] and not row[3] and total is None, 'Unaccounted premium cell')
        benefit=_flat(row[1]);amount=_amount(_flat(row[2]))
        if _key(benefit)=='total': total=amount
        else:
            _require(_key(benefit) in BENEFITS, 'Unknown premium benefit')
            details.append((benefit,amount))
    _require(details and total is not None and sum(v for _,v in details)==total, 'Premium detail does not reconcile')
    _require(tail and len(tail)==4 and all(not any(r[1:]) for r in tail), 'Unaccounted premium continuation')
    comments=_key(tail[0][0]); prefix='comments:premiums/feesforthetimeperiodshownabove.'
    suffix='anyquestionsinregardstocommissions,bonusorawardsshouldbedirectedtoyourproducer.'
    _require(comments.startswith(prefix) and comments.endswith(suffix), 'Unaccounted comments')
    body=comments[len(prefix):-len(suffix)]; footnotes={}
    patterns=[('base',r'(\d)basecommissionspaidtoproducerduringthetimeperiodshownabove\.'),
        ('bonus',r'(\d)bonuspaidtoproducerforperiod(\d{2}/\d{2}/\d{4})to(\d{2}/\d{2}/\d{4})'),
        ('prorated',r'(\d)bonushasbeenpro-ratedbasedonthepremium\.')]
    while body:
        matches=[(kind,re.match(pattern,body)) for kind,pattern in patterns]
        matches=[(kind,m) for kind,m in matches if m]
        _require(len(matches)==1,'Unknown source footnote')
        kind,match=matches[0]
        _require(kind not in footnotes and match[1] not in {v['number'] for v in footnotes.values()}, 'Duplicate footnote')
        footnotes[kind]={'number':match[1],'text':match[0]}
        if kind=='bonus':
            _require(_date(match[2])<=_date(match[3]),'Reversed bonus period')
            footnotes[kind]['period']=[match[2],match[3]]
        body=body[match.end():]
    expected=[f'Pursuant to 29 CFR 2520.103-5(c), {metadata["carrier"]} certifies that the statements above are complete and accurate.',
        'The information reported above is for informational purposes only. It is not to be relied upon for amounts that may be due and owing with respect to the Policy.',
        'If you have questions regarding your filing obligations, please consult with your legal and/or tax advisor.']
    _require([_key(r[0]) for r in tail[1:]]==list(map(_key,expected)), 'Unaccounted certification or disclaimer')
    return format(total,'.2f'),footnotes


def recipient_values(main, nested, footnotes):
    """Combine only exact source name/address/code blocks, never equal amounts."""
    rows={}; used=set(); referenced=set(); current=None; bonus_header=False; bonus_active=False; bonus_count=0
    for index,cells in enumerate(main[5:],5):
        identity, payment, bonus, additional, code = cells
        if identity:
            _require(not bonus_header and (not bonus_active or bonus_count>0), 'Incomplete previous bonus block')
            _require(not bonus and not additional, 'Unaccounted recipient cell')
            lines=[_flat(line) for line in identity.splitlines() if line.strip()]
            heading=[]
            while lines and _key(' '.join(heading))!=_key(RECIPIENT):heading.append(lines.pop(0))
            _require(_key(' '.join(heading))==_key(RECIPIENT) and 3<=len(lines)<=5
                and _key(code)=='organizationcode3', 'Incomplete recipient name/address/code')
            key=tuple(map(_key,lines))+('3',)
            if key not in rows:rows[key]={'identity':lines,'components':[],'commission':Decimal(0),'fees':Decimal(0)}
            current=rows[key]; bonus_header=False;bonus_active=False;bonus_count=0
            text=_flat(payment)
            if text.startswith('Amount of commissions paid '):
                # The caller supplies nested grids paired with the parent row.
                candidates=[(n,v,text) for n,v,text in nested if n==index]
                _require(len(candidates)==1,'Missing or competing base commission grid')
                number,values,grid_text=candidates[0]
                _require(len(values)>=2 and all(len(r)==2 for r in values) and _key(values[0][0])=='typeofbenefit', 'Unknown base grid')
                header=re.fullmatch(r'basecommission(\d)',_key(values[0][1]))
                _require(header and footnotes.get('base',{}).get('number')==header[1], 'Unbound base commission footnote')
                referenced.add('base');used.add(number)
                _require(text.startswith('Amount of commissions paid '+grid_text), 'Nested base grid does not account for parent words')
                text=text[len('Amount of commissions paid '+grid_text):].strip()
                for n,(benefit,value) in enumerate(values[1:],1):
                    _require(_key(benefit) in BENEFITS,'Unknown base benefit')
                    amount=_amount(_flat(value)); current['commission']+=amount
                    current['components'].append(ScheduleABrokerPaymentComponent(component_id=f'page-2-row-{index}-base-{n}',
                        source_label='Commissions',amount=format(amount,'.2f'),source_page=2,
                        source_text=json.dumps({'benefit':benefit,'amount':value,'footnote':footnotes['base']['text']})))
            if text:
                marker=re.fullmatch(r'bonusesandadditionalpaymentspaid(\d)',_key(text))
                _require(marker and footnotes.get('prorated',{}).get('number')==marker[1], 'Unclassified payment heading')
                referenced.add('prorated');bonus_header=True
            continue
        _require(current is not None and not code,'Unowned recipient continuation')
        if not any(cells):continue
        if _key(payment)=='typeofbenefit':
            heading=re.fullmatch(r'bonusamount(\d)',_key(bonus))
            _require(bonus_header and heading and footnotes.get('bonus',{}).get('number')==heading[1]
                and _key(additional)=='additionalpayments','Unknown bonus category headings')
            referenced.add('bonus');bonus_header=False;bonus_active=True
            continue
        _require(bonus_active and _key(payment) in BENEFITS
            and 'bonus' in referenced and not bonus_header,'Unaccounted payment continuation')
        bonus_count+=1
        for category,value in [('Bonus',bonus),('Additional compensation',additional)]:
            amount=_amount(_flat(value));current['fees']+=amount
            current['components'].append(ScheduleABrokerPaymentComponent(component_id=f'page-2-row-{index}-{category}',
                source_label=category,amount=format(amount,'.2f'),source_page=2,
                source_text=json.dumps({'benefit':payment,'amount':value,'footnote':footnotes['bonus']['text'],
                    'bonus_period':footnotes['bonus']['period'],'prorated':footnotes['prorated']['text']})))
    _require(not bonus_header and (not bonus_active or bonus_count>0)
        and used=={n for n,_,_ in nested} and referenced==set(footnotes), 'Unaccounted payment grid or footnote')
    result=[]
    for item in rows.values():
        lines=item['identity']; components=item['components']
        _require(components,'Recipient without classified source cells')
        row=_row(lines[0],lines[1:],format(item['commission'],'.2f'),format(item['fees'],'.2f'),2,
            json.dumps({'identity':lines,'components':[c.model_dump() for c in components]}),provider='Independent complete Sun Life source cells')
        _require(row and row.city and row.state and row.zip_code,'Incomplete recipient address')
        row.organization_code='3';row.organization_code_defaulted=False;row.payment_components=components
        mark_payment_columns(row);result.append(row)
    return result


def read_sunlife_packet(content, pages, coverage=None):
    """Return typed source data, including an explicit no-named-payment case."""
    if len(pages) not in {2,3} or 'Group Policy Number:' not in pages[0][1] or 'Sun Life' not in pages[0][1]:return None
    try:
        return _read_packet(content,pages,coverage)
    except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError,PdfReadError):return None


def _read_packet(content,pages,coverage):
    import pdfplumber,pypdfium2 as pdfium
    from pypdf import PdfReader
    from app.services.schedule_a_closed_source import _PDFIUM_LOCK,ClosedSourceProof
    from app.services.schedule_a_native_word_geometry import character_geometry_agrees
    from app.services.schedule_a_broker_roster import _fingerprint
    from app.services.extractor import _broker_page_coverage
    digest=hashlib.sha256(content).hexdigest()
    _require([n for n,_ in pages]==list(range(1,len(pages)+1)),'Incomplete page numbering')
    coverage=dict(coverage or {'source_sha256':digest,'page_count':len(pages),'pages':_broker_page_coverage(pages)})
    _require(coverage.get('source_sha256',digest)==digest and coverage.get('page_count')==len(pages)
        and len(coverage.get('pages',[]))==len(pages) and all(p.get('readable') for p in coverage['pages']), 'Incomplete source coverage')
    source=PdfReader(BytesIO(content));root=source.trailer['/Root']
    _require(len(source.pages)==len(pages) and not root.get('/AcroForm') and not root.get('/OCProperties')
        and not (root.get('/Names') or {}).get('/EmbeddedFiles'),'Unaccounted embedded content')
    for number,page in enumerate(source.pages):
        _require(not page.get('/Annots'),'Unaccounted annotations')
        for image in page.images:
            rgb=image.image.convert('RGB');signature=(*rgb.size,hashlib.sha256(rgb.tobytes()).hexdigest())
            _require(signature==LOGO if number==0 else signature in SHADING,'Unaccounted image')
    with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
        _require(len(doc.pages)==len(independent)==len(pages),'Page count changed')
        decoded=[]
        for i,page in enumerate(doc.pages[1:],1):
            other=independent[i];tp=other.get_textpage()
            try:_require(character_geometry_agrees(page,tp,page.height),'Independent financial glyphs disagree')
            finally:tp.close();other.close()
            decoded.append(owned_tables(page))
        first,all_first,outside=decoded[0]
        _require(len(first)==(3 if len(pages)==2 else 2),'Unknown primary table layout')
        account=first[0].extract(x_tolerance=1,y_tolerance=2); main=first[1].extract(x_tolerance=1,y_tolerance=2)
        metadata=primary_values(account,main)
        if len(pages)==3:
            _require(len(decoded[1][0])==len(decoded[1][1])==1,'Unaccounted continuation table')
            premium=decoded[1][0][0]
        else:premium=first[2]
        metadata['premium'],footnotes=premium_values(premium.extract(x_tolerance=1,y_tolerance=2),metadata)
        nested=[]
        for t in all_first:
            if t in first:continue
            matches=[i for i,row in enumerate(first[1].rows) if row.cells[1] and _inside(t.bbox,row.cells[1])]
            _require(len(matches)==1,'Unowned nested payment grid')
            words=doc.pages[1].extract_words(x_tolerance=1,y_tolerance=2)
            grid_text=_flat(' '.join(w['text'] for w in words if t.bbox[0]<=(w['x0']+w['x1'])/2<t.bbox[2]
                and t.bbox[1]<=(w['top']+w['bottom'])/2<t.bbox[3]))
            nested.append((matches[0],t.extract(x_tolerance=1,y_tolerance=2),grid_text))
        rows=recipient_values(main,nested,footnotes)
        _require(sum(Decimal(r.commission_total) for r in rows)==Decimal(metadata['commission']), 'Commission detail does not match printed section total')
        metadata['fees']=format(sum((Decimal(r.fee_total) for r in rows),Decimal(0)),'.2f')
        metadata['bonus_footnotes']=footnotes
        _require(rows or (len(main)==5 and metadata['commission']=='0.00' and not footnotes), 'Unconfirmed no-payment statement')
        cover=independent[0];tp=cover.get_textpage()
        try:letter=cover_metadata(doc.pages[0],tp,account=account[1],carrier=metadata['carrier'],recipients=[r.name for r in rows])
        finally:tp.close();cover.close()
        _require(outside==f'{letter["printed_page"]+1} 5500 Schedule A Insurance Information', 'Unaccounted primary-page words')
        if len(pages)==3:_require(decoded[1][2]==str(letter['printed_page']+2),'Unaccounted continuation words')
    coverage.update(source_contract=metadata['contract'],source_carrier_ein=metadata['ein'],
        source_policy_period=[metadata['start'],metadata['end']],source_layout='Complete native Sun Life packet',
        complete_sunlife_packet=True,printed_commission_total=metadata['commission'],
        derived_classified_fee_total=metadata['fees'],source_zero_named_payments=not rows)
    mark_closed_roster(rows,'Complete original Sun Life packet: all recipient, commission, bonus and additional-payment cells agree independently. Base commissions reconcile to the printed total. Fees are the sum of classified bonus/additional cells; their printed historical-period footnotes are retained.')
    proof=ClosedSourceProof(digest,_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
    return SunLifePacket(metadata,rows,coverage,proof)
