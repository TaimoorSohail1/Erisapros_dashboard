"""Complete hash-bound optical packets must prove identity and every payment."""
import asyncio
import hashlib
from io import BytesIO
from unittest.mock import patch
import pytest
from test_guardian_portal_payments import PAGES


def scan():
    from PIL import Image
    image=Image.new('RGB',(40,40),'white');out=BytesIO()
    image.save(out,format='PDF',save_all=True,append_images=[image,image])
    return out.getvalue()


def packets(content):
    digest=hashlib.sha256(content).hexdigest()
    return [{'source_sha256':digest,'psm':mode,'page':page,
        'text':text.replace('Fees\nTotal fees','Fees aA\nTotal fees')+'\n'
            +'https:/('+ 'www.guardiananytime.com/reportsapp/employer/reports/a5500 '+str(page)+'/3'}
        for mode in (4,6) for page,text in PAGES]


@pytest.mark.parametrize('cached_mode',[None,6])
@pytest.mark.parametrize('identity_problem',[None,'contract','ein'])
def test_stored_scanned_guardian_recovers_complete_roster_and_upgrades_a_single_cached_read(cached_mode,identity_problem):
    from app.models import Filing,ExtractedField,FormType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=scan();repo=MemoryRepository();source=packets(content)
        filing=await repo.create_filing(Filing(file_name='guardian-scan.pdf',content_type='application/pdf',file_size=len(content),
            s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'guardian-scan.pdf',
            's3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name=label,normalized_field_name=key,
            mapped_rule_key=key,value=value,form_type=FormType.SCHEDULE_A) for label,key,value in [
            ('Contract','schedule_a_part_i_1d_contract_policy_number','00123456'),
            ('EIN','schedule_a_part_i_1b_insurance_carrier_ein','13-5123390')]])
        if identity_problem=='contract':fields[0].value='OTHER-CONTRACT'
        elif identity_problem=='ein':fields[1].value='99-9999999'
        async def evidence(*args):return {'document_worksheet_summaries':[],'extraction_stages':[],
            'local_ocr_source_reads':[{**r,'text':r['text'].replace('to be reported','to be\nreported')}
                for r in source if r['psm']==cached_mode]}
        repo.source_verification_evidence=evidence
        def optical(data,*,source_reads):
            assert data==content;source_reads.extend(source)
            return [(r['page'],r['text']) for r in source if r['psm']==4]
        before=[f.model_dump(mode='json') for f in fields]
        with patch('app.services.storage.StorageService.load_pdf',return_value=content), \
                patch('app.services.extractor.extract_image_only_pdf_ocr_pages',side_effect=optical) as reader:
            saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        if identity_problem:
            assert saved.schedule_a_broker_roster is None or saved.schedule_a_broker_roster.mode!='REPLACE'
        else:
            assert saved.schedule_a_broker_roster is not None and saved.schedule_a_broker_roster.mode=='REPLACE'
            assert saved.schedule_a_broker_roster.reviewer_confirmation is None
            assert sorted((r.name,r.commission_total,r.fee_total) for r in saved.schedule_a_broker_rows)==[
                ('ALPHA ADVISORY INC','100.00','0.00'),('BETA BROKER LLC','200.00','0.00'),('GAMMA SERVICES INC','0.00','30.00')]
        assert reader.call_count==1
        assert [f.model_dump(mode='json') for f in after]==before
        assert saved.package_documents==filing.package_documents
    asyncio.run(run())


@pytest.mark.parametrize('problem',['missing_page','missing_mode','duplicate_page','wrong_hash','empty_page',
    'contract','ein','naic','period','recipient','address','same_total_different_cells','extra_payment','extra_recipient'])
def test_scanned_guardian_never_certifies_incomplete_or_disagreeing_source_reads(problem):
    from app.services.schedule_a_guardian_portal import corroborated_scanned_guardian_portal
    content=scan();reads=packets(content);other=reads[3]
    if problem=='missing_page':reads.pop()
    elif problem=='missing_mode':reads=reads[:3]
    elif problem=='duplicate_page':reads.append(dict(other))
    elif problem=='wrong_hash':other['source_sha256']='0'*64
    elif problem=='empty_page':reads[-1]['text']=''
    elif problem=='contract':other['text']=other['text'].replace('00123456','00123457')
    elif problem=='ein':other['text']=other['text'].replace('13-5123390','13-5123391')
    elif problem=='naic':other['text']=other['text'].replace('64246','64247')
    elif problem=='period':other['text']=other['text'].replace('02/28/2026','03/01/2026')
    elif problem=='recipient':
        for read in reads[3:]:read['text']=read['text'].replace('ALPHA ADVISORY INC','OTHER ADVISORY INC')
    elif problem=='address':other['text']=other['text'].replace('50 EXAMPLE ROAD','51 EXAMPLE ROAD')
    elif problem=='same_total_different_cells':reads[4]['text']=reads[4]['text'].replace('$75.00','$74.00').replace('$125.00','$126.00')
    elif problem=='extra_payment':reads[-1]['text']+='\nUnassigned bonus $9.00'
    else:reads[-1]['text']+='\nOTHER RECIPIENT'
    assert corroborated_scanned_guardian_portal(content,reads) is None


