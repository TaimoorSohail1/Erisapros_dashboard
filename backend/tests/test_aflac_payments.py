from io import BytesIO
from decimal import Decimal
from datetime import datetime
from unittest.mock import patch
import asyncio,hashlib
import pytest
from test_parallel_packet import Canvas
from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
from app.services.schedule_a_aflac_payments import corroborated_aflac_payments


def document(fault=None,duplicate=False):
    output=BytesIO();c=Canvas(output)
    for y,line in [(750,'SCHEDULE A EARNINGS REPORT'),(730,'Group Number     Total Premium Collected     Group Covered Count'),
        (710,'NPS09            $4,616.69                     4'),(690,'Name of Insurance Carrier'),(675,'AFLAC'),
        (655,'PLAN YEAR 05/01/2025-04/30/2026')]:c.drawString(50,y,line)
    c.drawString(50,600,'Agent Address Block w/ Full Name')
    c.drawString(280,600,'Fees Paid' if fault=='swapped_columns' else 'Commissions Paid')
    c.drawString(440,600,'Commissions Paid' if fault=='swapped_columns' else 'Other' if fault=='unknown_column' else 'Fees Paid')
    top=575
    for i in range(2 if duplicate else 1):
        if fault!='no_recipient':
            c.drawString(50,top,'EXAMPLE BROKER LLC');c.drawString(50,top-14,'1 MAIN ST')
            if fault!='no_locality':c.drawString(50,top-28,'BOSTON, MA 02110')
        c.drawString(310,top-42,'$1,010.001' if fault=='precision' else '$1,010.00')
        if fault!='missing_fee':c.drawString(480,top-42,'$3.00')
        top-=85
    if fault!='no_totals':
        c.drawString(220,top-12,'Sum:');c.drawString(310,top-12,'$0.00' if fault=='totals' else '$2,020.00' if duplicate else '$1,010.00')
        c.drawString(480,top-12,'$6.00' if duplicate else '$3.00')
    if fault=='extra_money':c.drawString(50,top-45,'Additional payment $2.00')
    if fault=='bare_money':c.drawString(50,top-45,'Additional payment 2.00')
    if fault=='extra_text':c.drawString(50,top-45,'Another recipient not accounted for')
    c.showPage();c.save();return output.getvalue()


def read(content,**updates):
    pages=extract_pdf_layout_text_pages(content)
    coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':len(pages),'pages':_broker_page_coverage(pages),**updates}
    result=corroborated_aflac_payments(content,pages,coverage)
    return result,coverage


def test_complete_physical_columns_and_printed_totals_close_the_packet():
    from app.services.schedule_a_closed_source import proof_matches
    content=document();(rows,proof),coverage=read(content)
    assert proof is not None and len(rows)==1
    assert rows[0].name=='EXAMPLE BROKER LLC' and rows[0].commission_total=='1010.00' and rows[0].fee_total=='3.00'
    assert len(rows[0].payment_components)==2
    assert proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())
    assert coverage['source_group_number']=='NPS09' and coverage['physical_payment_cells']==4
    assert 'source_carrier_ein' not in coverage and 'source_policy_period' not in coverage


def test_repeated_physical_recipients_retain_both_payments():
    (rows,proof),_=read(document(duplicate=True))
    assert proof is not None and len(rows)==2
    assert sum(Decimal(r.commission_total) for r in rows)==Decimal('2020.00')
    assert len({p.component_id for r in rows for p in r.payment_components})==4


@pytest.mark.parametrize('fault',['swapped_columns','unknown_column','no_recipient','no_locality','precision','missing_fee','no_totals','totals','extra_money','bare_money','extra_text'])
def test_missing_unknown_or_unreconciled_source_roles_remain_unproved(fault):
    assert read(document(fault))[0]==([],None)


