"""Explain neighboring-line fragments without repairing independent source text.

PDFium's bounded read includes any intersecting ink. A descender from the
preceding line can therefore accompany a correctly read word. Its separate
font boxes identify word ownership; its tight boxes must explain the complete
bounded result. This check alone never attests a broker roster or an image.
"""
import math
import re


def _key(value):
    return re.sub(r'\s+', '', str(value or '')).casefold()


def character_geometry_agrees(physical, textpage, height):
    # Verify the full physical page, including any reviewer notes. The normal
    # read can exclude identified notes; this alternate read cannot silently
    # discard an independently extracted character to explain a disagreement.
    words = physical.extract_words(x_tolerance=1, y_tolerance=2)
    characters = []
    for index in range(textpage.count_chars()):
        value = textpage.get_text_range(index, 1)
        if value and value.isspace():
            continue
        if len(value) != 1 or not value.isprintable():
            return False
        loose = textpage.get_charbox(index, loose=True)
        tight = textpage.get_charbox(index)
        if (not all(math.isfinite(x) for x in (*loose, *tight))
                or loose[0] >= loose[2] or loose[1] >= loose[3]
                or tight[0] >= tight[2] or tight[1] >= tight[3]):
            return False
        characters.append((value, (loose[0] + loose[2]) / 2,
            height - (loose[1] + loose[3]) / 2,
            (tight[0], height - tight[3], tight[2], height - tight[1])))
    if not words or not characters:
        return False

    owners = [0] * len(characters)
    for word in words:
        selected = []
        intersecting = []
        inset = min(.1, (word['bottom'] - word['top']) / 4)
        left, right = word['x0'] - .1, word['x1'] + .1
        top, bottom = word['top'] + inset, word['bottom'] - inset
        for index, (value, center_x, center_y, ink) in enumerate(characters):
            if left <= center_x <= right and word['top'] <= center_y <= word['bottom']:
                selected.append(value)
                owners[index] += 1
            if ink[0] < right and ink[2] > left and ink[1] < bottom and ink[3] > top:
                intersecting.append(value)
        if _key(''.join(selected)) != _key(word['text']):
            return False
        bounded = textpage.get_text_bounded(left, height - bottom, right, height - top)
        if _key(bounded) != _key(''.join(intersecting)):
            return False
    # No unseen source words, duplicate ownership, punctuation loss or
    # expected-text substitution can qualify as a neighboring-line fragment.
    return all(count == 1 for count in owners)
