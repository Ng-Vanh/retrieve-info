"""Bỏ menu/footer/sidebar theo tần suất dòng (không có HTML gốc để lọc theo thẻ).

Học ở 2 cấp:
- host: dòng xuất hiện ở >= 30% trang HTML của host (và >= 20 trang);
- mục con (host + đoạn path đầu, bỏ vi/en): >= 50% trang của mục (và >= 8 trang) — vd mỗi lab
  trên research.hust.edu.vn có menu riêng.
Dòng 1 từ cũng tính (mục menu "Liên hệ", "VI", "EN").
- khối menu: menu chỉ có trên một số kiểu trang (< 30% host, vd fami) → dòng ngắn (<= 15 từ) có ở
  >= 10 trang (và >= 5% host) chỉ bị xóa khi đứng thành khối >= 3 dòng liền nhau.

Trang còn < MIN_CHARS sau khi bỏ: thân bài không lấy được khi crawl (vd sem.hust.edu.vn chỉ có
title + sidebar "tin mới") → giữ phần còn lại, gắn cờ `thin`. Ngoại lệ: trang liên hệ (địa chỉ, email
lặp ở footer nhưng chính là nội dung) → giữ nguyên, gắn `bp_suspect`; hồ sơ người (tên + học vị)
→ giữ bản đã bỏ menu, không gắn cờ.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit

HOST_FRAC, HOST_DOCS = 0.3, 20
MENU_WORDS, MENU_DOCS, MENU_FRAC, MENU_RUN = 15, 10, 0.05, 3  # khối menu: >= 3 dòng ngắn phổ biến liền nhau
SECTION_FRAC, SECTION_DOCS = 0.5, 8
MIN_CHARS = 100
LANG_SEG = {'vi', 'en', 'en_us', 'vi_vn', 'vn', 'web'}
FOOTER = re.compile(r'^(copyright|bản quyền|©|\(c\)\s*\d{4}|all rights reserved|powered by|thiết kế bởi|designed by)', re.I)
CONTACT_URL = re.compile(r'lien-he|contact', re.I)
# Hồ sơ người: thân trang chỉ là tên + học vị, ngắn là bình thường — giữ bản đã bỏ menu, không gắn thin
PERSON_URL = re.compile(r'con-nguoi|/people/|/person|giang-vien|can-bo|staff|thanh-vien|member|/organs', re.I)


def section(url: str) -> str:
    parts = [s for s in urlsplit(url).path.split('/') if s]
    while parts and parts[0].lower() in LANG_SEG:
        parts.pop(0)
    return parts[0].lower() if len(parts) > 1 else ''  # trang lá ở gốc host không thuộc mục nào


def _lines(text: str) -> set[str]:
    return {l.strip() for l in text.split('\n') if l.strip()}


def learn(docs) -> dict[tuple[str, str], set[str]]:
    """Returns {(host, ''): lines, (host, section): lines}."""
    count, total = defaultdict(Counter), Counter()
    for d in docs:
        if d['doc_type'] != 'html':
            continue
        lines = _lines(d['content'])
        keys = [(d['domain'], '')]
        if sec := section(d['url']):
            keys.append((d['domain'], sec))
        for k in keys:
            total[k] += 1
            count[k].update(lines)
    out = {}
    for k, c in count.items():
        if not k[1]:
            need = max(MENU_DOCS, MENU_FRAC * total[k])
            if menu := {l for l, n in c.items() if n >= need and len(l.split()) <= MENU_WORDS}:
                out[(k[0], '*menu')] = menu
        frac, low = (HOST_FRAC, HOST_DOCS) if not k[1] else (SECTION_FRAC, SECTION_DOCS)
        if total[k] < low:
            continue
        need = max(low, frac * total[k])
        if lines := {l for l, n in c.items() if n >= need}:
            out[k] = lines
    return out


def lines_for(bp: dict, host: str, url: str) -> set[str]:
    return bp.get((host, ''), set()) | bp.get((host, section(url)), set())


def menu_for(bp: dict, host: str) -> set[str]:
    return bp.get((host, '*menu'), set())


def _menu_runs(lines: list[str], menu: set[str], always: set[str]) -> set[int]:
    """Chỉ số các dòng thuộc khối >= MENU_RUN dòng liền nhau đều là dòng menu (dòng trống không cắt khối)."""
    out, run = set(), []
    for i, l in enumerate(lines + ['\x00']):
        s = l.strip()
        if s and (s in menu or s in always):
            run.append(i)
        elif s:
            if sum(lines[j].strip() in menu for j in run) >= MENU_RUN:
                out.update(run)
            run = []
    return out


def strip(content: str, title: str, lines: set[str], url: str = '', menu: set[str] = frozenset()) -> tuple[str, int, str | None]:
    """Returns (new_content, removed_chars, flag) with flag in {None, 'thin', 'bp_suspect'}."""
    all_lines = content.split('\n')
    runs = _menu_runs(all_lines, menu, lines) if menu else set()
    kept = [l for i, l in enumerate(all_lines)
            if not (l.strip() and l.strip() != title and (i in runs or l.strip() in lines or (len(l) < 200 and FOOTER.match(l.strip()))))]
    new = re.sub(r'\n{3,}', '\n\n', '\n'.join(kept)).strip()
    if new == content:
        return content, 0, None
    if len(new) < MIN_CHARS:
        if CONTACT_URL.search(url):
            return content, 0, 'bp_suspect'
        if new and PERSON_URL.search(url):
            return new, len(content) - len(new), None
        return new or title, len(content) - len(new or title), 'thin'
    return new, len(content) - len(new), None
