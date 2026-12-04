"""Distinguish a named recipient from an explicit missing-name placeholder."""
import re

MISSING_RECIPIENT_NAMES=frozenset({
    'n/a','n.a','none','not applicable','unknown','not provided','not available',
    'no broker','no brokers','no agent','no agents','unidentified','tbd',
})


def is_missing_recipient_name(value):
    text=re.sub(r'\s+',' ',str(value or '')).strip(' .:-[]()').casefold()
    return not text or text in MISSING_RECIPIENT_NAMES or bool(re.fullmatch(r'n\s*/\s*a',text))
