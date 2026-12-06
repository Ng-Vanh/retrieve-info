"""Danh sách URL còn cần crawl = urls_clean.tsv trừ URL đã có trong dataset (JSONL: url, final_url).

Usage: python scripts/make_todo.py data/urls_clean.tsv data/urls_todo.tsv <dir_jsonl_đã_crawl>...
So khớp theo URL chuẩn hóa (clean_urls.classify), nên http/https, www, "/" cuối... vẫn khớp.
"""
import glob
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clean_urls import classify  # noqa: E402

PROXY = ".libopac.hust.edu.vn"  # proxy thư viện tới CSDL trả phí (0-ebookcentral-...), không crawl


def key(url):
    return classify(url)[1]


def main(clean, dst, *dirs):
    have = set()
    for d in dirs:
        for f in glob.glob(os.path.join(d, "*.jsonl")):
            for line in open(f, encoding="utf-8"):
                if line.strip():
                    r = json.loads(line)
                    have.update(k for k in (key(r["url"]), key(r.get("final_url") or "")) if k)
    rows = [l.rstrip("\n").split("\t") for l in open(clean, encoding="utf-8")][1:]
    rows = [r for r in rows if not r[1].endswith(PROXY)]
    todo = [r for r in rows if key(r[0]) not in have]
    with open(dst, "w", encoding="utf-8") as fo:
        fo.write("url\thost\tdoc_type\n")
        fo.writelines("\t".join(r) + "\n" for r in todo)
    print(f"clean={len(rows):,} đã có={len(rows) - len(todo):,} còn crawl={len(todo):,} "
          f"(không tính dlib: {sum(r[1] != 'dlib.hust.edu.vn' for r in todo):,})")
    print(dict(Counter(r[2] for r in todo)))


if __name__ == "__main__":
    main(*sys.argv[1:])
