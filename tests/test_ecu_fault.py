import time

import pytest

from tests.diagnostic import ProtocolError, frame_payload
from tests.support import (
    assert_cyclic_frame, assert_intervals, collect_frames, send_payload,
)


pytestmark = [pytest.mark.fault, pytest.mark.ecu]


def assert_broadcasts_continue(ecu, database):
    for frame_id, period, tolerance in ((0x100, 0.1, 0.04), (0x200, 0.5, 0.1)):
        frames = collect_frames(ecu.bus, frame_id, 2, timeout=1.4)
        for message, _ in frames:
            assert_cyclic_frame(database, frame_id, message)
        assert_intervals(frames, period, tolerance)


def test_drop_fault_has_p2_timeout_but_preserves_broadcasts(ecu_factory, project_dbc):
    ecu = ecu_factory("--fault", "drop")
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="P2"):
        ecu.request(b"\x10\x03", timeout=0.32)
    assert 0.28 <= time.monotonic() - started < 0.8
    assert_broadcasts_continue(ecu, project_dbc)


def test_default_250ms_delay_does_not_block_engine_cycles(ecu_factory, project_dbc):
    ecu = ecu_factory("--fault", "delay")
    started = time.monotonic()
    send_payload(ecu, b"\x10\x03")
    engine_frames = []
    deadline = started + 0.8
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "Delayed diagnostic response never arrived"
        message = ecu.bus.recv(timeout=remaining)
        assert message is not None, "Delayed diagnostic response never arrived"
        if message.is_extended_id or message.is_remote_frame or message.is_error_frame:
            continue
        if message.arbitration_id == 0x100:
            engine_frames.append((message, message.timestamp))
        elif message.arbitration_id == 0x7E8:
            assert frame_payload(message) == b"\x50\x03"
            break
    assert 0.20 <= time.monotonic() - started < 0.8
    assert len(engine_frames) >= 2, "Delay blocked the 100ms broadcasts"
    for message, _ in engine_frames:
        assert_cyclic_frame(project_dbc, 0x100, message)
    assert_intervals(engine_frames, 0.1, 0.04)
    assert_broadcasts_continue(ecu, project_dbc)


def test_custom_delay_exceeds_short_p2_then_response_arrives(ecu_factory):
    ecu = ecu_factory("--fault", "delay", "--delay-ms", "120")
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="P2"):
        ecu.request(b"\x22\xF1\x80", timeout=0.03)
    assert ecu.receive(0x22, timeout=0.5) == b"\x62\xF1\x80\x01\x00\x00"
    assert 0.09 <= time.monotonic() - started < 0.6


def test_malformed_fault_is_rejected_but_preserves_broadcasts(ecu_factory, project_dbc):
    ecu = ecu_factory("--fault", "malformed")
    with pytest.raises(ProtocolError, match="payload length: 8"):
        ecu.request(b"\x10\x03")
    assert_broadcasts_continue(ecu, project_dbc)
