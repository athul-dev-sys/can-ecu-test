import cantools
import pytest


pytestmark = [pytest.mark.cyclic, pytest.mark.python_only]


@pytest.mark.parametrize("frame_id,data,signals", [
    (0x100, b"\xE8\x03\x6E", {"EngineSpeed": 1000, "CoolantTemp": 70}),
    (0x100, b"\xDC\x05\x78", {"EngineSpeed": 1500, "CoolantTemp": 80}),
    (0x200, b"\xD4\x30\x4B", {"BatteryVoltage": 12.5, "SOC": 75}),
    (0x200, b"\x2E\x31\x50", {"BatteryVoltage": 12.59, "SOC": 80}),
], ids=["engine-min", "engine-max", "battery-min", "battery-max"])
def test_decode_and_encode_known_boundary_vectors(project_dbc, frame_id, data, signals):
    message = project_dbc.get_message_by_frame_id(frame_id)
    assert message.length == 3 and not message.is_extended_frame
    assert message.decode(data) == pytest.approx(signals)
    assert message.encode(signals, strict=True) == data


@pytest.mark.parametrize("frame_id,signals", [
    (0x100, {"EngineSpeed": 8001, "CoolantTemp": 75}),
    (0x200, {"BatteryVoltage": 65.536, "SOC": 75}),
], ids=["RPM-out-of-range", "voltage-out-of-range"])
def test_strict_encoding_rejects_out_of_range(project_dbc, frame_id, signals):
    with pytest.raises(cantools.database.errors.EncodeError):
        project_dbc.encode_message(frame_id, signals, strict=True)
