import asyncio
from copy import deepcopy
import hashlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.models import (DocumentType,ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,
    Filing,FormType,ScheduleABrokerRosterReview,ScheduleABrokerRow)
from app.repositories import MemoryRepository
from app.services.schedule_a_sunlife_packet import primary_values,premium_values,recipient_values,SunLifePacket
from app.services.schedule_a_sunlife_source import scalar_updates,verify_sunlife_source,zero_binding,zero_payment_destination_review


def grids():
    account=[['Name','Policy/Account Number','Date'],['EMPLOYER INC\n1 MAIN ST\nBoston, MA 02110','123456','05/07/2026']]
    main=[['Name of insurance carrier','EIN (Insurance Carrier)','NAIC code','Policy or Contract Year',None],
        [None,None,None,'From','To'],['Sun Life Assurance Company of Canada','38-1082080','80802','03/01/2025','02/28/2026'],
        ['Contract or identification number','SEE ABOVE #','Approximate number of persons covered at end of policy or contract year',None,'10'],
        ['Insurance fees and commissions paid to agents, brokers, and other persons:\nTotal Amount of commissions paid\n$15.00',None,None,None,'']]
    comments=('Comments: Premiums/Fees for the time period shown above. '
        '1 Bonus paid to producer for period 01/01/2024 to 12/31/2024 '
        '2 Bonus has been pro-rated based on the premium. '
        '3 Base Commissions paid to producer during the time period shown above. '
        'Any questions in regards to commissions, bonus or awards should be directed to your producer.')
    premium=[['Total Premium received 03/01/2025 to 02/28/2026','Type of Benefit','Gross Premium',''],
        [None,'Life','$100.00',None],[None,'Total','$100.00',None],[comments,None,None,None],
        ['Pursuant to 29 CFR 2520.103-5(c), Sun Life Assurance Company of Canada certifies that the statements above are complete and accurate.',None,None,None],
        ['The information reported above is for informational purposes only. It is not to be relied upon for amounts that may be due and owing with respect to the Policy.',None,None,None],
        ['If you have questions regarding your filing obligations, please consult with your legal and/or tax advisor.',None,None,None]]
    return account,main,premium


def recipients(main):
    name='Name and address of the agents,\nbrokers or other persons to whom\ncommissions or fees paid\nNAMED BROKER INC\n1 MAIN ST\nBoston, MA 02110'
    main += [[name,'Bonuses and additional payments paid 2',None,None,'Organization Code 3'],
        [None,'Type of Benefit','Bonus Amount 1','Additional Payments',None],
        [None,'Life','$7.00','$2.00',None],
        [name.replace('Boston,','Boston ,'),'Amount of commissions paid Type of Benefit Base Commission 3 Life $15.00',None,None,'Organization Code 3']]
    return [(8,[['Type of Benefit','Base Commission 3'],['Life','$15.00']],'Type of Benefit Base Commission 3 Life $15.00')]


def test_repeat_recipient_combines_distinct_physical_cells_and_preserves_bonus_period():
    account,main,premium=grids();nested=recipients(main)
    metadata=primary_values(account,main);amount,notes=premium_values(premium,metadata)
    rows=recipient_values(main,nested,notes)
    assert amount=='100.00' and len(rows)==1
    assert (rows[0].commission_total,rows[0].fee_total)==('15.00','9.00')
    assert len({p.component_id for p in rows[0].payment_components})==3
    assert any('01/01/2024' in p.source_text for p in rows[0].payment_components)


@pytest.mark.parametrize('fault',['extra_comment','wrong_premium_total','different_period','bonus_period_reversed','unknown_benefit'])
def test_incomplete_or_competing_premium_roles_hold(fault):
    account,main,premium=grids();metadata=primary_values(account,main)
    if fault=='extra_comment':premium[3][0]+=' Additional fees $20'
    if fault=='wrong_premium_total':premium[2][2]='$101.00'
    if fault=='different_period':premium[0][0]=premium[0][0].replace('03/01','01/01')
    if fault=='bonus_period_reversed':premium[3][0]=premium[3][0].replace('01/01/2024 to 12/31/2024','12/31/2024 to 01/01/2024')
    if fault=='unknown_benefit':premium[1][1]='Unallocated extra amount'
    with pytest.raises(ValueError):premium_values(premium,metadata)


@pytest.mark.parametrize('fault',['missing_grid','unknown_cell','missing_bonus_header','missing_bonus_rows','unbound_footnote'])
def test_unowned_or_unclassified_payments_hold(fault):
    account,main,premium=grids();nested=recipients(main)
    _,notes=premium_values(premium,primary_values(account,main))
    if fault=='missing_grid':nested=[]
    if fault=='unknown_cell':main[7][0]='Extra recipient $20'
    if fault=='missing_bonus_header':main[6]=[None,None,None,None,None]
    if fault=='missing_bonus_rows':main[7]=[None,None,None,None,None]
    if fault=='unbound_footnote':notes['base']['number']='4'
    with pytest.raises(ValueError):recipient_values(main,nested,notes)


