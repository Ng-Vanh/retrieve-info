"""Title, cờ chất lượng, ngôn ngữ, quality_score. Không xóa doc nào — chỉ gắn cờ."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit

BAD_TITLES = {'', 'no data', 'untitled', 'trang chủ', 'home', 'index'}
SITE_TITLE_DOCS = 20  # title dùng chung cho > N trang của host = tên site, không phải title bài


def slug_title(url: str) -> str:
    path = unquote(urlsplit(url).path).rstrip('/')
    name = path.rsplit('/', 1)[-1] or urlsplit(url).hostname or ''
    name = re.sub(r'\.(html?|php|aspx?|jsp|sem|pdf|docx?|xlsx?|pptx?)$', '', name, flags=re.I)
    name = re.sub(r'[-_]\d{3,}$', '', name)  # id cuối slug: ...-655917
    return re.sub(r'[-_+\s]+', ' ', name).strip()


_EDGE_PUNCT = ' |»«>•·-–—:*#'
NAV = re.compile(r'(>>|»|›|/)\s*\S+.*(>>|»|›)|^(trang chủ|home)\b', re.I)


def clean_title(t: str, suffixes: set[str]) -> str:
    """Bỏ ký tự trang trí ở mép ("» Đơn vị", "| x |") và đuôi tên site ("… | Trường Điện - Điện tử")."""
    t = t.strip(_EDGE_PUNCT)
    for sep in (' | ', ' - ', ' – ', ' — '):
        if sep in t:
            head, tail = t.rsplit(sep, 1)
            if tail.strip() in suffixes and len(head.strip(_EDGE_PUNCT)) >= 5:
                t = head.strip(_EDGE_PUNCT)
            break
    return t


def fix_title(doc: dict, shared_titles: set[str], bp_lines: set[str], common_lines: set[str] = frozenset(),
              suffixes: set[str] = frozenset()) -> tuple[str, str | None]:
    """Returns (title, how) with how in {None, 'content', 'url'}.

    Title "xấu" = rỗng / "No data" / dùng chung cho > SITE_TITLE_DOCS trang (tên site, tên lab).
    Thay bằng dòng đầu có nghĩa của content (không phải menu, không phải dòng hay đứng đầu trang
    khác của host — tên đơn vị, breadcrumb), nếu không có thì từ slug URL.
    """
    t = clean_title(doc['title'], suffixes)
    if t.lower() not in BAD_TITLES and doc['title'] not in shared_titles and t not in shared_titles:
        return t, None
    for line in doc['content'].split('\n')[:15]:
        s = line.strip().strip(_EDGE_PUNCT)
        if (line.strip() in bp_lines or s in common_lines or s in shared_titles or s == t or NAV.search(s)
                or not (10 <= len(s) <= 200) or not (2 <= len(s.split()) <= 30)):
            continue
        if sum(c.isalpha() for c in s) < 0.6 * len(s):
            continue
        return s, 'content'
    slug = slug_title(doc['url'])
    if len(slug.split()) < 3:  # "tin tuc" -> thêm đoạn path trước: "smse polymer lab tin tuc"
        parts = [p for p in unquote(urlsplit(doc['url']).path).split('/') if p]
        if len(parts) >= 2:
            slug = re.sub(r'[-_+\s]+', ' ', parts[-2]).strip() + ' ' + slug
    return slug or t, 'url'


# ---------- language ----------
_VI = set('ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ')


def language(text: str, url: str) -> str:
    sample = text[:5000].lower()
    letters = sum(c.isalpha() for c in sample)
    if letters < 50:
        return 'en' if re.search(r'/en(/|$)', url) else 'vi'
    ratio = sum(c in _VI for c in sample) / letters
    if ratio >= 0.05:
        return 'vi'
    if ratio < 0.01:
        return 'en'
    return 'mixed'


# ---------- flags ----------
CONTACT_URL = re.compile(r'lien-he|contact|con-nguoi|/people/|person|giang-vien|can-bo|staff|nhan-su|thanh-vien|member|phong-ban|don-vi', re.I)
LISTING_URL = re.compile(r'/(tag|tags|category|categories|danh-muc|chuyen-muc|author|tac-gia|archives?)(/|$)|/page/\d+|[?&]page=\d+', re.I)
ERROR_TEXT = re.compile(r'(404|không tìm thấy trang|trang không tồn tại|page not found|not found|nothing found|can.t find what you|không có dữ liệu|vui lòng đăng nhập|please log ?in|access denied)', re.I)
MSSV = re.compile(r'\b20\d{6}\b')
PERSON_LINE = re.compile(r'\b(Nguyễn|Trần|Lê|Phạm|Hoàng|Huỳnh|Phan|Vũ|Võ|Đặng|Bùi|Đỗ|Hồ|Ngô|Dương|Lý)\s+\w+.*\b(\d{1,2}[/.-]\d{1,2}[/.-](19|20)\d{2}|20\d{6})\b')


def flags(doc: dict) -> list[str]:
    text, url = doc['content'], doc['url']
    f = []
    n = len(text)
    if n < 100 and not CONTACT_URL.search(url):
        f.append('short')
    if n > 50_000:
        f.append('long')
    if doc['doc_type'] == 'html':
        lines = [l for l in text.split('\n') if l.strip()]
        shortish = sum(len(l.split()) < 6 for l in lines)
        if LISTING_URL.search(url) or (len(lines) >= 20 and shortish > 0.75 * len(lines) and n < 1500
                                       and not CONTACT_URL.search(url)):
            f.append('listing')
        if n < 600 and ERROR_TEXT.search(text[:300]):
            f.append('error_page')
    if len(set(MSSV.findall(text))) >= 20 or len(PERSON_LINE.findall(text)) >= 20:
        f.append('personal_list')
    return f


PENALTY = {'thin': .5, 'short': .4, 'listing': .4, 'error_page': .8, 'personal_list': .5, 'bp_suspect': .2, 'long': .1}


def score(doc: dict) -> float:
    s = 1.0 - sum(PENALTY.get(f, 0) for f in doc['quality_flags'])
    text = doc['content'][:20000]
    if text and sum(c.isalpha() for c in text) / len(text) < 0.5:
        s -= .2  # chủ yếu số / ký hiệu (bảng số liệu)
    if doc.get('title_fixed') == 'url':
        s -= .1
    if doc.get('duplicate_of'):
        s -= .3
    return round(max(0.0, min(1.0, s)), 3)


def strip_accents(s: str) -> str:
    s = unicodedata.normalize('NFD', s.replace('đ', 'd').replace('Đ', 'D'))
    return ''.join(c for c in s if not unicodedata.combining(c))
