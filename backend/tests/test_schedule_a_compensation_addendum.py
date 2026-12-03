from app.services.schedule_a_compensation_addendum import addendum_roster


MAIN='''Schedule A (Form 5500) Parts I and III
Name of Plan:
Example Health Plan
Part I Information Concerning Insurance Contract Coverage, Fee, and Commissions
1. Coverage
(a) Name of Insurance carrier: Example Insurance Company
(b) EIN: 12-3456789 (c) NAIC code: 12345 (d) Contract or identification number: POLICY-42
2. Insurance fees and commissions paid to agents, brokers, and other persons
Totals Total amount of commissions paid: $100.00 Total fees paid/amount: $0.00
(a) Name and address of the agents, brokers or other persons to whom commissions or fees were paid:
Example Brokerage LLC
100 MAIN STREET
BOSTON MA 02110
(b) Amount of commissions paid: $100.00
(c) Fees paid / Amount: $0.00
(d) Fees paid/Purpose: N/A
(e) Organizational Code: 3
Part III Welfare Benefit Contract Information
Total premiums: $2000.00
'''

ADDENDUM='''Addendum to Schedules A & C (Form 5500) Part I
Name of Plan: Example Health Plan
Schedule A
Part I Information Concerning Insurance Contract Coverage, Fee and Compensations
1. (a) Name of insurance carrier: Example Insurance Company
(b) Contract or Identification number: POLICY-42
2. Insurance fees and compensations paid to agents, brokers, and other persons
Totals Compensations Paid / Amount:
(a) Name and address of the agents, brokers, and other persons to whom fees were paid:
Another Brokerage LLC
200 STATE STREET, BOSTON, MA 02110
Bonus Amount: $25.00
Manual Payment:
Total (b):
Schedule C
Part I Service Provider Information
2. List service providers in descending order of compensation received.
(a) Name
(b) Employer Identification Number
(e) Fees and Commissions paid by plan
Bonus Amount:
Manual Payment:
Total (f):
'''


def test_named_schedule_a_bonus_goes_to_its_own_recipient_as_fee():
    rows=addendum_roster([(1,'Carrier cover letter'),(2,MAIN),(3,ADDENDUM)])
    assert [(r.name,r.commission_total,r.fee_total) for r in rows]==[
        ('Example Brokerage LLC','100.00','0.00'),('Another Brokerage LLC','0.00','25.00')]
    assert rows[1].payment_components[0].source_label=='Bonus Amount'
    assert rows[1].printed_fee_total=='0.00'
    assert rows[1].city=='BOSTON' and rows[1].state=='MA' and rows[1].zip_code=='02110'


def test_cross_contract_cross_plan_and_populated_schedule_c_are_not_assumed_same_payment():
    for text in (ADDENDUM.replace('POLICY-42','POLICY-43'),
                 ADDENDUM.replace('Example Health Plan','Other Health Plan'),
                 ADDENDUM+'Other Compensation: $5.00',
                 ADDENDUM.replace('(a) Name\n','(a) Name Another Recipient LLC\n'),
                 ADDENDUM.replace('Totals Compensations Paid / Amount:', 'Totals Compensations Paid / Amount: $50.00'),
                 ADDENDUM.replace('Manual Payment:\nTotal (b)', 'Manual Payment: $10.00\nTotal (b)')):
        assert not addendum_roster([(1,MAIN),(2,text)])


def test_unexplained_payments_in_main_or_extra_pages_keep_hold():
    assert not addendum_roster([(1,MAIN.replace('$100.00\n(c)','$90.00\n(c)')),(2,ADDENDUM)])
    assert not addendum_roster([(1,MAIN),(2,ADDENDUM),(3,'Extra payment: 50.00')])
    assert not addendum_roster([(1,MAIN),(2,MAIN),(3,ADDENDUM)])


def test_full_source_proof_requires_separate_pdf_readers():
    from io import BytesIO
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
    from app.services.extractor import extract_pdf_layout_text_pages,extract_schedule_a_broker_rows_from_document
    from app.services.schedule_a_closed_source import closed_native_roster,proof_matches
    stream=BytesIO();pdf=PdfWriter()
    for text in ('Carrier cover letter\nEnclosed are the certified insurance information and named recipient addendum for your annual report.',MAIN,ADDENDUM):
        page=pdf.add_blank_page(width=850,height=1000)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Courier')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):pdf._add_object(font)})})
        commands=['BT /F1 7 Tf 25 970 Td 12 TL']
        for line in text.splitlines():
            literal=line.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
            commands.append(f'({literal}) Tj T*')
        commands.append('ET');source=DecodedStreamObject();source.set_data('\n'.join(commands).encode('ascii'))
        page[NameObject('/Contents')]=pdf._add_object(source)
    pdf.write(stream);content=stream.getvalue();coverage={}
    pages=extract_pdf_layout_text_pages(content)
    extract_schedule_a_broker_rows_from_document(content,'synthetic.pdf',page_coverage=coverage)
    rows,proof=closed_native_roster(content,pages,coverage)
    assert proof is not None
    assert proof_matches(proof,rows,coverage,proof.source_sha256)
    assert len(rows)==2 and rows[1].fee_total=='25.00'
    rows[1].fee_total='26.00'
    assert not proof_matches(proof,rows,coverage,proof.source_sha256)
