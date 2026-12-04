"""Close complete annual reports using physical roles and independent PDF reads.

Provider names, deduplication guesses and current FTW values are never evidence.
"""
from io import BytesIO
from decimal import Decimal
from datetime import datetime
import hashlib,json,re
from app.models import ScheduleABrokerPaymentComponent
from app.services.schedule_a_native_brokers import _row,mark_closed_roster
from app.services.broker_payment_policy import apply_payment_policy
CASH=re.compile(r'\$\s*(-?\d+(?:,\d{3})*\.\d{2})(?![\d.])')
TITLE=re.compile(r'^\s*Annual\s+Policy\s+Information\s+Report\s*$',re.I|re.M)
LOGOS={(1711,453,'11563ed908f68df2b3078f099de01d494b0d0f2bf38b124d8bf9c779967e8b40'),(1711,453,'49e0547776fca882766bab49bc570a309d1e01aa82518afe70395f0114894e91')}
# Decoded public issuer artwork and its solid PDF transparency-mask resource.
# Unknown images, even below an otherwise recognized report, remain a hold.
LOGOS.update({(400,221,'06df6392ae26c47dbb068200a7b720c8c54b9de136271738efcbe813bb244343'),
    (400,221,'b2f2347ead53c193f238b4a38841b94561f7bdb5b68d70d5de8d254e85681abf')})
def require(value,reason):
 if not value:raise ValueError(reason)
def one(pattern,text,flags=re.I|re.M):
 found=list(re.finditer(pattern,text,flags));require(len(found)==1,'Missing or competing role '+pattern[:40]);return found[0]
