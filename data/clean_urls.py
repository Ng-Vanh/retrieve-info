"""Bước 1: chuẩn hóa + lọc + dedupe URL -> danh sách sẵn để crawl.

Usage: python scripts/clean_urls.py data/hust_urls_filtered.txt data/urls_clean.tsv
Output TSV: url<TAB>host<TAB>doc_type (url = URL để crawl, xem fetch_url)   (+ in thống kê lý do bị loại)
"""
import re
import sys
from collections import Counter
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, unquote, quote

DOC_EXT = {"pdf": "pdf", "doc": "word", "docx": "word", "xls": "excel", "xlsx": "excel",
           "ppt": "ppt", "pptx": "ppt"}
JUNK_EXT = {"jpg", "jpeg", "png", "gif", "bmp", "svg", "webp", "ico", "tif", "tiff",
            "mp4", "avi", "mov", "wmv", "flv", "mkv", "mp3", "wav", "ogg",
            "css", "js", "json", "xml", "zip", "rar", "7z", "gz", "tar", "exe", "apk", "msi",
            "woff", "woff2", "ttf", "eot", "otf", "swf", "txt", "csv"}
NOISE_PARAMS = re.compile(r"^(utm_.*|fbclid|gclid|jsessionid|phpsessid|sid|redirect|ref|lang|"
                          r"spc\..*|f\..*|_ga|mc_.*|view)$", re.I)
UUID_ENTITY = re.compile(r"^/(entities/[a-z]+|items)/[0-9a-f-]{36}$", re.I)

JUNK_PATH = [
    ("tag", re.compile(r"/(tag|tags)/", re.I)),
    ("author", re.compile(r"/author/", re.I)),
    ("pagination", re.compile(r"/page[-/]\d+/?(\?|$)", re.I)),
    ("feed", re.compile(r"/(rss|feed|atom)(/|\.|$)", re.I)),
    ("savefile", re.compile(r"/savefile/", re.I)),      # bản tải về trùng với bài gốc
    ("print", re.compile(r"/(print|in-bai-viet)/", re.I)),
    ("login", re.compile(r"/(login|logout|wp-admin|wp-login|user/(login|register|password))", re.I)),
    ("action", re.compile(r"(banners/click|lich-lam-viec/export|_struts_action|p_p_lifecycle=1|/calendar/)", re.I)),
]
LOGIN_HOSTS = re.compile(r"^(mail|sso|webmail|lms|dk-sis|ctt-sis|qldt)\.", re.I)
# eHUST: chỉ phần tin tức công khai (thay thế ctt.hust.edu.vn, nay redirect sang đây); còn lại cần đăng nhập
PUBLIC_PATHS = {"e.hust.edu.vn": ("/students/news",)}
PAGE_PARAMS = re.compile(r"^(page|p|paged|start|offset|limit|sort|order|orderby)$", re.I)


def normalize(url: str):
    p = urlsplit(url.strip())
    host = (p.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    path = quote(unquote(p.path), safe="/%:@!$&'()*+,;=-._~") or "/"
    path = re.sub(r"/{2,}", "/", path)
    path = re.sub(r"/(index|default)\.(php|html?|aspx?)$", "/", path, flags=re.I)
    if len(path) > 1:
        path = path.rstrip("/")
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not NOISE_PARAMS.match(k)]
    if host == "dlib.hust.edu.vn" and UUID_ENTITY.match(path):
        q = []  # gộp mọi biến thể filter của 1 item/person về 1 URL
    return host, path, q


def classify(url: str):
    """Trả về (reason_drop | None, normalized_url, host, doc_type)."""
    try:
        host, path, q = normalize(url)
    except ValueError:
        return "invalid", None, None, None
    if not (host == "hust.edu.vn" or host.endswith(".hust.edu.vn")):
        return "offsite", None, None, None
    if LOGIN_HOSTS.match(host):
        return "login_host", None, None, None
    if host in PUBLIC_PATHS and not path.startswith(PUBLIC_PATHS[host]):
        return "login_host", None, None, None
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    if ext in JUNK_EXT:
        return "junk_ext", None, None, None
    full = path + ("?" + urlencode(q) if q else "")
    for name, rx in JUNK_PATH:
        if rx.search(full):
            return name, None, None, None
    if any(k.lower() in ("s", "q", "search", "keyword", "query", "tu-khoa") for k, _ in q):
        return "search", None, None, None
    if any(PAGE_PARAMS.match(k) for k, _ in q):
        return "pagination", None, None, None
    if len(url) > 300:
        return "too_long", None, None, None
    norm = urlunsplit(("https", host, path, urlencode(sorted(q)), ""))
    return None, norm, host, DOC_EXT.get(ext, "html")


def fetch_url(raw: str, norm: str) -> str:
    """URL để crawl: dạng chuẩn hóa, nhưng giữ "/" cuối nếu bản gốc có.
    Nhiều site (NukeViet, WordPress) redirect 301 khi thiếu "/", tốn thêm 1 request/URL.
    Dedupe vẫn theo `norm` (không có "/" cuối)."""
    p = urlsplit(norm)
    if urlsplit(raw.strip()).path.endswith("/") and p.path != "/":
        return urlunsplit(p._replace(path=p.path + "/"))
    return norm


def main(src: str, dst: str) -> None:
    drop, seen, hosts, types = Counter(), set(), Counter(), Counter()
    total = 0
    with open(src, encoding="utf-8") as fi, open(dst, "w", encoding="utf-8") as fo:
        fo.write("url\thost\tdoc_type\n")
        for line in fi:
            if not line.strip():
                continue
            total += 1
            reason, norm, host, dt = classify(line)
            if reason:
                drop[reason] += 1
                continue
            if norm in seen:
                drop["duplicate"] += 1
                continue
            seen.add(norm)
            hosts[host] += 1
            types[dt] += 1
            fo.write(f"{fetch_url(line, norm)}\t{host}\t{dt}\n")
    print(f"input={total:,}  kept={len(seen):,}  dropped={total - len(seen):,}")
    print("\nLý do loại:")
    for k, v in drop.most_common():
        print(f"  {k:12s} {v:>8,}")
    print("\nLoại tài liệu:", dict(types))
    print(f"\nSố host: {len(hosts)}. Top 20:")
    for h, v in hosts.most_common(20):
        print(f"  {h:35s} {v:>7,}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
