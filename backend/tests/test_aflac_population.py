import pytest
from app.services.schedule_a_aflac_population import labelled_group_count,aflac_population
TEXT='''SCHEDULE A EARNINGS REPORT
Group Number     Total Premium Collected      Group Covered Count
NPS09            $4,616.69                     4
Name of Insurance Carrier
AFLAC
PLAN YEAR 05/01/2025-04/30/2026
'''


def test_covered_group_count_is_separate_from_premium_and_dates():
    assert labelled_group_count([(1,TEXT)])==('NPS09','4,616.69','4','05/01/2025','04/30/2026')


@pytest.mark.parametrize('problem',['repeated_group','wrong_role','fractional','negative','invalid_period','reversed_period','unreadable','extra_group'])
def test_conflicting_or_unreadable_group_roles_cannot_recover(problem):
    text=TEXT
    if problem=='repeated_group':text+=TEXT
    if problem=='wrong_role':text=text.replace('Group Covered Count','Employee Count')
    if problem=='fractional':text=text.replace('4\nName','4.5\nName')
    if problem=='negative':text=text.replace('4\nName','-4\nName')
    if problem=='unreadable':text=text.replace('4\nName','unknown\nName')
    if problem=='invalid_period':text=text.replace('04/30/2026','04/31/2026')
    if problem=='reversed_period':text=text.replace('04/30/2026','04/30/2024')
    if problem=='extra_group':text+='Group Covered Count 8'
    assert labelled_group_count([(1,text)]) is None


def test_two_native_reads_recover_only_the_count():
    from test_guardian_portal_payments import pdf
    from app.services.extractor import extract_pdf_layout_text_pages
    content=pdf([(1,TEXT)])
    fields=aflac_population(content,extract_pdf_layout_text_pages(content))
    assert len(fields)==1 and fields[0].value=='4'
