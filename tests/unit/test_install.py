"""Exercise the installer against a tiny synthetic model without network access."""
import hashlib
from pathlib import Path
import subprocess

import pytest

from scripts import install
from wechat_bridge.attachments import transcription

DATA = b'synthetic model'


@pytest.fixture
def model(tmp_path, monkeypatch):
    path = tmp_path.resolve() / 'cache' / 'model.bin'
    monkeypatch.setattr(install, 'MODEL', path)
    monkeypatch.setattr(install, 'MODEL_SIZE', len(DATA))
    monkeypatch.setattr(transcription, 'MODEL_SIZE', len(DATA))
    monkeypatch.setattr(transcription, 'MODEL_SHA256', hashlib.sha256(DATA).hexdigest())
    monkeypatch.setattr(install.subprocess, 'run', lambda *a, **kw: pytest.fail('unexpected download'))
    return path


@pytest.mark.parametrize('existing', [None, b'corrupt'])
def test_install_and_reuse(model, monkeypatch, existing):
    if existing:
        model.parent.mkdir()
        model.write_bytes(existing)
    calls = []
    def download(args, **kwargs):
        calls.append(args)
        assert kwargs['check'] and kwargs['timeout'] == 1800
        assert '--max-time' not in args and '--progress-bar' in args
        assert args[args.index('--speed-time') + 1] == '60'
        assert args[args.index('--speed-limit') + 1] == '1024'
        assert '/resolve/main/' not in install.URL
        assert args[-1] == install.URL and args[args.index('--proto') + 1] == '=https'
        assert int(args[args.index('--max-filesize') + 1]) == len(DATA)
        target = Path(args[args.index('--output') + 1])
        assert target != model and target.parent.parent == model.parent
        target.write_bytes(DATA)
    monkeypatch.setattr(install.subprocess, 'run', download)
    assert install.install_model() == 'downloaded and verified'
    assert install.install_model() == 'already verified'
    assert len(calls) == 1 and model.read_bytes() == DATA
    assert list(model.parent.iterdir()) == [model]


@pytest.mark.parametrize('failure', ['wrong_hash', 'short', 'timeout', 'network', 'disk'])
def test_failure_preserves_old_file(model, monkeypatch, capsys, failure):
    model.parent.mkdir()
    model.write_bytes(b'previous')
    def download(args, **kwargs):
        target = Path(args[args.index('--output') + 1])
        target.write_bytes(bytes(len(DATA)) if failure == 'wrong_hash' else b'partial')
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(args, 1800)
        if failure == 'network':
            raise subprocess.CalledProcessError(22, args)
        if failure == 'disk':
            raise OSError('private path')
    monkeypatch.setattr(install.subprocess, 'run', download)
    assert install.main() is None
    error = capsys.readouterr().err
    assert 'Warning:' in error and 'Retry' in error and 'private path' not in error
    assert list(model.parent.iterdir()) == [model]
    assert model.read_bytes() == b'previous'


def test_symlink_is_not_replaced(model, capsys):
    model.parent.mkdir()
    model.symlink_to(model.parent / 'other')
    install.main()
    assert 'unsafe_model_path' in capsys.readouterr().err
    assert model.is_symlink()
