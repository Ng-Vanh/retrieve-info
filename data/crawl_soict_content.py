#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
SOICT Article Content Crawler
Đọc danh sách URL từ hust_urls_filtered.txt, lọc các URL thuộc domain soict,
tải HTML và chỉ trích xuất phần text nội dung bài viết (loại bỏ header/menu/sidebar/footer).
Xuất kết quả ra file JSON dạng: [{"url": "...", "content": "..."}, ...]
"""

import os
import re
import json
import time
import html
import argparse
from urllib.parse import urlparse
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Các đuôi file không phải trang bài viết HTML
NON_HTML_EXTENSIONS = (
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".svg", ".webp", ".ico",
    ".mp3", ".mp4", ".avi", ".mkv", ".mov",
    ".zip", ".rar", ".7z", ".tar", ".gz",
    ".css", ".js", ".json", ".xml", ".txt", ".cpp", ".h",
    ".woff", ".woff2", ".ttf", ".eot",
)

# Các pattern URL không phải bài viết (phân trang danh sách, tag, tracking)
SKIP_URL_PATTERNS = (
    r"/page/\d+",
    r"/tag/",
    r"/author/",
    r"/feed/?$",
    r"fbclid=",
    r"utm_",
)

# Thẻ HTML luôn bị bỏ qua hoàn toàn
IGNORE_TAGS = {"script", "style", "noscript", "svg", "iframe", "form", "header", "nav", "footer", "aside"}

# Thẻ xuống dòng khi gom text
BLOCK_TAGS = {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "section", "article"}

# Class/ID nhận diện vùng nội dung bài viết chính (WordPress / SOICT / Portal)
MAIN_CONTENT_KEYWORDS = (
    "entry-content",
    "post-content",
    "article-content",
    "td-post-content",
    "single-content",
    "page-content",
    "main-content",
    "content-detail",
    "detail-content",
    "news-detail",
)

# Class/ID nhận diện vùng rác (sidebar, menu, comment, chia sẻ, bài liên quan...)
BOILERPLATE_KEYWORDS = (
    "sidebar",
    "widget",
    "navbar",
    "nav-menu",
    "main-menu",
    "top-menu",
    "breadcrumb",
    "footer",
    "header",
    "comment",
    "related-post",
    "related_post",
    "social-share",
    "share-box",
    "pagination",
    "wp-pagenavi",
    "cookie",
    "popup",
)


class ArticleExtractor(HTMLParser):
    """Trích xuất text sạch từ vùng bài viết chính của trang HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tag_stack = []
        self.skip_depth = 0

        # Theo dõi vùng nội dung chính (<article>, <main>, hoặc div.entry-content...)
        self.main_depth = 0
        self.has_main_container = False

        self.main_chunks = []
        self.body_chunks = []
        self.in_body = False

    def _has_keyword(self, attrs_dict, keywords):
        cls = attrs_dict.get("class", "").lower()
        el_id = attrs_dict.get("id", "").lower()
        combined = f"{cls} {el_id}"
        return any(kw in combined for kw in keywords)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs_dict = dict((k.lower(), v or "") for k, v in attrs)

        is_void = tag in {"br", "hr", "img", "input", "meta", "link"}

        if tag == "body":
            self.in_body = True

        # Kiểm tra điều kiện bỏ qua (skip)
        should_skip = (
            self.skip_depth > 0
            or tag in IGNORE_TAGS
            or self._has_keyword(attrs_dict, BOILERPLATE_KEYWORDS)
        )

        # Kiểm tra xem có phải vùng nội dung chính không
        is_main_marker = (
            tag in {"article", "main"}
            or self._has_keyword(attrs_dict, MAIN_CONTENT_KEYWORDS)
        )

        if not is_void:
            entered_skip = False
            if should_skip:
                if self.skip_depth == 0:
                    entered_skip = True
                self.skip_depth += 1

            entered_main = False
            if not should_skip and (self.main_depth > 0 or is_main_marker):
                if self.main_depth == 0:
                    self.has_main_container = True
                    entered_main = True
                self.main_depth += 1

            self.tag_stack.append((tag, should_skip, entered_main))

        if not should_skip and tag in BLOCK_TAGS:
            if self.main_depth > 0:
                self.main_chunks.append("\n")
            if self.in_body:
                self.body_chunks.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "body":
            self.in_body = False

        # Đóng thẻ khớp gần nhất trong stack
        for idx in range(len(self.tag_stack) - 1, -1, -1):
            st_tag, was_skip, _ = self.tag_stack[idx]
            if st_tag == tag:
                popped = self.tag_stack[idx:]
                del self.tag_stack[idx:]
                for p_tag, p_skip, _ in popped:
                    if p_skip and self.skip_depth > 0:
                        self.skip_depth -= 1
                    if not p_skip and self.main_depth > 0:
                        self.main_depth -= 1
                break

        if self.skip_depth == 0 and tag in BLOCK_TAGS:
            if self.main_depth > 0:
                self.main_chunks.append("\n")
            if self.in_body:
                self.body_chunks.append("\n")

    def handle_data(self, data):
        if self.skip_depth > 0:
            return
        text = html.unescape(data)
        if not text.strip():
            if self.main_depth > 0 and self.main_chunks and not self.main_chunks[-1].endswith((" ", "\n")):
                self.main_chunks.append(" ")
            if self.in_body and self.body_chunks and not self.body_chunks[-1].endswith((" ", "\n")):
                self.body_chunks.append(" ")
            return

        if self.main_depth > 0:
            self.main_chunks.append(text)
        if self.in_body:
            self.body_chunks.append(text)

    def get_clean_text(self) -> str:
        raw = "".join(self.main_chunks if self.has_main_container and self.main_chunks else self.body_chunks)
        lines = []
        for line in raw.splitlines():
            cleaned = re.sub(r"\s+", " ", line).strip()
            if cleaned:
                lines.append(cleaned)
        return "\n".join(lines)


