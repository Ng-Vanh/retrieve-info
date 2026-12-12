"""Dựng lại content PDF từ text theo trang (cache của pdf_refetch.py).

- bỏ header/footer lặp: dòng trong 3 dòng đầu/cuối trang, lặp (sau khi thay số bằng #) ở >= 50% trang
- bỏ số trang ("12", "Trang 3", "3/20", "- 4 -") ở đầu/cuối trang
- ghép dòng bị ngắt giữa câu (dòng sau bắt đầu bằng chữ thường), bỏ gạch nối cuối dòng
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .pdf_refetch import cache_path

EDGE = 3
PAGE_NO = re.compile(r'^[\W_]*(trang|page)?\s*\d{1,4}(\s*(/|of|trên)\s*\d{1,4})?[\W_]*$', re.I)


def _keys(line: str, page: int) -> set[str]:
    """Header/footer: giống hệt giữa các trang, hoặc chỉ khác ở số trang (±3, cho trang bìa không đánh số)."""
    s = line.strip().lower()
    keys = {s}
    if any(abs(int(n) - page) <= 3 for n in re.findall(r'\d{1,4}', s)):
        keys.add(re.sub(r'\d+', '#', s))
    return keys


def _edge(p: list[str]) -> int:
    return max(1, min(EDGE, len(p) // 3))


def _join_wrapped(lines: list[str]) -> list[str]:
    out = []
    for l in lines:
        if out and out[-1] and l and l[0].islower() and not out[-1].endswith(('.', ':', ';', '!', '?')):
            out[-1] = out[-1][:-1] + l if out[-1].endswith('-') and len(out[-1]) > 1 and out[-1][-2].isalpha() else out[-1] + ' ' + l
        else:
            out.append(l)
    return out


def rebuild(pages: list[str]) -> str:
    pages = [[l.strip() for l in p.split('\n') if l.strip()] for p in pages]
    n = sum(1 for p in pages if p)
    repeated = set()
    if n >= 3:
        c = Counter()
        for no, p in enumerate(pages, 1):
            e = _edge(p)
            c.update(set().union(*(_keys(l, no) for l in p[:e] + p[-e:])) if p else set())
        repeated = {k for k, v in c.items() if v >= max(3, 0.5 * n)}
    out = []
    for no, p in enumerate(pages, 1):
        keep, e = [], _edge(p)
        for i, l in enumerate(p):
            edge = i < e or i >= len(p) - e
            if edge and (_keys(l, no) & repeated or PAGE_NO.match(l)):
                continue
            keep.append(l)
        out.extend(_join_wrapped(keep))
    return '\n'.join(out)


def load(cache: Path, url: str) -> dict | None:
    f = cache_path(cache, url)
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding='utf-8'))
    except (ValueError, OSError):  # file ghi dở khi tiến trình bị dừng: xóa để lần tải sau tải lại
        f.unlink(missing_ok=True)
        return None