def _decode_nyl(pages):
 require([n for n,_ in pages]==[1,2],'Not one complete letter/report packet')
 cover,report=pages[0][1],pages[1][1]
 require(TITLE.search(report) and not TITLE.search(cover),'Report title missing')
 cover_flat=re.sub(r'\s+',' ',cover)
 require('New York Life Group Benefit Solutions' in cover_flat and 'Dear Valued Customer' in cover_flat,'Unrecognized cover')
 require(not CASH.search(cover) and '$' not in cover,'Unassigned cover payment')
 require(not re.search(r'Schedule\s+C\b',cover+'\n'+report,re.I),'Separate service disclosure')
 heading=one(r'^\s*Name\s+of\s+Insurance\s+Carrier\s{2,}Policy\s+or\s+Benefit\s+Type\s*$',report)
 row=next(l.strip() for l in report[heading.end():].splitlines() if l.strip())
 name=re.sub(r'\s+',' ',one(r'^(?P<name>.+?)\s+(?:BTL\s+Fully\s+Insured\s+Basic\s+Group|VTL\s+Fully\s+Insured\s+Voluntary\s+Group)\s*$',row)['name']).strip()
 ein=one(r'^\s*EIN\s+(\d{2}-\d{7})\b',report)[1]
 naic=one(r'^\s*NAIC\s+Code\s+(\d{5})\b',report)[1]
 contract=one(r'^\s*Contract/Policy\s+Number\s+([A-Z0-9][A-Z0-9/-]*)\b',report)[1]
 dates=[one(r'^\s*Contract/Policy\s+Year\s+'+role+r':\s*(\d{2}/\d{2}/\d{4})\b',report)[1] for role in ['From','To']]
 require(datetime.strptime(dates[0],'%m/%d/%Y')<=datetime.strptime(dates[1],'%m/%d/%Y'),'Invalid policy period')
 premium=one(r'Total\s+premiums\s+paid\s+to\s+Insurance\s+Company\s+during\s+the\s+policy\s+year:\s*'+CASH.pattern,report)
 table=one(r'^\s*Agent\s+Name\s+and\s+Address\s+of\s+Each\s+Recipient\s+of\s+Amount\s+of\s+Amount\s+of\s+Purpose\s+for\s*\n\s*Number\s+Fees\s+and/or\s+Commissions\s+Commissions\s+Paid\s+Fees\s+Paid\s+Which\s+Paid\s*$',report)
 footer=one(r'If\s+you\s+have\s+any\s+questions\s+regarding\s+the\s+information\s+being\s+provided\s+on\s+this\s+Annual\s+Policy\s+Information\s+Report',report)
 require(premium.end()<table.start()<table.end()<footer.start(),'Unordered report sections')
 body=report[table.end():footer.start()];lines=[re.sub(r'\s+',' ',l).strip() for l in body.splitlines() if l.strip()];rows=[];ids=[];index=0;physical=[]
 while index<len(lines):
  line=lines[index]
  if re.fullmatch(r'\$\s*\$\s*',line):index+=1;continue
  amounts=list(CASH.finditer(line));require(len(amounts)==2 and line.count('$')==2,'Unreadable payment row')
  identity=one(r'^CGI-(\d{6})([A-Z].+?)\s*$',line[:amounts[0].start()])
  require(not line[amounts[0].end():amounts[1].start()].strip(),'Unassigned payment text')
  purpose=re.sub(r'\s+',' ',line[amounts[1].end():]).strip();require(purpose in {'General Agency Fees','Standard Commissions'},'Unclassified purpose '+repr(purpose))
  require(identity[1] not in ids,'Repeated physical agent identity');ids.append(identity[1]);address=[];index+=1
  while index<len(lines) and '$' not in lines[index]:address.append(lines[index]);index+=1
  require(len(address) in {2,3} and re.fullmatch(r"[A-Z][A-Z .'-]+ [A-Z]{2} \d{5}(?:-\d{4})?",address[-1]),'Incomplete payee address')
  require(all(re.match(r'^(?:\d+\b|P\.?\s*O\.?\s*BOX\b|SUITE\b|STE\b|BUILDING\b)',l,re.I) for l in address[:-1]),'Unassigned address text')
  values=[format(Decimal(m[1].replace(',','')),'.2f') for m in amounts]
  quote=table[0]+'\n'+line+'\n'+'\n'.join(address)
  broker=_row(identity[2],address,*values,2,quote,provider='Complete annual policy report recipient cells')
  require(broker is not None,'Invalid recipient name')
  broker.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-2-agent-{identity[1]}-{column}',source_label=label,amount=value,source_page=2,source_text=quote) for column,(label,value) in enumerate(zip(['Commission','Fees'],values))]
  rows.append(broker);physical.extend(values)
 require(rows,'No recipient rows')
 require(len(CASH.findall(report))==1+len(physical),'Unassigned monetary cells elsewhere')
 require(not CASH.search(report[footer.start():]),'Payment after closing footer')
 require(len({re.sub(r'\W','',r.name.casefold()) for r in rows})==len(rows),'Repeated recipient needs independent identity handling')
 return {'name':name,'ein':ein,'naic':naic,'contract':contract,'dates':dates},apply_payment_policy(rows)

