import time

import can


SIGNALS = {
    0x100: {
        "EngineSpeed": (0, 16, 1, 0, 1000, 1500),
        "CoolantTemp": (16, 8, 1, -40, 70, 80),
    },
    0x200: {
        "BatteryVoltage": (0, 16, 0.001, 0, 12.5, 12.59),
        "SOC": (16, 8, 1, 0, 75, 80),
    },
}


def send_raw(client, data, **flags):
    fields = {"arbitration_id": 0x7E0, "is_extended_id": False, "data": data}
    fields.update(flags)
    client.bus.send(can.Message(**fields), timeout=0.2)


def send_payload(client, payload, **flags):
    data = flags.pop("data", bytes([len(payload)]) + payload + bytes(7 - len(payload)))
    send_raw(client, data, **flags)


def assert_no_response(client, timeout=0.12):
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        message = client.bus.recv(timeout=remaining)
        if message is None:
            return
        assert not (
            message.arbitration_id == 0x7E8
            and not message.is_extended_id
            and not message.is_remote_frame
            and not message.is_error_frame
        ), f"Unexpected diagnostic response: {message}"


def collect_frames(bus, frame_id, count, timeout):
    frames = []
    deadline = time.monotonic() + timeout
    while len(frames) < count:
        remaining = deadline - time.monotonic()
        assert remaining > 0, f"Only {len(frames)}/{count} frames for 0x{frame_id:X}"
        message = bus.recv(timeout=remaining)
        assert message is not None, f"Timed out capturing 0x{frame_id:X}"
        if (
            message.arbitration_id == frame_id
            and not message.is_extended_id
            and not message.is_remote_frame
            and not message.is_error_frame
        ):
            # SocketCAN kernel timestamps avoid measuring pytest queue-drain speed.
            timestamp = message.timestamp if message.timestamp > 0 else time.monotonic()
            frames.append((message, timestamp))
    return frames


def assert_cyclic_frame(database, frame_id, message):
    assert not message.is_fd
    assert message.dlc == 3 and len(message.data) == 3
    dbc_message = database.get_message_by_frame_id(frame_id)
    assert dbc_message.length == 3 and not dbc_message.is_extended_frame
    assert {signal.name for signal in dbc_message.signals} == set(SIGNALS[frame_id])
    for name, (start, length, scale, offset, low, high) in SIGNALS[frame_id].items():
        signal = dbc_message.get_signal_by_name(name)
        assert signal.start == start and signal.length == length
        assert signal.byte_order == "little_endian" and not signal.is_signed
        assert abs(signal.scale - scale) < 1e-9
        assert signal.offset == offset
        # Physical DBC limits can be wider than the simulator's operating range.
        if signal.minimum is not None:
            assert signal.minimum <= low
        if signal.maximum is not None:
            assert signal.maximum >= high
    decoded = dbc_message.decode(message.data)
    for name, (_, _, _, _, low, high) in SIGNALS[frame_id].items():
        assert low - 1e-9 <= decoded[name] <= high + 1e-9, (name, decoded)
    # Explicit raw checks prevent a wrong DBC from making bad bytes appear valid.
    raw = int.from_bytes(message.data[:2], "little")
    if frame_id == 0x100:
        assert decoded["EngineSpeed"] == raw
        assert decoded["CoolantTemp"] == message.data[2] - 40
    else:
        assert abs(decoded["BatteryVoltage"] - raw * 0.001) < 1e-9
        assert decoded["SOC"] == message.data[2]
    return decoded


def assert_intervals(frames, period, tolerance):
    # Functional pass/fail tolerances, NOT latency or performance benchmarks.
    for (_, previous), (_, current) in zip(frames, frames[1:]):
        interval = current - previous
        assert period - tolerance <= interval <= period + tolerance, (
            f"Cycle {interval:.3f}s outside {period:.3f}s +/- {tolerance:.3f}s"
        )
