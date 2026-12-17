"""Encrypted voice fixtures generated from synthetic PCM, without personal recordings."""
import asyncio
import base64
import io
import wave

from mcp import Client
import json
import subprocess
import pysilk
import pytest

from tests.support.proof import installed_build
from wechat_bridge.cli import main
from wechat_bridge.attachments import voice
from tests.support.live import factory, import_case
from tests.support.schemas import TABLE, CHAT
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.mcp.server import create_server
from wechat_bridge.mcp.service import ToolService


def voice_case(tmp_path, rows, *, server=123, extra=None):
    schema = f"""
    CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY);
    INSERT INTO Name2Id VALUES('{CHAT}'),('other');
    CREATE TABLE VoiceInfo(chat_name_id INTEGER, create_time INTEGER, local_id INTEGER, svr_id INTEGER, voice_data BLOB);
    INSERT INTO VoiceInfo VALUES {rows};
    """
    config = import_case(tmp_path, {'message/message_0.db': f'UPDATE {TABLE} SET local_type=34, server_id={server} WHERE local_id=1'},
                         {'message/media_0.db': schema, **(extra or {})})
    service = ToolService(config, adapter_factory=factory)
    item, = service.queries.recent_messages('2000-01-01T00:00:00Z', type='voice')['items']
    assert item['type'] == 'voice' and item['parse_status'] == 'ok'
    return service, item['message_id']


def clip():
    output = io.BytesIO()
    pysilk.encode(io.BytesIO(bytes(9600)), output, 24000, 24000)
    return output.getvalue()


@pytest.mark.parametrize('server_id, media_id', [(123, 0), (123, 123), (0, 0)])
def test_audio_delivery(tmp_path, server_id, media_id):
    service, mid = voice_case(tmp_path, f"(1,1700000000,1,{media_id},x'{clip().hex()}')", server=server_id)
    async def run():
        async with Client(create_server(service.config, adapter_factory=factory)) as client:
            return await client.call_tool('get_voice', {'message_id': mid})
    reply = asyncio.run(run())
    assert not reply.is_error
    audio = reply.content[1]
    assert audio.type == 'audio' and audio.mime_type == 'audio/wav'
    with wave.open(io.BytesIO(base64.b64decode(audio.data))) as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 24000, 2)
        assert reply.structured_content['duration_ms'] == wav.getnframes() // 24 == 200


@pytest.mark.parametrize('rows, code', [
    ("(2,1700000000,1,123,x'01'),(1,1700000001,1,123,x'02'),(1,1700000000,1,456,x'03')", 'voice_unavailable'),
    ("(1,1700000000,1,0,x'01'),(1,1700000000,1,123,x'02')", 'voice_ambiguous'),
    ("(1,1700000000,1,123,x'01')", 'unsupported_voice_format'),
])
def test_voice_fails_closed(tmp_path, rows, code):
    service, mid = voice_case(tmp_path, rows)
    with pytest.raises(BridgeError) as error:
        service.voice(mid)
    assert error.value.code == code


def test_cli_voice(tmp_path, monkeypatch, capsys):
    service, mid = voice_case(tmp_path, f"(1,1700000000,1,123,x'{clip().hex()}')")
    installed_build(monkeypatch, tmp_path)
    def run(message, *args):
        code = main(['--state-dir', str(service.config.state_dir), 'get-voice', message, *args])
        return code, json.loads(capsys.readouterr().out)
    assert run(mid)[1]['output_written'] is False
    target = tmp_path / 'out.wav'
    assert run(mid, '--output', str(target))[1]['output_written'] is True
    assert target.stat().st_mode & 0o777 == 0o600
    assert run(mid, '--output', str(target)) == (2, {'error': 'output_exists'})
    assert target.read_bytes() == service.voice(mid)[1]
    other = service.queries.recent_messages('2000-01-01T00:00:00Z', type='reply')['items'][0]
    assert run(other['message_id']) == (2, {'error': 'not_voice_message'})


