"""手写向量库 —— 存向量 + 算余弦相似度取 top-k。

这是 RAG「在线检索」的核心，也是面试最爱问的「向量检索原理」。

我们故意不引入 Chroma / FAISS，就为了把「检索」这两个字拆到只剩数学：

    两个向量 a、b 的相似度 = cos(夹角) = (a·b) / (|a|·|b|)

因为我们入库时已经把向量「归一化」成单位长度（|a|=|b|=1），分母变成 1，
于是余弦相似度就退化成一次点积 `a·b`，取值范围 [-1, 1]：

    1  → 方向完全一致（最像）
    0  → 互相垂直（无关）
    -1 → 方向相反（语义相反）

「检索 top-k」= 拿问题向量，和库里的 N 个向量各点积一次，取出分数最高的 k 个。
"""

import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from functools import cached_property
from math import log1p
from pathlib import Path
from time import perf_counter

import numpy as np

from aurora.chunker import Chunk
from aurora.diagnostics import log_timing


def _terms(text: str):
    for word in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.lower().replace("_", "")):
        if word.isascii() or len(word) == 1:
            yield word
        else:
            yield from (word[i:i + 2] for i in range(len(word) - 1))


@dataclass
class SearchResult:
    """一次命中的检索结果：片段 + 相似度分数。"""

    chunk: Chunk
    score: float


class VectorStore:
    """极简向量库：内存里持有一个向量矩阵 + 一段元数据，能存盘、能查。"""

    def __init__(self, chunks: list[Chunk] | None = None,
                 vectors: np.ndarray | None = None):
        self.chunks: list[Chunk] = chunks or []
        # 形状 (n, dim) 的矩阵，第 i 行对应 chunks[i]
        self.vectors: np.ndarray = vectors

    def add(self, chunk: Chunk, vector: np.ndarray) -> None:
        if self.vectors is None:
            self.vectors = vector.reshape(1, -1)
        else:
            self.vectors = np.vstack([self.vectors, vector.reshape(1, -1)])
        self.chunks.append(chunk)
        self.__dict__.pop("_keyword_index", None)

    @cached_property
    def _keyword_index(self) -> dict[str, list[tuple[int, float]]]:
        started = perf_counter()
        documents = [Counter(_terms(f"{chunk.heading} {chunk.text}")) for chunk in self.chunks]
        lengths = [document.total() for document in documents]
        mean_length = sum(lengths) / len(documents) if documents else 0
        frequencies = Counter(term for document in documents for term in document)
        weights = {
            term: log1p((len(documents) - count + 0.5) / (count + 0.5))
            for term, count in frequencies.items()
        }
        postings = defaultdict(list)
        for row, document in enumerate(documents):
            normalization = 1.2 * (0.25 + 0.75 * lengths[row] / (mean_length or 1))
            for term, count in document.items():
                score = weights[term] * 2.2 * count / (count + normalization)
                postings[term].append((row, score))
        log_timing("build_keyword_index", started)
        return postings

    def search_hybrid(
        self, query: str, query_vector: np.ndarray, top_k: int = 3,
    ) -> list[SearchResult]:
        """融合 BM25 和向量排名，返回前 top_k 个片段及其余弦相似度。"""
        if top_k <= 0 or self.vectors is None or not len(self.vectors):
            return []
        candidate_count = max(20, top_k)
        vector_hits = self.search(query_vector, top_k=candidate_count)
        keyword_scores = Counter()
        for term in sorted(set(_terms(query))):
            for row, score in self._keyword_index.get(term, ()):
                keyword_scores[row] += score
        if not keyword_scores:
            return vector_hits[:top_k]

        keyword_rows = sorted(keyword_scores, key=lambda row: (-keyword_scores[row], row))
        keyword_chunks = [self.chunks[row] for row in keyword_rows[:candidate_count]]
        fused = Counter()
        for ranking in ([hit.chunk for hit in vector_hits], keyword_chunks):
            for rank, chunk in enumerate(ranking, 1):
                fused[id(chunk)] += 1 / (60 + rank)

        cosine_hits = {id(hit.chunk): hit for hit in vector_hits}
        keyword_positions = {id(self.chunks[row]): row for row in keyword_rows[:candidate_count]}
        results = []
        for chunk_id, _ in fused.most_common(top_k):
            if chunk_id in cosine_hits:
                results.append(cosine_hits[chunk_id])
            else:
                row = keyword_positions[chunk_id]
                results.append(SearchResult(self.chunks[row], float(self.vectors[row] @ query_vector)))
        return results

    def search(self, query_vector: np.ndarray, top_k: int = 3) -> list[SearchResult]:
        """检索最相关的 top_k 个片段。

        `self.vectors @ query_vector` 就是「矩阵点积」：一次算出问题向量和
        全部 N 个向量的相似度，得到一个长度 N 的数组——这就是 numpy 比手写
        for 循环快的原因（底层用 BLAS 并行算）。
        """
        if self.vectors is None or len(self.vectors) == 0:
            return []
        scores = self.vectors @ query_vector  # 形状 (N,)
        # argsort 默认升序，[::-1] 反转成降序，取前 top_k 个下标
        top_indices = np.argsort(scores)[::-1][:top_k]
        return [
            SearchResult(chunk=self.chunks[i], score=float(scores[i]))
            for i in top_indices
        ]

    def save(self, directory: str | Path) -> None:
        """把向量和元数据存到磁盘（离线建库的最后一步）。"""
        d = Path(directory)
        d.mkdir(parents=True, exist_ok=True)
        np.save(d / "vectors.npy", self.vectors)
        (d / "chunks.json").write_text(
            json.dumps([asdict(c) for c in self.chunks], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, directory: str | Path) -> "VectorStore":
        d = Path(directory)
        vectors = np.load(d / "vectors.npy")
        chunks = [Chunk(**c) for c in json.loads((d / "chunks.json").read_text(encoding="utf-8"))]
        return cls(chunks=chunks, vectors=vectors)

    def __len__(self) -> int:
        return len(self.chunks)
