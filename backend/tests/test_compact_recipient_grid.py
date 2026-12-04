from app.services.schedule_a_compact_recipient_grid import text_grid_rows

SOURCE='''Schedule A insurance information
Gross Premium Paid: $13,941.00
Broker Name and Address                     Commission          Fees
BETA ADVISORY LLC                           $1,156.00           $120.00
PO BOX 9101
PLAINVIEW NY 11803 9001

Groups with multiple benefit coverages:
The participant estimate uses an actuarial factor of 2.2.
'''


def test_closed_grid_preserves_both_categories_and_literal_address():
    rows=text_grid_rows([(1,SOURCE),(2,'')])
    assert len(rows)==1
    row=rows[0]
    assert row.name=='BETA ADVISORY LLC'
    assert row.commission_total=='1156.00' and row.fee_total=='120.00'
    assert row.zip_code=='11803-9001'
    assert row.city=='PLAINVIEW'


def test_unclassified_extra_payment_or_repeated_source_schedules_cannot_attest_one_grid():
    assert not text_grid_rows([(1,SOURCE+'Additional compensation: $500.00')])
    assert not text_grid_rows([(1,SOURCE),(2,SOURCE)])
    assert not text_grid_rows([(1,SOURCE.replace('$120.00',''))])


def test_extra_payment_without_currency_sign_cannot_be_ignored():
    for extra in ('Additional compensation: 500.00', 'Other recipient paid 500.00', '$500.0'):
        assert not text_grid_rows([(1,SOURCE+'\n'+extra)])
    assert not text_grid_rows([(1,SOURCE),(2,'Payment to another recipient: 500.00')])


def test_an_unassigned_amount_before_the_grid_cannot_be_treated_as_premium():
    for extra in ('Other broker commission: $9.00', 'Unassigned amount 9.00'):
        assert not text_grid_rows([(1, extra + '\n' + SOURCE)])


def test_derived_sums_do_not_claim_printed_section_totals():
    rows=text_grid_rows([(1,SOURCE)])
    assert rows
    assert not any(v.validator=='native_printed_broker_section_totals' for r in rows for v in r.validation_results)


def test_independent_column_positions_must_agree_with_text_categories():
    from unittest.mock import patch
    from types import SimpleNamespace
    from app.services.schedule_a_compact_recipient_grid import corroborated_compact_grid
    def word(text,x,y):return {'text':text,'x0':x,'x1':x+len(text)*4,'top':y,'bottom':y+10}
    header=[word(t,x,100) for t,x in [('Broker',40),('Name',76),('and',100),('Address',125),('Commission',360),('Fees',480)]]
    names=[word(t,x,120) for t,x in [('BETA',40),('ADVISORY',65),('LLC',110)]]
    address=[word(t,x,y) for t,x,y in [('PO',40,135),('BOX',55,135),('9101',80,135),
        ('PLAINVIEW',40,150),('NY',85,150),('11803',100,150),('9001',128,150)]]
    class Page:
        chars=[]
        annots=[]
        images=[]
        def __init__(self,words):self.words=words
        def dedupe_chars(self):return self
        def extract_words(self,**kwargs):return self.words
    class Document:
        def __init__(self,words):self.pages=[Page(words),Page([])]
        def __enter__(self):return self
        def __exit__(self,*args):pass
    for swapped in (False,True):
        amounts=[word(t,x,120) for t,x in zip(('$120.00','$1,156.00') if swapped else ('$1,156.00','$120.00'),(350,470))]
        with patch('pdfplumber.open',return_value=Document(header+names+amounts+address)), \
             patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=True):
            rows,proof=corroborated_compact_grid(b'fixture',[(1,SOURCE),(2,'')],{'page_count':2,'pages':[]})
        assert (proof is not None) is not swapped