def _decode_cigna(pages):
 require([n for n,_ in pages]==[1,2],'Not one complete letter/report packet')
 cover,report=pages[0][1],pages[1][1]
 flat=lambda value:re.sub(r'\s+',' ',value).strip()
 require('Cigna Supplemental Health Solutions' in flat(cover) and 'Dear Valued Customer' in flat(cover),'Unrecognized cover')
 require('$' not in cover and not re.search(r'Schedule\s+C\b',cover+'\n'+report,re.I),'Unassigned cover or separate service disclosure')
 title=one(r'^\s*Annual\s+Policy\s+Information\s+Report\s*\("APIR"\)\s*$',report)
 name=flat(one(r'^\s*Insurer:\s*([^\n]+?)\s*$',report)[1])
 ein=one(r'^\s*EIN:\s*(\d{2}-\d{7})\s*$',report)[1]
 naic=one(r'^\s*NAIC\s+Code:\s*(\d{5})\s*$',report)[1]
 contract=one(r'^\s*Contract/Policy\s+Number:\s*([A-Z0-9][A-Z0-9/-]*)\s*$',report)[1]
 dates=[one(r'^\s*Contract/Policy\s+Year\s+'+role+r':\s*(\d{2}/\d{2}/\d{4})\s*$',report)[1] for role in ['From','To']]
 require(datetime.strptime(dates[0],'%m/%d/%Y')<=datetime.strptime(dates[1],'%m/%d/%Y'),'Invalid policy period')
 premium=one(r'Total\s+premiums\s+paid\s+to\s+Cigna\s+during\s+the\s+policy\s+year:\s*'+CASH.pattern,report)
 table=one(r'^\s*Name\s+and\s+Address\s+of\s+Amount\s+of\s+Amount\s+Purpose\s*\n\s*Each\s+Recipient\s+of\s+Fees\s+Commissions\s+of\s+Fees\s+Paid\s+for\s+Which\s+Paid\s*\n\s*and/or\s+Commissions\s+Paid\s*$',report)
 footer=one(r'^\s*Notes:\s*[^\n]*$',report)
 require(title.end()<premium.start()<table.start()<table.end()<footer.start(),'Unordered report sections')
 lines=[flat(l) for l in report[table.end():footer.start()].splitlines() if l.strip()]
 rows=[];physical=[];index=0
 while index<len(lines):
  require(index+2<len(lines),'Truncated recipient')
  recipient,paid,city=lines[index:index+3];index+=3
  amounts=list(CASH.finditer(paid))
  require(len(amounts)==2 and paid.count('$')==2,'Unreadable payment columns')
  street=paid[:amounts[0].start()].strip()
  require(re.match(r'^(?:\d+\b|P\.?\s*O\.?\s*BOX\b)',street,re.I) and re.fullmatch(r"[A-Za-z][A-Za-z .'-]+,? [A-Z]{2} \d{5}(?:-\d{4})?",city),'Incomplete recipient address')
  require(not paid[amounts[0].end():amounts[1].start()].strip(),'Unassigned payment text')
  purpose=paid[amounts[1].end():].strip()
  require(purpose in {'Standard Commissions','Service Fees'},'Unclassified payment purpose')
  values=[format(Decimal(m[1].replace(',','')),'.2f') for m in amounts]
  quote=table[0]+'\n'+recipient+'\n'+paid+'\n'+city
  broker=_row(recipient,[street,city],*values,2,quote,provider='Complete annual policy report recipient cells')
  require(broker is not None,'Invalid recipient identity')
  broker.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-2-recipient-{len(rows)+1}-{column}',source_label=label,amount=value,source_page=2,source_text=quote) for column,(label,value) in enumerate(zip(['Commission','Fees'],values))]
  rows.append(broker);physical.extend(values)
 require(rows and len(CASH.findall(report))==1+len(physical),'Unassigned report money')
 require(not CASH.search(report[footer.start():]),'Payment after closing footer')
 require('certified as being complete and accurate' in flat(report[footer.start():]),'Missing complete-report certification')
 require(len({re.sub(r'\W','',r.name.casefold()) for r in rows})==len(rows),'Repeated recipient needs independent identity handling')
 population=re.search(r'Approximate\s+Number\s+of\s+persons\s+covered\s+at\s+the([^\n]*)\n\s*end\s+of\s+the\s+policy\s+year:([^\n]*)',report,re.I)
 unprovided=bool(population and flat(population[1]+' '+population[2])=='Please refer to your census reports or billing statement for this information.')
 metadata={'name':name,'ein':ein,'naic':naic,'contract':contract,'dates':dates}
 if unprovided:metadata['population_unprovided']=True
 return metadata,apply_payment_policy(rows)


def _decode(pages):
 require(pages and not re.search(r'Schedule\s+C\b','\n'.join(t for _,t in pages),re.I),'Separate disclosure')
 answer=_decode_cigna(pages) if re.search(r'Annual\s+Policy\s+Information\s+Report\s*\("APIR"\)',pages[-1][1],re.I) else _decode_nyl(pages)
 # A missing dollar sign cannot hide an extra decimal payment elsewhere.
 number=re.compile(r'(?<![\d.])-?\d+(?:,\d{3})*\.\d{2}(?![\d.])')
 text='\n'.join(t for _,t in pages)
 require(len(number.findall(text))==len(CASH.findall(text)),'Unassigned bare monetary cell')
 residual=CASH.sub('',text)
 residual=re.sub(r'^\s*(?:Agent\s+Name\s+and\s+Address\s+of\s+Each\s+Recipient|Name\s+and\s+Address\s+of\s+Amount\s+of).*?(?=^\s*(?:If\s+you\s+have\s+any\s+questions\s+regarding\s+the\s+information\s+being\s+provided|Notes:))','',residual,flags=re.I|re.M|re.S)
 require(not re.search(r'\b(?:bonus(?:es)?|commissions?|fees?|payments?|compensation|overrides?|awards?|premiums?|unassigned|unallocated)\s*:?\s*\(?-?\d',residual,re.I),'Unassigned integer payment')
 return answer


