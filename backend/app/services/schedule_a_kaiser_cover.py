"""A known issuer cover is nonpayment only when sponsor and period bind."""
from datetime import datetime
import hashlib,re

# Hash of normalized, public issuer boilerplate after "Enclosed is your
# information". It contains no client, address, period or document fingerprint.
COVER_BODY_SHA256='88464f363ded28e13fa7bd688ce0a89ae1f0bd231eb34c1fa71dc407d6eb12fc'
BLANK='This page is intentionally left blank.'
MONTH=r'(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}'
POSTAL=r'[A-Za-z .\'-]+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?'
STREET=r'\d+[A-Za-z0-9 .#/\'-]{2,100}'


def _flat(text):return re.sub(r'\s+',' ',text.replace('\u2019',"'").replace('\u25cf','')).strip()


def statement_pages(pages):
    selected=[];nonpayment=[];cover=None
    for page,text in pages:
        if _flat(text).casefold()==BLANK.casefold():
            nonpayment.append({'page':page,'role':'explicit_blank_page_notice'})
        elif re.match(r'Attention:\s*5500 Central Team\b',_flat(text),re.I):
            if cover is not None or selected or page!=pages[0][0]:raise ValueError('Competing issuer cover')
            cover=text;nonpayment.append({'page':page,'role':'issuer_cover_bound_to_sponsor_and_period'})
        else:selected.append((page,text))
    if not selected:raise ValueError('Missing statement')
    return selected,nonpayment,cover


def validate_cover(text,metadata):
    text='\n'.join(_flat(line) for line in text.splitlines() if line.strip())
    marker='Enclosed is your information'
    if text.count(marker)!=1:raise ValueError('Unknown cover opening')
    header,tail=text.split(marker,1)
    if hashlib.sha256(_flat(marker+tail).casefold().encode()).hexdigest()!=COVER_BODY_SHA256:
        raise ValueError('Unknown issuer cover content')
    lines=[_flat(line) for line in header.splitlines() if line.strip()]
    if len(lines)!=8 or lines[0].casefold()!='attention: 5500 central team':raise ValueError('Unknown cover roles')
    if (not re.fullmatch(STREET,lines[1]) or not re.fullmatch(POSTAL,lines[2])
            or not re.fullmatch(r"[A-Za-z .'\u2019,-]{2,120}",lines[4]) or not re.fullmatch(STREET,lines[5])
            or any(re.search(r'\b(?:commission|fees?|bonus|payment|paid)\b',lines[i],re.I) for i in [1,2,4,5])):
        raise ValueError('Unknown cover address or contact role')
    sponsor=re.escape(_flat(metadata['sponsor']))
    period=re.fullmatch(sponsor+r' Reporting Period:\s*(\d{2}/\d{4})\s*-\s*(\d{2}/\d{4})',lines[3],re.I)
    if period is None or [period[1],period[2]]!=re.split(r'\s*-\s*',metadata['period']):raise ValueError('Cover sponsor or period differs')
    dated=re.fullmatch(POSTAL+r'\s+('+MONTH+r')',lines[6],re.I)
    if (dated is None or datetime.strptime(dated[1],'%B %d, %Y')!=datetime.strptime(metadata['certification_date'],'%B %d, %Y')
            or not re.fullmatch('Dear '+sponsor+':',lines[7],re.I)):
        raise ValueError('Cover recipient or date differs')


def native_nonpayment_images(document):
    """Only one image bounded by certification and signer can be a signature."""
    from app.services.schedule_a_closed_source import _lines
    from app.services.schedule_a_pdf_source import source_page
    result=[]
    for number,page in enumerate(document.pages,1):
        if page.annots:return None
        text=source_page(page).extract_text() or ''
        if _flat(text).casefold()==BLANK.casefold() and (page.images or page.rects or page.lines or page.curves):return None
        if not page.images:continue
        if (len(page.images)!=1 or result or not re.search(r'Part IV:\s*Provision of Information',text,re.I)
                or re.search(r'\d+\)\s*Name and address of the agent',text,re.I)):return None
        lines=_lines(source_page(page).extract_words(x_tolerance=1,y_tolerance=2))
        titles=[i for i,line in enumerate(lines) if 'vice president, commercial membership administration'==_flat(' '.join(w['text'] for w in line)).casefold()]
        ends=[line for line in lines if re.search(r'complete and accurate\.', ' '.join(w['text'] for w in line),re.I)]
        if len(titles)!=1 or len(ends)!=1 or titles[0]<1:return None
        signer=lines[titles[0]-1];title=lines[titles[0]];image=page.images[0]
        if (not re.fullmatch(r"[A-Za-z .'\u2019,-]{2,120}",' '.join(w['text'] for w in signer))
                or not max(w['bottom'] for w in ends[0])<image['top']<image['bottom']<min(w['top'] for w in signer)
                or not min(w['x0'] for w in signer)-1<=image['x0']<image['x1']<=max(w['x1'] for w in title)+1):return None
        result.append({'page':number,'role':'issuer_certification_signature','box':[image[k] for k in ('x0','top','x1','bottom')]})
    return result
