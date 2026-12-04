"""Repeated policy copies disclose different recipients, not extra premiums."""
import pytest
from app.services.schedule_a_numbered_recipient import numbered_recipient
from app.services.extractor import extract_tabular_broker_rows


def letter(name='Example Agency LLC',amount='100.00',contract='POLICY-42',total='300.00'):
    return f'''August 5, 2026
Part I Information Concerning Insurance Contract Coverage, Fees and Commissions
1 Coverage Information
 (a) Insurance carrier                           Example Life Insurance Company
 (b) Example EIN                                 12-3456789
 (c) Example NAIC Code                           12345
 (d) Contract or ID number                       {contract}
 (e) Number covered at end of year               Administrator should estimate persons covered
 (f) Policy or contract year - From              3/1/2025
 (g) Policy or contract year - To                2/28/2026
2 Insurance fee and commission information
 (a) Total amount of commissions paid            ${total}
 (b) Total amount of fees paid                   $0.00
3 Persons receiving commissions or fees
 (a) Persons receiving commissions               {name}
 or fees                                        1 Main Street
                                                Test Town, NY 10001
 (b) Sales and base commissions paid             ${amount}
 (c) Fees Paid                                  (d) Purpose
 $0.00                                          N/A
 (e) Organization Code                          3
'''


def packet():
    welfare='Part III Welfare Benefit Contract Information\n10 Nonexperience-rated contracts\n(a) Total premium and subscription charges $500.00'
    return [(1,letter()),(2,welfare),(3,letter('Another Agency Inc','200.00')),(4,welfare)]


def test_recipients_on_matching_policy_copies_reconcile_once_to_the_repeated_total():
    rows=numbered_recipient(packet())
    assert [(r.name,r.commission_total,r.source_page) for r in rows]==[
        ('Example Agency LLC','100',1),('Another Agency Inc','200',3)]
    assert sum(float(r.commission_total) for r in rows)==300


@pytest.mark.parametrize('change',[('POLICY-42','POLICY-99'),('12-3456789','98-7654321'),
    ('3/1/2025','1/1/2025'),('$300.00','$301.00')])
def test_different_contract_identity_period_or_totals_prevent_combining_copies(change):
    pages=packet();pages[2]=(3,pages[2][1].replace(*change))
    assert not numbered_recipient(pages)


def test_unknown_appendix_payments_and_repeated_recipient_identity_are_not_summed():
    assert not numbered_recipient(packet()+[(5,'Unassigned additional compensation $5.00')])
    pages=packet();pages[2]=(3,letter('Example Agency LLC','200.00'))
    assert not numbered_recipient(pages)


@pytest.mark.parametrize('extra', ['Unassigned payment $5.00', 'Unassigned payment 5.00'])
def test_unaccounted_money_on_a_recipient_copy_prevents_automatic_reconciliation(extra):
    pages = packet()
    pages[0] = (1, pages[0][1] + '\n' + extra)
    assert not numbered_recipient(pages)


def test_the_same_repeated_total_is_not_added_for_each_recipient():
    pages = packet()
    pages[0] = (1, pages[0][1].replace('$100.00', '$300.00'))
    pages[2] = (3, pages[2][1].replace('$200.00', '$300.00'))
    assert not numbered_recipient(pages)


def test_different_benefit_information_is_not_combined_even_when_contract_and_premium_match():
    pages=packet();pages[1]=(2,pages[1][1]+'\nBenefit Type: Life');pages[3]=(4,pages[3][1]+'\nBenefit Type: Long Term Disability')
    assert not numbered_recipient(pages)


def test_a_cover_letter_date_is_not_a_tabular_broker_payment():
    rows=extract_tabular_broker_rows([(1,'Commission Fees\nAugust 5, 2026\nAugust Benefits LLC 100.00 5.00')])
    assert [r.name for r in rows]==['August Benefits LLC']


def test_complete_repeated_letters_have_independent_source_proof():
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,extract_schedule_a_broker_rows_from_document
    from app.services.schedule_a_closed_source import closed_native_roster
    content=pdf_bytes([text for _,text in packet()]);pages=extract_pdf_layout_text_pages(content);coverage={}
    rows=extract_schedule_a_broker_rows_from_document(content,'synthetic.pdf',page_coverage=coverage)
    proved,proof=closed_native_roster(content,pages,coverage)
    assert len(rows)==len(proved)==2 and proof is not None
