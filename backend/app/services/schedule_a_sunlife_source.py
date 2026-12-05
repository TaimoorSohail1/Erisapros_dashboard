"""Apply complete Sun Life source roles without approving human decisions.

Zero-payment packets preserve the current broker list. They never authorize
an empty replacement. Their source is rechecked before matching a destination;
positive or unknown current payments remain a genuine review decision.
"""
import asyncio
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import re

from app.models import (AuditLog,DocumentType,ExtractedFieldStatus,ExtractionValidationResult,
    FormType,NormalizedExtractionField,NormalizedExtractionResult,ScheduleABrokerRosterReview,SourceEvidence)
from app.services.schedule_a_sunlife_packet import read_sunlife_packet

LABELS={
    'schedule_a_part_i_1a_name_of_insurance_company':('1a. Name of Insurance Company','carrier'),
    'schedule_a_part_i_1b_insurance_carrier_ein':('1b. Insurance Carrier EIN','ein'),
    'schedule_a_part_i_1c_naic_code':('1c. NAIC Code','naic'),
    'schedule_a_part_i_1d_contract_policy_number':('1d. Contract/Policy Number','contract'),
    'schedule_a_part_i_1e_persons_covered_end_of_policy_year':('1e. Persons Covered (End of Policy Year)','count'),
    'schedule_a_part_i_1f_policy_year_beginning_date':('1f. Policy Year Beginning Date','start'),
    'schedule_a_part_i_1g_policy_year_ending_date':('1g. Policy Year Ending Date','end'),
    'schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier':('10a. Total premiums or subscription charges paid to carrier','premium'),
    'schedule_a_part_i_3b_amount_of_commissions':('3b. Amount of Commissions','commission'),
    'schedule_a_part_i_3c_amount_of_fees':('3c. Amount of Fees','fees'),
}
VALIDATOR='complete_sunlife_source_role'
SOURCE_CHECKS={'source_evidence','source_value_conflict','candidate_conflict',VALIDATOR}


def protected_roster(filing):
    return bool(getattr(filing.schedule_a_broker_roster,'reviewer_confirmation',None)
        or any(v.validator.startswith('reviewer_') and v.status=='PASS'
            for row in filing.schedule_a_broker_rows for v in row.validation_results))


def scalar_updates(fields,packet):
    from app.services.schedule_a_source_verification import _reviewer_owned
    from app.services.schedule_a_extraction_pipeline import _validate_field
    from app.services.schedule_a_benefit_identity import REPLACED
    updates=[]
    quote='Complete original policy/account '+packet.metadata['contract']+'; '+json.dumps(packet.metadata,sort_keys=True)
    for f in fields:
        if (f.mapped_rule_key not in LABELS or f.form_type!=FormType.SCHEDULE_A
                or f.source_document_type!=DocumentType.SCHEDULE_A or _reviewer_owned(f)
                or f.status in {ExtractedFieldStatus.EDITED,ExtractedFieldStatus.IGNORED}
                or f.proposed_value not in {'',f.value}
                or sum(v.mapped_rule_key==f.mapped_rule_key for v in fields)!=1):continue
        label,role=LABELS[f.mapped_rule_key];value=packet.metadata[role]
        native=NormalizedExtractionField(field_name=label,value=value,page=2,source_text=quote,confidence=.99,
            candidate_values=[value],evidence=[SourceEvidence(provider='Complete independent Sun Life packet roles',page=2,source_text=quote)])
        checks=_validate_field(native)
        if any(v.status=='ERROR' for v in checks):continue
        replaced=SOURCE_CHECKS|({v.validator for v in checks})
        if role in {'carrier','ein','naic','contract','count','start','end'}:replaced|=REPLACED
        if role in {'commission','fees'}:
            from app.services.schedule_a_broker_source_repair import PAYMENT_TOTAL_DEPENDENT_VALIDATORS
            replaced|=PAYMENT_TOTAL_DEPENDENT_VALIDATORS
        validations=[v for v in f.validation_results if v.validator not in replaced]+checks
        validations.append(ExtractionValidationResult(validator=VALIDATOR,status='PASS',normalized_value=json.dumps(
            {'source_sha256':packet.proof.source_sha256,'role':role,'value':value},sort_keys=True),
            reason='Every original packet word and typed source cell was independently checked; payment components and historical bonus-period notes are retained.'))
        blocked=any(v.status=='ERROR' for v in validations)
        after=f.model_copy(update={'value':value,'proposed_value':'' if blocked else value,'source_text':quote,
            'page':2,'confidence':.99,'validation_results':validations,
            'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason':f.status_reason if blocked else 'Labelled policy role verified against the complete original Sun Life packet.'},deep=True)
        if f.model_dump(exclude={'updated_at'})!=after.model_dump(exclude={'updated_at'}):
            after.updated_at=datetime.utcnow();updates.append((f,after))
    return updates


def zero_binding(packet):
    return {'source_sha256':packet.proof.source_sha256,'coverage_sha256':packet.proof.coverage_sha256,
        'contract':packet.metadata['contract'],'carrier_ein':packet.metadata['ein'],'version':1}


