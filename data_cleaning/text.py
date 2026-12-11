"""Chuẩn hóa text: Unicode, khoảng trắng, chữ giãn, kiểu đặt dấu tiếng Việt.

`normalize_text` dùng cho content; `normalize_inline` cho title / truy vấn (Indexing phải dùng
cùng `fix_tone_marks` cho truy vấn, nếu không "hoà" sẽ không khớp "hòa").
"""
from __future__ import annotations

import re
import unicodedata

VOWELS = set('aăâeêioôơuưy')
TONES = '̣̀́̉̃'  # huyền, sắc, hỏi, ngã, nặng
# Âm tiết mở oa / oe / uy: kiểu "mới" đặt dấu ở nguyên âm sau (hoà, khoẻ, thuỷ), kiểu phổ biến
# (chiếm ~3/4 dữ liệu) đặt ở nguyên âm đầu (hòa, khỏe, thủy). Đưa tất cả về kiểu phổ biến.
_PAIRS = {}
for v1, v2 in (('o', 'a'), ('o', 'e'), ('u', 'y')):
    for t in TONES:
        for a in (v1, v1.upper()):
            for b in (v2, v2.upper()):
                _PAIRS[a + unicodedata.normalize('NFC', b + t)] = unicodedata.normalize('NFC', a + t) + b
_TONE_RE = re.compile(r'(\w*?)(' + '|'.join(map(re.escape, _PAIRS)) + r')(?!\w)')


def _base(ch: str) -> str:
    return unicodedata.normalize('NFD', ch)[0].lower()


def _fix(m: re.Match) -> str:
    head, pair = m.group(1), m.group(2)
    if head:
        prev = _base(head[-1])
        # "quỷ": u thuộc phụ âm qu; "ngoằ"… : nguyên âm khác đứng trước → không phải âm tiết oa/oe/uy
        if prev in VOWELS or (pair[0] in 'uU' and prev == 'q'):
            return m.group(0)
    return head + _PAIRS[pair]


def fix_tone_marks(text: str) -> str:
    return _TONE_RE.sub(_fix, text)


_INVISIBLE = re.compile('[​‌‍⁠﻿­]')
_CONTROL = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SPACES = re.compile(r'[^\S\n]+')
_SYMBOL_LINE = re.compile(r'^[\W_]+$')  # "|", "-----", "•" … (không chữ, không số)


def _unspace(line: str) -> str:
    """'T r ư ờ n g  Đ ạ i' -> 'Trường Đại' (chữ giãn khi extract PDF)."""
    toks = line.split()
    if len(toks) < 6 or sum(len(t) == 1 for t in toks) < 0.8 * len(toks):
        return line
    words = re.split(r'\s{2,}', line.strip())
    if len(words) > 1:
        return ' '.join(w.replace(' ', '') for w in words)
    return ''.join(toks)


def normalize_inline(s: str) -> str:
    s = unicodedata.normalize('NFC', s or '')
    s = _INVISIBLE.sub('', _CONTROL.sub(' ', s.replace('\xa0', ' ')))
    return fix_tone_marks(_SPACES.sub(' ', s).strip())


def normalize_text(s: str) -> str:
    s = unicodedata.normalize('NFC', s or '').replace('\r\n', '\n').replace('\r', '\n')
    s = _INVISIBLE.sub('', _CONTROL.sub(' ', s.replace('\xa0', ' ')))
    out, blank = [], False
    for line in s.split('\n'):
        line = _SPACES.sub(' ', _unspace(line)).strip()
        if not line:
            if out and not blank:
                out.append('')
            blank = True
            continue
        if _SYMBOL_LINE.match(line):
            continue
        out.append(line)
        blank = False
    while out and not out[-1]:
        out.pop()
    return fix_tone_marks('\n'.join(out))