def _inspect(content,pages):
 import pdfplumber
 from pypdf import PdfReader
 from app.services.schedule_a_pdf_source import source_page
 from app.services.schedule_a_closed_source import native_source_words_agree
 original=_decode(pages)
 with pdfplumber.open(BytesIO(content)) as pdf:
  require(len(pdf.pages)==2 and not any(p.annots for p in pdf.pages),'Annotated or extra source pages')
  physical=[(i+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '') for i,p in enumerate(pdf.pages)]
  geometry_images=[p.images for p in pdf.pages]
 other=_decode(physical)
 sig=lambda a:(a[0],[(r.name,r.address_line_1,r.city,r.state,r.zip_code,r.commission_total,r.fee_total) for r in a[1]])
 require(sig(original)==sig(other),'Separate role reads disagree')
 require(native_source_words_agree(content,2),'Full independent native words disagree')
 art=[]
 for index,p in enumerate(PdfReader(BytesIO(content)).pages):
  images=list(p.images);boxes=geometry_images[index]
  require(len(boxes)<=1 and len(images)<=2 and bool(images)==bool(boxes),'Unclassified images')
  for box in boxes:require(box['top']>=0 and box['bottom']<100 and box['x0']>300,'Misplaced header artwork')
  for item in images:
   image=item.image.convert('RGB');key=(*image.size,hashlib.sha256(image.tobytes()).hexdigest())
   require(key in LOGOS,'Unknown public header artwork')
   art.append({'page':index+1,'role':'public_issuer_logo_or_solid_mask','pixel_sha256':key[-1]})
 return original[0],original[1],art


def corroborated_annual_report(content,pages,coverage=None):
 if not pages or not re.search(r'Annual\s+Policy\s+Information\s+Report',pages[-1][1],re.I):return None
 try:
  metadata,rows,art=_inspect(content,pages)
  from app.services.extractor import _broker_page_coverage,is_probable_person_or_entity_name
  require(is_probable_person_or_entity_name(metadata['name']),'Invalid insurer identity')
  from app.services.schedule_a_closed_source import ClosedSourceProof
  from app.services.schedule_a_broker_roster import _fingerprint
  digest=hashlib.sha256(content).hexdigest()
  if coverage is None:coverage={'source_sha256':digest,'page_count':len(pages),'pages':_broker_page_coverage(pages)}
  require(coverage.get('source_sha256')==digest and coverage.get('page_count')==2 and [p.get('page') for p in coverage.get('pages',[])]==[1,2] and all(p.get('readable') for p in coverage['pages']),'Incomplete page coverage')
  coverage.update(source_contract=metadata['contract'],source_carrier_ein=metadata['ein'],source_policy_period=metadata['dates'],source_layout='Complete annual policy report',physical_payment_cells=2*len(rows))
  if art:coverage['non_payment_images']=art
  mark_closed_roster(rows,'Every recipient and both labelled payment cells in the complete two-page annual report agree across native layout, separate physical-role extraction and independent native words. Blank template slots are not payments; premiums are separate.')
  return metadata,rows,coverage,ClosedSourceProof(digest,_fingerprint(rows),hashlib.sha256(json.dumps(coverage,sort_keys=True,separators=(',',':')).encode()).hexdigest())
 except (ValueError,TypeError,KeyError,IndexError,StopIteration,OSError,ArithmeticError):return None


