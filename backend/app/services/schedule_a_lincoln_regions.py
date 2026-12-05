"""Original-byte optical cells for image-only Lincoln reporting packets.

No currency glyph or digit is repaired by substitution. Two complete lossless
page reads retain their word coordinates; each monetary word is reread from
its own original raster cell in both single-line and block modes. Consumers
must still prove policy ownership and reconcile the complete payment flow.
"""
from collections import OrderedDict
import copy
import csv
import hashlib
import math
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
from pypdf.errors import PdfReadError

_LOCK = threading.RLock()
_CACHE = OrderedDict()
_CANDIDATE = re.compile(r'[$\u00a2\u00a3\u20acS]?[\dSOso,]+\.[\dSOso]{2}')
_LITERAL = re.compile(r'\$?\s*(?:\d+|\d{1,3}(?:,\d{3})+)\.\d{2}')


def _pixel_size(width, height):
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        raise ValueError('Invalid source page size')
    pixels = [math.ceil(width * (600 / 72)), math.ceil(height * (600 / 72))]
    if max(pixels) > 9000 or pixels[0] * pixels[1] > 50_000_000:
        raise ValueError('Source raster exceeds the bounded optical workload')
    return pixels


def _words(path):
    with path.open(encoding='utf-8', errors='replace', newline='') as stream:
        result = []
        for row in csv.DictReader(stream, delimiter='\t'):
            if row['level'] != '5' or not row['text'].strip():
                continue
            x, y, width, height = (int(row[k]) for k in ['left', 'top', 'width', 'height'])
            if width <= 0 or height <= 0:
                raise ValueError('Unreadable word geometry')
            result.append({'text': row['text'], 'box': [x, y, x + width, y + height],
                'line': [int(row[k]) for k in ['block_num', 'par_num', 'line_num']],
                'word': int(row['word_num'])})
        return result


def _paired_full_values(records):
    """Agree on a monetary cell by its source position, never by totals."""
    from decimal import Decimal
    result = {(r['page'], r['psm']): {} for r in records}

    def same_cell(left, right):
        a, b = left['box'], right['box']
        # A skipped currency glyph can shorten the left edge of one word.
        # Preserve the same baseline and final digit; a neighboring column
        # or row cannot qualify merely because its amount happens to match.
        return (max(abs(a[1] - b[1]), abs(a[3] - b[3]), abs(a[2] - b[2])) <= 2
            and abs(a[0] - b[0]) <= max(a[3] - a[1], b[3] - b[1]))

    for page in (1, 2):
        left, right = [next(r for r in records if r['page'] == page and r['psm'] == mode) for mode in (4, 6)]
        a = [(i, w) for i, w in enumerate(left['words']) if _CANDIDATE.fullmatch(w['text'])]
        b = [(i, w) for i, w in enumerate(right['words']) if _CANDIDATE.fullmatch(w['text'])]
        for index, word in a:
            candidates = [(j, other) for j, other in b if same_cell(word, other)]
            if len(candidates) != 1:
                continue
            other_index, other = candidates[0]
            if len([w for _, w in a if same_cell(w, other)]) != 1:
                continue
            literals = [w['text'].strip() for w in (word, other)]
            if not all(_LITERAL.fullmatch(value) for value in literals):
                continue
            values = [Decimal(value.replace('$', '').replace(',', '').strip()) for value in literals]
            if values[0] == values[1]:
                result[(page, 4)][index] = values[0]
                result[(page, 6)][other_index] = values[0]
    return result


def corrected_page(record, *, verified_full_cells=None):
    """Rebuild lines only from position-owned, independently reread cash cells."""
    from decimal import Decimal
    words = record['words']
    replacements = {}
    cells = record.get('cells', [])
    expected = {i for i, word in enumerate(words) if _CANDIDATE.fullmatch(word['text'])}
    if {cell.get('word_index') for cell in cells} != expected or len(cells) != len(expected):
        raise ValueError('Incomplete or duplicate monetary-cell coverage')
    for cell in cells:
        index = cell['word_index']; word = words[index]
        if cell.get('original_text') != word['text'] or cell.get('word_box') != word['box']:
            raise ValueError('Monetary-cell ownership changed')
        left, top, right, bottom = word['box']
        width, height = record['page_pixels']
        if (cell.get('box') != [max(0, left - 12), max(0, top - 8), min(width, right + 12), min(height, bottom + 8)]
                or not re.fullmatch(r'[a-f0-9]{64}', cell.get('cell_raster_sha256', ''))):
            raise ValueError('Unbound physical monetary rectangle')
        values = cell.get('reads', [])
        if len(values) != 2 or {v.get('psm') for v in values} != {6, 7}:
            raise ValueError('Missing independent monetary segmentation')
        parsed = []
        for value in values:
            literal = value.get('text', '').strip()
            if not _LITERAL.fullmatch(literal):
                parsed.append(None)
                continue
            parsed.append(Decimal(literal.replace('$', '').replace(',', '').strip()))
        agreed = (verified_full_cells or {}).get(index)
        if agreed is not None:
            if any(value is not None and value != agreed for value in parsed):
                raise ValueError('A readable monetary cell contradicts the complete page reads')
            replacements[index] = '$' + format(agreed, '.2f')
        else:
            if None in parsed:
                raise ValueError('Unclear monetary glyph remains')
            if parsed[0] != parsed[1]:
                raise ValueError('Independent monetary cells disagree')
            replacements[index] = '$' + format(parsed[0], '.2f')
    groups = OrderedDict()
    for index, word in enumerate(words):
        text = replacements.get(index, word['text'])
        # A currency-bearing word that was not read as a physical monetary
        # cell cannot disappear during line reconstruction.
        if '$' in text and index not in replacements:
            raise ValueError('Unassigned currency word')
        groups.setdefault(tuple(word['line']), []).append((word['word'], text))
    return '\n'.join(' '.join(text for _, text in sorted(items)) for items in groups.values())


