from __future__ import annotations

import struct
import zlib

import pytest

from aiostudiolive import protocol as p
from aiostudiolive.testing import tree_from_flat, ubjson_encode
from aiostudiolive.ubjson import UBJSONError, decode


def test_build_and_frame_roundtrip() -> None:
    pkt = p.build("PV", p.encode_pv("aux/ch5/mute", 1.0))
    out = p.FrameReader().feed(pkt)
    assert len(out) == 1
    assert out[0].code == "PV"
    assert p.decode_pv(out[0].payload) == ("aux/ch5/mute", 1.0, b"\x00\x00")


def test_frame_split_across_reads_including_magic() -> None:
    a = p.build("KA")
    b = p.build("PS", p.encode_ps("line/ch1/username", "Vox"))
    stream = a + b
    reader = p.FrameReader()
    got = []
    for i in range(len(stream)):  # one byte at a time
        got += reader.feed(stream[i : i + 1])
    assert [x.code for x in got] == ["KA", "PS"]
    assert p.decode_ps(got[1].payload) == ("line/ch1/username", "Vox")


def test_frame_resync_on_garbage() -> None:
    reader = p.FrameReader()
    out = reader.feed(b"\x00garbageUC" + p.build("KA") + b"UC\x00\x01\x01\x00")
    assert [x.code for x in out] == ["KA"]


def test_json_roundtrip() -> None:
    assert p.decode_json(p.encode_json({"id": "Subscribe"})) == {"id": "Subscribe"}


def test_json_rejects_non_object() -> None:
    with pytest.raises(p.ProtocolError):
        p.decode_json(struct.pack("<I", 2) + b"[]")


def test_pv_malformed() -> None:
    with pytest.raises(p.ProtocolError):
        p.decode_pv(b"no-null-terminator")


def test_zb_decode() -> None:
    tree = tree_from_flat({"aux/ch5/mute": 1.0, "global/mixer_name": "X"})
    payload = b"\x00" * 4 + zlib.compress(ubjson_encode(tree))
    decoded = p.decode_zb(payload)
    assert decoded["id"] == "Synchronize"
    assert decoded["children"]["aux"]["children"]["ch5"]["values"]["mute"] == pytest.approx(1.0)


def test_inflate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(p, "MAX_DECOMPRESSED", 10)
    with pytest.raises(p.ProtocolError):
        p.inflate(zlib.compress(b"x" * 1000))


def test_chunk_assembler() -> None:
    blob = zlib.compress(ubjson_encode({"id": "Synchronize"}))
    half = len(blob) // 2
    ck = p.ChunkAssembler()
    hdr = lambda off, part: b"\x00" * 4 + struct.pack("<III", off, len(blob), len(part))  # noqa: E731
    assert ck.feed(hdr(0, blob[:half]) + blob[:half]) is None
    assert ck.feed(hdr(half, blob[half:]) + blob[half:]) == {"id": "Synchronize"}


def test_chunk_total_limit() -> None:
    with pytest.raises(p.ProtocolError):
        p.ChunkAssembler().feed(b"\x00" * 4 + struct.pack("<III", 0, 2**31, 1) + b"x")


def test_ms_faders() -> None:
    payload = b"fdrs\x00\x00" + struct.pack("<H", 3) + struct.pack("<3H", 0, 32768, 65535)
    payload += b"\x02" + struct.pack("<BBHH", 4, 0, 0, 2) + struct.pack("<BBHH", 7, 0, 2, 1)
    out = p.decode_ms_faders(payload)
    assert out["aux"] == pytest.approx([0.0, 0.5], abs=1e-3)
    assert out["main"] == pytest.approx([1.0])


def test_ms_truncated() -> None:
    with pytest.raises(p.ProtocolError):
        p.decode_ms_faders(b"fdrs\x00\x00\xff\x00")


@pytest.mark.parametrize(
    "data",
    [b"{i\x05ab", b"{i\x01aX", b"S\x69\x7f", b"{" * 100 + b"}" * 100, b""],
)
def test_ubjson_fails_closed(data: bytes) -> None:
    with pytest.raises(UBJSONError):
        decode(data)


def test_ubjson_types() -> None:
    value = {"a": 1, "b": 200, "c": -3000, "d": 70000, "e": 0.5, "f": "s", "g": [1, "x"], "h": True}
    assert decode(ubjson_encode(value)) == value


def test_chunk_out_of_sequence_is_rejected_and_bounded() -> None:
    ck = p.ChunkAssembler()
    hdr = struct.pack("<III", 1, 1000, 10)
    for _ in range(50):  # offset never matches what was received: nothing accumulates
        with pytest.raises(p.ProtocolError):
            ck.feed_blob(b"\x00" * 4 + hdr + b"x" * 10)
    assert ck._size == 0
    assert ck._parts == []


def test_chunk_size_mismatch_rejected() -> None:
    with pytest.raises(p.ProtocolError):
        p.ChunkAssembler().feed_blob(b"\x00" * 4 + struct.pack("<III", 0, 100, 50) + b"x" * 10)


def test_ubjson_node_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    import aiostudiolive.ubjson as u

    monkeypatch.setattr(u, "MAX_NODES", 1000)
    with pytest.raises(UBJSONError):
        decode(b"[" + b"Z" * 5000 + b"]")


def test_decompression_bomb_rejected() -> None:
    blob = zlib.compress(b"[" + b"Z" * (p.MAX_DECOMPRESSED + 10) + b"]")
    with pytest.raises(p.ProtocolError):
        p.decode_state_blob(blob)


def test_unknown_fader_group_skipped() -> None:
    payload = b"fdrs\x00\x00" + struct.pack("<H", 1) + struct.pack("<H", 1)
    payload += b"\x01" + struct.pack("<BBHH", 99, 0, 0, 1)
    assert p.decode_ms_faders(payload) == {}


def test_mute_bitmap_rejects_malformed() -> None:
    good = b"mt64" + bytes(2) + struct.pack("<H", 2) + b"\x01\x00" + b"\x01"
    good += struct.pack("<BBHH", 0, 0, 0, 2)
    assert p.decode_mute_bitmap(good) == {"line": [True, False]}
    for bad in (
        b"mt6",  # too short
        b"levl" + good[4:],  # wrong stream
        good[:9],  # values truncated
        good[:-3],  # section table truncated
        good[:-2] + struct.pack("<H", 9),  # section past the values
    ):
        with pytest.raises(p.ProtocolError):
            p.decode_mute_bitmap(bad)
