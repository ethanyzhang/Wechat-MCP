import asyncio
import base64
import json
import os
import sys

import pytest

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.integration.test_mcp_service import service_case
from tests.support.live import factory, import_case, sync_text_index
from tests.support.images import png

TOOLS = {'status', 'list_moments', 'get_moment', 'list_moment_notifications', 'list_conversations', 'list_contacts', 'get_group', 'search_messages',
         'get_messages', 'recent_messages', 'get_context', 'list_attachments', 'get_attachment', 'get_voice', 'transcribe_voice'}


async def exercise(client):
    tools = await client.list_tools()
    assert {t.name for t in tools.tools} == TOOLS
    assert all(t.annotations.read_only_hint for t in tools.tools)
    status = await client.call_tool('status', {})
    assert status.structured_content['read_only']
    assert status.structured_content['ready_for_local_queries']
    contacts = await client.call_tool('list_contacts', {'query': 'Same name'})
    assert len(contacts.structured_content['items']) == 2
    conversations = await client.call_tool('list_conversations', {})
    group = next(c for c in conversations.structured_content['items'] if c['kind'] == 'group')
    members = await client.call_tool('get_group', {'conversation_id': group['conversation_id']})
    assert len(members.structured_content['items']) == 2
    search = await client.call_tool('search_messages', {'query': 'Known message'})
    hit = search.structured_content['items'][0]
    context = await client.call_tool('get_context', {'message_id': hit['message_id']})
    assert context.structured_content['message']['text'] == 'Known message'
    timeline = await client.call_tool('get_messages', {'conversation_id': group['conversation_id']})
    assert len(timeline.structured_content['items']) == 4
    assert any(m['source']['server_id'] == '9007199254740993' for m in timeline.structured_content['items'])
    recent = await client.call_tool('recent_messages', {'start': '2000-01-01T00:00:00Z'})
    assert not recent.is_error and len(recent.structured_content['items']) == 4
    assert all('sender_display_name' in m and 'conversation_display_name' in m for m in recent.structured_content['items'])
    unread = await client.call_tool('list_conversations', {'unread_only': True, 'sort': 'recent'})
    assert not unread.is_error
    naive = await client.call_tool('recent_messages', {'start': '2000-01-01'})
    assert naive.is_error
    attachments = await client.call_tool('list_attachments', {})
    for item in attachments.structured_content['items']:
        result = await client.call_tool('get_attachment', {'attachment_id': item['attachment_id']})
        assert not result.is_error
        metadata = result.structured_content
        assert metadata['representation'] == 'original'
        blocks = [b for b in result.content if b.type in ('image', 'resource')]
        assert len(blocks) == 1
        if item['kind'] == 'file':
            assert base64.b64decode(blocks[0].resource.blob) == b'test'
        else:
            assert base64.b64decode(blocks[0].data) == png()
        resource = await client.read_resource(metadata['resource_uri'])
        assert base64.b64decode(resource.contents[0].blob) == (b'test' if item['kind'] == 'file' else png())
    for name, arguments in [('search_messages', {'query': 'Known', 'limit': 201}),
                            ('search_messages', {'query': 'Known', 'limit': True}),
                            ('get_context', {'message_id': hit['message_id'], 'before': 80, 'after': 80}),
                            ('list_contacts', {'shell': 'arbitrary command'})]:
        result = await client.call_tool(name, arguments)
        assert result.is_error
        assert 'Traceback' not in ''.join(b.text for b in result.content if b.type == 'text')


def test_official_client_in_memory_exercises_all_tools_and_binary_resources(tmp_path):
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)
    async def scenario():
        async with Client(create_server(case.config, adapter_factory=factory)) as client:
            await exercise(client)
    asyncio.run(scenario())


