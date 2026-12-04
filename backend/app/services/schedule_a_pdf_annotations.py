"""Distinguish plain, invisible document links from unaccounted PDF content."""
import math


def _has_unaccounted_annotations(pages):
    for page in pages:
        for reference in page.get('/Annots') or []:
            item=reference.get_object()
            # No appearance, popup, field, script or extra action is admitted.
            if (set(item)-{'/Type','/Subtype','/F','/Border','/Rect','/A'}
                    or item.get('/Subtype')!='/Link'
                    or item.get('/F',0) not in {0,4}):return True
            border=item.get('/Border')
            if border is None or len(border)!=3 or any(float(v)!=0 for v in border):return True
            rectangle=item.get('/Rect')
            if rectangle is None or len(rectangle)!=4 or not all(math.isfinite(float(v)) for v in rectangle):return True
            action=item.get('/A')
            if (not action or set(action)-{'/Type','/S','/URI'} or action.get('/S')!='/URI'
                    or not isinstance(action.get('/URI'),str) or not action['/URI'].strip()):return True
    return False


def has_unaccounted_annotations(pages):
    try:
        return _has_unaccounted_annotations(pages)
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return True
