import copy
from unittest.mock import patch
import pytest
from app.services.schedule_a_lincoln_regions import corrected_page, corroborated_scanned_lincoln, _pixel_size, _paired_full_values


def record(original='$60.00', first='$0.00', second='$0.00'):
    return {'page_pixels': [5100, 6600], 'words': [
        {'text': 'Totals:', 'box': [100, 200, 180, 220], 'line': [1, 1, 1], 'word': 1},
        {'text': original, 'box': [300, 200, 400, 220], 'line': [1, 1, 1], 'word': 2}],
        'cells': [{'word_index': 1, 'original_text': original, 'word_box': [300, 200, 400, 220],
            'box': [288, 192, 412, 228], 'cell_raster_sha256': 'a' * 64,
            'reads': [{'psm': 6, 'text': first}, {'psm': 7, 'text': second}]}]}


def test_a_currency_ocr_error_is_replaced_only_by_two_cell_owned_reads():
    data = record(); before = copy.deepcopy(data)
    assert corrected_page(data) == 'Totals: $0.00' and data == before


def test_a_real_printed_sixty_is_not_changed_to_zero():
    assert corrected_page(record(first='$60.00', second='$60.00')) == 'Totals: $60.00'


@pytest.mark.parametrize('original', ['$SO.00', '945,549.40', '\u00a2201.82'])
def test_known_glyph_failure_shapes_still_require_independent_physical_values(original):
    assert corrected_page(record(original=original, first='$45,549.40', second='$45,549.40')) == 'Totals: $45549.40'


@pytest.mark.parametrize('fault', ['missing_cell', 'duplicate_cell', 'wrong_owner', 'moved_word', 'moved_crop',
    'unbound_raster', 'missing_mode', 'duplicate_mode', 'numeric_disagreement', 'unreadable_glyph', 'fractional_cent', 'unassigned_currency'])
def test_incomplete_or_disagreeing_cells_stay_held(fault):
    data = record(); cell = data['cells'][0]
    if fault == 'missing_cell': data['cells'] = []
    if fault == 'duplicate_cell': data['cells'].append(copy.deepcopy(cell))
    if fault == 'wrong_owner': cell['original_text'] = '$99.00'
    if fault == 'moved_word': cell['word_box'][0] = 301
    if fault == 'moved_crop': cell['box'][0] = 280
    if fault == 'unbound_raster': cell['cell_raster_sha256'] = ''
    if fault == 'missing_mode': cell['reads'].pop()
    if fault == 'duplicate_mode': cell['reads'][1]['psm'] = 6
    if fault == 'numeric_disagreement': cell['reads'][1]['text'] = '$60.00'
    if fault == 'unreadable_glyph': cell['reads'][0]['text'] = '$SO.00'
    if fault == 'fractional_cent': cell['reads'][0]['text'] = '$0.001'
    if fault == 'unassigned_currency': data['words'].append({'text': '$unknown', 'box': [500, 200, 600, 220], 'line': [1, 1, 1], 'word': 3})
    with pytest.raises(ValueError): corrected_page(data)


def test_unrelated_sources_do_not_start_optical_work():
    with patch('app.services.schedule_a_lincoln_regions.read_lincoln_regions') as read:
        assert corroborated_scanned_lincoln(b'not a source', [{'text': 'Another company report'}]) is None
    read.assert_not_called()


def test_no_metadata_can_turn_a_malformed_source_into_a_complete_packet():
    assert corroborated_scanned_lincoln(b'not a PDF', [{'text': 'LINCOLN LIFE SCHEDULE A REPORTING INFORMATION'}], bundle={}) is None


def test_scanned_page_dimensions_are_preserved_instead_of_forced_to_letter():
    assert _pixel_size(616.32, 794.64) != _pixel_size(612, 792)
    assert _pixel_size(595, 842)[1] > _pixel_size(612, 792)[1]


@pytest.mark.parametrize('size', [(0, 792), (-1, 792), (float('nan'), 792), (612, float('inf')), (5000, 5000)])
def test_unbounded_or_invalid_rasters_stay_held(size):
    with pytest.raises(ValueError): _pixel_size(*size)


def packet_records(original='$0.00', crop='SO.00'):
    return [{'page': p, 'psm': m, **(record(original=original, first=crop, second=crop)
            if p == 2 else {'page_pixels': [5100, 6600], 'words': [], 'cells': []})}
        for p in (1, 2) for m in (4, 6)]


@pytest.mark.parametrize('original,crop,expected', [('$0.00', 'SO.00', '$0.00'), ('$60.00', 'S60.00', '$60.00')])
def test_complete_agreed_page_cells_survive_unreadable_crop_variants(original, crop, expected):
    records = packet_records(original, crop); agreement = _paired_full_values(records)
    for row in records[2:]:
        assert corrected_page(row, verified_full_cells=agreement[(2, row['psm'])]) == 'Totals: ' + expected


def test_a_different_readable_crop_is_still_a_conflict():
    records = packet_records(); records[2]['cells'][0]['reads'][0]['text'] = '$60.00'
    agreement = _paired_full_values(records)
    with pytest.raises(ValueError): corrected_page(records[2], verified_full_cells=agreement[(2, 4)])


@pytest.mark.parametrize('offset', [(0, 200), (200, 0)])
def test_equal_amounts_in_different_physical_rows_or_columns_are_not_agreement(offset):
    records = packet_records(); word = records[3]['words'][1]
    word['box'] = [word['box'][0] + offset[0], word['box'][1] + offset[1], word['box'][2] + offset[0], word['box'][3] + offset[1]]
    agreement = _paired_full_values(records)
    assert agreement[(2, 4)] == agreement[(2, 6)] == {}
    with pytest.raises(ValueError): corrected_page(records[2], verified_full_cells=agreement[(2, 4)])


def test_full_context_different_readable_numbers_are_not_declared_agreed():
    records = packet_records(); records[3]['words'][1]['text'] = '$60.00'
    assert _paired_full_values(records)[(2, 4)] == {}
