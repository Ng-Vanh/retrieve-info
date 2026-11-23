#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
HUST Per-Domain Article Content Crawler
Chạy trích xuất nội dung bài viết theo profile riêng của từng domain (sme, smse, fami, ctt, sofl, scls, clc, fed, sem, fpt, sdh...).
Mỗi domain xuất ra một file JSON riêng: <output-dir>/<domain>.json với định dạng [{"url": "...", "content": "..."}].
"""

import os
import re
import json
import time
import html
import argparse
from collections import Counter
from urllib.parse import urlparse, parse_qsl, urlencode
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from domain_profiles import DOMAIN_PROFILES, get_domain_profile

NON_HTML_EXTENSIONS = (
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".svg", ".webp", ".ico",
    ".mp3", ".mp4", ".avi", ".mkv", ".mov",
    ".zip", ".rar", ".7z", ".tar", ".gz",
    ".css", ".js", ".json", ".xml", ".txt", ".cpp", ".h",
    ".woff", ".woff2", ".ttf", ".eot",
)

IGNORE_TAGS = {"script", "style", "noscript", "svg", "iframe", "form", "header", "nav", "footer", "aside"}
BLOCK_TAGS = {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "section", "article"}


class ProfileArticleExtractor(HTMLParser):
    """Trích xuất text bài viết theo cấu hình main/boilerplate riêng của từng domain."""

    def __init__(self, main_keywords, boilerplate_keywords):
        super().__init__(convert_charrefs=True)
        self.main_keywords = main_keywords
        self.boilerplate_keywords = boilerplate_keywords

        self.tag_stack = []
        self.skip_depth = 0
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

        should_skip = (
            self.skip_depth > 0
            or tag in IGNORE_TAGS
            or self._has_keyword(attrs_dict, self.boilerplate_keywords)
        )
        is_main_marker = (
            tag in {"article", "main"}
            or self._has_keyword(attrs_dict, self.main_keywords)
        )

        if not is_void:
            if should_skip:
                self.skip_depth += 1
            if not should_skip and (self.main_depth > 0 or is_main_marker):
                if self.main_depth == 0:
                    self.has_main_container = True
                self.main_depth += 1
            self.tag_stack.append((tag, should_skip))

        if not should_skip and tag in BLOCK_TAGS:
            if self.main_depth > 0:
                self.main_chunks.append("\n")
            if self.in_body:
                self.body_chunks.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "body":
            self.in_body = False

        for idx in range(len(self.tag_stack) - 1, -1, -1):
            st_tag, _ = self.tag_stack[idx]
            if st_tag == tag:
                popped = self.tag_stack[idx:]
                del self.tag_stack[idx:]
                for _, p_skip in popped:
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


def clean_url_for_profile(url: str, strip_params: tuple) -> str:
    """Loại bỏ các query param tracking/rác (như fbclid, utm_*, inheritRedirect) nhưng giữ param định danh bài viết."""
    parsed = urlparse(url)
    if not parsed.query or not strip_params:
        return url

    strip_set = {p.lower() for p in strip_params}
    kept = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k.lower() not in strip_set]
    new_query = urlencode(kept)
    return parsed._replace(query=new_query).geturl()


def load_domain_urls(input_file: str, profile: dict):
    """Lọc và chuẩn hóa danh sách URL cho một domain profile cụ thể."""
    urls = []
    seen = set()
    skipped_binary = 0
    skipped_junk = 0
    hosts = profile["hosts"]
    skip_patterns = profile["skip_url_patterns"]
    strip_params = profile["strip_query_params"]

    with open(input_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            u = line.strip().strip('"').strip("'")
            if not u:
                continue

            parsed = urlparse(u)
            if parsed.scheme not in ("http", "https"):
                continue

            host = (parsed.hostname or "").lower()
            if host not in hosts:
                continue

            path_lower = parsed.path.lower()
            if any(path_lower.endswith(ext) for ext in NON_HTML_EXTENSIONS):
                skipped_binary += 1
                continue

            u_lower = u.lower()
            if any(re.search(pat, u_lower, re.IGNORECASE) for pat in skip_patterns):
                skipped_junk += 1
                continue

            cleaned_u = clean_url_for_profile(u, strip_params)
            if cleaned_u not in seen:
                seen.add(cleaned_u)
                urls.append(cleaned_u)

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


def fetch_and_extract(session: requests.Session, url: str, profile: dict, min_chars: int):
    try:
        resp = session.get(url, timeout=12, allow_redirects=True)
        if resp.status_code != 200:
            return None, f"HTTP {resp.status_code}", f"HTTP {resp.status_code}"

        content_type = resp.headers.get("Content-Type", "").lower()
        if "text/html" not in content_type:
            ct_short = content_type.split(";")[0].strip() or "unknown"
            return None, f"Not HTML ({ct_short})", f"Not HTML ({ct_short})"

        resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
        extractor = ProfileArticleExtractor(
            main_keywords=profile["main_keywords"],
            boilerplate_keywords=profile["boilerplate_keywords"],
        )
        extractor.feed(resp.text)
        text = extractor.get_clean_text()

        if len(text) < min_chars:
            return None, "Too short", f"Too short ({len(text)} chars)"

        return {"url": url, "content": text}, None, None
    except requests.exceptions.Timeout:
        return None, "Timeout", "Timeout (>12s)"
    except requests.exceptions.SSLError as e:
        return None, "SSL Error", f"SSL Error: {e}"
    except requests.exceptions.ConnectionError as e:
        return None, "Connection Error", f"Connection Error: {e}"
    except Exception as e:
        return None, type(e).__name__, str(e)


def crawl_single_domain(domain_key: str, input_file: str, output_dir: str, workers: int, min_chars: int, verbose: bool = False):
    profile = get_domain_profile(domain_key)
    urls, skipped_bin, skipped_junk = load_domain_urls(input_file, profile)

    os.makedirs(output_dir, exist_ok=True)
    out_path = os.path.join(output_dir, f"{profile['key']}.json")
    err_log_path = os.path.join(output_dir, f"{profile['key']}.errors.log")

    print(f"\n=== [{profile['key'].upper()}] {profile['description']} (CMS: {profile['cms']}) ===")
    print(f"[*] Số URL cần crawl: {len(urls):,} (Bỏ qua: {skipped_bin} file nhị phân/PDF, {skipped_junk} URL rác)")
    print(f"[*] File log lỗi: {os.path.abspath(err_log_path)}")

    if not urls:
        print("[!] Không có URL nào để crawl.")
        return

    session = create_session(workers)
    results = []
    failed_count = 0
    done_count = 0
    error_stats = Counter()
    start_time = time.time()

    with open(err_log_path, "w", encoding="utf-8") as f_err:
        try:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {executor.submit(fetch_and_extract, session, u, profile, min_chars): u for u in urls}
                for future in as_completed(futures):
                    req_url = futures[future]
                    done_count += 1
                    item, err_cat, err_detail = future.result()
                    if item:
                        results.append(item)
                    else:
                        failed_count += 1
                        error_stats[err_cat] += 1
                        f_err.write(f"[{err_detail}] {req_url}\n")
                        if verbose:
                            print(f"\n  [ERR] [{err_detail}] {req_url}")

                    if done_count % 25 == 0 or done_count == len(urls):
                        f_err.flush()
                        elapsed = int(time.time() - start_time)
                        top_errs = ", ".join(f"{k}:{v}" for k, v in error_stats.most_common(3))
                        err_hint = f" ({top_errs})" if top_errs else ""
                        print(
                            f"  -> Tiến độ: {done_count}/{len(urls)} | Thành công: {len(results)} | Bỏ qua/Lỗi: {failed_count}{err_hint} | {elapsed}s",
                            end="\r",
                        )
        except KeyboardInterrupt:
            print("\n\n[!] Đã dừng giữa chừng (Ctrl+C). Đang lưu phần bài viết đã thu được...")

    results.sort(key=lambda x: x["url"])
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"\n[✓] Lưu {len(results):,} bài viết tại: {os.path.abspath(out_path)}")
    if error_stats:
        print("[*] Thống kê nguyên nhân bỏ qua/lỗi:")
        for cat, cnt in error_stats.most_common():
            print(f"    - {cat}: {cnt:,}")
        print(f"    -> Chi tiết từng URL lỗi xem tại: {os.path.abspath(err_log_path)}")


def main():
    default_input = "hust_urls_filtered.txt"
    if not os.path.exists(default_input) and os.path.exists(os.path.join("..", "hust_urls_filtered.txt")):
        default_input = os.path.join("..", "hust_urls_filtered.txt")

    default_out_dir = os.path.join("data", "articles") if os.path.isdir("data") else "articles"

    parser = argparse.ArgumentParser(description="Crawl article text per HUST domain into JSON")
    parser.add_argument(
        "--domain",
        nargs="+",
        help=f"Tên domain cần crawl (ví dụ: sme smse fami ctt). Hỗ trợ: {', '.join(sorted(DOMAIN_PROFILES.keys()))}",
    )
    parser.add_argument("--all", action="store_true", help="Crawl tất cả domain đã cấu hình")
    parser.add_argument("--input", type=str, default=default_input, help="File txt chứa danh sách URL đã lọc")
    parser.add_argument("--output-dir", type=str, default=default_out_dir, help="Thư mục chứa các file JSON đầu ra")
    parser.add_argument("--workers", type=int, default=10, help="Số luồng tải song song (mặc định: 10)")
    parser.add_argument("--min-chars", type=int, default=100, help="Bỏ qua trang có nội dung ngắn hơn số ký tự này")
    parser.add_argument("--verbose", action="store_true", help="In chi tiết từng URL lỗi ra màn hình ngay khi chạy")

    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"[!] Không tìm thấy file input: {args.input}")
        return

    if args.all:
        targets = sorted(DOMAIN_PROFILES.keys())
    elif args.domain:
        targets = args.domain
    else:
        parser.print_help()
        return

    for d in targets:
        crawl_single_domain(d, args.input, args.output_dir, args.workers, args.min_chars, verbose=args.verbose)


if __name__ == "__main__":
    main()
