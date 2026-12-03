"""Closed recipient grid with commission, contingent, override and fee cells.

The printed columns remain separate. Only the approved outbound payment
policy combines confirmed non-commission compensation into Fees.
"""
from collections import Counter
from decimal import Decimal
import re

from app.models import ScheduleABrokerPaymentComponent
from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_native_brokers import _row,mark_closed_roster

AMOUNT=r'-?\d[\d,]*\.\d{2}'
CASH=re.compile(r'\$\s*(-?\d[\d,]*(?:\.\d+)?)(?![\d.])')
DECIMAL=re.compile(r'(?<![\d.])-?\d[\d,]*\.\d+(?![\d.])')
ROW=re.compile(r'^(?P<name>[A-Za-z][^$\n]+?)\s{2,}'+
    r'\s+'.join(r'\$\s*(?P<'+key+'>'+AMOUNT+r')' for key in ('commission','contingent','override','fees'))+
    r'\s+(?P<code>0?[0-9])\s*$')
TOTALS=(('commission',r'TOTAL\s+COMMISSIONS\s+PAID'),
    ('contingent',r'TOTAL\s+CONTINGENT\s+COMP\s+PAID'),('override',r'TOTAL\s+GA\s+OVERRIDES\s+PAID'))


def named_compensation_rows(pages):
    rows=[];grid_count=0
    for page,text in pages:
        heading=re.search(r'A\)\s*NAME\s*&\s*ADDRESS\s+OF\s+AGENT\s+OR',text,re.I)
        if not heading:
            # A separately labelled financial section is not another broker
            # payment. Unknown appendices with money cannot silently disappear.
            if (re.search(r'\$|(?<!\d)\d+\.\d{2}\b',text)
                    and not re.search(r'(?im)^\s*PART\s+III\s*-',text)):return []
            if re.search(r'\bPayee\b|\bSchedule\s+C\b|Additional\s+(?:payee|broker)\s+compensation',text,re.I):return []
            continue
        grid_count+=1
        if grid_count!=1 or len(re.findall(r'A\)\s*NAME\s*&\s*ADDRESS\s+OF\s+AGENT\s+OR',text,re.I))!=1:return []
        if not re.search(r'\bPART\s+I\b',text,re.I):return []
        before=text[:heading.start()];summaries={}
        for key,label in [('commission',r'AMOUNT\s+OF\s+COMMISSIONS\s+PAID'),('fees',r'FEES\s+PAID\s*/\s*AMOUNT')]:
            matches=list(re.finditer(r'(?im)^[ \t]*'+label+r'\s*:[ \t]*\$\s*('+AMOUNT+r')[ \t]*$',before))
            if len(matches)>1:return []
            if matches:summaries[key]=Decimal(matches[0][1].replace(',',''));before=before.replace(matches[0][0],'')
        if (summaries and set(summaries)!={'commission','fees'}) or CASH.search(before) or DECIMAL.search(before):return []
        region=text[heading.start():]
        header=re.search(r'COMM\.\s+CONT\.\s*COMP\*?\s+GA\s+OVR\.',region,re.I)
        if not header or not re.search(r'C\)\s*AMOUNT\s+D\)\s*PURPOSE',region,re.I):return []
        prefix=region[:header.start()]
        if (not re.search(r'B\)\s*AMOUNT\s+OF\s+COMMISSION\s+PAID',prefix,re.I)
                or not re.search(r'FEES\s+PAID',prefix,re.I) or not re.search(r'E\)\s*ORG\.',prefix,re.I)
                or not re.search(r'\bCODE\b',region[:header.end()+100],re.I)):return []
        body=region[header.end():]
        first_total=re.search(TOTALS[0][1],body,re.I)
        if not first_total:return []
        recipient_text=body[:first_total.start()]
        lines=recipient_text.splitlines();starts=[(i,ROW.fullmatch(line.strip())) for i,line in enumerate(lines)]
        starts=[(i,m) for i,m in starts if m]
        if not starts:return []
        expected=[];page_rows=[];sums={key:Decimal(0) for key in ('commission','contingent','override')}
        for index,(line_no,match) in enumerate(starts):
            stop=starts[index+1][0] if index+1<len(starts) else len(lines)
            address=[line.strip() for line in lines[line_no+1:stop] if line.strip()]
            if (not address or not re.search(r'\b[A-Z]{2}\s+\d{5}(?:-\d{4})?$',address[-1])
                    or any(CASH.search(line) or DECIMAL.search(line) for line in address)):return []
            values={key:match[key].replace(',','') for key in ('commission','contingent','override','fees')}
            quote='\n'.join(lines[line_no:stop])
            row=_row(match['name'].strip(),address,values['commission'],values['fees'],page,quote,
                provider='Closed named recipient four-column compensation grid')
            if row is None:return []
            row.organization_code=str(int(match['code']));row.organization_code_defaulted=False
            row.printed_commission_total=values['commission'];row.printed_fee_total=values['fees']
            row.payment_components=[ScheduleABrokerPaymentComponent(component_id=f'page-{page}-recipient-{index}-{key}',
                source_label=label,amount=values[key],source_page=page,source_text=quote)
                for key,label in [('commission','Commission'),('contingent','Contingent compensation'),
                    ('override','GA overrides'),('fees','Fees')]]
            page_rows.append(row);expected.extend(values.values())
            for key in sums:sums[key]+=Decimal(values[key])
        if summaries and (summaries['commission']!=sum(sums.values())
                or summaries['fees']!=sum(Decimal(r.printed_fee_total) for r in page_rows)):return []
        for key,label in TOTALS:
            totals=list(re.finditer(label+r'\s*\$\s*('+AMOUNT+r')(?![\d.])',body,re.I))
            if len(totals)!=1 or Decimal(totals[0][1].replace(',',''))!=sums[key]:return []
            expected.append(totals[0][1].replace(',',''))
        normalize=lambda amounts:Counter(Decimal(v.replace(',','')) for v in amounts)
        # Every monetary cell is either one recipient component or one checked
        # printed subtotal. Equal values keep distinct physical cell IDs.
        if normalize(CASH.findall(body))!=normalize(expected) or normalize(DECIMAL.findall(body))!=normalize(expected):return []
        rows.extend(page_rows)
    if not rows:return []
    return mark_closed_roster(apply_payment_policy(rows),
        'All recipient payment cells are classified; printed commission, contingent compensation and override subtotals reconcile independently.')


def corroborated_named_grid(content,pages,coverage):
    rows=named_compensation_rows(pages)
    if not rows:return [],None
    from io import BytesIO
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    from app.services.schedule_a_closed_source import _corroborate_numbered_words,_lines
    with pdfplumber.open(BytesIO(content)) as document:
        for page in document.pages:
            words=source_page(page).extract_words(x_tolerance=1,y_tolerance=2)
            headers=[line[0] for line in _lines(words) if re.search(
                r'A\)\s*NAME\s*&\s*ADDRESS\s+OF\s+AGENT\s+OR',' '.join(w['text'] for w in line),re.I)]
            # A logo above the payment grid is harmless. An image below it,
            # or on another page, can contain an unread recipient or payment.
            if page.images and (len(headers)!=1 or any(i['bottom']>headers[0]['top'] for i in page.images)):
                return [],None
    return _corroborate_numbered_words(content,rows,coverage,reader=named_compensation_rows)
