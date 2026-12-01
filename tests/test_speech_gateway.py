import asyncio
import struct
import warnings
from contextlib import asynccontextmanager
from threading import Event
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.exceptions import StarletteDeprecationWarning
from starlette.websockets import WebSocketDisconnect

from app import speech_gateway
from app.main import app
from app.speech_adapters import MockStream, SherpaStream
from app.profile import SessionNotFoundError

# 此处沿用项目已有的 httpx，Starlette 的兼容提示仅在导入测试客户端时屏蔽。
with warnings.catch_warnings():
    warnings.filterwarnings('ignore', message='Using `httpx` with `starlette.testclient` is deprecated', category=StarletteDeprecationWarning)
    from fastapi.testclient import TestClient


def test_sherpa_uses_float32_and_explicit_final_markers():
    async def exchange():
        socket = AsyncMock()
        socket.recv.side_effect = [
            '{"segment":0,"text":"成都","is_final":false}',
            '{"segment":0,"text":"成都工作","is_final":true,"is_eof":true}',
            'Done!',
        ]
        stream = SherpaStream(socket)
        await stream.send(struct.pack('<3h', -32768, 0, 16384))
        socket.send.assert_awaited_once_with(struct.pack('<3f', -1, 0, 0.5))
        interim = await stream.receive()
        assert (interim.text, interim.final) == ('成都', False)
        await stream.finish()
        socket.send.assert_awaited_with('Done')
        final = await stream.receive()
        assert (final.text, final.final) == ('成都工作', True)
        assert await stream.receive() is None

    asyncio.run(exchange())


@pytest.fixture
def speech_client(monkeypatch):
    session_id = uuid4()

    def require_test_session(candidate):
        if candidate != session_id:
            raise SessionNotFoundError()

    monkeypatch.setattr(speech_gateway, 'check_session', require_test_session)
    monkeypatch.setenv('SPEECH_BACKEND', 'mock')
    with TestClient(app, client=('127.0.0.1', 43210)) as client:
        yield client, f'/ws/sessions/{session_id}/audio', str(session_id)


def test_mock_emits_interim_before_stop_without_submitting_turn(speech_client, monkeypatch):
    client, path, session_id = speech_client
    monkeypatch.setattr('app.main.submit_turn', lambda *_: pytest.fail('语音网关不能提交发言'))
    with client.websocket_connect(path, headers={'Origin': 'http://127.0.0.1:5173'}) as ws:
        assert ws.receive_json() == {'type': 'ready', 'backend': 'mock', 'session_id': session_id}
        ws.send_bytes(bytes(3200))
        first = ws.receive_json()
        ws.send_bytes(bytes(3200))
        second = ws.receive_json()
        assert (first['type'], first['text'], first['revision']) == ('interim', '重庆也', 1)
        assert (second['type'], second['text'], second['revision']) == ('interim', '重庆也可', 2)
        assert first['segment_id'] == second['segment_id']
        ws.send_text('stop')
        assert ws.receive_json() == {
            'type': 'final', 'text': '重庆也可以考虑。', 'session_id': session_id, 'segment_id': first['segment_id'],
        }
        assert ws.receive_json() == {'type': 'ended', 'session_id': session_id}
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1000


@pytest.mark.parametrize('frame', [b'\0', bytes(6402), 'unsupported'])
def test_invalid_frames_return_error_and_close(speech_client, frame):
    client, path, _ = speech_client
    with client.websocket_connect(path) as ws:
        assert ws.receive_json()['type'] == 'ready'
        if isinstance(frame, bytes):
            ws.send_bytes(frame)
        else:
            ws.send_text(frame)
        assert ws.receive_json()['code'] == 'INVALID_AUDIO'
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_unknown_session_and_nonlocal_origin_rejected(speech_client):
    client, path, _ = speech_client
    with client.websocket_connect(f'/ws/sessions/{uuid4()}/audio') as ws:
        assert ws.receive_json()['code'] == 'SESSION_NOT_FOUND'
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(path, headers={'Origin': 'https://example.test'}):
            pytest.fail('外部来源不能连接语音网关')
    assert closed.value.code == 1008


def test_disconnect_closes_upstream_and_releases_slot(speech_client, monkeypatch):
    client, path, _ = speech_client
    closed = Event()

    @asynccontextmanager
    async def open_stream(_backend):
        try:
            yield MockStream()
        finally:
            closed.set()

    monkeypatch.setattr(speech_gateway, 'open_speech_stream', open_stream)
    for _ in range(3):
        closed.clear()
        with client.websocket_connect(path) as ws:
            assert ws.receive_json()['type'] == 'ready'
            ws.close()
            assert closed.wait(2)


def test_asr_connection_error_is_reported_without_internal_details(speech_client, monkeypatch):
    client, path, _ = speech_client

    @asynccontextmanager
    async def unavailable(_backend):
        raise ConnectionRefusedError('内部地址')
        yield

    monkeypatch.setattr(speech_gateway, 'open_speech_stream', unavailable)
    with client.websocket_connect(path) as ws:
        error = ws.receive_json()
        assert error['code'] == 'ASR_UNAVAILABLE'
        assert '内部地址' not in error['message']


def test_final_does_not_write_until_existing_turns_endpoint_is_called(postgres_test_schema, monkeypatch):
    monkeypatch.setenv('SPEECH_BACKEND', 'mock')
    with TestClient(app, client=('127.0.0.1', 43210)) as client:
        base = '/sessions/' + client.post('/sessions').json()['session_id']
        baseline = client.get(base + '/preferences').json()
        with client.websocket_connect('/ws' + base + '/audio') as ws:
            assert ws.receive_json()['type'] == 'ready'
            ws.send_bytes(bytes(3200))
            assert ws.receive_json()['type'] == 'interim'
            assert client.get(base + '/preferences').json() == baseline
            ws.send_text('stop')
            assert ws.receive_json()['type'] == 'final'
            assert ws.receive_json()['type'] == 'ended'
        assert client.get(base + '/preferences').json() == baseline
        result = client.post(base + '/turns', json={'speaker': '咨询师', 'text': '重庆也可以考虑吗？'})
        assert result.status_code == 201
        assert result.json()['turn_no'] == 1
        assert client.get(base + '/preferences').json() == baseline
