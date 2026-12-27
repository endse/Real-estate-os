import base64
import json

import pytest
from fakes import CALLER, start_in

from app.voice import exotel


def parse(data):
    return exotel.parse_message(json.dumps(data))


def test_parses_the_documented_messages():
    start = parse(start_in())
    assert (start.stream_sid, start.call_sid, start.sample_rate) == ("MZ1", "CA1", 8000)
    assert start.from_number == CALLER
    payload = base64.b64encode(bytes(320)).decode()
    media = parse({"event": "media", "media": {"payload": payload, "timestamp": "40"}})
    assert media == exotel.Media(bytes(320), 40)
    assert parse({"event": "connected"}) == exotel.Connected()
    assert parse({"event": "dtmf", "dtmf": {"digit": "1", "duration": "90"}}) == exotel.Dtmf("1")
    assert parse({"event": "mark", "mark": {"name": "m1"}}) == exotel.Mark("m1")
    assert parse({"event": "stop", "stop": {"reason": "x"}}) == exotel.Stop("x")


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "[]",
        "null",
        b"\xff\xfe",
        '{"event":"surprise"}',
        '{"event":"start"}',
        '{"event":"start","start":[]}',
        '{"event":"media","media":{"payload":"***"}}',
        '{"event":"media","media":{"payload":5}}',
        '{"event":"mark","mark":null}',
    ],
)
def test_malformed_or_unknown_is_none(raw):
    assert exotel.parse_message(raw) is None


def test_every_outbound_value_is_a_string():
    def check(value):
        if isinstance(value, dict):
            for item in value.values():
                check(item)
        else:
            assert isinstance(value, str)

    for message in (
        exotel.media_message("MZ1", bytes(320)),
        exotel.mark_message("MZ1", "m1"),
        exotel.clear_message("MZ1"),
        exotel.stop_message("MZ1"),
    ):
        check(message)


def test_mask_number_keeps_last_four():
    assert exotel.mask_number(CALLER) == "******5678"
    assert exotel.mask_number("123") == "******"
    assert exotel.mask_number(None) is None
