"""Decode only a single self-contained HEVC still from a WXGF image."""
from pathlib import Path
import re
import signal
import subprocess

from ..core.errors import BridgeError


def _sample(raw: bytes) -> bytes:
    # WXGF header fields: https://docs.rs/wechat-media/4.14.0/src/wechat_media/wxgf_container.rs.html#1-23
    # The stored frame count is zero-based. Reject animation and separate alpha
    # before touching any encoded picture, even when later records are missing.
    if len(raw) < 20 or not raw.startswith(b'wxgf') or raw[11:13] != b'\0\0':
        raise BridgeError('unsupported_image_format')
    version = int.from_bytes(raw[5:7], 'big')
    flags = 16 if version >= 2 else 15
    if version > 5 or raw[4] <= flags or raw[flags] & 0x80:
        raise BridgeError('unsupported_image_format')
    # Some senders append a trailer after the length-prefixed Annex B stream.
    marker = re.search(rb'\x00?\x00\x00\x01\x40\x01', raw[raw[4]:raw[4] + 1024])
    if not marker:
        raise BridgeError('unsupported_image_format')
    start = raw[4] + marker.start()
    end = start + int.from_bytes(raw[start - 4:start], 'big')
    if start < raw[4] + 4 or end > len(raw) or raw.find(b'\x00\x00\x01', end) != -1:
        raise BridgeError('unsupported_image_format')
    units = re.split(rb'\x00?\x00\x00\x01', raw[start:end], maxsplit=6)[1:]
    if len(units) not in (4, 5) or any(len(unit) < 3 or unit[0] & 0x81 or unit[1] != 1 for unit in units):
        raise BridgeError('unsupported_image_format')
    # ITU-T H.265 Table 7-1. VPS, SPS, PPS, optional prefix SEI, exactly one
    # IDR slice with first_slice_segment_in_pic_flag set. No other pictures.
    types = [unit[0] >> 1 for unit in units]
    if types[:-1] not in ([32, 33, 34], [32, 33, 34, 39]) or types[-1] not in (19, 20) or not units[-1][2] & 128:
        raise BridgeError('unsupported_image_format')
    return b''.join(len(unit).to_bytes(4, 'big') + unit for unit in units)


def static_png(raw: bytes, max_bytes: int) -> bytes:
    """Convert one verified still in a bounded child process without writing media to disk."""
    sample = _sample(raw)
    try:
        output = subprocess.run(['/usr/bin/swift', str(Path(__file__).with_suffix('.swift')), str(max_bytes)],
                                input=sample, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=310, check=True).stdout
    except subprocess.TimeoutExpired:
        raise BridgeError('image_decode_timeout') from None
    except subprocess.CalledProcessError as error:
        # wxgf.swift starts its own ten-second timer after cold toolchain startup.
        code = {70: 'decoded_image_too_large', 71: 'content_too_large',
                -signal.SIGALRM: 'image_decode_timeout'}.get(error.returncode, 'unsupported_image_format')
        raise BridgeError(code) from None
    except OSError:
        raise BridgeError('attachment_read_failed') from None
    if len(output) > max_bytes:
        raise BridgeError('content_too_large')
    if not output.startswith(b'\x89PNG\r\n\x1a\n'):
        raise BridgeError('unsupported_image_format')
    return output
