"""Account for scanned Kaiser source roles without reading postal marks as data."""
from collections import Counter
from datetime import datetime
import hashlib
from io import BytesIO
import json
import re
import copy
import csv
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

PUBLIC_BODY_WORDS = '001e83aac29f133e2a89ca05857e97688e2e7afcbb9926c5de003b25c7356454'
ISSUER_ADDRESS = 'Attention: 5500 Central Team 3840 Murphy Canyon Road San Diego, CA 92123'
ROUTE = re.compile(r'MB \d{2} (?P<code>\d{6}) \d{5} [A-Z] \d{2} [A-Z]')
_READ_CACHE = {}
_READ_LOCK = threading.Lock()


def _flat(text):
    return re.sub(r'\s+', ' ', text).strip()


def _public_words(text):
    # Only the fixed public text is canonicalized. No source value is repaired.
    text = re.sub(r'(?m)^\s*[e@\u2022\u25cf]\s+(?=(?:Kaiser Foundation|The name|The amount|The approximate|The total))', '', text)
    return re.sub(r'[^a-z0-9]', '', text.casefold())


def _lines(words):
    """Use shared vertical ink, including short punctuation and descenders."""
    groups = []
    def height(word):
        return word['box'][3] - word['box'][1]

    def same_line(group, word):
        anchor = max(group, key=height)
        top, bottom = word['box'][1], word['box'][3]
        other_top, other_bottom = anchor['box'][1], anchor['box'][3]
        overlap = min(bottom, other_bottom) - max(top, other_top)
        return (overlap >= .5 * min(height(word), height(anchor))
                and abs(top + bottom - other_top - other_bottom) <= max(height(word), height(anchor)))

    for word in sorted(words, key=lambda w: (w['box'][1] + w['box'][3], w['box'][0])):
        group = next((g for g in reversed(groups[-3:]) if same_line(g, word)), None)
        if group is None:
            group = []
            groups.append(group)
        group.append(word)
    return [(' '.join(w['text'] for w in sorted(g, key=lambda w: w['box'][0])),
             [min(w['box'][0] for w in g), min(w['box'][1] for w in g),
              max(w['box'][2] for w in g), max(w['box'][3] for w in g)]) for g in groups]


def _brand(line):
    if len(line) > 80 or not re.search(r'KAISER PERMANENTE', line, re.I):
        return False
    glyphs = re.sub(r'KAISER PERMANENTE', '', line, flags=re.I)
    return ('$' not in glyphs and len(re.sub(r'[^A-Za-z]', '', glyphs)) <= 3
            and len(re.sub(r'\D', '', glyphs)) <= 1
            and not re.search(r'\d[.,]\d', glyphs))


def _margin_words(record, route_code=None):
    width, _ = record['page_pixels']
    for word in record['words']:
        left, top, right, bottom = word['box']
        if .07 * width <= left and right <= .93 * width:
            continue
        token = word['text']
        short = len(re.sub(r'\W', '', token)) <= 2
        routing = bool(route_code and re.fullmatch(re.escape(route_code) + r'(?:\s*\d+/\d+)?', token))
        if ('$' in token or right - left > .02 * width
                or not (short or routing and bottom - top > 1.5 * (right - left))):
            raise ValueError('Unaccounted source content in the outer margin')


def _record(bundle, page, mode, variant):
    matches = [r for r in bundle['records'] if r['page'] == page and r['psm'] == mode and r['variant'] == variant]
    if len(matches) != 1:
        raise ValueError('Missing or competing optical region')
    record = matches[0]
    width, height = record['page_pixels']
    if (any(type(v) is not int or not 0 < v <= 12000 for v in (width, height))
            or not isinstance(record['text'], str) or not record['text'].strip()):
        raise ValueError('Incomplete optical page')
    left, top, right, bottom = record['box']
    if not 0 <= left < right <= width or not 0 <= top < bottom <= height:
        raise ValueError('Region is outside the original page')
    if variant in {'full', 'horizontal_core'}:
        expected = [0, 0, width, height] if variant == 'full' else [round(.07 * width), 0, round(.93 * width), height]
        if record['box'] != expected:
            raise ValueError('A statement region would lose top or bottom source rows')
    if not isinstance(record.get('words'), list) or not record['words']:
        raise ValueError('Missing physical word positions')
    for word in record['words']:
        box = word['box']
        if (not isinstance(word['text'], str) or len(box) != 4
                or any(type(v) is not int for v in box)
                or not left <= box[0] < box[2] <= right or not top <= box[1] < box[3] <= bottom):
            raise ValueError('Invalid original-pixel word position')
    if variant in {'cover_header', 'cover_public_body'}:
        positioned = '\n'.join(line for line, _ in _lines(record['words']))
        if _public_words(record['text']) != _public_words(positioned):
            raise ValueError('Region text and positioned words disagree')
    return record


