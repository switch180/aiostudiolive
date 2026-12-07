from aiostudiolive.discovery import parse_announcement
from aiostudiolive.protocol import MAGIC


def _da(body: bytes) -> bytes:
    return MAGIC + b"\x08\xcf" + b"DA" + b"\x00" * 4 + b"\x00" * 20 + body


def test_parse_announcement() -> None:
    pkt = _da(b"StudioLive 24R\x00AUD\x00RA2E0001\x00Studio\x00")
    assert parse_announcement(pkt) == ("StudioLive 24R", "RA2E0001", "Studio")


def test_reject_non_studiolive() -> None:
    assert parse_announcement(_da(b"Toaster\x00AUD\x00S1\x00")) is None
    assert parse_announcement(b"junk") is None