def annual_report_identity(content,pages):
 answer=corroborated_annual_report(content,pages)
 if answer is None:return []
 from app.models import NormalizedExtractionField,SourceEvidence,ExtractionValidationResult
 metadata=answer[0]
 pairs=[('1a. Name of Insurance Company',metadata['name'],'Name of Insurance Carrier: '),('1b. Insurance Carrier EIN',metadata['ein'],'EIN: '),('1c. NAIC Code',metadata['naic'],'NAIC Code: '),('1d. Contract/Policy Number',metadata['contract'],'Contract/Policy Number: ')]
 quote=pages[1][1]
 proof=ExtractionValidationResult(validator='complete_native_policy_identity',status='PASS',reason='One complete annual-report policy was corroborated across original native roles, independent physical roles and all native words.',normalized_value=json.dumps({'kind':'complete_annual_report','source_sha256':answer[3].source_sha256,'contract':metadata['contract'],'ein':metadata['ein'],'period':metadata['dates']},sort_keys=True))
 return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,page=2,source_text=quote,evidence=[SourceEvidence(provider='Three complete original annual-report reads',page=2,source_text=quote)],validation_results=[proof.model_copy(deep=True)]) for label,value,role in pairs]


def _population_default(content,pages):
 answer=corroborated_annual_report(content,pages)
 if answer is None or not answer[0].get('population_unprovided'):return None
 from app.models import NormalizedExtractionField,NormalizedExtractionResult
 from app.services.schedule_a_customer_rules import apply_missing_schedule_a_field_defaults
 result=NormalizedExtractionResult(provider='Complete annual-report population role',fields=[NormalizedExtractionField(field_name='1a. Name of Insurance Company',value=answer[0]['name'])])
 apply_missing_schedule_a_field_defaults(result)
 return next(f for f in result.fields if f.field_name.startswith('1e.'))


def annual_population_candidate(field):
 from app.models import DocumentType,ExtractedFieldStatus,FormType
 from app.services.schedule_a_source_verification import _reviewer_owned
 return (field.mapped_rule_key=='schedule_a_part_i_1e_persons_covered_end_of_policy_year'
     and field.source_document_type==DocumentType.SCHEDULE_A and field.form_type==FormType.SCHEDULE_A
     and not _reviewer_owned(field) and field.proposed_value in ('',field.value)
     and field.status in {ExtractedFieldStatus.MATCHED,ExtractedFieldStatus.LOW_CONFIDENCE}
     and str(field.value).strip() not in {'','0'})


def annual_population_updates(content,pages,fields):
 candidates=[f for f in fields if annual_population_candidate(f)]
 if not candidates or sum(f.mapped_rule_key=='schedule_a_part_i_1e_persons_covered_end_of_policy_year' for f in fields)!=1:return []
 source=_population_default(content,pages)
 if source is None:return []
 from app.models import ExtractedFieldStatus
 from app.services.schedule_a_benefit_identity import _checks
 updates=[]
 for field in candidates:
  replaced={'persons_covered','persons_covered_semantics','source_evidence','source_value_conflict','candidate_conflict'}
  checks=[v for v in field.validation_results if v.validator not in replaced]+_checks(source)
  blocked=any(v.status=='ERROR' for v in checks)
  updates.append((field,field.model_copy(update={'value':source.value,'proposed_value':'' if blocked else source.value,'source_text':source.source_text,'page':None,'confidence':1.0,'validation_results':checks,'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,'status_reason':field.status_reason if blocked else 'Complete original report explicitly directs the population to a separate census; applied the existing configured missing-value default, not a printed headcount.','updated_at':datetime.utcnow()},deep=True)))
 return updates


def reconcile_annual_population(result,content,pages):
 original=[f for f in result.fields if f.field_name.startswith('1e.')]
 if len(original)>1 or any(f.decision in {'EDITED','IGNORED','KEEP_CURRENT'} or any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I) for v in f.validation_results) for f in original):return
 from app.services.schedule_a_customer_rules import is_approved_missing_field_default
 if original and is_approved_missing_field_default(original[0]):return
 source=_population_default(content,pages)
 if source is None:return
 source.validation_results=[v for f in original for v in f.validation_results if v.validator not in {'persons_covered','persons_covered_semantics','source_evidence','source_value_conflict','candidate_conflict'}]
 raw=dict(result.raw or {})
 raw['annual_population_role_recovery']={'source_sha256':hashlib.sha256(content).hexdigest(),'previous_fields':[f.model_dump(mode='json') for f in original]}
 result.raw=raw
 result.fields=[f for f in result.fields if not f.field_name.startswith('1e.')]+[source]
