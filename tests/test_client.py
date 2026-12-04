import time

import can
import pytest

from tests.diagnostic import NegativeResponse, ProtocolError


pytestmark = [pytest.mark.diag, pytest.mark.python_only]


def reply(peer, payload):
    peer.send(can.Message(
        arbitration_id=0x7E8, is_extended_id=False,
        data=bytes([len(payload)]) + payload + bytes(7 - len(payload)),
    ))


@pytest.mark.parametrize("payload,response", [
    (b"\x10\x03", b"\x50\x03"),
    (b"\x22\xF1\x00", b"\x62\xF1\x00\x04\xB0"),
    (b"\x19\x02\xFF", b"\x59\x02\x09\x12\x34\x56\x09"),
], ids=["session", "big-endian-DID", "seven-byte-DTC"])
def test_positive_response_and_padded_request(virtual_pair, payload, response):
    client, peer = virtual_pair
    reply(peer, response)
    assert client.request(payload) == response
    sent = peer.recv(timeout=0.1)
    assert sent is not None
    assert sent.arbitration_id == 0x7E0
    assert not sent.is_extended_id and not sent.is_fd
    assert sent.dlc == 8
    assert bytes(sent.data) == bytes([len(payload)]) + payload + bytes(7 - len(payload))


def test_negative_response_exposes_service_and_nrc(virtual_pair):
    client, peer = virtual_pair
    reply(peer, b"\x7F\x22\x31")
    with pytest.raises(NegativeResponse) as caught:
        client.request(b"\x22\xDE\xAD")
    assert caught.value.service == 0x22
    assert caught.value.nrc == 0x31


@pytest.mark.parametrize("data,dlc,is_fd", [
    (bytes(8), 8, False),
    (b"\x08\x50\x01" + bytes(5), 8, False),
    (b"\x03\x50\x01", 3, False),
    (b"\x02\x50\x01" + bytes(5), 7, False),
    (b"\x02\x50\x01" + bytes(5), 8, True),
], ids=["zero-length", "malformed-length-eight", "truncated", "wrong-DLC", "CAN-FD"])
def test_invalid_response_framing(virtual_pair, data, dlc, is_fd):
    client, peer = virtual_pair
    peer.send(can.Message(
        arbitration_id=0x7E8, is_extended_id=False,
        data=data, dlc=dlc, is_fd=is_fd,
    ))
    with pytest.raises(ProtocolError):
        client.request(b"\x10\x01")


@pytest.mark.parametrize("response", [b"\x62\xF1\x00", b"\x7F\x22\x31", b"\x7F\x10"])
def test_response_must_echo_service(virtual_pair, response):
    client, peer = virtual_pair
    reply(peer, response)
    with pytest.raises(ProtocolError):
        client.request(b"\x10\x01")


def test_ignores_other_ids_extended_remote_and_error_frames(virtual_pair):
    client, peer = virtual_pair
    for flags in (
        {"arbitration_id": 0x100, "is_extended_id": False},
        {"arbitration_id": 0x7E8, "is_extended_id": True},
        {"arbitration_id": 0x7E8, "is_extended_id": False, "is_remote_frame": True},
        {"arbitration_id": 0x7E8, "is_extended_id": False, "is_error_frame": True},
    ):
        # Invalid diagnostic data must not matter on a frame that should be ignored.
        peer.send(can.Message(data=bytes(8), **flags))
    reply(peer, b"\x50\x01")
    assert client.request(b"\x10\x01") == b"\x50\x01"


def test_p2_deadline_under_unrelated_traffic(virtual_pair):
    client, peer = virtual_pair
    for _ in range(100):
        peer.send(can.Message(arbitration_id=0x100, is_extended_id=False, data=bytes(3)))
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="P2"):
        client.request(b"\x10\x01", timeout=0.03)
    assert 0.02 <= time.monotonic() - started < 0.5


def test_request_send_time_is_part_of_deadline(virtual_pair, monkeypatch):
    client, peer = virtual_pair
    reply(peer, b"\x50\x01")
    # Advance the monotonic clock without sleeping or fabricating an ECU.
    clock = iter((100.0, 100.03))
    monkeypatch.setattr("tests.diagnostic.time.monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError):
        client.request(b"\x10\x01", timeout=0.02)


@pytest.mark.parametrize("payload", [b"", bytes(8)], ids=["empty", "too-long"])
def test_invalid_local_request_is_not_sent(virtual_pair, payload):
    client, peer = virtual_pair
    with pytest.raises(ValueError):
        client.request(payload)
    assert peer.recv(timeout=0) is None


def test_suppressed_request_does_not_wait(virtual_pair):
    client, peer = virtual_pair
    assert client.request(b"\x3E\x80", expect_response=False) is None
    sent = peer.recv(timeout=0.1)
    assert sent is not None
    assert bytes(sent.data) == b"\x02\x3E\x80" + bytes(5)
