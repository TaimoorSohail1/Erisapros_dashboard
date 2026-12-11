"""Recover existing recipients' amounts from explicitly labelled physical cells.

This is a per-recipient recovery, not evidence that a whole roster is complete.
The caller must verify the original document hash and source-group ownership.
"""
from io import BytesIO
import re
import pdfplumber
from app.models import ExtractionValidationResult, SourceEvidence
from app.services.schedule_a_broker_roster import _money

VERSION = 'labelled-recipient-cells-v1'


def _key(value):
    return re.sub(r'[^A-Z0-9]', '', str(value or '').upper())


def _amount(value):
    text = re.sub(r'\s+', '', str(value or ''))
    if not re.fullmatch(r'\(?-?\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?\)?', text):
        return None
    return _money(text)


def recover_recipient_cells(content, pages, original_rows):
    """Preserve recipients and history; correct only a uniquely identified row."""
    if not original_rows:
        return None
    matches = {i: [] for i in range(len(original_rows))}
    page_text = {number: _key(text) for number, text in pages}
    with pdfplumber.open(BytesIO(content)) as pdf:
        for page_no, page in enumerate(pdf.pages, 1):
            for table in page.find_tables():
                text_rows = table.extract()
                commission_cols = {col for cells in text_rows for col, text in enumerate(cells)
                    if re.search(r'amount\s+of\s+sales.*base\s+commissions', str(text or ''), re.I | re.S)}
                fee_cols = {col for cells in text_rows for col, text in enumerate(cells)
                    if re.search(r'\(c\)\s*amount', str(text or ''), re.I)}
                if len(commission_cols) != 1 or len(fee_cols) != 1:
                    continue
                commission_col, fee_col = next(iter(commission_cols)), next(iter(fee_cols))
                for ri, cells in enumerate(text_rows):
                    for ci, text in enumerate(cells):
                        bounds = table.rows[ri].cells[ci]
                        if not text or bounds is None or ci >= commission_col:
                            continue
                        name_text = _key(text)
                        for index, row in enumerate(original_rows):
                            if any(v.validator.startswith('reviewer_') and v.status == 'PASS' for v in row.validation_results):
                                continue
                            identity = [_key(row.name), _key(row.address_line_1), _key(row.zip_code)]
                            if (not all(identity) or len(identity[0]) < 8
                                    or not all(part in name_text for part in identity)
                                    or not all(part in page_text.get(page_no, '') for part in identity)
                                    or row.source_page is not None and row.source_page != page_no):
                                continue
                            amounts = []
                            quotes = []
                            for col in (commission_col, fee_col):
                                found = []
                                for offset, candidate in enumerate(text_rows):
                                    cell = table.rows[offset].cells[col]
                                    if (cell and cell[1] >= bounds[1] - .5 and cell[3] <= bounds[3] + .5
                                            and (amount := _amount(candidate[col])) is not None):
                                        found.append(amount); quotes.append(str(candidate[col]))
                                amounts.append(found[0] if len(found) == 1 else None)
                            if (all(value is not None for value in amounts)
                                    and all(_key(quote) in page_text.get(page_no, '') for quote in quotes)):
                                matches[index].append((amounts, page_no, str(text), bounds))
    result = [row.model_copy(deep=True) for row in original_rows]
    changed = False
    for index, candidates in matches.items():
        if len(candidates) != 1:
            continue
        (commission, fees), page, quote, bounds = candidates[0]
        row = result[index]
        if _money(row.commission_total) == commission and _money(row.fee_total) == fees:
            continue
        previous = f'Previous extraction: Commission={row.commission_total}; Fees={row.fee_total}.'
        row.commission_total, row.fee_total = commission, fees
        row.source_page = page
        # Old components describe the superseded amount and must not take
        # precedence over these freshly recovered, separately labelled cells.
        row.commission_rows = []; row.fee_rows = []; row.payment_components = []
        row.commission_source_text = row.fee_source_text = f'{quote}\nCommission {commission}; Fees {fees}. {previous}'
        row.evidence.append(SourceEvidence(provider=VERSION, page=page, source_text=row.commission_source_text,
            bounding_box=list(bounds)))
        row.validation_results = [v for v in row.validation_results if v.validator != 'complete_source_broker_roster']
        row.validation_results.append(ExtractionValidationResult(validator=VERSION, status='PASS',
            reason='Recipient and both labelled physical payment cells agree with original-page text. '+previous))
        changed = True
    return result if changed else None
