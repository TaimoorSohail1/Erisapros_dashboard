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
from pypdf.errors import PdfReadError

VIEW_PREFIX='source-view-v1:'


@dataclass(frozen=True)
class SourceScheduleGroup:
    group_key: str
    pages: tuple[int,...]
    contract_number: str | None
    benefit: str | None


def _carrier_report_hint(text):
    flat = re.sub(r'\s+', ' ', text)
    return bool(
        re.search(r'Schedule A\s*/\s*5500', flat, re.I) and re.search(r"Guardian['’]s EIN", flat, re.I)
        or re.search(r'Name of Service Organization\s*:\s*Health Net', flat, re.I)
        or re.search(r'Part [I|l1]\s*:\s*Information Concerning Insurance Coverage', flat, re.I)
        and 'kaiser foundation health plan' in flat.casefold()
    )


def _carrier_header(text):
    """Completed carrier report identity, independent of filename or FTW data."""
    flat = re.sub(r'\s+', ' ', text).strip()
    has = lambda label: label.casefold() in flat.casefold()
    statement = completed_benefit_statement(text)
    if statement:
        return ('Completed benefit statement', statement['contract'], statement['ein'],
            tuple(statement['period']), statement['carrier'], statement['naic'], statement['benefit'], statement['persons'])
    from app.services.schedule_a_lettered_coverage import lettered_coverage_header
    lettered = lettered_coverage_header(text)
    if lettered:
        values = lettered['values']
        return ('Completed lettered Coverage', values[3], values[1], tuple(values[5:7]), tuple(values))
    eins = set(re.findall(r'\b[0-9]{2}-[0-9]{7}\b', flat))
    if (re.search(r'Schedule A\s*/\s*5500', flat, re.I)
            and all(has(label) for label in ('Plan Name', 'Plan Number'))
            and re.search(r"Guardian['’]s EIN", flat, re.I)
            and re.search(r"Guardian['’]s NAIC", flat, re.I)
            and re.search(r'employees covered at the end of the plan year', flat, re.I)):
        contracts = set(re.findall(r'\b[0-9]{8}\b', flat))
        periods = re.findall(r'\bFrom\s+To\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\b', flat, re.I)
        printed_eins = re.findall(r"Guardian['’]s EIN\s+(?:Guardian['’]s NAIC\s+)?([0-9]{2}-[0-9]{7})", flat, re.I)
        if len(contracts) == len(eins) == len(periods) == len(printed_eins) == 1 and printed_eins[0] in eins:
            return ('Guardian portal', next(iter(contracts)), next(iter(eins)), periods[0])
    if (re.search(r'following information is for.*form 5500, Schedule A', flat, re.I)
            and re.search(r'Name of Service Organization\s*:\s*Health Net', flat, re.I)
            and re.search(r'Tax\s+ID\s*#\s*:\s*[0-9]{2}-[0-9]{7}\b', flat, re.I)
            and all(has(label) for label in ('Data for Period', 'Benefits and Coverage',
                'Premiums received by Health Net', 'Commission and bonus amounts paid to broker(s)',
                'Total Compensation Paid to Brokers')) and len(eins) == 1):
        # Group suffix detail is not a printed master policy identifier.
        return ('Health Net statement', None, next(iter(eins)), None)
    if (re.search(r'Part [I|l1]\s*:\s*Information Concerning Insurance Coverage', flat, re.I)
            and has('Kaiser Foundation Health Plan')
            and all(has(label) for label in ('INSURANCE INFORMATION', 'Form 5500',
                'Information Concerning Insurance Contract Coverage', 'Insurance Carrier NAIC Code',
                'Total Amount of Commissions Paid:', 'Total Amount of Fees Paid:'))):
        contracts = re.findall(r'Plan Sponsor Contract or Identification Number\s*:\s*([A-Z0-9/_-]+)', flat, re.I)
        carrier_eins = re.findall(r'Insurance Carrier Employer Identification Number\s*:\s*([0-9]{2}-[0-9]{7})', flat, re.I)
        if len(contracts) == len(carrier_eins) == 1:
            return ('Kaiser statement', contracts[0], carrier_eins[0], None)
    return None


def completed_benefit_statement(text):
    """Completed Part I/III statements with explicit per-benefit legacy IDs."""
    flat = re.sub(r'\s+', ' ', text).strip()
    if not all(label in flat.upper() for label in ('INFORMATION FOR COMPLETION OF PART I',
            'INFORMATION FOR COMPLETION OF PART III', 'BENEFITS PROVIDED PERSONS COVERED', 'NAME OF EACH RECIPIENT')):
        return None
    carrier = re.search(r'Name of Carrier:\s*(.+?)\s*-\s*NAIC Code\s+(\d{5})\b', flat, re.I)
    ein = re.search(r'EIN Number:\s*(\d{2}-\d{7})\b', flat, re.I)
    contract = re.search(r'Legacy Group ID:\s*([A-Z0-9/-]+(?:\s+[A-Z0-9/-]+)?)(?=\s+Type of Contract:)', flat, re.I)
    period = re.search(r'Data for Period:\s*(\d{2}-\d{2}-\d{4})\s+to\s+(\d{2}-\d{2}-\d{4})', flat, re.I)
    benefit = re.search(r'Benefits Provided Persons Covered\s+(.+?)\s+(\d+(?:,\d{3})*)(?=\s+(?:Name of Each Recipient|Amount of))', flat, re.I)
    if not all((carrier, ein, contract, period, benefit)):
        return None
    return dict(carrier=carrier[1], naic=carrier[2], ein=ein[1], contract=re.sub(r'\s+', '', contract[1]),
        period=[value.replace('-', '/') for value in period.groups()], benefit=benefit[1].upper(), persons=benefit[2].replace(',', ''))


