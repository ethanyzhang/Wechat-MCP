"""Offline Chinese transcription of a bounded WAV produced by the voice decoder."""
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import wave

from ..core.errors import BridgeError

MODEL = Path.home() / '.cache/whisper.cpp/ggml-small-q5_1.bin'
MODEL_SIZE = 190085487
MODEL_SHA256 = 'ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb'
MAX_TEXT_BYTES = 64 * 1024


def valid_model(path: Path) -> bool:
    """Check the exact size and SHA-256 before installation or inference."""
    if path.stat().st_size != MODEL_SIZE:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == MODEL_SHA256


def transcribe(wav: bytes) -> str:
    """Keep native logs and model errors out of the protocol and bound inference time."""
    if not MODEL.is_file():
        raise BridgeError('voice_model_missing')
    try:
        result = subprocess.run([sys.executable, '-I', '-B', '-m', __name__], input=wav,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
        if result.returncode == 3:
            raise BridgeError('voice_model_missing')
        if result.returncode == 2:
            raise BridgeError('voice_model_invalid')
        if result.returncode or len(result.stdout) > MAX_TEXT_BYTES:
            raise BridgeError('transcription_failed')
        text = result.stdout.decode('utf-8').strip()
    except subprocess.TimeoutExpired:
        raise BridgeError('transcription_timeout') from None
    except (OSError, UnicodeError):
        raise BridgeError('transcription_failed') from None
    if not text:
        raise BridgeError('no_speech_detected')
    return text


def _run():
    """Use only the pinned local model and pass waveform samples directly to Whisper."""
    try:
        if not valid_model(MODEL):
            sys.exit(2)
    except FileNotFoundError:
        sys.exit(3)
    except OSError:
        sys.exit(2)

    import numpy as np
    from pywhispercpp.model import Model

    with wave.open(io.BytesIO(sys.stdin.buffer.read()), 'rb') as wav:
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype='<i2')
        # Whisper expects normalized mono audio at 16 kHz.
        positions = np.arange(0, samples.size, wav.getframerate() / 16000)
        audio = np.interp(positions, np.arange(samples.size), samples).astype(np.float32) / 32768
    model = Model(str(MODEL), language='zh', print_progress=False, print_realtime=False,
                  context_params={'use_gpu': False})
    text = ''.join(segment.text for segment in model.transcribe(audio)).strip().encode('utf-8')
    if len(text) > MAX_TEXT_BYTES:
        sys.exit(1)
    sys.stdout.buffer.write(text)


if __name__ == '__main__':
    _run()
