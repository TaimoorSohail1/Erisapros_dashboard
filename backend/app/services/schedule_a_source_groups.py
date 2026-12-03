"""Physical Schedule A groups and immutable views of an existing upload.

Grouping uses independently completed Part I headers, not unique contract
numbers: separate benefits can legitimately reuse one contract and count.
Views retain their original document identity and never upload new files.
"""
from dataclasses import dataclass
from io import BytesIO
import base64
import hashlib
import json
import re

VIEW_PREFIX='source-view-v1:'


@dataclass(frozen=True)
class SourceScheduleGroup:
    group_key: str
    pages: tuple[int,...]
    contract_number: str | None
    benefit: str | None


def _starts_schedule(text):
    # Carrier statements can be completed schedules without the official
    # Part I grid. Require the full labelled insurance/contract identity.
    if (re.search(r'INSURANCE\s+INFORMATION',text,re.I)
            and re.search(r'FORM\s+5500\s*[^\w\r\n]*\s*SCHEDULE\s+A\b',text,re.I)
            and all(re.search(label,text,re.I) for label in (
                r'Policyholder\s+Name\s*:',r'Policy\s+Number\s*:',r'Policy\s+Type\s*:',
                r'Policy\s+Contract\s+Year\s*:',r'Number\s+of\s+covered\s+lives\s*:',r'\bEIN\s*:',r'\bNAIC\s*:'))):
        return True
    if not re.search(r'\bPART\s+I\b',text,re.I):return False
    if not re.search(r'(?im)^\s*1[.)]\s*(?:COVERAGE\b|Information\s+concerning\s+insurance)',text):return False
    labels=(r'\b(?:CARRIER|Name\s+of\s+Insurance\s+(?:Company|Carrier))\s*:',
        r'\bEIN\s*:',r'\bCONTRACT\s+(?:(?:OR\s+IDENTIFICATION)\s+)?NUMBER\s*:',
        r'\b(?:NUMBER\s+OF\s+)?PERSONS\s+COVERED\b')
    return all(re.search(label,text,re.I) for label in labels)


def partition_schedule_a_pages(pages):
    if not pages:return []
    pages=sorted(pages)
    if [p for p,_ in pages]!=list(range(1,len(pages)+1)):return []
    starts=[p for p,text in pages if _starts_schedule(text)]
    if not starts:return []
    if starts[0]>1:
        prefix='\n'.join(t for p,t in pages if p<starts[0])
        # A plain cover letter may accompany the first group. An unexplained
        # payment or recipient before it cannot be assigned by page proximity.
        if re.search(r'\$|\d[\d,]*\.\d{2}\b|Name\s+and\s+Address\s+of\s+(?:the\s+)?(?:Agent|Broker|Recipient)',prefix,re.I):return []
    groups=[]
    for i,start in enumerate(starts):
        first=1 if i==0 else start
        last=starts[i+1]-1 if i+1<len(starts) else len(pages)
        text='\n'.join(t for p,t in pages if first<=p<=last)
        contracts=set(re.findall(r'(?im)\bCONTRACT\s+(?:(?:OR\s+IDENTIFICATION)\s+)?NUMBER\s*:[ \t]*([A-Z0-9][A-Z0-9/_-]*)[ \t]*$',text))
        contracts.update(re.findall(r'(?im)^\s*PART\s+III\s*-[ \t]*([A-Z0-9][A-Z0-9/_-]*)[ \t]*$',text))
        contracts.update(re.findall(r'(?im)^\s*Policy\s+Number\s*:[ \t]*([A-Z0-9][A-Z0-9/_-]*)[ \t]*$',text))
        if len(contracts)>1:return []
        benefits={re.sub(r'\s+',' ',v).strip().upper() for v in re.findall(r'(?im)\b7[.)]\s*BENEFIT\s+TYPE\s*:[ \t]*([^\n]+)',text)}
        benefits.update(re.sub(r'\s+',' ',v).strip().upper() for v in re.findall(r'(?im)^\s*Policy\s+Type\s*:[ \t]*([^\n]+)',text))
        group_pages=tuple(range(first,last+1))
        groups.append(SourceScheduleGroup(f'pages-{first}-{last}',group_pages,
            next(iter(contracts),None),next(iter(benefits)) if len(benefits)==1 else None))
    return groups


def corroborated_partition(primary,independent):
    first,second=partition_schedule_a_pages(primary),partition_schedule_a_pages(independent)
    return first if first and first==second else []


def source_view_key(original_key,source_sha256,pages):
    value={'key':original_key,'sha256':source_sha256,'pages':list(pages)}
    _validate_view(value)
    return VIEW_PREFIX+base64.urlsafe_b64encode(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).decode().rstrip('=')


def _validate_view(value):
    if (not isinstance(value,dict) or set(value)!={'key','sha256','pages'}
            or not isinstance(value['key'],str) or not value['key'] or value['key'].startswith(VIEW_PREFIX)
            or not isinstance(value['sha256'],str) or not re.fullmatch(r'[a-f0-9]{64}',value['sha256'])):
        raise ValueError('Invalid source view identity.')
    pages=value['pages']
    if (not isinstance(pages,list) or not pages or len(pages)>1000 or any(type(p) is not int or p<1 for p in pages)
            or pages!=sorted(set(pages))):raise ValueError('Invalid source view pages.')


def decode_source_view(key):
    try:
        if not isinstance(key,str) or not key.startswith(VIEW_PREFIX) or len(key)>16000:raise ValueError()
        payload=key[len(VIEW_PREFIX):]
        value=json.loads(base64.b64decode(payload+'='*(-len(payload)%4),altchars=b'-_',validate=True))
        _validate_view(value)
        return value
    except (ValueError,TypeError,UnicodeError) as exc:
        raise ValueError('Invalid source view.') from exc


def materialize_source_view(original,view):
    from pypdf import PdfReader,PdfWriter
    _validate_view(view)
    if hashlib.sha256(original).hexdigest()!=view['sha256']:raise ValueError('Original source changed; rebuild its Schedule A groups.')
    reader=PdfReader(BytesIO(original))
    if view['pages'][-1]>len(reader.pages):raise ValueError('Source view page is outside the original document.')
    writer=PdfWriter()
    writer.append(reader,pages=[p-1 for p in view['pages']],import_outline=False)
    # Freeze metadata so repeated loads of identical source pages are stable.
    writer.add_metadata({'/Producer':'ERISAPros source view v1'})
    output=BytesIO();writer.write(output)
    return output.getvalue()