@pytest.mark.parametrize('broken', [True, False])
def test_second_shard(tmp_path, broken):
    rows = "(1,1700000000,1,123,x'01')"
    sql = "CREATE TABLE wrong(id INTEGER);" if broken else f"""
        CREATE TABLE Name2Id(user_name TEXT);
        INSERT INTO Name2Id VALUES('{CHAT}');
        CREATE TABLE VoiceInfo(chat_name_id INTEGER, create_time INTEGER, local_id INTEGER, svr_id INTEGER, voice_data BLOB);
        INSERT INTO VoiceInfo VALUES {rows};"""
    service, mid = voice_case(tmp_path, rows, extra={'message/media_1.db': sql})
    with pytest.raises(BridgeError) as error:
        service.voice(mid)
    assert error.value.code == ('voice_source_unavailable' if broken else 'voice_ambiguous')


def test_decode_bounds(monkeypatch):
    data = clip()
    for damaged in (data[:-1], data + b'\x01', data[:10]):
        with pytest.raises(BridgeError, match='voice_decode_failed'):
            voice.decode_voice(damaged)
    def timeout(*args, **kwargs):
        assert kwargs['timeout'] == 10
        raise subprocess.TimeoutExpired('decoder', 10)
    monkeypatch.setattr(voice.subprocess, 'run', timeout)
    with pytest.raises(BridgeError, match='voice_decode_failed'):
        voice.decode_voice(data)
    monkeypatch.setattr(voice, 'MAX_PCM', 9599)
    with pytest.raises(BridgeError, match='content_too_large'):
        voice.decode_voice(data)


def test_transcription_frontends(tmp_path, monkeypatch, capsys):
    from wechat_bridge.attachments import transcription
    service, mid = voice_case(tmp_path, f"(1,1700000000,1,123,x'{clip().hex()}')")
    installed_build(monkeypatch, tmp_path)
    def recognize(data):
        assert data == service.voice(mid)[1]
        return '你好'
    monkeypatch.setattr(transcription, 'transcribe', recognize)
    expected = {'message_id': mid, 'duration_ms': 200, 'language': 'zh', 'text': '你好'}
    assert main(['--state-dir', str(service.config.state_dir), 'transcribe-voice', mid]) == 0
    assert json.loads(capsys.readouterr().out) == expected

    async def run():
        async with Client(create_server(service.config, adapter_factory=factory)) as client:
            return await client.call_tool('transcribe_voice', {'message_id': mid})
    result = asyncio.run(run())
    assert not result.is_error and result.structured_content == expected
    assert [item.type for item in result.content] == ['text']


def test_transcription_requires_local_model(tmp_path, monkeypatch):
    from wechat_bridge.attachments import transcription
    monkeypatch.setattr(transcription, 'MODEL', tmp_path / 'absent.bin')
    with pytest.raises(BridgeError, match='voice_model_missing'):
        transcription.transcribe(b'')


@pytest.mark.parametrize('code, output, error', [
    (0, ' 你好 '.encode(), None), (0, b' ', 'no_speech_detected'),
    (0, b'\xff', 'transcription_failed'), (0, bytes(65537), 'transcription_failed'),
    (1, b'private', 'transcription_failed'), (2, b'', 'voice_model_invalid'), (3, b'', 'voice_model_missing'),
    (None, b'', 'transcription_timeout'),
])
def test_transcription_worker(tmp_path, monkeypatch, code, output, error):
    from wechat_bridge.attachments import transcription
    model = tmp_path / 'fixture.bin'
    model.touch()
    monkeypatch.setattr(transcription, 'MODEL', model)
    def worker(args, **kwargs):
        assert kwargs['timeout'] == 120 and kwargs['input'] == b'audio'
        assert kwargs['stderr'] == subprocess.DEVNULL and 'audio' not in args
        if code is None:
            raise subprocess.TimeoutExpired(args, 120)
        return subprocess.CompletedProcess(args, code, stdout=output)
    monkeypatch.setattr(transcription.subprocess, 'run', worker)
    if error:
        with pytest.raises(BridgeError) as raised:
            transcription.transcribe(b'audio')
        assert raised.value.public_dict() == {'error': error}
    else:
        assert transcription.transcribe(b'audio') == '你好'


def test_model_disappears_before_worker_check(tmp_path, monkeypatch):
    from wechat_bridge.attachments import transcription
    monkeypatch.setattr(transcription, 'MODEL', tmp_path / 'gone.bin')
    with pytest.raises(SystemExit) as error:
        transcription._run()
    assert error.value.code == 3