def read_lincoln_regions(content):
    """Capture complete lossless pages and original monetary word cells.

    A bounded two-page scan is a cover plus one completed reporting worksheet;
    readers must separately establish those roles. No DB or vendor transport
    is used. Unknown forms, annotations and native overlays remain held.
    """
    tesseract = shutil.which('tesseract')
    if not tesseract:
        return None
    digest = hashlib.sha256(content).hexdigest()
    with _LOCK:
        if digest in _CACHE:
            _CACHE.move_to_end(digest)
            return copy.deepcopy(_CACHE[digest])
        try:
            import pypdfium2 as pdfium
            from pypdf import PdfReader
            from app.services.schedule_a_closed_source import _PDFIUM_LOCK
            native = PdfReader(BytesIO(content)); root = native.trailer['/Root']
            if (len(native.pages) != 2 or len(content) > 25_000_000
                    or root.get('/AcroForm') or root.get('/OCProperties')
                    or (root.get('/Names') or {}).get('/EmbeddedFiles')
                    or any(p.get('/Annots') or (p.extract_text() or '').strip() for p in native.pages)):
                return None
            records = []
            with tempfile.TemporaryDirectory(prefix='lincoln-original-cells-') as directory:
                folder = Path(directory)
                for number in [1, 2]:
                    with _PDFIUM_LOCK, pdfium.PdfDocument(content) as document:
                        page = document[number - 1]
                        _pixel_size(page.get_width(), page.get_height())
                        image = page.render(scale=600 / 72).to_pil()
                    raster = folder / f'page-{number}.png'; image.save(raster)
                    raster_sha = hashlib.sha256(raster.read_bytes()).hexdigest()
                    for mode in [4, 6]:
                        prefix = folder / f'page-{number}-{mode}'
                        subprocess.run([tesseract, str(raster), str(prefix), '--psm', str(mode), 'txt', 'tsv'],
                            check=True, capture_output=True, timeout=60)
                        words = _words(prefix.with_suffix('.tsv'))
                        if not words:
                            return None
                        record = {'page': number, 'psm': mode, 'dpi': 600, 'page_pixels': list(image.size),
                            'raster_sha256': raster_sha, 'text': prefix.with_suffix('.txt').read_text(encoding='utf-8', errors='replace'),
                            'words': words, 'cells': []}
                        candidates = [(i, word) for i, word in enumerate(words) if _CANDIDATE.fullmatch(word['text'])]
                        if len(candidates) > 100:
                            return None
                        for index, word in candidates:
                            left, top, right, bottom = word['box']
                            # Keep neighboring lines and adjacent columns out
                            # of this read; no thresholding or glyph editing.
                            box = [max(0, left - 12), max(0, top - 8), min(image.width, right + 12), min(image.height, bottom + 8)]
                            cell = folder / f'cell-{number}-{mode}-{index}.png'; image.crop(tuple(box)).save(cell)
                            reads = []
                            for segmentation in [6, 7]:
                                response = subprocess.run([tesseract, str(cell), 'stdout', '--psm', str(segmentation)],
                                    check=True, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20)
                                reads.append({'psm': segmentation, 'text': response.stdout})
                            record['cells'].append({'word_index': index, 'original_text': word['text'], 'word_box': word['box'],
                                'box': box, 'cell_raster_sha256': hashlib.sha256(cell.read_bytes()).hexdigest(), 'reads': reads})
                        records.append(record)
                    image.close()
            bundle = {'source_sha256': digest, 'page_count': 2, 'records': records,
                'tesseract_version': subprocess.check_output([tesseract, '--version'], text=True, timeout=10).splitlines()[0]}
            _CACHE[digest] = copy.deepcopy(bundle)
            while len(_CACHE) > 2:
                _CACHE.popitem(last=False)
            return bundle
        except (OSError, ValueError, KeyError, TypeError, PdfReadError, subprocess.SubprocessError):
            return None


