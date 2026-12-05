"""Account for exact overprinted glyphs without merging source data rows.

Both readers must account for every original character with equal multiplicity.
Only the same character at the same physical position may be an overprint.
This source check alone approves no scalar, roster, policy or financial value.
"""
from collections import Counter
from io import BytesIO
import math,re


def _key(value):return re.sub(r'\s+','',str(value or '')).casefold()


def overprinted_page_agrees(physical,textpage,height):
    original=[c for c in physical.chars if str(c['text']).strip()]
    if not original or any(len(c['text'])!=1 or not c['text'].isprintable() for c in original):return False
    # Conflicting letters painted at one origin are ambiguous, never a duplicate.
    origins={}
    for c in original:
        point=(round(c['x0'],4),round(c['top'],4))
        if point in origins and origins[point]!=c['text']:return False
        origins[point]=c['text']
    clean=physical.dedupe_chars(tolerance=.0001)
    visible=[c for c in clean.chars if str(c['text']).strip()]
    if len(visible)>=len(original):return False
    raw=[];groups={};unique=[]
    for i in range(textpage.count_chars()):
        value=textpage.get_text_range(i,1)
        if value.isspace():continue
        if len(value)!=1 or not value.isprintable():return False
        loose=textpage.get_charbox(i,loose=True);tight=textpage.get_charbox(i)
        if (not all(math.isfinite(v) for v in (*loose,*tight)) or loose[0]>=loose[2]
                or loose[1]>=loose[3] or tight[0]>=tight[2] or tight[1]>=tight[3]):return False
        item=(value,(loose[0]+loose[2])/2,height-(loose[1]+loose[3])/2,
            (tight[0],height-tight[3],tight[2],height-tight[1]))
        raw.append(item);signature=(value,*[round(v,4) for v in (*loose,*tight)])
        if signature not in groups:groups[signature]=0;unique.append(item)
        groups[signature]+=1
    if (Counter(c['text'] for c in original)!=Counter(v[0] for v in raw)
            or len(unique)!=len(visible) or not any(n==2 for n in groups.values())
            or any(n not in {1,2} for n in groups.values())):return False
    words=clean.extract_words(x_tolerance=1,y_tolerance=2);owners=[0]*len(unique)
    for word in words:
        left,right=word['x0']-.1,word['x1']+.1;top,bottom=word['top'],word['bottom']
        selected=[]
        for i,(value,x,y,_) in enumerate(unique):
            if left<=x<=right and top<=y<=bottom:selected.append(value);owners[i]+=1
        if _key(''.join(selected))!=_key(word['text']):return False
        native=Counter(c['text'] for c in original if left<=(c['x0']+c['x1'])/2<=right and top<=(c['top']+c['bottom'])/2<=bottom)
        independently_read=Counter(v for v,x,y,_ in raw if left<=x<=right and top<=y<=bottom)
        if native!=independently_read:return False
        inset=min(.1,(bottom-top)/4);ink=[v for v,_,_,b in raw if b[0]<right and b[2]>left and b[1]<bottom-inset and b[3]>top+inset]
        bounded=textpage.get_text_bounded(left,height-bottom+inset,right,height-top-inset)
        if _key(bounded)!=_key(''.join(ink)):return False
    return bool(words) and all(n==1 for n in owners)


def overprinted_native_source_agrees(content,page_count):
    import pdfplumber
    import pypdfium2 as pdfium
    from app.services.schedule_a_closed_source import _PDFIUM_LOCK
    try:
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as independent:
            if len(doc.pages)!=page_count or len(independent)!=page_count:return False
            for i,p in enumerate(doc.pages):
                tp=independent[i].get_textpage()
                try:
                    if not overprinted_page_agrees(p,tp,p.height):return False
                finally:tp.close()
        return True
    except (ValueError,TypeError,KeyError,IndexError,OSError,RuntimeError):return False