def load_soict_urls(input_file: str, exact_domain: bool = False):
    """Đọc file danh sách URL và lọc các URL bài viết thuộc domain soict."""
    urls = []
    seen = set()
    skipped_binary = 0
    skipped_junk = 0

    with open(input_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            u = line.strip().strip('"').strip("'")
            if not u:
                continue

            parsed = urlparse(u)
            if parsed.scheme not in ("http", "https"):
                continue

            host = (parsed.hostname or "").lower()
            if exact_domain:
                if host not in ("soict.hust.edu.vn", "www.soict.hust.edu.vn"):
                    continue
            else:
                if host != "soict.hust.edu.vn" and not host.endswith(".soict.hust.edu.vn"):
                    continue

            path_lower = parsed.path.lower()
            if any(path_lower.endswith(ext) for ext in NON_HTML_EXTENSIONS):
                skipped_binary += 1
                continue

            u_lower = u.lower()
            if any(re.search(pat, u_lower) for pat in SKIP_URL_PATTERNS):
                skipped_junk += 1
                continue

            if u not in seen:
                seen.add(u)
                urls.append(u)

    return urls, skipped_binary, skipped_junk


def create_session(workers: int) -> requests.Session:
    session = requests.Session()
    retries = Retry(total=2, backoff_factor=0.3, status_forcelist=[500, 502, 503, 504], raise_on_status=False)
    adapter = HTTPAdapter(max_retries=retries, pool_connections=workers, pool_maxsize=workers * 2)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    })
    return session


def fetch_and_extract(session: requests.Session, url: str, min_chars: int):
    """Tải trang HTML và trả về dict {"url": url, "content": text} hoặc None."""
    try:
        resp = session.get(url, timeout=12, allow_redirects=True)
        if resp.status_code != 200:
            return None, f"HTTP {resp.status_code}"

        content_type = resp.headers.get("Content-Type", "").lower()
        if "text/html" not in content_type:
            return None, "Not HTML"

        resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
        extractor = ArticleExtractor()
        extractor.feed(resp.text)
        text = extractor.get_clean_text()

        if len(text) < min_chars:
            return None, "Too short"

        return {"url": url, "content": text}, None
    except Exception as e:
        return None, str(e)


def main():
    default_input = "hust_urls_filtered.txt"
    if not os.path.exists(default_input) and os.path.exists(os.path.join("..", "hust_urls_filtered.txt")):
        default_input = os.path.join("..", "hust_urls_filtered.txt")

    parser = argparse.ArgumentParser(description="Crawl article text from SOICT URLs into JSON")
    parser.add_argument("--input", type=str, default=default_input, help="File txt chứa danh sách URL đã lọc")
    parser.add_argument("--output", type=str, default="soict_articles.json", help="File JSON đầu ra")
    parser.add_argument("--workers", type=int, default=10, help="Số luồng tải song song (mặc định: 10)")
    parser.add_argument("--min-chars", type=int, default=100, help="Bỏ qua trang có nội dung ngắn hơn số ký tự này (mặc định: 100)")
    parser.add_argument("--exact-domain", action="store_true", help="Chỉ lấy soict.hust.edu.vn, bỏ qua users.soict / ds.soict")

    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"[!] Không tìm thấy file input: {args.input}")
        return

    urls, skipped_bin, skipped_junk = load_soict_urls(args.input, exact_domain=args.exact_domain)
    print(f"[*] Input: {os.path.abspath(args.input)}")
    print(f"[*] Số URL soict hợp lệ cần crawl: {len(urls):,} (Đã bỏ qua: {skipped_bin} file nhị phân/PDF, {skipped_junk} URL phân trang/rác)")
    print(f"[*] Output JSON: {os.path.abspath(args.output)} | Luồng: {args.workers}\n" + "=" * 65)

    session = create_session(args.workers)
    results = []
    failed_count = 0
    done_count = 0
    start_time = time.time()

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(fetch_and_extract, session, u, args.min_chars): u for u in urls}
        for future in as_completed(futures):
            done_count += 1
            item, err = future.result()
            if item:
                results.append(item)
            else:
                failed_count += 1

            if done_count % 25 == 0 or done_count == len(urls):
                elapsed = int(time.time() - start_time)
                print(
                    f"  [Tiến độ: {done_count}/{len(urls)} | Thành công: {len(results)} | Bỏ qua/Lỗi: {failed_count} | {elapsed}s]",
                    end="\r",
                )

    # Sắp xếp ổn định theo URL trước khi lưu
    results.sort(key=lambda x: x["url"])

    out_dir = os.path.dirname(os.path.abspath(args.output))
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"\n\n[HOÀN TẤT] Đã trích xuất {len(results):,} bài viết.")
    print(f"[HOÀN TẤT] File JSON đã lưu tại: {os.path.abspath(args.output)}")


if __name__ == "__main__":
    main()