def corroborated_scanned_lincoln(content, source_reads, *, bundle=None):
    """Attest only two complete, cell-verified and reconciled optical packets."""
    import json
    from datetime import datetime
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    from app.models import ScheduleABrokerPaymentComponent
    from app.services.extractor import _read_scanned_lincoln_broker_roster, _broker_page_coverage
    from app.services.schedule_a_native_brokers import mark_closed_roster
    from app.services.schedule_a_broker_roster import _fingerprint
    from app.services.schedule_a_closed_source import ClosedSourceProof
    # Never run the expensive optical path on an unrelated document.
    if not any(re.search(r'LINCOLN.*(?:LIFE|ANNUITY)', r.get('text', ''), re.I)
               and 'SCHEDULE A REPORTING INFORMATION' in r.get('text', '').upper()
               for r in source_reads or []):
        return None
    try:
        digest = hashlib.sha256(content).hexdigest()
        pdf = PdfReader(BytesIO(content)); root = pdf.trailer['/Root']
        if (len(pdf.pages) != 2 or root.get('/AcroForm') or root.get('/OCProperties')
                or (root.get('/Names') or {}).get('/EmbeddedFiles')
                or any(p.get('/Annots') or (p.extract_text() or '').strip() or not list(p.images) for p in pdf.pages)):
            return None
        bundle = bundle if bundle is not None else read_lincoln_regions(content)
        if not bundle or bundle.get('source_sha256') != digest or bundle.get('page_count') != 2:
            return None
        records = bundle.get('records', [])
        if len(records) != 4 or {(r.get('page'), r.get('psm')) for r in records} != {(p, m) for p in (1, 2) for m in (4, 6)}:
            return None
        import pypdfium2 as pdfium
        from app.services.schedule_a_closed_source import _PDFIUM_LOCK
        with _PDFIUM_LOCK, pdfium.PdfDocument(content) as physical:
            dimensions = [_pixel_size(physical[p].get_width(), physical[p].get_height()) for p in range(2)]
        full_values = _paired_full_values(records)
        packets = []; identities = []; scalar_roles = []
        for mode in (4, 6):
            selected = sorted((r for r in records if r['psm'] == mode), key=lambda r: r['page'])
            if any(r.get('dpi') != 600 or r.get('page_pixels') != dimensions[r['page'] - 1]
                   or not re.fullmatch(r'[a-f0-9]{64}', r.get('raster_sha256', '')) for r in selected):
                return None
            pages = [(r['page'], corrected_page(r, verified_full_cells=full_values[(r['page'], r['psm'])])) for r in selected]
            retained = sorted((r['page'], r['text']) for r in source_reads
                if r.get('source_sha256') == digest and r.get('psm') == mode
                and type(r.get('page')) is int and isinstance(r.get('text'), str))
            if [p for p, _ in retained] != [1, 2]:
                return None
            cover, statement = retained[0][1], retained[1][1]
            if (statement.upper().count('SCHEDULE A REPORTING INFORMATION') != 1
                    or 'Dear Client:' not in cover or 'Enclosure' not in cover):
                return None
            header = statement.split('2. Insurance fee', 1)
            if len(header) != 2:
                return None
            contracts = re.findall(r'Contract\s+or\s+identification\s+number\s*:\s*([A-Z0-9]+(?:[ \t]+\d{5})?)[ \t]*$', header[0], re.I | re.M)
            eins = re.findall(r'\b\d{2}-\d{7}\b', header[0])
            naics = re.findall(r'NAIC\s+code\s*:\s*(\d{5})\b', header[0], re.I)
            insurer = re.findall(r'Name of insurance carrier:\s*([^\n]+)', header[0], re.I)
            periods = re.findall(r'\b(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\b', header[0])
            if (len(contracts) != 1 or len(eins) != 1 or len(naics) != 1 or len(insurer) != 1
                    or not periods or len(set(periods)) != 1):
                return None
            if datetime.strptime(periods[0][0], '%m/%d/%Y') > datetime.strptime(periods[0][1], '%m/%d/%Y'):
                return None
            company = insurer[0].casefold()
            if company not in {'the lincoln national life insurance company', 'lincoln life & annuity company of new york',
                               'lincoln life and annuity company of new york'}:
                return None
            contract = re.sub(r'\s+', '', contracts[0])
            # The cover is a separate policy-owned read, never a payee source.
            cover_id = re.findall(r'Group Policy Number:\s*([A-Z0-9]+)', cover, re.I)
            cover_period = re.findall(r'Schedule A Reporting For:\s*(\d{2}/\d{2}/\d{4})\s+to\s+(\d{2}/\d{2}/\d{4})', cover, re.I)
            if len(cover_id) != 1 or cover_id[0] != contracts[0].split()[0] or cover_period != [periods[0]]:
                return None
            # Retain a complete valid identity agreed by both original reads.
            # An invalid alternative reporting-unit OCR is not a new policy
            # number. Any different *valid* new primary identity still holds.
            fresh_header = pages[1][1].split('2. Insurance fee', 1)
            if (len(fresh_header) != 2 or pages[1][1].upper().count('SCHEDULE A REPORTING INFORMATION') != 1
                    or len(re.findall(r'Contract\s+or\s+identification\s+number', pages[1][1], re.I)) != 1):
                return None
            new_contracts = re.findall(r'Contract\s+or\s+identification\s+number\s*:\s*([A-Z0-9]+(?:[ \t]+\d{5})?)[ \t]*$', fresh_header[0], re.I | re.M)
            if new_contracts and new_contracts != contracts:
                return None
            fresh_base = re.findall(r'Contract\s+or\s+identification\s+number\s*:\s*([A-Z0-9]+)', fresh_header[0], re.I)
            fresh_cover = re.findall(r'Group Policy Number:\s*([A-Z0-9]+)', pages[0][1], re.I)
            if fresh_base != [contracts[0].split()[0]] or fresh_cover != cover_id:
                return None
            if (re.findall(r'\b\d{2}-\d{7}\b', fresh_header[0]) != eins
                    or re.findall(r'NAIC\s+code\s*:\s*(\d{5})\b', fresh_header[0], re.I) != naics
                    or re.findall(r'Name of insurance carrier:\s*([^\n]+)', fresh_header[0], re.I) != insurer
                    or set(re.findall(r'\b(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\b', fresh_header[0])) != set(periods)):
                return None
            identities.append((contract, eins[0], naics[0], company, periods[0]))
            # The cover identifies the policy separately from the zero unit
            # printed after it on the reporting worksheet. Do not derive a
            # shorter identifier by trimming an unseparated numeric string.
            split_contract = contracts[0].split()
            base = split_contract[0] if len(split_contract) == 2 and split_contract[1] == '00000' else None
            from app.services.schedule_a_lincoln_primary import PREMIUM_PATTERN
            premium = PREMIUM_PATTERN.findall(pages[1][1])
            if len(premium) > 1:
                return None
            scalar_roles.append({'policy_base': base, 'reporting_unit': '00000' if base else None,
                'contract_reporting_quote': '(d) Contract or identification number: ' + base + ' 00000' if base else None,
                'premium_charges': premium[0].replace('$', '').replace(',', '') if premium else None})
            packets.extend({'page': p, 'psm': mode, 'text': text, 'source_sha256': digest} for p, text in pages)
        if identities[0] != identities[1] or scalar_roles[0] != scalar_roles[1] or any(len({r['raster_sha256'] for r in records if r['page'] == p}) != 1 for p in (1, 2)):
            return None
        pages, rows = _read_scanned_lincoln_broker_roster(packets, digest, 2)
        if not rows:
            return None
        for row_index, row in enumerate(rows):
            row.payment_components = [ScheduleABrokerPaymentComponent(
                component_id=f'page-{row.source_page}-{row_index}-{category}-{index}', source_page=row.source_page,
                source_label=item.purpose or category, amount=item.amount,
                source_text=(row.commission_source_text if category == 'Commissions' else row.fee_source_text))
                for category, items in [('Commissions', row.commission_rows), ('Fees', row.fee_rows)]
                for index, item in enumerate(items)]
        mark_closed_roster(rows, 'Two complete lossless source packets agree on position-owned monetary cells; independent crops recover unreadable cells. Any different readable number remains held. Every recipient subtotal and printed category total reconciles.')
        coverage = {'source_sha256': digest, 'page_count': 2, 'pages': _broker_page_coverage(pages),
            'source_contract': identities[0][0], 'source_carrier_ein': identities[0][1],
            'lincoln_primary_roles': scalar_roles[0],
            'source_policy_period': list(identities[0][4]), 'source_read_modes': [4, 6],
            'source_money_cell_modes': [6, 7],
            'full_context_agreed_money_cells': sum(len(values) for values in full_values.values()),
            'optical_geometry_sha256': hashlib.sha256(json.dumps(bundle, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}
        return pages, rows, coverage, ClosedSourceProof(digest, _fingerprint(rows),
            hashlib.sha256(json.dumps(coverage, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
    except (ValueError, TypeError, KeyError, IndexError, OSError, ArithmeticError, PdfReadError):
        return None
