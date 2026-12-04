from io import BytesIO
import pytest
from openpyxl import Workbook
from app.services.schedule_a_workbook_source import closed_workbook_roster


def source(problem=None):
    book=Workbook();sheet=book.active
    rows=[('Form 5500 - Insurance Information',),('Group Number:',None,'22910'),('Group Name:',None,'Example Group'),
        ('Number of Subscribers:',None,155),('Number of Members:',None,306),('Commissions Paid:',None,13256.50),
        ('Premium Paid:',None,147462.55),
        ('This statement contains only the data necessary to complete your Form 5500.',),
        ('It does not represent the actual form. For further information about filing,',),
        ('please contact your attorney or tax consultant.',),('APPENDIX',),('BROKER COMMISSIONS',),
        ('Broker Name:',None,'$Commissions Paid:'),('Recipient One LLC',None,10310.57),('Recipient Two LLC',None,2945.93)]
    if problem=='total':rows[5]=('Commissions Paid:',None,13000)
    if problem=='missing_recipient':rows.pop()
    if problem=='unassigned_payment':rows.append(('Unknown payment',None,None,20))
    if problem=='fees':rows.insert(7,('Other Fees:',None,20))
    if problem=='unknown_financial_row':rows.insert(7,('Other reimbursement:',None,20))
    if problem=='missing_public_statement':rows.pop(7)
    if problem=='table_heading_as_name':rows[13]=('$Commissions Paid',None,10310.57)
    if problem=='fractional_cents':rows[13]=('Recipient One LLC',None,10310.571)
    for row in rows:sheet.append(row)
    if problem=='other_sheet':book.create_sheet('Other payment').append(['Fees paid',20])
    if problem=='comment':
        from openpyxl.comments import Comment
        sheet['A1'].comment=Comment('Additional compensation','carrier')
    if problem=='unknown_image':
        from PIL import Image
        from openpyxl.drawing.image import Image as XLImage
        image=BytesIO();Image.new('RGB',(10,10),'red').save(image,format='PNG');image.seek(0)
        sheet.add_image(XLImage(image),'A1')
    output=BytesIO();book.save(output);return output.getvalue()


def test_complete_commission_only_appendix_has_two_recipients_and_derived_zero_fees():
    answer=closed_workbook_roster(source());assert answer is not None
    contract,rows,proof,coverage=answer
    assert contract=='22910' and len(rows)==2 and coverage['page_count']==1
    assert [r.commission_total for r in rows]==['10310.57','2945.93']
    assert all(r.fee_total=='0' and r.fee_rows==[] and r.printed_fee_total is None for r in rows)
    assert all(any('derived' in v.reason for v in r.validation_results) for r in rows)


@pytest.mark.parametrize('problem',['total','missing_recipient','unassigned_payment','fees','unknown_financial_row','missing_public_statement','table_heading_as_name','fractional_cents','other_sheet','comment','unknown_image'])
def test_incomplete_or_other_payment_sources_cannot_authorize_replacement(problem):
    assert closed_workbook_roster(source(problem)) is None
