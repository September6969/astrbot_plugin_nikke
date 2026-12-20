"""角色卡压缩仅改变网页传输，不改变字体表、图标或旧 TTF 兼容入口。"""
import base64
import struct
import zlib
from unittest.mock import patch

from astrbot_plugin_nikke.features.character import replica


def test_card_webfont_roundtrips_all_original_tables():
    normal = replica.rajdhani_font()
    compact = replica.rajdhani_card_font()
    assert compact.startswith("data:font/woff;base64,") and normal.startswith("data:font/ttf;base64,")
    orig = base64.b64decode(normal.split(",", 1)[1], validate=True)
    woff = base64.b64decode(compact.split(",", 1)[1], validate=True)
    assert woff.startswith(b"wOFF") and len(woff) < len(orig) // 2
    raw, inflated = {}, {}
    for i in range(struct.unpack_from(">H", orig, 4)[0]):
        tag, check, offset, length = struct.unpack_from(">4sIII", orig, 12 + 16 * i)
        raw[tag] = orig[offset:offset + length]
    for i in range(struct.unpack_from(">H", woff, 12)[0]):
        tag, offset, length, original_length, check = struct.unpack_from(">4sIIII", woff, 44 + 20 * i)
        encoded = woff[offset:offset + length]
        inflated[tag] = zlib.decompress(encoded) if length < original_length else encoded
    assert inflated == raw


def test_card_webfont_missing_preserves_original_ttf():
    with patch.object(replica, "_load_font_data_uri", side_effect=lambda name: {"Rajdhani-Bold.ttf": "ttf"}.get(name)):
        assert replica.rajdhani_card_font() == "ttf"

