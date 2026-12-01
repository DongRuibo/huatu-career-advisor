# 将单条语音连接中的识别快照转换为工作台字幕事件。

from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict


@dataclass(frozen=True)
class Recognition:
    segment: int
    text: str
    final: bool


class TranscriptEvent(TypedDict):
    type: Literal["interim", "final"]
    session_id: str
    segment_id: str
    text: str
    revision: NotRequired[int]


class Transcript:
    def __init__(self, session_id: str, stream_id: str):
        self.session_id = session_id
        self.stream_id = stream_id
        self.segment = -1
        self.revision = 0
        self.text = ""
        self.finalized = False

    def update(self, result: Recognition) -> TranscriptEvent | None:
        if result.segment < self.segment or (result.segment == self.segment and self.finalized):
            return None
        if result.segment != self.segment:
            self.segment = result.segment
            self.revision = 0
            self.text = ""
            self.finalized = False
        text = result.text.strip()
        if not result.final and text == self.text:
            return None

        # 空 final 也能清除已有的临时字幕，客户端只为非空文本创建草稿。
        had_interim = self.revision > 0
        self.text = text
        self.finalized = result.final
        event: TranscriptEvent = {
            "type": "final" if result.final else "interim",
            "session_id": self.session_id,
            "segment_id": f"{self.stream_id}-{result.segment}",
            "text": text,
        }
        if result.final:
            return event if text or had_interim else None
        self.revision += 1
        event["revision"] = self.revision
        return event
