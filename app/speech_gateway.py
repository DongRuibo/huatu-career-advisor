# 接收本地工作台的语音帧，转发字幕事件。业务提交由工作台显式调用原有接口。

import asyncio
import os
import re
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
from websockets.exceptions import WebSocketException

from app.db import connect
from app.profile import SessionNotFoundError, require_session
from app.speech_adapters import SpeechStream, open_speech_stream
from app.speech_protocol import Transcript

router = APIRouter()
LOCAL_ORIGIN = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?")
MAX_FRAME_BYTES = 6400
MAX_SECONDS = 90
MAX_AUDIO_BYTES = 16000 * 2 * MAX_SECONDS
FLUSH_SECONDS = 5
slots = asyncio.Semaphore(2)


class SpeechError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def check_session(session_id: UUID) -> None:
    with connect() as conn:
        require_session(conn, session_id)


async def forward_audio(socket: WebSocket, stream: SpeechStream, stopped: asyncio.Event) -> None:
    total = 0
    while True:
        event = await socket.receive()
        if event["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(event["code"])
        if stopped.is_set():
            raise SpeechError("INVALID_AUDIO", "结束语音后无法再接收音频")
        if event.get("text") == "stop":
            stopped.set()
            await stream.finish()
            continue
        audio = event.get("bytes")
        if not audio or len(audio) > MAX_FRAME_BYTES or len(audio) % 2:
            raise SpeechError("INVALID_AUDIO", "音频帧不符合 PCM16 格式或大小限制")
        total += len(audio)
        if total > MAX_AUDIO_BYTES:
            raise SpeechError("RECORDING_LIMIT", "单次语音达到 90 秒上限，请重新开始")
        await stream.send(audio)


async def forward_transcripts(
    socket: WebSocket, stream: SpeechStream, transcript: Transcript, stopped: asyncio.Event,
) -> None:
    while (result := await stream.receive()) is not None:
        event = transcript.update(result)
        if event is not None:
            await socket.send_json(event)
    if not stopped.is_set():
        raise SpeechError("ASR_UNAVAILABLE", "语音识别服务提前结束，请重试")


@router.websocket("/ws/sessions/{session_id}/audio")
async def transcribe(socket: WebSocket, session_id: UUID) -> None:
    origin = socket.headers.get("origin")
    if not socket.client or socket.client.host not in {"127.0.0.1", "::1"} or (
        origin is not None and not LOCAL_ORIGIN.fullmatch(origin)
    ):
        await socket.close(code=1008)
        return

    await socket.accept()
    sid = str(session_id)
    close_code = 1000
    try:
        if slots.locked():
            raise SpeechError("ASR_BUSY", "语音连接已满，请结束其他录音后重试")
        async with slots:
            await run_in_threadpool(check_session, session_id)
            backend = os.getenv("SPEECH_BACKEND", "sherpa")
            if backend not in {"sherpa", "mock"}:
                raise SpeechError("ASR_UNAVAILABLE", "语音识别后端配置无效")
            async with open_speech_stream(backend) as stream:
                await socket.send_json({"type": "ready", "session_id": sid, "backend": backend})
                stopped = asyncio.Event()
                transcript = Transcript(sid, uuid4().hex)
                audio = asyncio.create_task(forward_audio(socket, stream, stopped))
                captions = asyncio.create_task(forward_transcripts(socket, stream, transcript, stopped))
                stop = asyncio.create_task(stopped.wait())
                try:
                    done, _ = await asyncio.wait((audio, captions, stop), timeout=MAX_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                    if not done:
                        raise SpeechError("RECORDING_LIMIT", "单次语音达到 90 秒上限，请重新开始")
                    if audio in done:
                        audio.result()
                    if captions not in done:
                        # 刷新最后一句期间仍监听浏览器断线，最多等待上游五秒。
                        done, _ = await asyncio.wait((audio, captions), timeout=FLUSH_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                        if audio in done:
                            audio.result()
                        if not done:
                            raise SpeechError("ASR_TIMEOUT", "等待最终转写超时，请重试")
                    captions.result()
                finally:
                    for task in (audio, captions, stop):
                        task.cancel()
                    await asyncio.gather(audio, captions, stop, return_exceptions=True)
                await socket.send_json({"type": "ended", "session_id": sid})
    except WebSocketDisconnect:
        return
    except (SpeechError, SessionNotFoundError, psycopg.Error, KeyError, OSError, WebSocketException, ValueError) as error:
        if isinstance(error, SpeechError):
            code, message = error.code, str(error)
        elif isinstance(error, SessionNotFoundError):
            code, message = "SESSION_NOT_FOUND", "咨询会话不存在，请重新创建会话"
        elif isinstance(error, (psycopg.Error, KeyError)):
            code, message = "SESSION_UNAVAILABLE", "暂时无法验证咨询会话，请检查数据库"
        else:
            code, message = "ASR_UNAVAILABLE", "语音识别服务不可用，请检查本地 ASR 服务"
        try:
            await socket.send_json({"type": "error", "session_id": sid, "code": code, "message": message})
        except WebSocketDisconnect:
            return
        close_code = 1008 if code in {"INVALID_AUDIO", "SESSION_NOT_FOUND", "RECORDING_LIMIT"} else 1011
    await socket.close(code=close_code)