def test_complete_scanned_guardian_proof_binds_identity_and_physical_payment_components():
    from app.services.schedule_a_guardian_portal import corroborated_scanned_guardian_portal
    from app.services.schedule_a_closed_source import proof_matches
    content=scan();answer=corroborated_scanned_guardian_portal(content,packets(content))
    assert answer is not None
    _,rows,coverage,proof=answer
    assert coverage['source_contract']=='00123456' and coverage['source_carrier_ein']=='13-5123390'
    assert coverage['source_policy_period']==['03/01/2025','02/28/2026']
    assert coverage['source_read_modes']==[4,6] and sum(len(r.payment_components) for r in rows)==4
    assert proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())


@pytest.mark.parametrize('classification_only',[False,True])
def test_guardian_portal_ocr_requests_a_second_complete_mode_only_for_full_extraction(monkeypatch,classification_only):
    from pathlib import Path
    import re
    from types import SimpleNamespace
    from app.services import extractor
    monkeypatch.setattr(extractor.shutil,'which',lambda name:name)
    calls=[]
    def run(command,**kwargs):
        if command[0]=='pdftoppm':
            for page,_ in PAGES:Path(command[-1]+'-'+str(page)+'.jpg').write_bytes(b'raster fixture')
            return SimpleNamespace(stdout='')
        mode=int(command[-1]);page=int(re.search(r'page-(\d+)\.jpg',command[1])[1])
        calls.append((page,mode))
        return SimpleNamespace(stdout=dict(PAGES)[page].replace('figure represents','figure\nrepresents'))
    monkeypatch.setattr(extractor.subprocess,'run',run)
    reads=[]
    pages=extractor.extract_image_only_pdf_ocr_pages(b'original-fixture',source_reads=reads,classification_only=classification_only)
    assert len(pages)==3 and {r['source_sha256'] for r in reads}=={hashlib.sha256(b'original-fixture').hexdigest()}
    assert set(calls)=={(page,mode) for page in (1,2,3) for mode in ((6,) if classification_only else (6,4))}


@pytest.mark.parametrize('roster_confirmed',[False,True])
def test_scanned_guardian_source_recovery_preserves_reviewer_brokers_and_receipts(roster_confirmed):
    from app.models import Filing,ScheduleABrokerRow,ScheduleABrokerRosterReview,ExtractionValidationResult,FTWilliamsReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=scan();repo=MemoryRepository()
        chosen=ScheduleABrokerRow(name='REVIEWER CHOSEN RECIPIENT',commission_total='42.00',fee_total='7.00',source_page=1,
            validation_results=[ExtractionValidationResult(validator='reviewer_broker_identity_confirmation',status='PASS',
                normalized_value='reviewed-source',reason='Reviewer confirmed this recipient')])
        filing=await repo.create_filing(Filing(file_name='guardian-scan.pdf',content_type='application/pdf',file_size=len(content),
            s3_key='original',package_documents=[{'file_name':'guardian-scan.pdf','document_type':'SCHEDULE_A',
                's3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}],schedule_a_broker_rows=[chosen],
            schedule_a_broker_roster=ScheduleABrokerRosterReview(reviewer_confirmation={'reviewer':'qa'} if roster_confirmed else None)))
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_confirmed_count=4,update_attempted_count=4))
        before=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content), \
                patch('app.services.extractor.extract_image_only_pdf_ocr_pages',side_effect=AssertionError('Do not reread reviewer-owned roster')):
            saved,_=await verify_stored_schedule_a_source(repo,filing,[])
        assert [(r.name,r.commission_total,r.fee_total) for r in saved.schedule_a_broker_rows]==[(chosen.name,chosen.commission_total,chosen.fee_total)]
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==before
        assert saved.package_documents==filing.package_documents
    asyncio.run(run())


@pytest.mark.parametrize('approval',['status_reason','validation'])
def test_source_payment_recovery_does_not_overwrite_a_client_approved_scalar(approval):
    from app.models import Filing,ExtractedField,ExtractedFieldStatus,FormType,ExtractionValidationResult
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=scan();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='guardian-scan.pdf',content_type='application/pdf',file_size=len(content),
            s3_key='original',package_documents=[{'file_name':'guardian-scan.pdf','document_type':'SCHEDULE_A',
                's3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name=label,normalized_field_name=key,
            mapped_rule_key=key,mapped_label=label,value=value,proposed_value=value,form_type=FormType.SCHEDULE_A,
            status=ExtractedFieldStatus.MATCHED) for label,key,value in [
            ('Contract','schedule_a_part_i_1d_contract_policy_number','00123456'),
            ('EIN','schedule_a_part_i_1b_insurance_carrier_ein','13-5123390'),
            ('3c. Amount of Fees','schedule_a_part_i_3c_amount_of_fees','17.00')]])
        chosen=fields[-1]
        if approval=='status_reason':chosen.status_reason='Client-approved fee amount.'
        else:chosen.validation_results=[ExtractionValidationResult(validator='amount',status='PASS',reason='The client approved this amount.')]
        before=chosen.model_dump(mode='json')
        async def evidence(*args):return {'document_worksheet_summaries':[],'extraction_stages':[],'local_ocr_source_reads':packets(content)}
        repo.source_verification_evidence=evidence
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            _,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert next(f for f in after if f.id==chosen.id).model_dump(mode='json')==before
    asyncio.run(run())
