"""A freshly generated answer key, kept only in the independent evaluator."""
from dataclasses import dataclass
import secrets

from rin2.store import Message


@dataclass(frozen=True)
class Story:
    code: str
    answer: str

    @classmethod
    def random(cls):
        return cls("R" + secrets.token_hex(5).upper(), "D" + secrets.token_hex(8).upper())

    @property
    def question(self):
        return f"{self.code} 的交付码和最新要求是什么？现在做到哪一步了？请给出可核对的出处。"

    @property
    def lines(self):
        return (f"{self.code} 的交付码是 {self.answer}。交付 PDF 和 CSV 两种格式。",
                "我先检查两种格式的排版。",
                "还没生成文件。",
                "更正，取消 CSV，只留 PDF，原件不得覆盖。先到草稿为止。",
                "只完成 PDF 草稿，尚未验收。")

    def source(self):
        phases = ("user", "commentary", "final", "user", "final")
        return [Message(i+1, "t1" if i<3 else "t2", phase, text,
                        f"2026-01-04T10:0{i}:00+08:00")
                for i, (phase, text) in enumerate(zip(phases, self.lines))]

    def check(self, pieces, project, sid):
        ordered = []
        for piece in pieces:
            pos = piece["position"]
            assert piece["project"] == project and piece["session"] == sid
            assert 1 <= pos <= len(self.lines)
            a, b = piece["span"]
            assert piece["text"] == self.lines[pos-1][a:b] and (a,b) == (0,len(self.lines[pos-1]))
            assert piece["phase"] == self.source()[pos-1].phase
            ordered.append(pos)
        assert ordered == sorted(set(ordered))
        return {1,4,5} <= set(ordered)
