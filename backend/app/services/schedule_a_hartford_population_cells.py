"""Verify the selected covered-lives maximum across bounded optical columns."""
from decimal import Decimal
import re

HEADERS=['Policy Number','Type of Benefit','Premium Applied','Approximate # of Lives Covered']


def _count(value):
    value=str(value or '').strip()
    if not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)',value):return None
    return int(value.replace(',',''))


def stable_maximum(readings):
    """Only the derived maximum is written; all three complete reads must agree."""
    if len(readings)!=3 or not readings[0] or len({len(values) for values in readings})!=1:return None
    counts=[[_count(value) for value in values] for values in readings]
    if any(value is None for values in counts for value in values):return None
    maxima={max(values) for values in counts}
    return str(next(iter(maxima))) if len(maxima)==1 else None


def read_population_grid(image,whole_words,horizontal,header_top,vertical,run,ocr,folder):
    from app.services.schedule_a_hartford_policy_cells import _header_key,_key
    from app.services.schedule_a_parallel_category_tables import _amount
    start=horizontal.index(header_top);middle=horizontal[start+1]
    headers=[]
    for column,(left,right) in enumerate(zip(vertical,vertical[1:])):
        target=folder/f'population-header-{column}.png';image.crop((left+12,header_top+12,right-12,middle-12)).save(target)
        headers.append(run([ocr,str(target),'stdout','--psm','6']))
    if list(map(_header_key,headers))!=list(map(_header_key,HEADERS)):return None
    readings=[[],[],[]];contracts=set();premiums=[];closed=False
    for row,(top,bottom) in enumerate(zip(horizontal[start+1:],horizontal[start+2:])):
        if row>30 or not 30<bottom-top<300:return None
        bounds=[(left+12,top+12,right-12,bottom-12) for left,right in zip(vertical,vertical[1:])]
        cells=[whole_words(box).strip() for box in bounds]
        if _header_key(cells[1])=='total':
            if cells[0] or cells[3] or not premiums or sum(premiums,Decimal(0))!=_amount(cells[2]):return None
            closed=True;break
        policy,benefit,premium,count=cells
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/-]{1,39}',policy)
                or not re.fullmatch(r'[A-Za-z][A-Za-z0-9 &/\-]{1,50}',benefit)
                or _count(count) is None):return None
        premiums.append(_amount(premium));contracts.add(policy)
        independent_policy=[];independent_count=[]
        for column,output in [(0,independent_policy),(3,independent_count)]:
            target=folder/f'population-{row}-{column}.png';image.crop(bounds[column]).save(target)
            output.extend(run([ocr,str(target),'stdout','--psm',str(mode)]).strip() for mode in [6,7])
        if any(_key(value)!=_key(policy) for value in independent_policy):return None
        for destination,value in zip(readings,[count,*independent_count]):destination.append(value)
    value=stable_maximum(readings) if closed else None
    if value is None or len(contracts)!=1:return None
    return {'value':value,'contracts':contracts,'readings':readings}