def _region_words(full_words, region, financial=False):
    left, top, right, bottom = region['box']
    for word in full_words:
        x0, y0, x1, y1 = word['box']
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        if not left <= x <= right or not top <= y <= bottom:
            continue
        matches = [w for w in region['words'] if w['box'][0] - 7 <= x <= w['box'][2] + 7
                   and w['box'][1] - 7 <= y <= w['box'][3] + 7]
        if not matches:
            raise ValueError('A cropped read lost original source words')
        if financial and (re.search(r'\d', word['text']) or re.fullmatch(r'paid|fees?|bonus|commission|compensation|amount|premium', _public_words(word['text']))):
            if not any(_public_words(w['text']) == _public_words(word['text']) for w in matches):
                raise ValueError('An unassigned cover number or payment term disagrees')


def _header(text, metadata, certification):
    from app.services.schedule_a_kaiser_cover import MONTH, POSTAL, STREET
    lines = [_flat(line) for line in text.splitlines() if line.strip()]
    if len(lines) != 4:
        raise ValueError('Unknown cover address roles')
    sponsor = re.escape(_flat(metadata['sponsor']))
    period = re.fullmatch(sponsor + r' Reporting Period:\s*(\d{2}/\d{4})\s*-\s*(\d{2}/\d{4})', lines[0], re.I)
    if period is None or [period[1], period[2]] != re.split(r'\s*-\s*', metadata['period']):
        raise ValueError('Cover sponsor or reporting period disagrees')
    dated = re.fullmatch(POSTAL + r'\s+(' + MONTH + ')', lines[3], re.I)
    if (not re.fullmatch(r"[A-Za-z .'\u2019,-]{2,120}", lines[1]) or not re.fullmatch(STREET, lines[2])
            or dated is None or datetime.strptime(dated[1], '%B %d, %Y') != datetime.strptime(certification, '%B %d, %Y')
            or re.search(r'\b(?:commission|fees?|bonus|payment|paid)\b', ' '.join(lines[1:3]), re.I)):
        raise ValueError('Unbound or financial cover header')


def _raster(content, page, size):
    import pypdfium2 as pdfium
    from app.services.schedule_a_closed_source import _PDFIUM_LOCK
    with _PDFIUM_LOCK:
        document = pdfium.PdfDocument(content)
        try:
            physical = document[page - 1]
            try:
                bitmap = physical.render(scale=400 / 72, fill_color=(255, 255, 255, 255))
                try:
                    image = bitmap.to_pil().convert('RGB')
                    if list(image.size) != size:
                        raise ValueError('Optical coordinates do not match the original page')
                    return image
                finally:
                    bitmap.close()
            finally:
                physical.close()
        finally:
            document.close()


def _ink_accounted(image, words, allowed=()):
    from PIL import Image, ImageChops, ImageDraw
    width, height = image.size
    ink = image.convert('L').point(lambda value: 255 if value < 180 else 0)
    mask = Image.new('L', image.size, 0)
    draw = ImageDraw.Draw(mask)
    for word in words:
        left, top, right, bottom = word['box']
        draw.rectangle((left - 7, top - 7, right + 7, bottom + 7), fill=255)
    for box in allowed:
        draw.rectangle(box, fill=255)
    remainder = ImageChops.subtract(ink, mask)
    draw = ImageDraw.Draw(remainder)
    draw.rectangle((0, 0, round(.07 * width), height), fill=0)
    draw.rectangle((round(.93 * width), 0, width, height), fill=0)
    if remainder.getbbox() is not None:
        raise ValueError('Unaccounted cover or blank-notice ink')


