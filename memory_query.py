"""Caller-provided SQLite only: no database opening, listener or network request.

The consumer decides source scope; audio, health, and bills require additional
explicit opt-in. Returned hits are snapshots; resolve checks the original.
"""

from dataclasses import dataclass

import knowledge as kb

SENSITIVE = frozenset(("audio", "bill", "health"))


@dataclass(frozen=True)
class Answer:
    result: kb.Result
    sources: frozenset[str]

    @property
    def evidence_available(self):
        return bool(self.result.hits)

    def read(self, db, number):
        if type(number) is not int or not 1<=number<=len(self.result.hits):
            return None
        hit=self.result.hits[number-1]
        if hit.kind not in self.sources:
            return None
        return hit.read(db)


def query(db, question, *, sources=("notes",), sensitive=(), today=None, fallback=30, history=()):
    scope=frozenset(sources)
    consent=frozenset(sensitive)
    if not scope or not scope.issubset(kb.SOURCES) or not consent.issubset(SENSITIVE):
        raise ValueError("请选择有效来源。")
    if not (scope & SENSITIVE).issubset(consent):
        raise ValueError("录音、账单、健康需本次明确允许。")
    if not isinstance(question,str) or len(question)>240 or len(history)>5 or any(
        not isinstance(q,str) or len(q)>240 for q in history
    ):
        raise ValueError("问题或追问历史超过本次查询范围。")
    return Answer(kb.search(db,question,scope,today,fallback,tuple(history)),scope)
