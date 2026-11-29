import json


def test_missing_manifest_returns_setup_required(tmp_path, source_root, capsys):
    from wechat_bridge.core.config import create_config
    from wechat_bridge.cli import main
    cfg = create_config(tmp_path / "state", source_root)
    code = main(["--state-dir", str(cfg.state_dir), "verify-keys"])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["error"] == "setup_required"


def test_inspect_schema_prints_aggregates_only(tmp_path, capsys):
    from tests.support.schemas import account_case
    from wechat_bridge.cli import main
    cfg = account_case(tmp_path)
    assert main(["--state-dir", str(cfg.state_dir), "inspect-schema"]) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["schema_count"] == 6
    assert "fictional" not in output
    assert "Msg_" not in output
    assert str(cfg.account_root) not in output


def test_archive_commands_are_gone(tmp_path, capsys):
    import pytest
    from wechat_bridge.cli import main
    for command in (['archive-refresh'], ['archive-status'], ['search-index'], ['archive-watch'], ['serve', '--no-watch']):
        with pytest.raises(SystemExit) as info:
            main(['--state-dir', str(tmp_path), *command])
        assert info.value.code == 2
    capsys.readouterr()


def test_search_cli_reads_live_and_validates_its_limit(tmp_path, capsys, monkeypatch):
    from tests.support.live import import_case, sync_text_index
    from tests.support.proof import installed_build
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path); args = ['--state-dir', str(cfg.state_dir)]
    installed_build(monkeypatch, tmp_path)
    sync_text_index(cfg)
    assert main(args + ['search', '发票', '--limit', '1']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['items'][0]['excerpt'] == '发票 invoice' and result['source'] == 'live'
    assert main(args + ['search', '发票', '--limit', '201']) == 2
    assert json.loads(capsys.readouterr().out) == {'error': 'invalid_limit'}
    assert not (cfg.state_dir / 'archive.sqlite3').exists()


def test_server_startup_failure_never_prints_nonprotocol_stdout(tmp_path, capsys):
    from wechat_bridge.cli import main
    assert main(['--state-dir', str(tmp_path.resolve() / 'missing'), 'serve']) == 2
    output = capsys.readouterr()
    assert output.out == ''
    assert json.loads(output.err) == {'error': 'invalid_private_state'}


def test_unexpected_exception_prints_redacted_internal_error(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    private = str(tmp_path / "private-account-folder")

    def fail(*args, **kwargs):
        raise PermissionError(13, "denied", private)
    monkeypatch.setattr("wechat_bridge.cli.create_config", lambda *args, **kwargs: object())
    monkeypatch.setattr("wechat_bridge.cli.discover", fail)
    assert main(["--state-dir", str(tmp_path / "state"), "discover"]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"error": "internal_error"}
    assert private not in captured.out + captured.err


def test_sql_runs_one_read_only_statement_per_target(tmp_path, capsys, monkeypatch):
    from tests.support.live import import_case
    from tests.support.proof import installed_build
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path); args = ['--state-dir', str(cfg.state_dir)]
    installed_build(monkeypatch, tmp_path)
    assert main(args + ['list-conversations', '--kind', 'group']) == 0
    conversation = json.loads(capsys.readouterr().out)['items'][0]['conversation_id']

    # One database: raw rows; the schema is readable through pragma_table_info.
    assert main(args + ['sql', 'SELECT username, type FROM SessionTable ORDER BY username', '--db', 'session/session.db']) == 0
    result = json.loads(capsys.readouterr().out)['results']
    assert result == [{'database': 'session/session.db', 'table': None,
                       'rows': [{'username': 'fictional-alice', 'type': 0}, {'username': 'fictional-room@chatroom', 'type': 1}]}]

    assert main(args + ['sql', "SELECT name FROM pragma_table_info('SessionTable')", '--db', 'session/session.db']) == 0
    assert [r['name'] for r in json.loads(capsys.readouterr().out)['results'][0]['rows']] == ['username', 'type']

    # Infinite floats stay strict JSON.
    assert main(args + ['sql', 'SELECT 1e999 AS p, -1e999 AS n', '--db', 'session/session.db']) == 0
    output = capsys.readouterr().out
    json.loads(output, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    assert json.loads(output)['results'][0]['rows'] == [{'p': {'float': 'Infinity'}, 'n': {'float': '-Infinity'}}]

    # A conversation: {msg} resolves per shard, BLOBs come back as hex.
    query = 'SELECT min(create_time) AS first, count(*) AS n, CAST(x\'00ff\' AS BLOB) AS b FROM {msg}'
    assert main(args + ['sql', query, '--conversation-id', conversation]) == 0
    result = json.loads(capsys.readouterr().out)['results']
    assert [(r['database'], r['rows'][0]['first'], r['rows'][0]['n'], r['rows'][0]['b']) for r in result] == [
        ('message/message_0.db', 1700000000, 2, {'hex': '00ff'}),
        ('message/message_1.db', 1700000001, 1, {'hex': '00ff'})]


def test_sql_refuses_writes_unknown_targets_and_oversized_results(tmp_path, capsys, monkeypatch):
    from tests.support.live import import_case
    from tests.support.proof import installed_build
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path); args = ['--state-dir', str(cfg.state_dir)]
    installed_build(monkeypatch, tmp_path)
    cases = [
        (['sql', 'DELETE FROM SessionTable', '--db', 'session/session.db'], 'operation_denied'),
        (['sql', "ATTACH 'x.db' AS x", '--db', 'session/session.db'], 'operation_denied'),
        (['sql', 'SELECT 1; SELECT 2', '--db', 'session/session.db'], 'multiple_or_empty_statements'),
        (['sql', 'SELECT 1', '--db', '../outside.db'], 'unknown_database'),
        (['sql', 'SELECT 1', '--conversation-id', 'conversation_' + '0' * 64], 'invalid_query'),
        (['sql', 'SELECT 1 FROM {msg}', '--conversation-id', 'conversation_' + '0' * 64], 'conversation_not_found'),
        (['sql', 'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n LIMIT 201) SELECT i FROM n',
          '--db', 'session/session.db'], 'result_limit'),
        (['sql', 'SELECT 1 AS x, 2 AS x', '--db', 'session/session.db'], 'duplicate_column'),
        (['sql', 'SELECT 1', '--db', 'message/message_fts.db'], 'unknown_database'),
        (['sql', 'SELECT 1'], 'invalid_arguments'),
        (['sql', 'SELECT 1', '--db', 'session/session.db', '--conversation-id', 'x'], 'invalid_arguments'),
    ]
    for command, code in cases:
        try:
            exit_code = main(args + command)
        except SystemExit as info:
            exit_code = info.code
        assert exit_code == 2, command
        assert json.loads(capsys.readouterr().out) == {'error': code}, command
