"""Decode WeChat SILK in a child process without writing voice data to disk."""
import io
import subprocess
import sys
import wave

from ..core.errors import BridgeError

RATE = 24000
HEADER = b'\x02#!SILK_V3'
FRAME_BYTES = RATE // 50 * 2  # One 20 ms mono Int16 frame per WeChat packet.
MAX_PCM = 8 * 1024 * 1024 - 44


def _pcm_length(data):
    """Reject partial packets before native decoding can silently shorten the clip."""
    if not isinstance(data, bytes) or not data.startswith(HEADER):
        raise BridgeError('unsupported_voice_format')
    pos = len(HEADER)
    expected = 0
    while pos < len(data):
        size = int.from_bytes(data[pos:pos + 2], 'little')
        pos += 2 + size
        if not 0 < size <= FRAME_BYTES or pos > len(data):
            raise BridgeError('voice_decode_failed')
        expected += FRAME_BYTES
        if expected > MAX_PCM:
            raise BridgeError('content_too_large')
    if not expected:
        raise BridgeError('voice_decode_failed')
    return expected


def decode_voice(data: bytes) -> bytes:
    """Return a complete mono PCM WAV, or a fixed error on failure or timeout."""
    expected = _pcm_length(data)
    try:
        pcm = subprocess.run([sys.executable, '-I', '-B', '-m', __name__], input=data,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise BridgeError('voice_decode_failed') from None
    if len(pcm) != expected:
        raise BridgeError('voice_decode_failed')
    output = io.BytesIO()
    with wave.open(output, 'wb') as wav:
        wav.setparams((1, 2, RATE, 0, 'NONE', 'NONE'))
        wav.writeframes(pcm)
    return output.getvalue()


if __name__ == '__main__':
    import pysilk

    # The parent validated all packet lengths and bounded their total count.
    pysilk.decode(sys.stdin.buffer, sys.stdout.buffer, RATE)
