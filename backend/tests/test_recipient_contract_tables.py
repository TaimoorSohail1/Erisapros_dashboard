"""Payment roles must stay attached to their own recipient block."""
from app.services.schedule_a_recipient_contract_tables import text_rows, table_rows

SOURCE='''Schedule A commission information
Contract
Identification Name and Address of Recipient of Commissions
000ID1       ALPHA ADVISORY INC
             Group Insurance Coverage(s)
             For Above Contract              Commissions Paid
             Dental                           36.55
             Total For Contract:              36.55
Contract
Identification Name and Address of Recipient of Commissions
000ID2       BETA BROKER LLC
             50 EXAMPLE ROAD BELMONT MA 02478
             Group Insurance Coverage(s)
             For Above Contract              Commissions Paid
             Dental                           1,992.14
             Total For Contract:              1,992.14
             Total Commissions Paid On Plan:   2,028.69
Contract
Identification Name of Recipient of Fees      Amount
000F1        BETA BROKER LLC                   $153.46
             Total Fees Paid                  $153.46
'''

TABLES=[
    [['Contract Identification','Name and Address of Recipient of Commissions',None,None],
     ['000ID1','ALPHA ADVISORY INC',None,None],
     ['', 'Group Insurance Coverage(s) For Above Contract','Commissions Paid',''],
     ['', 'Dental','36.55',''],['','Total For Contract:','36.55','']],
    [['Contract Identification',None,'Name and Address of Recipient of Commissions',None,None],
     ['000ID2',None,'BETA BROKER LLC\n50 EXAMPLE ROAD BELMONT MA 02478',None,None],
     ['',None,'Group Insurance Coverage(s) For Above Contract','Commissions Paid',''],
     ['',None,'Dental','1,992.14',''],['',None,'Total For Contract:','1,992.14',''],
     [None,'Total Commissions Paid On Plan:',None,'2,028.69',None]],
    [['Contract Identification','Name of Recipient of Fees','Amount'],
     ['000F1','BETA BROKER LLC','$153.46'],['','Total Fees Paid','$153.46']]]


def summary(rows):
    return sorted((r.name,r.commission_total,r.fee_total) for r in rows)


def test_layout_text_and_physical_table_cells_preserve_recipient_payment_roles():
    native=text_rows([(2,SOURCE)])
    physical=table_rows([(2,TABLES)])
    expected=[('ALPHA ADVISORY INC','36.55','0.00'),('BETA BROKER LLC','1992.14','153.46')]
    assert summary(native)==expected
    assert summary(physical)==expected
    assert next(r for r in native if r.name=='BETA BROKER LLC').address_line_1.startswith('50 ')
    assert next(r for r in native if r.name=='BETA BROKER LLC').city=='BELMONT'
    assert all(r.payment_components for r in native+physical)


def test_printed_total_mismatch_or_missing_recipient_does_not_prove_a_complete_list():
    assert not text_rows([(2,SOURCE.replace('2,028.69','2,029.69'))])
    assert not text_rows([(2,SOURCE.replace('ALPHA ADVISORY INC',''))])
    changed=[[list(row) for row in table] for table in TABLES]
    changed[1][-1][3]='2,029.69'
    assert not table_rows([(2,changed)])


def test_flat_address_requires_one_literal_boundary():
    from app.services.broker_address_policy import split_flat_source_address
    assert split_flat_source_address('50 EXAMPLE ROAD BELMONT MA 02478')==('50 EXAMPLE ROAD',None,'BELMONT','MA','02478')
    assert split_flat_source_address('50 ROAD AMERICA STREET NEW YORK NY 10005') is None
    assert split_flat_source_address('50 EXAMPLE ROAD') is None