def _barcode(image, box):
    ink = image.convert('L').point(lambda value: 255 if value < 180 else 0).crop(box)
    bounds = ink.getbbox()
    if bounds is None:
        raise ValueError('Missing postal barcode')
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    row = ink.crop((left, (top + bottom) // 2, right, (top + bottom) // 2 + 1)).tobytes()
    runs, current = [], 0
    for value in row + b'\0':
        if value:
            current += 1
        elif current:
            runs.append(current)
            current = 0
    if height > .025 * image.height or width < .1 * image.width or width < 8 * height or len(runs) < 25 or max(runs) > .03 * width:
        raise ValueError('Unknown content in the postal barcode band')
    return [box[0] + left, box[1] + top, box[0] + right, box[1] + bottom]


def _cover(content, bundle, mode, metadata, certification):
    full = _record(bundle, 1, mode, 'full')
    header = _record(bundle, 1, mode, 'cover_header')
    body = _record(bundle, 1, mode, 'cover_public_body')
    if '$' in full['text'] or hashlib.sha256(_public_words(body['text']).encode()).hexdigest() != PUBLIC_BODY_WORDS:
        raise ValueError('Unknown or financial issuer cover text')
    _header(header['text'], metadata, certification)
    width, height = full['page_pixels']
    if header['page_pixels'] != full['page_pixels'] or body['page_pixels'] != full['page_pixels'] or header['box'][3] >= body['box'][1]:
        raise ValueError('Competing cover regions')
    words = [w for w in full['words'] if .07 * width <= w['box'][0] and w['box'][2] <= .93 * width]
    _region_words(words, header)
    _region_words(words, body, financial=True)
    header_words = [w for w in words if header['box'][1] <= (w['box'][1] + w['box'][3]) / 2 <= header['box'][3]]
    header_full_text = ' '.join(line for line, _ in _lines(header_words))
    if _public_words(header_full_text) != _public_words(header['text']):
        raise ValueError('The full and cropped cover header disagree')
    prefix = _lines([w for w in words if w['box'][3] < header['box'][1]])
    routes = [(line, box) for line, box in prefix if ROUTE.fullmatch(line)]
    if len(routes) > 1:
        raise ValueError('Competing postal routing lines')
    issuer = [(line, box) for line, box in prefix if not routes or box[3] < routes[0][1][1]]
    if issuer and _brand(issuer[0][0]):
        issuer = issuer[1:]
    if _public_words(' '.join(line for line, _ in issuer)) != _public_words(ISSUER_ADDRESS):
        raise ValueError('Unknown issuer header content')
    gap_words = [w for w in words if header['box'][3] <= w['box'][1] and w['box'][3] <= body['box'][1]]
    if not re.fullmatch('Dear ' + re.escape(_flat(metadata['sponsor'])) + ':', _flat(' '.join(w['text'] for w in gap_words)), re.I):
        raise ValueError('Cover salutation or intervening content disagrees')
    if any(w['box'][1] > body['box'][3] for w in words):
        raise ValueError('Unknown content after the public cover')
    route_code = ROUTE.fullmatch(routes[0][0])['code'] if routes else None
    _margin_words(full, route_code)
    image = _raster(content, 1, full['page_pixels'])
    try:
        allowed = []
        if routes:
            band = [round(.07 * width), routes[0][1][3] + 3, round(.93 * width), header['box'][1]]
            postal_words = [w['text'] for w in words if band[1] <= w['box'][1] and w['box'][3] <= band[3]]
            if re.search(r'\b(?:paid|fees?|bonus|commission|compensation|amount|premium)\b|\d{2}', ' '.join(postal_words), re.I):
                raise ValueError('Unassigned financial content in the postal band')
            allowed.append(_barcode(image, band))
        # Tesseract can identify a full-page word while its box clips a glyph.
        # The separately read, text-checked regions supply actual positions for
        # that same source ink; do not grow a guessed box around the full read.
        _ink_accounted(image, words + header['words'] + body['words'], allowed)
    finally:
        image.close()
    return {'page': 1, 'role': 'issuer_cover_bound_to_sponsor_period_and_date', 'public_body_word_hash': PUBLIC_BODY_WORDS,
            'postal_barcode_verified': bool(routes), 'postal_routing_code': route_code}


def validate_kaiser_regions(content, bundle):
    """A complete original, both layouts and every monetary cell must agree."""
    from pypdf import PdfReader
    from app.services.extractor import _broker_page_coverage
    from app.services.schedule_a_broker_roster import _fingerprint
    from app.services.schedule_a_closed_source import ClosedSourceProof
    from app.services.schedule_a_kaiser_cover import BLANK, MONTH
    from app.services.schedule_a_kaiser_statement import HEADER, NUMBER, AMOUNT, _decode, _value, _statement_signature
    digest = hashlib.sha256(content).hexdigest()
    pdf = PdfReader(BytesIO(content))
    count = len(pdf.pages)
    if (bundle.get('source_sha256') != digest or not 2 <= count <= 20
            or any(page.get('/Annots') or (page.extract_text() or '').strip() for page in pdf.pages)):
        raise ValueError('Wrong original or non-optical source')
    answers = []
    for mode in (4, 6):
        full = [_record(bundle, page, mode, 'full') for page in range(1, count + 1)]
        core = [_record(bundle, page, mode, 'horizontal_core') for page in range(2, count + 1)]
        packet = []
        for record in core:
            lines = record['text'].splitlines()
            if 'INSURANCE INFORMATION' in record['text'] and lines and _brand(lines[0]):
                lines = lines[1:]
            packet.append((record['page'], '\n'.join(lines)))
            _margin_words(full[record['page'] - 1])
            if _flat(record['text']).casefold() == BLANK.casefold():
                image = _raster(content, record['page'], record['page_pixels'])
                try:
                    _ink_accounted(image, full[record['page'] - 1]['words'])
                finally:
                    image.close()
        metadata, rows, cells, inventory = _decode(packet)
        text = '\n'.join(r['text'] for r in full)
        body = '\n'.join(t for _, t in packet)
        if ([m[1] for m in HEADER.finditer(text)] != [str(n) for n in range(1, 8)]
                or Counter(_value(m[1]) for m in NUMBER.finditer(text)) != Counter(_value(m[1]) for m in NUMBER.finditer(body))
                or any(re.fullmatch(AMOUNT, m[1]) is None for m in re.finditer(r'\$\s*(\S+)', text))):
            raise ValueError('Unassigned or clipped source payments')
        certification, = list(re.finditer(MONTH, body))
        metadata['certification_date'] = certification[0]
        cover = _cover(content, bundle, mode, metadata, certification[0])
        signature = _statement_signature(metadata, rows, cells)
        answers.append((full, packet, rows, cells, metadata, inventory, cover, signature))
    if answers[0][-1] != answers[1][-1]:
        raise ValueError('Independent source regions disagree')
    full, packet, rows, cells, metadata, inventory, cover, _ = answers[0]
    whole = [(r['page'], r['text']) for r in full]
    coverage = {'source_sha256': digest, 'page_count': count, 'pages': _broker_page_coverage(whole),
        'source_read_modes': [4, 6], 'source_contract': metadata['contract'], 'source_carrier_ein': metadata['ein'],
        'source_policy_period': metadata['dates'], 'source_period_label': metadata['period'], 'source_premium': metadata['premium'],
        'recipient_cells': cells, 'physical_money_cells': inventory, 'source_layout': 'Kaiser seven-slot statement',
        'nonpayment_pages': [cover] + metadata.get('nonpayment_pages', []),
        'region_provenance': [{'page': r['page'], 'psm': r['psm'], 'variant': r['variant'], 'box': r['box'],
            'page_pixels': r['page_pixels'], 'text_sha256': hashlib.sha256(r['text'].encode()).hexdigest(),
            'word_boxes_sha256': hashlib.sha256(json.dumps(r['words'], sort_keys=True).encode()).hexdigest()} for r in bundle['records']]}
    if not all(p['readable'] for p in coverage['pages']):
        raise ValueError('Incomplete whole-source readability')
    coverage_hash = hashlib.sha256(json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return whole, rows, coverage, ClosedSourceProof(digest, _fingerprint(rows), coverage_hash)


def _cover_boxes(record):
    """Find captions in the whole page; no expected client value supplies a box."""
    width, height = record['page_pixels']
    words = [w for w in record['words'] if .07 * width <= w['box'][0] and w['box'][2] <= .93 * width]
    lines = _lines(words)
    enclosed, = [box for line, box in lines if line.startswith('Enclosed is your information')]
    reporting, = [box for line, box in lines if re.search(r'\bReporting Period:', line) and box[1] < enclosed[1]]
    salutation, = [box for line, box in lines if re.fullmatch(r'Dear .+:', line) and reporting[1] < box[1] < enclosed[1]]
    email, = [w['box'] for w in words if w['text'].rstrip('.,;').casefold() == '5500-central-team@kp.org' and w['box'][1] > enclosed[1]]
    padding = round(height * .004)
    return {'cover_header': [round(.07 * width), reporting[1] - padding, round(.93 * width), salutation[1] - padding],
            'cover_public_body': [round(.07 * width), enclosed[1] - padding, round(.93 * width), min(height, email[3] + padding)]}


def read_kaiser_regions(content):
    """Capture real text and TSV positions in both modes, with no provider call."""
    pdftoppm, tesseract = shutil.which('pdftoppm'), shutil.which('tesseract')
    if not pdftoppm or not tesseract:
        return None
    digest = hashlib.sha256(content).hexdigest()
    with _READ_LOCK:
        if digest in _READ_CACHE:
            return copy.deepcopy(_READ_CACHE[digest])
    try:
        from pypdf import PdfReader
        from PIL import Image
        from app.services.extractor import normalize_ocr_text
        pdf = PdfReader(BytesIO(content))
        if not 2 <= len(pdf.pages) <= 20 or any(p.get('/Annots') or (p.extract_text() or '').strip() for p in pdf.pages):
            return None
        records = []
        with tempfile.TemporaryDirectory(prefix='kaiser-source-regions-') as directory:
            root = Path(directory)
            source = root / 'source.pdf'
            source.write_bytes(content)
            subprocess.run([pdftoppm, '-png', '-r', '400', str(source), str(root / 'page')],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            images = sorted(root.glob('page-*.png'), key=lambda f: int(re.search(r'(\d+)\.png$', f.name)[1]))
            if len(images) != len(pdf.pages):
                return None

            def capture(image, page, variant, box, mode):
                target, output = root / f'region-{page}-{variant}-{mode}.png', root / f'ocr-{page}-{variant}-{mode}'
                image.crop(tuple(box)).save(target)
                subprocess.run([tesseract, str(target), str(output), '--psm', str(mode), 'txt', 'tsv'],
                               check=True, capture_output=True, timeout=60)
                text = normalize_ocr_text(output.with_suffix('.txt').read_text(encoding='utf-8', errors='replace'))
                with output.with_suffix('.tsv').open(encoding='utf-8', errors='replace', newline='') as table:
                    words = [{'text': r['text'],
                              'box': [int(r['left']) + box[0], int(r['top']) + box[1],
                                      int(r['left']) + int(r['width']) + box[0], int(r['top']) + int(r['height']) + box[1]]}
                             for r in csv.DictReader(table, delimiter='\t') if r['level'] == '5' and r['text'].strip()]
                record = {'page': page, 'variant': variant, 'box': box, 'page_pixels': list(image.size),
                          'psm': mode, 'text': text, 'words': words}
                records.append(record)
                return record

            for page, path in enumerate(images, 1):
                with Image.open(path) as image:
                    width, height = image.size
                    for mode in (4, 6):
                        full = capture(image, page, 'full', [0, 0, width, height], mode)
                        capture(image, page, 'horizontal_core', [round(.07 * width), 0, round(.93 * width), height], mode)
                        if page == 1:
                            for variant, box in _cover_boxes(full).items():
                                capture(image, page, variant, box, mode)
        result = {'source_sha256': digest, 'records': records,
                  'tesseract_version': subprocess.check_output([tesseract, '--version'], text=True, timeout=10).splitlines()[0]}
        with _READ_LOCK:
            if len(_READ_CACHE) >= 2:
                _READ_CACHE.pop(next(iter(_READ_CACHE)))
            _READ_CACHE[digest] = copy.deepcopy(result)
        return result
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
        return None
