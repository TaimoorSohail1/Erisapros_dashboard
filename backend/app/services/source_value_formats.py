"""Shared literal formats used before matching, comparison and FTW writing."""
import re


def printed_naic_company_code(value):
    """Recognize a separated all-zero prefix, never discard real code digits."""
    match=re.fullmatch(r'(?:0+\s*-\s*)?([0-9]{5})',str(value or '').strip())
    return match[1] if match else None


def usable_policy_identifier(value):
    text=str(value or '').strip()
    if (not text or len(text)>40 or not re.search(r'\d',text)
            or re.fullmatch(r'\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}',text)):
        return False
    return bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 /_.-]*',text))
