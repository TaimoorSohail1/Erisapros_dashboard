import copy
import pytest
from app.services.schedule_a_metlife_native_packet import PUBLIC,front_roles,cover_roles,identity_blocks,category_grid


def front():
    return PUBLIC['front'].format(YEAR='2025',FROM='04/01/2025',TO='03/31/2026',SPONSOR='EXAMPLE EMPLOYER LLC',
        CARRIER='METROPOLITAN LIFE INSURANCE COMPANY METROPOLITAN LIFE INSURANCE COMPANY',COMMISSION='2,455',FEES='896')


def metadata():return ['13-5581829','65978','POLICY001','527','04/01/2025','03/31/2026']


def test_primary_roles_and_both_printed_totals_are_preserved():
    value=front_roles(front(),metadata())
    assert value['canonical']==PUBLIC['front'] and value['totals']==(2455,896)
    assert value['sponsor']=='EXAMPLE EMPLOYER LLC' and value['contract']=='POLICY001'


@pytest.mark.parametrize('fault',['wrong_date','wrong_carrier','missing_fees','duplicate_total','inconsistent_year'])
def test_ambiguous_primary_roles_fail_closed(fault):
    text=front()
    if fault=='wrong_date':text=text.replace('03/31/2026','03/31/2025')
    if fault=='wrong_carrier':text=text.replace('METROPOLITAN LIFE INSURANCE COMPANY','UNKNOWN INSURER',1)
    if fault=='missing_fees':text=text.replace('Total fees paid/amount: 896','')
    if fault=='duplicate_total':text+=' Total Amount of commissions paid: 99 Total fees paid/amount: 10'
    if fault=='inconsistent_year':text=text.replace('For calendar plan year 2025','For calendar plan year 2024')
    with pytest.raises(ValueError):front_roles(text,metadata())


def cover():
    prefix='Metropolitan Life Insurance Company Sales & Broker Compensation Services 501 U.S. Highway 22, 2nd Floor - West Bridgewater, NJ 08807 Date: 09/07/2026 Attention: EXAMPLE PERSON Customer Name: EXAMPLE EMPLOYER LLC Address Line 1: 100 MAIN ST Address Line 2: City: BOSTON State: MA Zip Code: 02110 '
    contact=PUBLIC['contact']+' MetLife Account Representative Name : EXAMPLE PERSON Phone Number : +1 (630)978-5907 or 800-ASK-4-MET and MetLife will assist you in obtaining this information. MetLife appreciates your business.'
    return prefix+PUBLIC['cover'],contact


def test_public_boilerplate_is_separate_from_customer_and_contact_roles():
    assert cover_roles(*cover(),'EXAMPLE EMPLOYER LLC')==(PUBLIC['cover'],PUBLIC['contact'])


@pytest.mark.parametrize('fault',['wrong_customer','bad_date','payment_contact','missing_contact'])
def test_unknown_cover_metadata_is_not_payment_evidence(fault):
    a,b=cover()
    if fault=='wrong_customer':a=a.replace('EXAMPLE EMPLOYER LLC','OTHER EMPLOYER')
    if fault=='bad_date':a=a.replace('09/07/2026','09/31/2026')
    if fault=='payment_contact':b=b.replace('Name : EXAMPLE PERSON','Name : EXAMPLE PERSON $100 fee')
    if fault=='missing_contact':b=b.replace('Phone Number :','Number :')
    with pytest.raises(ValueError):cover_roles(a,b,'EXAMPLE EMPLOYER LLC')


def identities():
    caption='Name and address of the agents, brokers or other persons to whom commissions or fees were paid'
    return ''.join(caption+' Name: '+name+' Address Line 1: 160 FEDERAL ST FL 4 Address Line 2: City: BOSTON State: MA Organization Zip Code: 02110-1700 03 code: ' for name in ['RSC INS BROKERAGE INC','RSC INSURANCE BROKERAGE INC']).rstrip()


def test_distinct_physical_names_are_not_merged_and_org_code_is_normalized():
    values=identity_blocks(identities())
    assert len(values)==2 and values[0][0]!=values[1][0] and values[0][-1]==values[1][-1]=='3'


@pytest.mark.parametrize('text',['extra payment 99 ', 'missing name '])
def test_unassigned_identity_content_stays_held(text):
    with pytest.raises(ValueError):identity_blocks(text+identities())


def fee_grid():
    return [['Fees Paid',None,None],['Coverage','Amount','Purpose'],['LIFE','776','Supplemental\nCompensation'],['AD&D','120','Supplemental\nCompensation'],['','896','Sub Total']]


def test_fee_continuation_is_preserved_and_reconciled_exactly():
    from app.services.broker_payment_policy import payment_category
    original=fee_grid();before=copy.deepcopy(original);total,components=category_grid(original,'Fees Paid',5,4)
    assert total==896 and [c.amount for c in components]==['776.00','120.00']
    assert all(payment_category(c.source_label)=='FEE' for c in components) and original==before
    assert len({c.component_id for c in components})==2


@pytest.mark.parametrize('fault',['missing_detail','wrong_subtotal','wrong_category','unassigned_column','mixed_purpose','unknown_coverage','fractional_cent'])
def test_ambiguous_payment_grids_remain_held(fault):
    grid=fee_grid()
    if fault=='missing_detail':grid.pop(3)
    if fault=='wrong_subtotal':grid[-1][1]='900'
    if fault=='wrong_category':grid[0][0]='Commissions Paid'
    if fault=='unassigned_column':grid[2].append('99')
    if fault=='mixed_purpose':grid[2][2]='Commissions and Fees'
    if fault=='unknown_coverage':grid[2][0]='Other contract'
    if fault=='fractional_cent':grid[2][1]='776.001'
    with pytest.raises(ValueError):category_grid(grid,'Fees Paid',5,4)


def test_zero_category_requires_an_explicit_zero_subtotal():
    total,parts=category_grid([['Fees Paid',None,None],['Coverage','Amount','Purpose'],['','0','Sub Total']],'Fees Paid',5,2)
    assert total==0 and parts==[]


def test_payment_purpose_cannot_silently_move_between_physical_categories():
    grid=fee_grid();grid[0][0]='Commissions Paid'
    with pytest.raises(ValueError):category_grid(grid,'Commissions Paid',5,4)


@pytest.mark.parametrize('extra',[' Unassigned fee 99',' Another insurer disclosure'])
def test_unknown_public_continuation_is_retained_for_packet_rejection(extra):
    value=front_roles(front().replace('1. Coverage','1. Coverage'+extra),metadata())
    assert value['canonical']!=PUBLIC['front']
