"""Independently account for the three fixed decorative Sun Life bullets.

This cover-page check never verifies a financial page or recipient roster.
Every non-bullet character still passes the normal full geometry comparison.
"""
import json
from datetime import datetime
from pathlib import Path
import re

from app.services.schedule_a_native_word_geometry import character_geometry_agrees

PUBLIC = json.loads(Path(__file__).with_name('schedule_a_sunlife_public.json').read_text())
TOPS = [358.56, 371.28, 396.24]


def _key(text):
    return re.sub(r'\s+', '', str(text or '')).casefold()


def cover_words_agree(physical, independent):
    """Allow only the known three public bullet glyphs in their fixed slots."""
    bullets = [c for c in physical.chars if c['text'] == '●']
    if (len(bullets) != 3 or abs(physical.width - 612) > .01 or abs(physical.height - 792) > .01
            or any(c['fontname'] != 'unknown' or abs(c['size'] - .24) > .01
                or abs(c['x0'] - 50.4) > .01 or abs(c['x1'] - 56.4) > .01
                or abs(c['bottom'] - c['top'] - .24) > .01 for c in bullets)
            or any(abs(c['top'] - top) > .01 for c, top in zip(sorted(bullets, key=lambda c:c['top']), TOPS))):
        return False
    indexes = []; other_bullets = []
    for index in range(independent.count_chars()):
        if independent.get_text_range(index, 1) == '●':
            other_bullets.append(index)
        else:
            indexes.append(index)
    if len(other_bullets) != 3:
        return False
    filtered = physical.filter(lambda obj:not (obj.get('object_type') == 'char' and obj.get('text') == '●'))
    # The independent decoder orders decorative bullets differently from the
    # native paragraph extractor. Verify the complete fixed public wording in
    # both reads before accounting for those three glyphs separately.
    for text in [filtered.extract_text(x_tolerance=1, y_tolerance=2), independent.get_text_range()]:
        text = _key(text.replace('●', ''))
        start, end = text.find('dearvaluedcustomer:'), text.find('sincerely,')
        if start < 0 or end < start or text.count('dearvaluedcustomer:') != 1 or text.count('sincerely,') != 1:
            return False
        if text[start:end] != _key(PUBLIC['cover_core']):
            return False

    class RemainingCharacters:
        def count_chars(self): return len(indexes)
        def get_text_range(self, index, count):
            if count != 1: raise ValueError('Only single-character ownership checks are supported')
            return independent.get_text_range(indexes[index], count)
        def get_charbox(self, index, **kwargs):
            return independent.get_charbox(indexes[index], **kwargs)
        def get_text_bounded(self, *args): return independent.get_text_bounded(*args)

    return character_geometry_agrees(filtered, RemainingCharacters(), physical.height)


def cover_metadata(physical, independent, *, account, carrier, recipients):
    """Account for every cover word in a fixed public or typed metadata role."""
    if not cover_words_agree(physical, independent) or physical.find_tables():
        raise ValueError('Complete Sun Life cover words do not agree')
    regions = {
        'barcode': (17,15,60,20), 'counter': (575,10,591,21),
        'issuer': (388,20,558,110), 'sponsor': (64,103,380,176),
        'date': (388,135,558,155), 'subject': (50,187,563,212),
        'body': (50,218,563,711), 'brand': (50,717,563,740),
        'footer_code': (17,771,60,776),
    }
    words = physical.extract_words(x_tolerance=1,y_tolerance=2)
    data = {key:[] for key in regions}
    for word in words:
        if word['text'] == '●': continue
        x=(word['x0']+word['x1'])/2; y=(word['top']+word['bottom'])/2
        owners=[key for key,(left,top,right,bottom) in regions.items() if left<=x<=right and top<=y<=bottom]
        if len(owners)!=1: raise ValueError('Unaccounted Sun Life cover content')
        data[owners[0]].append(word['text'])
    text={key:' '.join(value) for key,value in data.items()}
    policy=str(account[1]).strip()
    barcode=re.fullmatch(r'(\d{6})-(\d{8})-([A-Za-z0-9/-]+)',_key(text['barcode']))
    if not barcode or barcode[3]!=_key(policy) or _key(text['footer_code'])!='ebg'+barcode[0]:
        raise ValueError('Competing cover policy identifier')
    datetime.strptime(barcode[2],'%m%d%Y')
    if not re.fullmatch(r'[1-9]\d{0,5}',text['counter']): raise ValueError('Unclear cover page number')
    cover_issuers={
        'sunlifeassurancecompanyofcanada':'Sun Life Assurance Company of Canada',
        'sunlifeandhealthinsurancecompany(u.s.)':'Sun Life and Health Insurance Company',
    }
    if _key(carrier) not in cover_issuers: raise ValueError('Unknown cover insurer')
    issuer=cover_issuers[_key(carrier)]+' PO Box 419596 Kansas City, MO 64141-6596 email: ebg_commissions@sunlife.com Tel: 1-800-440-1311'
    if _key(text['issuer'])!=_key(issuer): raise ValueError('Unaccounted issuer/contact text')
    sponsor=_key(text['sponsor']).replace('attn:benefitadministrator','')
    alphanumeric=lambda s:re.sub(r'[^a-z0-9]','',_key(s))
    if alphanumeric(sponsor)!=alphanumeric(account[0]): raise ValueError('Cover sponsor/account address differs')
    if datetime.strptime(text['date'],'%B %d, %Y')!=datetime.strptime(account[2],'%m/%d/%Y'):
        raise ValueError('Cover preparation dates differ')
    subject='Re: Schedule A (Form 5500) Insurance Information Group Policy Number: '+policy
    if _key(text['subject'])!=_key(subject): raise ValueError('Unaccounted cover subject')
    body=_key(text['body']);marker='sincerely,brokerservices'
    if body.count(marker)!=1: raise ValueError('Incomplete cover closing')
    core,tail=body.split(marker)
    if core!=_key(PUBLIC['cover_core']): raise ValueError('Unaccounted public letter wording')
    if not tail.endswith('enclosure'): raise ValueError('Unaccounted cover continuation')
    copy=tail[:-len('enclosure')]
    if copy:
        if not copy.startswith('cc.'): raise ValueError('Unaccounted cover copy recipient')
        names=copy[3:].split(',')
        if {alphanumeric(n) for n in names}!={alphanumeric(n) for n in recipients}:
            raise ValueError('Cover copies do not agree with source recipients')
    brands={
        'sunlifeassurancecompanyofcanada':'Sun Life Assurance of Canada',
        'sunlifeandhealthinsurancecompany(u.s.)':'Sun Life and Health Insurance Company (U.S.)',
    }
    if _key(carrier) not in brands: raise ValueError('Unknown legal insurer')
    brand=brands[_key(carrier)]+' is a member of the Sun Life group of companies. www.sunlife.com/us'
    if _key(text['brand'])!=_key(brand): raise ValueError('Unaccounted corporate footer')
    return {'printed_page':int(text['counter']),'policy':policy,'barcode':barcode[0]}
