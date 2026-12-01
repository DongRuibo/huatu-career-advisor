# 将工作台 PCM16 音频与 sherpa-onnx C++ 流式服务的消息格式互转。

import asyncio
import os
import sys
from array import array
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from websockets.asyncio.client import ClientConnection, connect

from app.speech_protocol import Recognition

SpeechBackend = Literal["mock", "sherpa"]


class SpeechStream(Protocol):
    async def send(self, audio: bytes) -> None: ...

    async def finish(self) -> None: ...

    async def receive(self) -> Recognition | None: ...


class SherpaResult(BaseModel):
    model_config = ConfigDict(strict=True)

    segment: int = Field(ge=0)
    text: str
    is_final: bool


class SherpaStream:
    def __init__(self, socket: ClientConnection):
        self.socket = socket

    async def send(self, audio: bytes) -> None:
        samples = array("h")
        samples.frombytes(audio)
        # 上游接收 16 kHz 单声道 Float32，客户端帧是 little-endian PCM16。
        if sys.byteorder != "little":
            samples.byteswap()
        await self.socket.send(array("f", (sample / 32768 for sample in samples)).tobytes())

    async def finish(self) -> None:
        await self.socket.send("Done")

    async def receive(self) -> Recognition | None:
        message = await self.socket.recv()
        if message == "Done!":
            return None
        result = SherpaResult.model_validate_json(message)
        return Recognition(result.segment, result.text, result.is_final)


class MockStream:
    def __init__(self):
        self.frames = 0
        self.results = asyncio.Queue[Recognition | None]()

    async def send(self, audio: bytes) -> None:
        self.frames += 1
        if self.frames == 1:
            self.results.put_nowait(Recognition(0, "重庆也", False))
        elif self.frames == 2:
            self.results.put_nowait(Recognition(0, "重庆也可", False))

    async def finish(self) -> None:
        if self.frames:
            self.results.put_nowait(Recognition(0, "重庆也可以考虑。", True))
        self.results.put_nowait(None)

    async def receive(self) -> Recognition | None:
        return await self.results.get()


@asynccontextmanager
async def open_speech_stream(backend: SpeechBackend) -> AsyncIterator[SpeechStream]:
    if backend == "mock":
        yield MockStream()
        return

    url = os.getenv("SPEECH_ASR_URL", "ws://127.0.0.1:6006")
    target = urlsplit(url)
    if target.scheme != "ws" or target.hostname not in {"127.0.0.1", "localhost", "::1"} or target.username is not None:
        raise ValueError("语音识别服务必须使用本地 WebSocket")
    async with connect(url, proxy=None, open_timeout=3, close_timeout=1, max_size=65536) as socket:
        yield SherpaStream(socket)