def _starts_schedule(text):
    if _carrier_header(text):
        return True
    # Carrier statements can be completed schedules without the official
    # Part I grid. Require the full labelled insurance/contract identity.
    if (re.search(r'INSURANCE\s+INFORMATION',text,re.I)
            and re.search(r'FORM\s+5500[^\w\r\n]*SCHEDULE\s+A\b',text,re.I)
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
    if any(_carrier_report_hint(text) and not _carrier_header(text) for _, text in pages):return []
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
        carrier = _carrier_header(dict(pages)[start])
        if carrier and carrier[1]:contracts.add(carrier[1])
        if len(contracts)>1:return []
        benefits={re.sub(r'\s+',' ',v).strip().upper() for v in re.findall(r'(?im)\b7[.)]\s*BENEFIT\s+TYPE\s*:[ \t]*([^\n]+)',text)}
        benefits.update(re.sub(r'\s+',' ',v).strip().upper() for v in re.findall(r'(?im)^\s*Policy\s+Type\s*:[ \t]*([^\n]+)',text))
        benefits.update(re.sub(r'\s+',' ',v).strip().upper() for v in re.findall(
            r'(?im)^[ \t]*1[.)][ \t]*COVERAGE[ \t]*-[ \t]*([^\r\n \t][^\r\n]*)',text))
        if carrier and carrier[0] == 'Completed benefit statement':
            benefits.add(carrier[6])
        group_pages=tuple(range(first,last+1))
        groups.append(SourceScheduleGroup(f'pages-{first}-{last}',group_pages,
            next(iter(contracts),None),next(iter(benefits)) if len(benefits)==1 else None))
    return groups


def corroborated_partition(primary,independent):
    first,second=partition_schedule_a_pages(primary),partition_schedule_a_pages(independent)
    identities = lambda pages: [(page, _carrier_header(text)) for page, text in pages if _carrier_header(text)]
    return first if first and first==second and identities(primary)==identities(independent) else []


def corroborated_native_group_roles(content,primary,independent):
    """Fill omitted layout-reader roles only after a complete native proof.

    Standard flattened paired reports may place populated header values in
    separate text objects that pypdf's layout output omits. Exact page boundaries
    and every explicit original role must still agree. No conflicting value is
    replaced, and this proof never approves payments or an FTW destination.
    """
    first,second=partition_schedule_a_pages(primary),partition_schedule_a_pages(independent)
    if len(first)<2 or len(first)!=len(second) or [g.pages for g in first]!=[g.pages for g in second]:return []
    if any(not b.contract_number or not b.benefit or
            (a.contract_number is not None and a.contract_number!=b.contract_number) or
            (a.benefit is not None and a.benefit!=b.benefit) for a,b in zip(first,second)):return []
    try:
        from app.services.extractor import extract_pdf_layout_text_pages
        from app.services.schedule_a_labelled_carrier import labelled_primary_carrier
        if extract_pdf_layout_text_pages(content)!=primary:return []
        carrier=labelled_primary_carrier(content,primary)
        if len(carrier)!=1 or carrier[0].value!='Standard Insurance Company':return []
        import pdfplumber
        import pypdfium2 as pdfium
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK
        from app.services.schedule_a_pdf_source import source_page
        from app.services.schedule_a_native_word_geometry import character_geometry_agrees
        with _PDFIUM_LOCK,pdfplumber.open(BytesIO(content)) as doc,pdfium.PdfDocument(content) as peer:
            actual=[(i+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '') for i,p in enumerate(doc.pages)]
            if actual!=independent or len(peer)!=len(doc.pages):return []
            for i,page in enumerate(doc.pages):
                other=peer[i];tp=other.get_textpage()
                try:
                    if not character_geometry_agrees(page,tp,other.get_height()):return []
                finally:tp.close();other.close()
        return second
    except (ValueError,TypeError,KeyError,IndexError,OSError,RuntimeError,PdfReadError):return []


def potential_mixed_packet(pages):
    """Route a partial native packet to complete-page verification, not grouping."""
    headers = sum(bool(_starts_schedule(text) or _carrier_report_hint(text)) for _, text in pages)
    return headers > 1 or bool(headers and any(not text.strip() for _, text in pages))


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
