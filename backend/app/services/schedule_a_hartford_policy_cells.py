"""Read insurer identity from a scanned, labelled four-column policy grid.

Whole-page column-aware OCR and two physical-cell segmentation modes must
agree. Covered-lives recovery separately requires the same selected maximum
across three complete, policy-owned count-column reads. Payments stay separate.
"""
import csv
from io import BytesIO,StringIO
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from app.models import NormalizedExtractionField,SourceEvidence

HEADERS=['Name of Insurance Carrier','EIN','NAIC Code','Policy Number']
LABELS=['1a. Name of Insurance Company','1b. Insurance Carrier EIN','1c. NAIC Code','1d. Contract/Policy Number']


def _key(value):return re.sub(r'\s+','',str(value or '')).casefold()


def _header_key(value):return re.sub(r'[^a-z]','',str(value or '').casefold())


def _confirmed_values(headers,other_headers,reads):
    if list(map(_header_key,headers))!=list(map(_header_key,HEADERS)) or list(map(_header_key,other_headers))!=list(map(_header_key,HEADERS)):return None
    if len(reads)!=4 or any(len(values)!=3 or len({_key(v) for v in values})!=1 for values in reads):return None
    values=[re.sub(r'\s+',' ',items[1]).strip() for items in reads]
    name,ein,naic,contract=values
    if (not re.fullmatch(r'[A-Za-z][A-Za-z &.,\'-]{2,100}',name) or 'hartford' not in name.casefold()
            or not re.fullmatch(r'\d{2}-\d{7}',ein) or not re.fullmatch(r'\d{5}',naic)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/-]{1,39}',contract)):return None
    return values


def read_hartford_policy_cells(content):
    renderer,ocr=shutil.which('pdftoppm'),shutil.which('tesseract')
    if not renderer or not ocr or not content.startswith(b'%PDF'):return []
    try:
        from pypdf import PdfReader
        from PIL import Image,ImageFilter
        from app.services.schedule_a_hartford_grid import _centers
        reader=PdfReader(BytesIO(content))
        if (not 1<=len(reader.pages)<=6 or reader.trailer['/Root'].get('/AcroForm')
                or any(p.get('/Annots') or (p.extract_text() or '').strip() for p in reader.pages)):return []
        started=time.monotonic();records=[];packet=[];populations=[]
        with tempfile.TemporaryDirectory(prefix='hartford-policy-cells-') as temporary:
            folder=Path(temporary);source=folder/'source.pdf';source.write_bytes(content)
            def run(args,timeout=30):
                if time.monotonic()-started>160:raise TimeoutError('Bounded optical read expired')
                return subprocess.run(args,check=True,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=timeout).stdout
            for page_number in range(1,len(reader.pages)+1):
                prefix=folder/f'page-{page_number}'
                run([renderer,'-f',str(page_number),'-l',str(page_number),'-singlefile','-jpeg','-r','400',str(source),str(prefix)],60)
                with Image.open(prefix.with_suffix('.jpg')) as opened:image=opened.convert('RGB')
                width,height=image.size
                if width*height>20_000_000:return []
                raw=run([ocr,str(prefix.with_suffix('.jpg')),'stdout','--psm','4','tsv'],60)
                words=[w for w in csv.DictReader(StringIO(raw),delimiter='\t') if w.get('level')=='5' and w.get('text','').strip()]
                packet.append(' '.join(w['text'] for w in words))
                if ('nameofinsurancecarrier' not in _key(packet[-1])
                        and not ('approximate' in _key(packet[-1]) and 'livescovered' in _key(packet[-1]))):continue
                binary=image.convert('L').point(lambda v:0 if v<160 else 255).filter(ImageFilter.MinFilter(11)).tobytes()
                line=re.compile(b'\x00{'+str(int(width*.65)).encode()+b',}')
                horizontal=_centers([y for y in range(height) if line.search(binary[y*width:(y+1)*width])])
                def whole_words(bounds):
                    left,top,right,bottom=bounds
                    selected=[w for w in words if left<=int(w['left'])+int(w['width'])/2<=right
                        and top<=int(w['top'])+int(w['height'])/2<=bottom]
                    return ' '.join(w['text'] for w in selected)
                for top,middle,bottom in zip(horizontal,horizontal[1:],horizontal[2:]):
                    if not 30<middle-top<300 or not 30<bottom-middle<200:continue
                    lo,hi=top+12,bottom-12
                    vertical=_centers([x for x in range(width) if binary[lo*width+x:hi*width+x:width].count(0)>=.90*(hi-lo)])
                    if len(vertical)!=5:continue
                    bounds=[(left+12,top+12,right-12,middle-12) for left,right in zip(vertical,vertical[1:])]
                    other_headers=[whole_words(box) for box in bounds]
                    from app.services.schedule_a_hartford_population_cells import HEADERS as POPULATION_HEADERS,read_population_grid
                    if list(map(_header_key,other_headers))==list(map(_header_key,POPULATION_HEADERS)):
                        try:
                            population=read_population_grid(image,whole_words,horizontal,top,vertical,run,ocr,folder)
                        except (ValueError,ArithmeticError):
                            # An unread population amount must not discard separately
                            # corroborated carrier identity cells.
                            population=None
                        if population:populations.append((page_number,population))
                        continue
                    if list(map(_header_key,other_headers))!=list(map(_header_key,HEADERS)):continue
                    headers=[];reads=[]
                    for column,(left,right) in enumerate(zip(vertical,vertical[1:])):
                        header=folder/f'header-{column}.png';image.crop(bounds[column]).save(header)
                        headers.append(run([ocr,str(header),'stdout','--psm','6']))
                        box=(left+12,middle+12,right-12,bottom-12)
                        cell=folder/f'value-{column}.png';image.crop(box).save(cell)
                        reads.append([whole_words(box),run([ocr,str(cell),'stdout','--psm','6']),run([ocr,str(cell),'stdout','--psm','7'])])
                    values=_confirmed_values(headers,other_headers,reads)
                    if values:records.append((page_number,values))
        text=_key(' '.join(packet))
        if ('annualstatementofpremiumsandproducercompensation' not in text or 'hartford' not in text or len(records)!=1):return []
        page,values=records[0]
        quote='; '.join(label+': '+value for label,value in zip(HEADERS,values))
        fields=[NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,page=page,
            source_text=quote,evidence=[SourceEvidence(provider='Whole-page and physical-cell optical identity reads',page=page,source_text=quote)])
            for label,value in zip(LABELS,values)]
        if len(populations)==1 and populations[0][1]['contracts']=={values[3]}:
            page,population=populations[0];count=population['value']
            quote=('Highest lives-covered count selected: '+count+'\nCounts in covered-lives column: '
                +', '.join(population['readings'][0])+'\nPolicy Number: '+values[3]
                +'\nApproximate # of Lives Covered\nIndependent complete count reads: '
                +' | '.join(', '.join(values) for values in population['readings']))
            fields.append(NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value=count,
                candidate_values=[count],confidence=.99,page=page,source_text=quote,
                evidence=[SourceEvidence(provider='Three complete policy-owned optical covered-lives columns',page=page,source_text=quote)]))
        return fields
    except Exception:return []
