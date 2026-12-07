# -*- coding: utf-8 -*-
"""对照实验：口语化问答/评论检索短板。

对比配置（68 条固定评测集，分子集统计 Recall@5 / MRR）：
  bm25        纯 BM25（无向量）
  hybrid_0.2  当前线上：RRF k=60，向量权重 0.2
  hybrid_0.05 / 0.1  更低向量权重
  rrf_k 10/20/60     RRF 常数敏感性（权重 0.2）
  src_boost   向量权重按来源分层：book 0.2，qa/comment 0.05

只读，不改索引与 search.py。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RAG = os.path.join(HERE, "..", "_distill", "rag")
sys.path.insert(0, RAG)

import search as S  # noqa: E402
from cases import CASES, BOOK_LABELS, label_of_parent  # noqa: E402


def subsets():
    book = [c for c in CASES if c[1] <= BOOK_LABELS]
    qa = [c for c in CASES if all(str(x).startswith(("qa#", "comment#")) for x in c[1])]
    return {"book": book, "qa_comment": qa, "all": list(CASES)}


def rank_of(hits, ok, k=5):
    for i, h in enumerate(hits[:k], 1):
        if label_of_parent(h["parent"]) in ok:
            return i
    return None


def main():
    h = S.Hybrid()
    subs = subsets()
    # 每条查询只算一次两路排序
    rankings = {q: h.rankings(q, 20) for q, *_ in CASES}

    def run(name, rrf_k=60, vw=None, bm25_only=False):
        row = {}
        for sub, cases in subs.items():
            hit = rr = 0
            for q, ok, *_ in cases:
                a, b = rankings[q]
                hits = a[:5] if bm25_only else h.fuse(a, b, top_k=5, rrf_k=rrf_k, vw=vw)
                r = rank_of(hits, ok)
                if r:
                    hit += 1
                    rr += 1 / r
            n = len(cases)
            row[sub] = (hit, n, rr / n)
        cells = " | ".join(
            f"{s}: {v[0]}/{v[1]}={v[0]/v[1]:.0%} MRR {v[2]:.2f}" for s, v in row.items())
        print(f"{name:14} {cells}")
        return row

    print("=== 对照实验（Recall@5 / MRR）===")
    base = run("bm25", bm25_only=True)
    cur = run("hybrid_0.2")
    run("hybrid_0.1", vw={k: 0.1 for k in S.Hybrid.VECTOR_WEIGHT})
    run("hybrid_0.05", vw={k: 0.05 for k in S.Hybrid.VECTOR_WEIGHT})
    run("rrf_k=10", rrf_k=10)
    run("rrf_k=20", rrf_k=20)
    run("src_boost", vw={"book": 0.2, "qa": 0.05, "comment": 0.05, "community": 0.2})
    run("src_boost2", vw={"book": 0.3, "qa": 0.05, "comment": 0.05, "community": 0.2})


if __name__ == "__main__":
    main()