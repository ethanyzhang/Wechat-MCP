import io
import signal
import struct
import pytest
from wechat_bridge.core.errors import BridgeError
from tests.support.images import corrupt_png, dat, png


def test_plain_and_xor_preserve_original_encoded_image_bytes():
    from wechat_bridge.attachments.images import decode_image
    raw=png()
    for encoded in (raw,bytes(v^99 for v in raw)):
        result=decode_image(io.BytesIO(encoded),material=None)
        assert result.data==raw
        assert (result.width,result.height)==(3,2)
        assert result.format=="PNG"


@pytest.mark.parametrize("variant,key",[(b'V1',b'cfcd208495d565ef'),(b'V2',b'0123456789abcdef')])
def test_segmented_dat_validates_lengths_padding_and_pixels(variant,key):
    from wechat_bridge.attachments.images import decode_image,ImageKeyMaterial
    raw=png(); material=ImageKeyMaterial(((key,77),))
    result=decode_image(io.BytesIO(dat(raw,key=key,variant=variant)),material=material)
    assert result.data==raw
    assert (result.width,result.height)==(3,2)


def test_wrong_key_missing_key_and_malformed_dat_are_explicit():
    from wechat_bridge.attachments.images import decode_image,ImageKeyMaterial
    with pytest.raises(BridgeError,match="image_key_unavailable"):
        decode_image(io.BytesIO(dat(png())),material=None)
    with pytest.raises(BridgeError,match="image_key_mismatch"):
        decode_image(io.BytesIO(dat(png())),material=ImageKeyMaterial(((b'x'*16,77),)))
    bad=b'\x07\x08V2\x08\x07'+struct.pack('<II',0xffffffff,3)+b'\0'
    with pytest.raises(BridgeError,match="malformed_image_header"):
        decode_image(io.BytesIO(bad),material=None)


def test_observed_v2_header_marker_one_is_supported():
    from wechat_bridge.attachments.images import decode_image,ImageKeyMaterial
    raw=png();encoded=bytearray(dat(raw));encoded[14]=1
    assert decode_image(io.BytesIO(encoded),material=ImageKeyMaterial(((b'0123456789abcdef',77),))).data==raw


def test_animated_gif_and_invalid_wxgf_are_unsupported():
    from wechat_bridge.attachments.images import decode_image
    from PIL import Image
    gif=io.BytesIO(); Image.new('RGB',(2,2)).save(gif,'GIF',save_all=True,append_images=[Image.new('RGB',(2,2),'red')])
    for encoded in (gif.getvalue(),b'wxgf'+b'x'*40):
        with pytest.raises(BridgeError,match="unsupported_image_format"):
            decode_image(io.BytesIO(encoded),material=None)


def test_image_size_limit():
    from wechat_bridge.attachments.images import decode_image
    raw=png()
    with pytest.raises(BridgeError,match="content_too_large"):
        decode_image(io.BytesIO(raw),material=None,max_bytes=20)
    assert decode_image(io.BytesIO(raw),material=None).data==raw


def test_corrupt_png_checksum_is_bounded_diagnostic():
    from wechat_bridge.attachments.images import decode_image
    with pytest.raises(BridgeError,match='malformed_image'):
        decode_image(io.BytesIO(corrupt_png()),material=None)


@pytest.mark.parametrize('mode,size',[('RGBA',(4000,4000)),('RGB',(5000,4000)),('L',(8000,5000)),('I;16',(6000,5000))])
def test_decoded_raster_budget_is_enforced_before_loading(mode,size):
    from PIL import Image
    from wechat_bridge.attachments.images import decode_image
    data=io.BytesIO();Image.new(mode,size).save(data,'PNG')
    # Grayscale 40M bytes fits; RGB/RGBA/16-bit rasters exceed50MiB.
    if mode=='L':
        assert decode_image(io.BytesIO(data.getvalue()),material=None).width==size[0]
    else:
        with pytest.raises(BridgeError,match='decoded_image_too_large'):
            decode_image(io.BytesIO(data.getvalue()),material=None)


def test_wxgf_rejects_extra_frames_truncation_and_missing_parameter_sets_before_native_decode(monkeypatch):
    from tests.support.images import wxgf
    from wechat_bridge.attachments import wxgf as decoder
    from wechat_bridge.attachments.images import decode_image
    monkeypatch.setattr(decoder.subprocess, 'run', lambda *args, **kw: pytest.fail('unexpected native decode'))
    raw = wxgf()
    frame = raw[raw.index(b'\x00\x00\x01\x28'):]
    start = raw.index(b'\x00\x00\x00\x01\x40')
    two_frames = raw[:start - 4] + struct.pack('>I', len(raw) - start + len(frame)) + raw[start:] + frame
    declared_animation = raw[:12] + b'\x01' + raw[13:]
    alpha = raw[:16] + b'\x80' + raw[17:]
    for malformed in (raw[:-1], raw + raw[17:], declared_animation, alpha, two_frames, raw.replace(b'\x40\x01', b'\x42\x01', 1),
                      raw.replace(b'\x28\x01\xaf', b'\x28\x01\x2f')):
        with pytest.raises(BridgeError, match='unsupported_image_format'):
            decode_image(io.BytesIO(malformed), material=None)


