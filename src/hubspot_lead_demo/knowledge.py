"""Find the case studies that fit an account.

This is keyword ranking (BM25), not embeddings. It needs no extra service, and it is enough for
a small library. With hundreds of documents, or synonyms that matter, swap in a vector search
behind the same search() method.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

LIBRARY = Path(__file__).parent / "case_studies"
# Words that say nothing about the subject of a project.
COMMON = frozenset("a an and are as at by for from has have in into is it its of on or our that "
                   "the their them they this to was we were which who with your".split())


@dataclass(frozen=True)
class CaseStudy:
    id: str
    title: str
    text: str


def words(text: str) -> list[str]:
    found = re.findall(r"[a-z0-9]+", text.lower())
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in found if w not in COMMON]


class Library:
    def __init__(self, folder: Path = LIBRARY) -> None:
        self.studies = [self._read(path) for path in sorted(folder.glob("*.md"))]
        self._counts = [Counter(words(s.title + " " + s.text)) for s in self.studies]
        self._average = sum(sum(c.values()) for c in self._counts) / max(1, len(self._counts))

    @staticmethod
    def _read(path: Path) -> CaseStudy:
        title, _, text = path.read_text(encoding="utf-8").partition("\n")
        return CaseStudy(path.stem, title.lstrip("# ").strip(), text.strip())

    def search(self, query: str, limit: int = 3) -> list[CaseStudy]:
        scores = [self._score(set(words(query)), counts) for counts in self._counts]
        ranked = sorted(zip(scores, self.studies, strict=True), key=lambda p: (-p[0], p[1].id))
        return [study for score, study in ranked[:limit] if score > 0]

    def _score(self, query: set[str], counts: Counter[str]) -> float:
        length = sum(counts.values()) / (self._average or 1)
        total = 0.0
        for word in query & counts.keys():
            holders = sum(word in other for other in self._counts)
            rarity = math.log(1 + (len(self._counts) - holders + 0.5) / (holders + 0.5))
            total += rarity * counts[word] * 2.5 / (counts[word] + 1.5 * (0.25 + 0.75 * length))
        return total
