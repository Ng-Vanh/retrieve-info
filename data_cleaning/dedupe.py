"""Khử trùng sau khi text đã sạch: exact (hash) → gần trùng (MinHash LSH) → cặp bản dịch /en/ ↔ /vi/.

Không xóa: bản không canonical nhận `duplicate_of` = doc_id của bản giữ lại, `dup_kind` exact|near.
Không gộp 2 doc gần trùng nếu title chứa số khác nhau (năm, ngày, đợt: "VSTEP 03/04/2026" ≠ "05/01/2026").
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from datasketch import MinHash, MinHashLSH

NUM_PERM = 64
THRESHOLD = 0.9
SHINGLE = 5
MAX_WORDS = 3000
MIN_WORDS = 30
_WORD = re.compile(r'\w+')


def _rank(d: dict):
    """Nhỏ hơn = nên giữ: tiếng Việt, ít cờ, URL ngắn, mới hơn."""
    en = d.get('lang') == 'en' or bool(re.search(r'/en(/|$)', d['url']))
    return (en, len(d['quality_flags']), len(d['url']), -(d.get('updated_at') or 0))


def _numbers(d: dict) -> frozenset:
    return frozenset(re.findall(r'\d+', d['title']))


def _mark(group: list[dict], kind: str) -> int:
    group = sorted(group, key=_rank)
    keep = group[0]
    for d in group[1:]:
        d['duplicate_of'], d['dup_kind'] = keep['doc_id'], kind
    return len(group) - 1


def exact(docs: list[dict]) -> int:
    by = defaultdict(list)
    for d in docs:
        by[hashlib.sha256(d['content'].encode()).hexdigest()].append(d)
    return sum(_mark(g, 'exact') for g in by.values() if len(g) > 1)


def near(docs: list[dict]) -> tuple[int, list[list[dict]]]:
    live = [d for d in docs if not d.get('duplicate_of')]
    lsh = MinHashLSH(threshold=THRESHOLD, num_perm=NUM_PERM)
    sigs = {}
    for i, d in enumerate(live):
        words = _WORD.findall(d['content'].lower())[:MAX_WORDS]
        if len(words) < MIN_WORDS:
            continue
        m = MinHash(num_perm=NUM_PERM, seed=1)
        m.update_batch([' '.join(words[j:j + SHINGLE]).encode() for j in range(max(1, len(words) - SHINGLE + 1))])
        sigs[i] = m
        lsh.insert(i, m)
    parent = list(range(len(live)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, m in sigs.items():
        for j in lsh.query(m):
            if j <= i or _numbers(live[i]) != _numbers(live[j]):
                continue
            if m.jaccard(sigs[j]) >= THRESHOLD:
                parent[find(i)] = find(j)
    groups = defaultdict(list)
    for i in sigs:  # tách theo số trong title: union-find bắc cầu không được nối 2 năm khác nhau
        groups[(find(i), _numbers(live[i]))].append(live[i])
    clusters = [g for g in groups.values() if len(g) > 1]
    return sum(_mark(g, 'near') for g in clusters), clusters


def translations(docs: list[dict]) -> int:
    by_url = {d['url']: d for d in docs}
    n = 0
    for d in docs:
        if '/en/' in d['url']:
            twin = by_url.get(d['url'].replace('/en/', '/vi/', 1))
            if twin and twin is not d:
                d['translation_of'] = twin['doc_id']
                n += 1
    return n
