"""Apply the completed statement's roles inside its own immutable page view."""
import re
from io import BytesIO
from app.models import NormalizedExtractionField
from app.services.source_role_recovery import CARRIER, EIN, NAIC, CONTRACT, BEGIN, END, PERSONS
from app.services.schedule_a_source_groups import completed_benefit_statement


def select_completed_statement_roles(result, pages, rules, *, content=None):
    answers = [(page, text, completed_benefit_statement(text)) for page, text in pages]
    answers = [(page, text, roles) for page, text, roles in answers if roles]
    if len(answers) != 1:
        return result
    page, text, roles = answers[0]
    values = {CARRIER: roles['carrier'], EIN: roles['ein'], NAIC: roles['naic'],
        CONTRACT: roles['contract'], BEGIN: roles['period'][0], END: roles['period'][1], PERSONS: roles['persons']}
    premium = re.search(r'10\.\s*Non-experience Rated Contracts:\s*Premiums[.\s]+([\d,]+(?:\.\d{2})?)\b', text, re.I)
    if premium:
        values['schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier'] = premium[1].replace(',', '')
    by_key = {rule.key: rule for rule in rules}
    from app.services.field_rules import find_rule_for_field
    result.fields = [field for field in result.fields
        if not ((rule := find_rule_for_field(field.field_name, rules)) and rule.key in values)]
    result.fields.extend(NormalizedExtractionField(field_name=by_key[key].label, value=value,
        page=page, source_text=text, confidence=.99) for key, value in values.items() if key in by_key)
    result.raw = {**(result.raw or {}), 'selected_statement_roles': {
        'version': 'completed-statement-roles-v1', 'page': page, 'contract': roles['contract'],
        'selected_rule_keys': sorted(values)}}
    if content is not None:
        try:
            import pdfplumber
            import pypdfium2 as pdfium
            from app.services.schedule_a_closed_source import _PDFIUM_LOCK
            from app.services.schedule_a_omaha_payments import _recipient_rows
            from app.services.schedule_a_pdf_source import source_page
            with _PDFIUM_LOCK, pdfplumber.open(BytesIO(content)) as document, pdfium.PdfDocument(content) as peer:
                physical = peer[page-1]
                text_page = physical.get_textpage()
                try:
                    rows = _recipient_rows(source_page(document.pages[page-1]), text_page, page)
                finally:
                    text_page.close()
                    physical.close()
            result.schedule_a_broker_rows = rows
            result.schedule_a_broker_roster = None
        except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
            # Usable local rows remain available; failure of stronger native
            # evidence is not evidence for an empty replacement roster.
            pass
    return result