def zero_case():
    content=b'original source bytes';sha=hashlib.sha256(content).hexdigest()
    metadata=dict(contract='123456',ein='38-1082080',carrier='Sun Life Assurance Company of Canada',naic='80802',
        count='10',start='03/01/2025',end='02/28/2026',premium='100.00',commission='0.00',fees='0.00')
    packet=SunLifePacket(metadata,[],{},SimpleNamespace(source_sha256=sha,coverage_sha256='b'*64))
    filing=Filing(id='filing',file_name='original.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
        package_documents=[dict(document_type='SCHEDULE_A',source_sha256=sha,s3_key='original',file_name='original.pdf')],
        schedule_a_zero_payment_source=zero_binding(packet))
    fields=[ExtractedField(id='contract',filing_id=filing.id,source_field_name='Contract',normalized_field_name='Contract',value='123456',proposed_value='123456',
        mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A),
        ExtractedField(id='ein',filing_id=filing.id,source_field_name='EIN',normalized_field_name='EIN',value='38-1082080',proposed_value='38-1082080',
        mapped_rule_key='schedule_a_part_i_1b_insurance_carrier_ein',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A)]
    return content,packet,filing,fields


@pytest.mark.parametrize('fault',[None,'positive_current','unknown_current','incomplete_query','changed_source','unverified_source','different_policy','missing_target','unknown_vendor_field','storage_unavailable','positive_header'])
def test_zero_source_preserves_only_verified_zero_current_payments(fault):
    content,packet,filing,fields=zero_case()
    records=[{'ftw_seq_no':'1','query_subparts':{'Broker':[{'NameXX':'CURRENT BROKER','CommPdAmtXX':'0','FeesPdAmtXX':'0'}]}}]
    original=deepcopy(records)
    if fault=='positive_current':records[0]['query_subparts']['Broker'][0]['FeesPdAmtXX']='20'
    if fault=='unknown_current':records[0]['query_subparts']['Broker'][0]['FeesPdAmtXX']=''
    if fault=='different_policy':fields[0].value='OTHER'
    if fault=='missing_target':records=[]
    if fault=='unknown_vendor_field':records[0]['query_subparts']['Broker'][0]['NewPaymentXX']='25'
    if fault=='positive_header':records[0]['query_results']={'InsBrokerFeesTotAmt':'25'}
    before=deepcopy(records)
    with patch('app.services.storage.StorageService.load_pdf',side_effect=RuntimeError('storage unavailable') if fault=='storage_unavailable' else None,return_value=b'changed' if fault=='changed_source' else content),\
         patch('app.services.extractor.extract_pdf_layout_text_pages',return_value=[(1,'source')]),\
         patch('app.services.schedule_a_sunlife_source.read_sunlife_packet',return_value=None if fault=='unverified_source' else packet):
        result=asyncio.run(zero_payment_destination_review(filing,fields,records,'1',create_new=False,
            current_complete=fault!='incomplete_query',fallback=None))
    assert records==before
    if fault is None:assert result is None and records==original
    else:assert result.mode=='PRESERVE' and result.state=='NEEDS_REVIEW'


def test_source_recovery_keeps_human_fields_and_unrelated_source_errors():
    _,packet,_,fields=zero_case()
    fields[0].status=ExtractedFieldStatus.EDITED;fields[0].value='MANUAL'
    fields[1].validation_results=[ExtractionValidationResult(validator='unrelated_check',status='ERROR',reason='Real uncertainty')]
    updates=scalar_updates(fields,packet)
    assert len(updates)==1 and updates[0][0].id=='ein'
    assert updates[0][1].status==ExtractedFieldStatus.LOW_CONFIDENCE and updates[0][1].proposed_value==''
    assert any(v.validator=='unrelated_check' for v in updates[0][1].validation_results)


def test_zero_recovery_records_source_binding_without_empty_replacement_permission():
    async def run():
        _,packet,filing,fields=zero_case();repo=MemoryRepository()
        filing.schedule_a_zero_payment_source=None
        filing.schedule_a_broker_rows=[ScheduleABrokerRow(name='Old hallucinated broker',commission_total='0',fee_total='0')]
        repo.filings[filing.id]=filing;repo.fields.update({f.id:f for f in fields})
        before=deepcopy(filing.package_documents)
        saved,_=await verify_sunlife_source(repo,filing,fields,packet)
        assert saved.schedule_a_zero_payment_source==zero_binding(packet)
        assert saved.schedule_a_broker_rows==[] and saved.schedule_a_broker_roster is None
        assert saved.package_documents==before
    asyncio.run(run())


def test_manual_broker_confirmation_survives_zero_source_recheck():
    async def run():
        _,packet,filing,fields=zero_case();repo=MemoryRepository()
        filing.schedule_a_broker_roster=ScheduleABrokerRosterReview(reviewer_confirmation={'human':'kept'})
        filing.schedule_a_broker_rows=[ScheduleABrokerRow(name='CONFIRMED BROKER',commission_total='1',fee_total='2')]
        repo.filings[filing.id]=filing;repo.fields.update({f.id:f for f in fields})
        before=deepcopy(filing.schedule_a_broker_rows)
        saved,_=await verify_sunlife_source(repo,filing,fields,packet)
        assert saved.schedule_a_broker_rows==before and saved.schedule_a_broker_roster.reviewer_confirmation=={'human':'kept'}
    asyncio.run(run())
