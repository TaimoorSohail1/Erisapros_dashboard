from io import BytesIO
from unittest.mock import patch
import pytest
from test_parallel_packet import Canvas
from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
from app.services.schedule_a_omaha_payments import corroborated_omaha_payments


def source(fault=None):
    out=BytesIO();c=Canvas(out);c.setFont('Helvetica',8)
    c.drawString(43,750,'I certify that the attached information is correct. Group Number(s): OLD001')
    if fault=='cover_payment':c.drawString(43,730,'Additional payment $99')
    c.showPage();c.drawString(43,750,'This Page Intentionally Left Blank');c.showPage()
    lines=['SUPPORT FOR FORM 5500, SCHEDULE A, INSURANCE INFORMATION','INFORMATION FOR COMPLETION OF PART I',
        'EXAMPLE EMPLOYER INC','FAIR OAKS, CA','Name of Carrier: Example Life Insurance Company - NAIC Code 12345',
        'EIN Number: 12-3456789','Group Identification NEW001 Data for Period: 02-01-2025 to 01-01-2026',
        'Number:','Legacy Group ID: OLD001','Type of Contract: NON-RETENTION','Benefits Provided Persons Covered','Life & AD&D 165']
    if fault=='extra_prefix':lines.insert(4,'Unallocated fees 50')
    if fault=='multi_benefit':lines[-1]='Dental 12 Vision 15'
    for i,line in enumerate(lines):c.drawString(43,760-i*12,line)
    c.drawString(220,589,'Amount of Amount of Service')
    c.drawString(220,580,'Commission Fees Paid or Other Purpose for Organization')
    for x,t in [(43,'Name of Each Recipient'),(235,'Paid'),(327,'Fees'),(425,'Which Paid'),(534,'Type')]:c.drawString(x,571,t)
    for n,top in enumerate([230,280]):
        c.drawString(43,792-top,'EXAMPLE BENEFIT SERVICES INC')
        c.drawString(256,792-top,'840' if n==0 else '0')
        c.drawString(393,792-top,'Agent or Broker of Record' if n==0 else 'Other Compensation')
        c.drawString(534,792-top,'10' if fault=='unknown_code' else '9' if fault=='non_default_code' else '3')
        if n==1:
            c.drawString(43,792-top-10,'NATIONAL INCENTIVE')
            if fault!='missing_fee':c.drawString(362 if fault!='wrong_column' else 500,792-top-10,'578')
            if fault=='duplicate_fee':c.drawString(362,792-top-20,'578')
        c.drawString(43,792-top-(20 if n else 10),'736 S STONE AVE')
        c.drawString(43,792-top-(30 if n else 20),'LA GRANGE, IL 60525')
    c.drawString(215,452,'INFORMATION FOR COMPLETION OF PART III')
    for i,line in enumerate(['10. Non-experience Rated Contracts:','Premiums . . . 8,401','Memo Items: Benefit Charges - Claims Paid . . . 0',
        'Administrative Service Fees . . . 0','Group Office: SOUTHERN CALIFORNIA']):c.drawString(43,432-i*12,line)
    if fault=='extra_tail':c.drawString(43,350,'Unassigned payment 100')
    c.showPage()
    if fault=='continuation':c.drawString(43,750,'Another recipient 99')
    c.showPage();c.save();content=out.getvalue();pages=extract_pdf_layout_text_pages(content)
    return content,pages,{'page_count':len(pages),'pages':_broker_page_coverage(pages)}


def test_wrapped_fee_belongs_to_second_recipient_without_duplicate_payment():
    rows,proof=corroborated_omaha_payments(*source())
    assert proof is not None and len(rows)==2
    assert [(r.commission_total,r.fee_total) for r in rows]==[('840','0'),('0','578')]
    assert rows[1].address_line_1=='NATIONAL INCENTIVE' and rows[1].address_line_2=='736 S STONE AVE'


def test_valid_printed_organization_code_is_preserved_instead_of_requiring_three():
    rows,proof=corroborated_omaha_payments(*source('non_default_code'))
    assert proof is not None and [row.organization_code for row in rows]==['9','9']


@pytest.mark.parametrize('fault',['cover_payment','extra_prefix','multi_benefit','unknown_code','missing_fee','wrong_column','duplicate_fee','extra_tail','continuation'])
def test_unassigned_content_or_ambiguous_cells_remain_held(fault):
    assert corroborated_omaha_payments(*source(fault))==([],None)


def test_independent_whole_packet_disagreement_prevents_roster_proof():
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=False):
        assert corroborated_omaha_payments(*source())==([],None)
