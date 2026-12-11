"""Metadata: doc_id, site, category, published_at, và thông tin văn bản hành chính."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

from .quality import strip_accents

YEARS = range(1995, 2028)


def doc_id(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def load_sites(md: Path) -> dict[str, str]:
    """hust-edu-vn-websites.md: | [host](url) ... | Chức năng | -> {host: chức năng}"""
    out = {}
    if not md.exists():
        return out
    for line in md.read_text(encoding='utf-8').splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) < 2:
            continue
        desc = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', cells[-1]).strip()
        for host in re.findall(r'\[([a-z0-9.-]+\.hust\.edu\.vn)\]', cells[0]):
            out.setdefault(host, desc)
    return out


CATEGORIES = [  # thứ tự = ưu tiên; khớp trên url + title đã bỏ dấu, chữ thường
    ('regulation', r'quy[- ]che|quy[- ]dinh|quyet[- ]dinh|van[- ]ban|huong[- ]dan|thong[- ]tu|nghi[- ]dinh|regulation'),
    ('admission', r'tuyen[- ]sinh|xet[- ]tuyen|admission|nhap[- ]hoc|chi[- ]tieu'),
    ('scholarship', r'hoc[- ]bong|scholarship'),
    ('jobs', r'tuyen[- ]dung|viec[- ]lam|career|recruit|thuc[- ]tap'),
    ('people', r'giang[- ]vien|can[- ]bo|/person|staff|nhan[- ]su|doi[- ]ngu|thanh[- ]vien|lecturer|faculty-member'),
    ('research', r'nghien[- ]cuu|research|cong[- ]bo|seminar|hoi[- ]thao|de[- ]tai|bai[- ]bao|publication|/lab|phong-thi-nghiem'),
    ('education', r'dao[- ]tao|lich[- ]thi|thoi[- ]khoa[- ]bieu|hoc[- ]phan|hoc[- ]phi|chuong[- ]trinh|ctdt|education|course|mon[- ]hoc|ke[- ]hoach'),
    ('announcement', r'thong[- ]bao|announcement|notice'),
    ('news', r'tin[- ]tuc|/news|su[- ]kien|event'),
    ('about', r'gioi[- ]thieu|about|lich[- ]su|co[- ]cau|to[- ]chuc|lien[- ]he|contact'),
]
_CAT = [(c, re.compile(p)) for c, p in CATEGORIES]


def category(url: str, title: str) -> str:
    key = strip_accents(f'{url} {title}').lower()
    for c, p in _CAT:
        if p.search(key):
            return c
    return 'other'


_URL_DATE = re.compile(r'/((?:19|20)\d{2})/(\d{1,2})(?:/(\d{1,2}))?/')
_VN_DATE = re.compile(r'ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+((?:19|20)\d{2})', re.I)
_NUM_DATE = re.compile(r'\b(\d{1,2})[/.-](\d{1,2})[/.-]((?:19|20)\d{2})\b')
_PDF_DATE = re.compile(r'D:((?:19|20)\d{2})(\d{2})(\d{2})')


def _iso(y, m, d=1):
    try:
        y, m, d = int(y), int(m), int(d or 1)
        if y in YEARS:
            return datetime(y, m, d).date().isoformat()
    except ValueError:
        pass
    return None


def published_at(url: str, content: str, pdf_meta: dict | None = None) -> str | None:
    m = _URL_DATE.search(url)
    if m and (v := _iso(m.group(1), m.group(2), m.group(3))):
        return v
    head = content[:600]  # ngày đăng thường ngay dưới title; sâu hơn dễ gặp ngày sinh, hạn nộp…
    for rx in (_VN_DATE, _NUM_DATE):
        m = rx.search(head)
        if m and (v := _iso(m.group(3), m.group(2), m.group(1))):
            return v
    if pdf_meta:
        m = _PDF_DATE.search(pdf_meta.get('creationDate') or '')
        if m:
            return _iso(*m.groups())
    return None


def crawled_at(ts) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat() if ts else None


# ---------- văn bản hành chính ----------
DOC_NUMBER = re.compile(r'(?:Số|Số hiệu)\s*[:.]?\s*(\d{1,5}\s*/\s*(?:\d{4}\s*/\s*)?[A-ZĐ]{1,6}(?:\s*-\s*[A-ZĐ0-9]{1,12})+)'
                        r'|\b(\d{1,5}/(?:\d{4}/)?(?:QĐ|TB|KH|HD|HĐ|CV|NQ|TT|QC|BC|CT|ĐHBK)(?:-[A-ZĐ0-9]{1,12})*)\b')
ISSUER = re.compile(r'^(BỘ [A-ZÀ-Ỹ ]+|ĐẠI HỌC BÁCH KHOA HÀ NỘI|TRƯỜNG [A-ZÀ-Ỹ ]+|VIỆN [A-ZÀ-Ỹ ]+|KHOA [A-ZÀ-Ỹ ]+|BAN [A-ZÀ-Ỹ ]+|PHÒNG [A-ZÀ-Ỹ ]+|HỘI ĐỒNG [A-ZÀ-Ỹ ]+)$')
SECTION = re.compile(r'^(Chương\s+[IVXLC\d]+|CHƯƠNG\s+[IVXLC\d]+|Điều\s+\d+|Mục\s+\d+|Phần\s+[IVXLC\d]+|PHẦN\s+[IVXLC\d]+)\b[.:]?\s*(.{0,150})')
LEGAL_HINT = re.compile(r'QUYẾT ĐỊNH|CỘNG HÒA XÃ HỘI|Điều 1\b|QUY CHẾ|QUY ĐỊNH|THÔNG BÁO|HƯỚNG DẪN')


def legal(content: str) -> dict | None:
    head = content[:3000]
    if not LEGAL_HINT.search(head):
        return None
    out = {}
    m = DOC_NUMBER.search(head)
    if m:
        out['doc_number'] = re.sub(r'\s+', '', m.group(1) or m.group(2))
    m = _VN_DATE.search(head)
    if m and (v := _iso(m.group(3), m.group(2), m.group(1))):
        out['issued_at'] = v
    for line in head.split('\n')[:12]:
        if ISSUER.match(line.strip()) and 'CỘNG HÒA' not in line:
            out['issuer'] = line.strip()
            break
    sections, pos = [], 0
    for line in content.split('\n'):
        m = SECTION.match(line.strip())
        if m:
            sections.append({'heading': line.strip()[:200], 'offset': pos})
        pos += len(line) + 1
    if len(sections) >= 2:
        out['sections'] = sections[:500]
    return out or None
