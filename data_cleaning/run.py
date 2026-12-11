#!/usr/bin/env python3
"""Clean dữ liệu đã crawl -> data/processed/documents.jsonl (+ report.json, samples/ để kiểm tay).

Không sửa dữ liệu gốc, không xóa doc: doc kém chỉ bị gắn `quality_flags` / `duplicate_of`.

Usage:
    python -m data_cleaning.run ../data/crawled/all_with_hf --out ../data/processed \
        --pdf-cache ~/vibesearch_crawl/pdf_pages --sites ../hust-edu-vn-websites.md
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import random
import time
from collections import Counter, defaultdict
from pathlib import Path

from . import boilerplate, dedupe, metadata, pdf_pages, quality
from .text import normalize_inline, normalize_text

FIELDS = ['doc_id', 'url', 'final_url', 'domain', 'site', 'title', 'title_raw', 'title_fixed', 'content',
          'doc_type', 'source_type', 'lang', 'category', 'published_at', 'crawled_at', 'char_count', 'word_count',
          'quality_flags', 'quality_score', 'duplicate_of', 'dup_kind', 'translation_of', 'legal', 'pdf',
          'updated_at']


def load(inputs):
    docs = []
    for src in inputs:
        files = [src] if src.endswith('.jsonl') else sorted(glob.glob(os.path.join(src, '*.jsonl')))
        for f in files:
            for line in open(f, encoding='utf-8'):
                if line.strip():
                    r = json.loads(line)
                    docs.append({'url': r['url'], 'final_url': r.get('final_url') or r['url'], 'domain': r['domain'],
                                 'title': r.get('title') or '', 'content': r['content'],
                                 'doc_type': r.get('doc_type') or 'html', 'updated_at': r.get('updated_at')})
    return docs


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('inputs', nargs='+')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--pdf-cache', type=Path)
    p.add_argument('--sites', type=Path)
    p.add_argument('--samples', type=int, default=100)
    a = p.parse_args(argv)
    t0 = time.time()
    rep = {'steps': {}}

    def step(name, **kv):
        rep['steps'][name] = kv
        print(f'[{time.time() - t0:6.0f}s] {name}: {kv}', flush=True)

    docs = load(a.inputs)
    raw = {d['url']: (d['title'], d['content']) for d in docs}
    step('load', docs=len(docs), chars=sum(len(d['content']) for d in docs))

    # 1. PDF theo trang (nếu đã tải lại)
    rebuilt = 0
    pdf_meta = {}
    if a.pdf_cache:
        for d in docs:
            if d['doc_type'] != 'pdf':
                continue
            c = pdf_pages.load(a.pdf_cache, d['final_url']) or pdf_pages.load(a.pdf_cache, d['url'])
            if not c:
                continue
            new = pdf_pages.rebuild(c['pages'])
            d['pdf'] = {'page_count': c['page_count']}
            pdf_meta[d['url']] = c.get('metadata') or {}
            if len(new) >= 0.5 * len(d['content']):
                d['content'] = new
                rebuilt += 1
    step('pdf_pages', pdfs=sum(d['doc_type'] == 'pdf' for d in docs), rebuilt=rebuilt)

    # 2. normalize
    before = sum(len(d['content']) for d in docs)
    for d in docs:
        d['title_raw'] = d['title']
        d['content'] = normalize_text(d['content'])
        d['title'] = normalize_inline(d['title'])
    step('normalize', chars_before=before, chars_after=sum(len(d['content']) for d in docs),
         docs_changed=sum(d['content'] != raw[d['url']][1] for d in docs))

    # 3. boilerplate theo host
    bp = boilerplate.learn(docs)
    removed, suspect = Counter(), Counter()
    host_chars = Counter()
    for d in docs:
        host_chars[d['domain']] += len(d['content'])
        d['quality_flags'] = []
        if d['doc_type'] != 'html':
            continue
        d['content'], n, flag = boilerplate.strip(d['content'], d['title'], boilerplate.lines_for(bp, d['domain'], d['url']), d['url'],
                                                       boilerplate.menu_for(bp, d['domain']))
        removed[d['domain']] += n
        if flag:
            d['quality_flags'].append(flag)
            suspect[flag] += 1
    step('boilerplate', groups=len(bp), lines=sum(map(len, bp.values())), chars_removed=sum(removed.values()), **suspect)
    rep['boilerplate_by_host'] = {h: {'removed_pct': round(100 * removed[h] / max(host_chars[h], 1), 1)}
                                  for h in sorted(host_chars, key=lambda h: -removed[h])}

    # 4. title
    shared = defaultdict(Counter)
    for d in docs:
        if d['doc_type'] == 'html':
            shared[d['domain']][d['title']] += 1
    shared = {h: {t for t, n in c.items() if n > quality.SITE_TITLE_DOCS} for h, c in shared.items()}
    first, suffix = defaultdict(Counter), defaultdict(Counter)  # dòng hay đứng đầu trang / đuôi title của host
    for d in docs:
        head = [l.strip().strip(quality._EDGE_PUNCT) for l in d['content'].split('\n')[:3]]
        first[d['domain']].update(set(head))
        for sep in (' | ', ' - ', ' – ', ' — '):
            if sep in d['title']:
                suffix[d['domain']][d['title'].rsplit(sep, 1)[1].strip()] += 1
                break
    first = {h: {l for l, n in c.items() if n > quality.SITE_TITLE_DOCS} for h, c in first.items()}
    suffix = {h: {l for l, n in c.items() if n > quality.SITE_TITLE_DOCS} for h, c in suffix.items()}
    fixed = Counter()
    for d in docs:
        d['title'], d['title_fixed'] = quality.fix_title(
            d, shared.get(d['domain'], set()), boilerplate.lines_for(bp, d['domain'], d['url']),
            first.get(d['domain'], set()), suffix.get(d['domain'], set()))
        fixed[d['title_fixed']] += 1
    step('title', fixed_from_content=fixed['content'], fixed_from_url=fixed['url'])

    # 5. flags, lang, metadata
    sites = metadata.load_sites(a.sites) if a.sites else {}
    for d in docs:
        d['quality_flags'] += quality.flags(d)
        d['lang'] = quality.language(d['content'], d['url'])
        d['doc_id'] = metadata.doc_id(d['url'])
        d['site'] = sites.get(d['domain'], d['domain'])
        d['source_type'] = 'html' if d['doc_type'] == 'html' else 'document'
        d['category'] = metadata.category(d['url'], d['title'])
        d['published_at'] = metadata.published_at(d['url'], d['content'], pdf_meta.get(d['url']))
        d['crawled_at'] = metadata.crawled_at(d['updated_at'])
        d['char_count'] = len(d['content'])
        d['word_count'] = len(d['content'].split())
        d['legal'] = metadata.legal(d['content']) if d['category'] in ('regulation', 'announcement', 'admission', 'education') or d['source_type'] == 'document' else None
    step('flags', **Counter(f for d in docs for f in d['quality_flags']))
    step('lang', **Counter(d['lang'] for d in docs))
    step('metadata', with_date=sum(bool(d['published_at']) for d in docs), legal=sum(bool(d['legal']) for d in docs),
         with_sections=sum(bool(d['legal'] and d['legal'].get('sections')) for d in docs))

    # 6. dedupe
    n_exact = dedupe.exact(docs)
    n_near, clusters = dedupe.near(docs)
    n_tr = dedupe.translations(docs)
    step('dedupe', exact=n_exact, near=n_near, near_clusters=len(clusters), translation_pairs=n_tr)

    # 7. score + ghi
    for d in docs:
        d['quality_score'] = quality.score(d)
    a.out.mkdir(parents=True, exist_ok=True)
    docs.sort(key=lambda d: (d['domain'], d['url']))
    with open(a.out / 'documents.jsonl', 'w', encoding='utf-8') as f:
        for d in docs:
            f.write(json.dumps({k: d.get(k) for k in FIELDS}, ensure_ascii=False) + '\n')
    good = [d for d in docs if not d.get('duplicate_of') and d['quality_score'] >= 0.5]
    rep['summary'] = {
        'docs': len(docs), 'chars': sum(d['char_count'] for d in docs),
        'unique_docs': sum(not d.get('duplicate_of') for d in docs),
        'index_ready (unique, score>=0.5)': len(good),
        'by_doc_type': Counter(d['doc_type'] for d in docs), 'by_lang': Counter(d['lang'] for d in docs),
        'by_category': Counter(d['category'] for d in docs),
        'score_hist': Counter(round(d['quality_score'], 1) for d in docs),
        'by_host': {h: {'docs': n, 'unique': sum(1 for d in docs if d['domain'] == h and not d.get('duplicate_of'))}
                    for h, n in Counter(d['domain'] for d in docs).most_common()},
    }
    step('write', **{k: v for k, v in rep['summary'].items() if isinstance(v, int)})
    (a.out / 'report.json').write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding='utf-8')
    write_samples(a.out / 'samples', docs, raw, bp, clusters, a.samples)


def _cut(s, n=1500):
    return s if len(s) <= n else s[:n] + f'\n… (+{len(s) - n} ký tự)'


def write_samples(out: Path, docs, raw, bp, clusters, n):
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    strata = defaultdict(list)
    for d in docs:
        strata[(d['doc_type'] != 'html', d['domain'])].append(d)
    pick = []
    keys = list(strata)
    while len(pick) < n and keys:
        for k in rng.sample(keys, len(keys)):
            if strata[k]:
                pick.append(strata[k].pop(rng.randrange(len(strata[k]))))
            if len(pick) >= n:
                break
        keys = [k for k in keys if strata[k]]
    with open(out / 'review_before_after.md', 'w', encoding='utf-8') as f:
        f.write('# Kiểm tay: trước / sau clean (ngẫu nhiên, chia theo host & loại)\n\n')
        for i, d in enumerate(pick, 1):
            t0, c0 = raw[d['url']]
            f.write(f"## {i}. {d['title']}\n\n- url: {d['url']}\n- loại: {d['doc_type']} · lang: {d['lang']} · category: {d['category']}"
                    f" · ngày: {d['published_at']} · cờ: {d['quality_flags']} · score: {d['quality_score']}"
                    f" · trùng: {d.get('duplicate_of')} · title gốc: {t0!r}\n\n"
                    f"<details><summary>TRƯỚC ({len(c0)} ký tự)</summary>\n\n```\n{_cut(c0)}\n```\n</details>\n\n"
                    f"**SAU ({d['char_count']} ký tự)**\n\n```\n{_cut(d['content'])}\n```\n\n")
    with open(out / 'boilerplate_lines.md', 'w', encoding='utf-8') as f:
        f.write('# Dòng bị coi là menu/footer theo host (duyệt: dòng nào là nội dung thật?)\n\n')
        for (h, sec), lines in sorted(bp.items(), key=lambda x: -len(x[1])):
            f.write(f'## {h} {sec if sec == "*menu" else "/" + sec if sec else "(cả host)"} ({len(lines)} dòng)\n\n' + ''.join(f'- {l}\n' for l in sorted(lines)[:80]) + '\n')
    with open(out / 'near_duplicates.md', 'w', encoding='utf-8') as f:
        f.write('# Cụm gần trùng (dòng đầu = bản giữ lại)\n\n')
        for g in sorted(clusters, key=len, reverse=True)[:60]:
            g = sorted(g, key=dedupe._rank)
            f.write(f'## {len(g)} doc — {g[0]["title"][:100]}\n\n' + ''.join(f'- {d["url"]}  ({d["char_count"]} ký tự)\n' for d in g[:10]) + '\n')
    with open(out / 'title_fixes.md', 'w', encoding='utf-8') as f:
        f.write('| title gốc | title mới | cách | url |\n|---|---|---|---|\n')
        fx = [d for d in docs if d['title_fixed']]
        for d in rng.sample(fx, min(150, len(fx))):
            f.write(f"| {d['title_raw'][:60]} | {d['title'][:80]} | {d['title_fixed']} | {d['url']} |\n")
    with open(out / 'flagged.md', 'w', encoding='utf-8') as f:
        by = defaultdict(list)
        for d in docs:
            for fl in d['quality_flags']:
                by[fl].append(d)
        for fl, ds in by.items():
            f.write(f'## {fl} ({len(ds)})\n\n')
            for d in rng.sample(ds, min(25, len(ds))):
                f.write(f"- {d['url']} — {d['title'][:70]!r} — {d['char_count']} ký tự — `{_cut(d['content'], 160).replace(chr(10), ' / ')}`\n")
            f.write('\n')


if __name__ == '__main__':
    main()
