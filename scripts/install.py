"""Run with uv run --locked python scripts/install.py to install the bridge and local speech model."""
from pathlib import Path
import subprocess
import sys
import tempfile

from wechat_bridge.attachments.transcription import MODEL, MODEL_SIZE, valid_model
from wechat_bridge.core.config import reject_symlinks
from wechat_bridge.core.errors import BridgeError

URL = f'https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/{MODEL.name}'


def install_model():
    """Publish only verified bytes, preserving the existing cache on interruption."""
    reject_symlinks(MODEL, 'unsafe_model_path')
    if MODEL.exists():
        if not MODEL.is_file():
            raise BridgeError('unsafe_model_path')
        if valid_model(MODEL):
            return 'already verified'
    MODEL.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    print('Downloading the Chinese transcription model (190 MB)...', flush=True)
    with tempfile.TemporaryDirectory(dir=MODEL.parent) as directory:
        target = Path(directory) / MODEL.name
        subprocess.run(['/usr/bin/curl', '--disable', '--fail', '--location', '--proto', '=https',
                        '--progress-bar', '--connect-timeout', '15', '--speed-limit', '1024',
                        '--speed-time', '60', '--retry', '2',
                        '--retry-all-errors', '--max-filesize', str(MODEL_SIZE), '--output', str(target), URL],
                       stdin=subprocess.DEVNULL, timeout=1800, check=True)
        if not valid_model(target):
            raise BridgeError('voice_model_invalid')
        target.replace(MODEL)
    return 'downloaded and verified'


def main():
    """Model installation is optional. uv has already installed the required packages."""
    try:
        status = install_model()
    except (BridgeError, OSError, subprocess.SubprocessError) as error:
        reason = error.code if isinstance(error, BridgeError) else type(error).__name__
        print(f'Warning: voice transcription unavailable ({reason}). Continue setup. '
              'Retry with uv run --locked python scripts/install.py.', file=sys.stderr)
    else:
        print(f'Whisper model {status}.')


if __name__ == '__main__':
    main()