def test_invalid_argument_values_are_normalized_without_echoing_input(tmp_path):
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)
    async def scenario():
        async with Client(create_server(case.config, adapter_factory=factory)) as client:
            for arguments in ({'query': 'x', 'limit': 201}, {'query': 'x', 'limit': True},
                              {'query': 'x', 'before': 1}, {'max_bytes': 0}):
                tool = 'get_attachment' if 'max_bytes' in arguments else 'search_messages'
                result = await client.call_tool(tool, arguments | ({'attachment_id': 'attachment_' + '0' * 64} if tool == 'get_attachment' else {}))
                assert result.is_error
                assert result.structured_content == {'error': 'invalid_arguments'}
                text = ''.join(b.text for b in result.content if b.type == 'text')
                assert text == '{"error":"invalid_arguments"}'
                assert 'pydantic' not in text and 'input_value' not in text
    asyncio.run(scenario())


def subprocess_environment(tmp_path):
    """Environment for a real `serve` subprocess: this checkout first, and the fixture's WeChat build pinned."""
    import plistlib
    from pathlib import Path
    plist = tmp_path / 'Info.plist'
    plist.write_bytes(plistlib.dumps({'CFBundleShortVersionString': '4.1.15', 'CFBundleVersion': '270102'}))
    site = str(Path(__file__).resolve().parents[1] / 'support' / 'stdio_site')
    path = os.pathsep.join(p for p in (site, os.environ.get('PYTHONPATH', '')) if p)
    return dict(os.environ, PYTHONPATH=path, WECHAT_BRIDGE_TEST_PLIST=str(plist))


def test_real_stdio_subprocess_handshake_delivery_and_reconnect(tmp_path):
    case, _ = service_case(tmp_path)
    sync_text_index(case.config)   # what WeChat itself keeps current; the subprocess reads it as is
    parameters = StdioServerParameters(command=sys.executable,
        args=['-m', 'wechat_bridge.cli', '--state-dir', str(case.config.state_dir), 'serve'],
        env=subprocess_environment(tmp_path))
    async def scenario():
        async with asyncio.timeout(20):
            async with Client(stdio_client(parameters)) as client:
                await exercise(client)
            async with Client(stdio_client(parameters)) as client:
                assert len((await client.list_tools()).tools) == len(TOOLS)
                assert (await client.call_tool('status', {})).structured_content['ready_for_local_queries']
    asyncio.run(scenario())


def test_metadata_response_budget_and_unreadable_source_are_safe(tmp_path):
    from wechat_bridge.mcp.server import create_server
    from tests.support.encrypted import Engine
    case, _ = service_case(tmp_path)
    with Engine(case.config.account_root / 'db_storage/contact/contact.db') as writer:
        writer.run("UPDATE contact SET nick_name=printf('%.*c', 600000, 'x') WHERE id=1")
    empty = import_case(tmp_path / 'empty')
    (empty.state_dir / 'keys.json').unlink()
    async def scenario():
        async with Client(create_server(case.config, adapter_factory=factory)) as client:
            response = await client.call_tool('list_contacts', {'limit': 200})
            assert response.is_error and response.structured_content['error'] == 'content_too_large'
        async with Client(create_server(empty, adapter_factory=factory)) as client:
            status = await client.call_tool('status', {})
            assert status.structured_content['ready_for_local_queries'] is False
            assert status.structured_content['source_error'] == 'setup_required'
            response = await client.call_tool('search_messages', {'query': 'anything'})
            assert response.is_error and response.structured_content['error'] == 'setup_required'
    asyncio.run(scenario())


def test_default_stdio_server_closes_cleanly_on_client_disconnect(tmp_path):
    case, _ = service_case(tmp_path)
    parameters = StdioServerParameters(command=sys.executable,
        args=['-m', 'wechat_bridge.cli', '--state-dir', str(case.config.state_dir), 'serve'], env=subprocess_environment(tmp_path))
    async def scenario():
        async with asyncio.timeout(12):
            async with Client(stdio_client(parameters)) as client:
                assert (await client.call_tool('status', {})).structured_content['ready_for_local_queries']
    asyncio.run(scenario())