async def verify_sunlife_source(repo,filing,fields,packet):
    from app.services.schedule_a_broker_roster import attest_source_broker_roster,source_roster_review
    from app.services.schedule_a_broker_source_repair import set_corroborated_totals
    updates=scalar_updates(fields,packet);values={}
    if not protected_roster(filing):
        if packet.rows:
            result=NormalizedExtractionResult(provider='Complete original Sun Life source',fields=[],
                schedule_a_broker_rows=packet.rows,raw={'independent_source_page_coverage':packet.coverage})
            set_corroborated_totals(result,packet.rows,corroboration='complete native and independent glyph/cell reads; bonuses and additional payments are classified fee sums, with their original period notes')
            attest_source_broker_roster(result,packet.rows,packet.proof.source_sha256,native_proof=packet.proof)
            checked=source_roster_review(packet.rows,result.schedule_a_broker_roster)
            if checked.mode!='REPLACE':return filing,fields
            values={'schedule_a_broker_rows':packet.rows,'schedule_a_broker_roster':checked,'schedule_a_zero_payment_source':None}
        else:
            # No fabricated payee and no empty replacement permission. The
            # destination guard will preserve only already-zero current payments.
            values={'schedule_a_broker_rows':[],'schedule_a_broker_roster':None,
                'schedule_a_zero_payment_source':zero_binding(packet)}
        values={k:v for k,v in values.items() if getattr(filing,k,None)!=v}
    if not updates and not values:return filing,fields
    saved=await repo.save_source_verification(filing,updates,values)
    if not saved:return (await repo.get_filing(filing.id)) or filing,await repo.list_fields(filing.id)
    await repo.add_audit(AuditLog(filing_id=filing.id,event='stored_sunlife_packet_verified',
        message='Complete original Sun Life packet verified without reupload or manual approval; zero-payment sources preserve current brokers.',
        details={'source_sha256':packet.proof.source_sha256,'source_zero_named_payments':not packet.rows,
            'recovered_rule_keys':[f.mapped_rule_key for f,_ in updates],'broker_count':len(packet.rows)}))
    by_id={f.id:after for f,after in updates}
    return saved,[by_id.get(f.id,f) for f in fields]


async def zero_payment_destination_review(filing,fields,records,sequence,*,create_new,current_complete,fallback):
    """A successful result is a field-only review, never a broker replacement."""
    binding=filing.schedule_a_zero_payment_source
    if not binding or protected_roster(filing):return fallback
    def hold(reason):
        return ScheduleABrokerRosterReview(mode='PRESERVE',state='NEEDS_REVIEW',source_sha256=binding.get('source_sha256'),
            reasons=[reason],destination_ready=False,destination_reason=reason)
    if filing.schedule_a_broker_rows:return hold('The zero-payment source no longer agrees with the stored recipient list.')
    if current_complete is not True:return hold('Refresh complete current FT Williams data before preserving the zero-payment broker list.')
    documents=[d for d in filing.package_documents if d.get('document_type')=='SCHEDULE_A']
    if len(documents)!=1 or documents[0].get('source_sha256')!=binding.get('source_sha256'):
        return hold('The zero-payment proof no longer matches the original source document.')
    try:
        from app.services.storage import StorageService
        from app.services.extractor import extract_pdf_layout_text_pages
        d=documents[0]
        content=await asyncio.to_thread(StorageService().load_pdf,d['s3_key'],d.get('s3_bucket') or filing.s3_bucket,d.get('storage_path'))
        if hashlib.sha256(content).hexdigest()!=binding['source_sha256']:return hold('The original zero-payment source has changed.')
        packet=await asyncio.to_thread(read_sunlife_packet,content,await asyncio.to_thread(extract_pdf_layout_text_pages,content))
        if not packet or packet.rows or zero_binding(packet)!=binding:return hold('The complete zero-payment source could not be independently reverified.')
    except Exception:
        # Optional storage/decoder failures must fail closed as a review hold,
        # rather than break ordinary review or authorize an empty replacement.
        return hold('The original zero-payment source is unavailable for verification.')
    normalize=lambda value:re.sub(r'[^a-z0-9]','',str(value or '').lower())
    for role,key in [('contract','schedule_a_part_i_1d_contract_policy_number'),('ein','schedule_a_part_i_1b_insurance_carrier_ein')]:
        values=[f.value for f in fields if f.mapped_rule_key==key]
        if len(values)!=1 or normalize(values[0])!=normalize(packet.metadata[role]):
            return hold('The reviewed policy identity differs from the verified zero-payment source.')
    if create_new:return None
    selected=[r for r in records if str(r.get('ftw_seq_no') or '')==str(sequence or '')]
    if len(selected)!=1:return hold('Select one confirmed Schedule A destination for the zero-payment source.')
    from app.services.schedule_a_broker_matching import current_schedule_a_broker_rows,_current_broker_row
    from app.services.schedule_a_broker_roster import _money
    for tag,value in (selected[0].get('query_results') or {}).items():
        if str(tag).casefold() in {'insbrokercommtotamt','insbrokerfeestotamt'} and str(value or '').strip():
            if _money(value) is None or Decimal(_money(value))!=0:
                return hold('The source has no named broker payments, but current FT Williams category totals differ or are unclear. Current brokers are preserved.')
    for current in current_schedule_a_broker_rows(selected[0]):
        if any(str(value or '').strip() and not re.fullmatch(
                r'(?:Name|AddressLine1|AddressLine2|City|State|ProvinceOrState|ZipCode|PostalCode|CommPdAmt|FeesPdAmt|FeesPdText|Code|ForeignAddy)(?:XX|\d{1,2})',str(tag))
                for tag,value in current.items()):
            return hold('Current FT Williams contains an unrecognized broker field; confirm the zero-payment comparison.')
        row=_current_broker_row(current)
        if any(_money(value) is None or Decimal(_money(value))!=0 for value in [row.commission_total,row.fee_total]):
            return hold('The source has no named broker payments, but current FT Williams broker payments are positive or unknown. Confirm the difference; current brokers are preserved.')
    return None