@pytest.mark.parametrize('gate',['native_words','physical_cells','recipient_read','hash','page_coverage'])
def test_every_independent_source_gate_is_required(gate):
    content=document()
    if gate=='hash':assert read(content,source_sha256='wrong')[0]==([],None)
    elif gate=='page_coverage':assert read(content,pages=[{'page':1,'readable':False}])[0]==([],None)
    elif gate=='physical_cells':
        with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=True),patch('pypdfium2.PdfTextPage.get_text_bounded',return_value='different source'):
            assert read(content)[0]==([],None)
    else:
        target='app.services.schedule_a_closed_source.native_source_words_agree' if gate=='native_words' else 'app.services.extractor.extract_aflac_broker_rows'
        with patch(target,return_value=False if gate=='native_words' else []):assert read(content)[0]==([],None)


def test_unavailable_native_pdf_is_not_a_roster_proof():
    from app.services.schedule_a_aflac_population import labelled_group_count
    text='SCHEDULE A EARNINGS REPORT AFLAC\nGroup Number Total Premium Collected Group Covered Count\nNPS09 $4,616.69 4\nPLAN YEAR 05/01/2025-04/30/2026'
    assert labelled_group_count([(1,text)])
    assert corroborated_aflac_payments(b'%PDF-unavailable',[(1,text)],{})==([],None)


def test_normal_stored_source_seam_replaces_stale_parser_rows_and_preserves_receipt():
    from app.models import Filing,FTWilliamsReview,ScheduleABrokerRow
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=document();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='original.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'original.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='STALE PARSER ROW',commission_total='1',fee_total='2')]))
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_receipt={
            'receipt_id':'prior-receipt','action':'SCHEDULE_A_UPDATED','verified_at':datetime(2025,1,1)},update_confirmed_count=2))
        before=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content),patch('app.services.ftwilliams.FTWilliamsService._post_xml',side_effect=AssertionError('No vendor transport')):
            saved,_=await verify_stored_schedule_a_source(repo,filing,[])
        assert saved.schedule_a_broker_roster.mode=='REPLACE'
        assert saved.schedule_a_broker_rows[0].name=='EXAMPLE BROKER LLC'
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==before
    asyncio.run(run())


def test_approved_broker_roster_is_not_replaced_by_new_source_recovery():
    from app.models import Filing,ScheduleABrokerRow,ScheduleABrokerRosterReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=document();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='original.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'original.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='CLIENT APPROVED BROKER',commission_total='1',fee_total='2')],
            schedule_a_broker_roster=ScheduleABrokerRosterReview(reviewer_confirmation={'reviewer':'test'})))
        before=[r.model_dump(mode='json') for r in filing.schedule_a_broker_rows]
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):saved,_=await verify_stored_schedule_a_source(repo,filing,[])
        assert [r.model_dump(mode='json') for r in saved.schedule_a_broker_rows]==before
        assert saved.schedule_a_broker_roster.reviewer_confirmation=={'reviewer':'test'}
    asyncio.run(run())


def test_group_role_is_recovered_but_complete_payments_do_not_approve_unclear_ein():
    from app.models import Filing,ExtractedField,FormType,DocumentType,ExtractedFieldStatus
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=document();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='original.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'original.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name=key,normalized_field_name=key,
            mapped_rule_key='schedule_a_part_i_'+key,value=value,source_document_type=DocumentType.SCHEDULE_A,form_type=FormType.SCHEDULE_A,
            status=ExtractedFieldStatus.LOW_CONFIDENCE,status_reason='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.')
            for key,value in [('1b_insurance_carrier_ein','52-0807803'),('1d_contract_policy_number','NPS09')]])
        before={f.id:f.model_dump(mode='json') for f in fields}
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert saved.schedule_a_broker_roster.mode=='REPLACE'
        ein=next(f for f in after if f.mapped_rule_key.endswith('1b_insurance_carrier_ein'))
        contract=next(f for f in after if f.mapped_rule_key.endswith('1d_contract_policy_number'))
        assert ein.model_dump(mode='json')==before[ein.id]
        assert contract.value=='NPS09' and contract.status==ExtractedFieldStatus.MATCHED
        assert 'Group Number' in contract.source_text
    asyncio.run(run())