def test_resource_failures_keep_safe_codes_without_traceback_or_private_path(tmp_path, monkeypatch, caplog):
    import errno
    from mcp.shared.exceptions import MCPError
    from wechat_bridge.mcp.server import create_server
    import wechat_bridge.mcp.service as service_module
    case, _ = service_case(tmp_path)
    async def scenario():
        async with Client(create_server(case.config, adapter_factory=factory)) as client:
            listed = (await client.call_tool('list_attachments', {})).structured_content['items']
            file = next(a for a in listed if a['kind'] == 'file')
            image = next(a for a in listed if a['kind'] == 'image')
            file_uri = (await client.call_tool('get_attachment', {'attachment_id': file['attachment_id']})).structured_content['resource_uri']
            image_uri = (await client.call_tool('get_attachment', {'attachment_id': image['attachment_id']})).structured_content['resource_uri']
            private_path = str(case.config.state_dir / 'decoded' / 'private-cache')
            real_resolve = service_module.resolve_attachment
            def failed_resolve(ref, *args, **kwargs):
                if ref.kind == 'image':
                    raise OSError(errno.ENOSPC, 'disk full', private_path)
                return real_resolve(ref, *args, **kwargs)
            monkeypatch.setattr(service_module, 'resolve_attachment', failed_resolve)
            with pytest.raises(MCPError, match='internal_error') as issue:
                await client.read_resource(image_uri)
            assert private_path not in str(issue.value)
            (case.config.account_root / 'msg/file/2023-11/test.bin').unlink()
            with pytest.raises(MCPError, match='attachment_not_local'):
                await client.read_resource(file_uri)
            with pytest.raises(MCPError, match='invalid_id'):
                await client.read_resource(file_uri.replace(file['attachment_id'], 'attachment_x'))
        assert private_path not in caplog.text
        assert 'Traceback' not in caplog.text
    asyncio.run(scenario())


def test_static_wxgf_delivers_full_size_original_and_separate_source(tmp_path):
    from io import BytesIO
    from PIL import Image
    from tests.support.encrypted import Engine
    from tests.support.images import wxgf
    from wechat_bridge.mcp.server import create_server

    case, _ = service_case(tmp_path)
    raw = wxgf() + b'synthetic trailer'
    case.image_path.write_bytes(raw)
    with Engine(case.config.account_root / 'db_storage/message/message_resource.db') as writer:
        writer.run(f'UPDATE MessageResourceDetail SET size={len(raw)} WHERE resource_id=3')

    async def scenario():
        async with Client(create_server(case.config, adapter_factory=factory)) as client:
            items = (await client.call_tool('list_attachments', {'kind': 'image'})).structured_content['items']
            aid = items[0]['attachment_id']
            result = await client.call_tool('get_attachment', {'attachment_id': aid, 'representation': 'decoded'})
            meta = result.structured_content
            assert meta['decoded_available'] and meta['representation'] == 'original'
            assert meta['content_representation'] == 'decoded' and meta['decoder_version'] == 'wxgf-hevc-v1'
            assert (meta['width'], meta['height']) == (64, 64)
            image = next(block for block in result.content if block.type == 'image')
            with Image.open(BytesIO(base64.b64decode(image.data))) as decoded:
                assert decoded.size == (64, 64)
                r, g, b = decoded.convert('RGB').getpixel((32, 32))
                assert r > 230 and max(g, b) < 25
            source = await client.call_tool('get_attachment', {'attachment_id': aid, 'representation': 'source'})
            file = next(block for block in source.content if block.type == 'resource')
            assert base64.b64decode(file.resource.blob) == raw
    asyncio.run(scenario())

    # Changing the source must still fail the synthetic proof's old expectation.
    from wechat_bridge.proof import run_proof
    report = run_proof(case.config, case.selection)
    assert report.versions['decoder'] == 'wxgf-hevc-v1'
    assert report.versions['macos']
    assert report.checks['original_image'].status == 'failed'