def test_wxgf_decode_timeout_fails_closed(monkeypatch):
    from tests.support.images import wxgf
    from wechat_bridge.attachments import wxgf as decoder
    from wechat_bridge.attachments.images import decode_image

    def timeout(command, **kwargs):
        assert kwargs['timeout'] == 310
        raise decoder.subprocess.TimeoutExpired(command, kwargs['timeout'])

    monkeypatch.setattr(decoder.subprocess, 'run', timeout)
    with pytest.raises(BridgeError, match='image_decode_timeout'):
        decode_image(io.BytesIO(wxgf()), material=None)


def test_wxgf_rejects_raster_over_budget():
    from tests.support.images import wxgf
    from wechat_bridge.attachments.images import decode_image
    with pytest.raises(BridgeError, match='decoded_image_too_large'):
        decode_image(io.BytesIO(wxgf()), material=None, max_bytes=64 * 64 * 4 - 1)


def test_wxgf_removes_padding_for_an_odd_canvas():
    from tests.support.images import wxgf
    from wechat_bridge.attachments.images import decode_image
    raw = wxgf()
    from PIL import Image
    image = decode_image(io.BytesIO(raw[:7] + struct.pack('>HH', 63, 63) + raw[11:]), material=None)
    assert (image.width, image.height) == (63, 63)
    with Image.open(io.BytesIO(image.data)) as png:
        assert png.size == (63, 63)


def test_wxgf_refuses_a_smaller_picture_than_the_declared_canvas():
    from tests.support.images import wxgf
    from wechat_bridge.attachments.images import decode_image
    raw = wxgf()
    with pytest.raises(BridgeError, match='unsupported_image_format'):
        decode_image(io.BytesIO(raw[:7] + struct.pack('>H', 128) + raw[9:]), material=None)


def test_supported_static_wxgf_inside_synthetic_dat():
    from tests.support.images import wxgf
    from wechat_bridge.attachments.images import decode_image, ImageKeyMaterial
    image = decode_image(io.BytesIO(dat(wxgf())), material=ImageKeyMaterial(((b'0123456789abcdef', 77),)))
    assert (image.format, image.width, image.height) == ('PNG', 64, 64)


def test_legacy_v1_never_sends_wxgf_to_the_native_decoder(monkeypatch):
    from tests.support.images import wxgf
    from wechat_bridge.attachments import images
    monkeypatch.setattr(images, 'static_png', lambda *args: pytest.fail('unexpected native decode'))
    encoded = dat(wxgf(), key=b'cfcd208495d565ef', variant=b'V1')
    for material in (None, images.ImageKeyMaterial(((bytes(16), 77), (bytes(16), 88)))):
        with pytest.raises(BridgeError, match='unsupported_image_format'):
            images.decode_image(io.BytesIO(encoded), material=material)


@pytest.mark.parametrize('status,code', [(-signal.SIGALRM, 'image_decode_timeout'),
                                        (71, 'content_too_large'), (1, 'unsupported_image_format'),
                                        (None, 'attachment_read_failed')])
def test_wxgf_worker_errors_are_preserved_for_dat(monkeypatch, status, code):
    from tests.support.images import wxgf
    from wechat_bridge.attachments import wxgf as decoder
    from wechat_bridge.attachments.images import decode_image, ImageKeyMaterial

    def fail(command, **kwargs):
        if status is None:
            raise FileNotFoundError()
        raise decoder.subprocess.CalledProcessError(status, command)

    monkeypatch.setattr(decoder.subprocess, 'run', fail)
    with pytest.raises(BridgeError, match=code):
        decode_image(io.BytesIO(dat(wxgf())), material=ImageKeyMaterial(((b'0123456789abcdef', 77),)))


def test_wxgf_preserves_top_left_pixels_when_dropping_padding(monkeypatch):
    from PIL import Image
    from tests.support.images import wxgf
    from wechat_bridge.attachments import images
    raster = Image.new('RGB', (4, 4), 'black')
    raster.putpixel((0, 0), (255, 0, 0))
    raster.putpixel((2, 2), (0, 255, 0))
    output = io.BytesIO()
    raster.save(output, 'PNG')
    monkeypatch.setattr(images, 'static_png', lambda *args: output.getvalue())
    raw = wxgf()
    image = images.decode_image(io.BytesIO(raw[:7] + struct.pack('>HH', 3, 3) + raw[11:]), material=None)
    with Image.open(io.BytesIO(image.data)) as png:
        assert png.tobytes() == raster.crop((0, 0, 3, 3)).tobytes()
