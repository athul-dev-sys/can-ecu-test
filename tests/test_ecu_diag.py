import time

import pytest

from tests.diagnostic import NegativeResponse
from tests.support import assert_no_response, send_payload, send_raw


pytestmark = [pytest.mark.diag, pytest.mark.ecu]


def assert_nrc(ecu, payload, nrc):
    with pytest.raises(NegativeResponse) as caught:
        ecu.request(payload)
    assert caught.value.service == payload[0]
    assert caught.value.nrc == nrc


@pytest.mark.parametrize("session", [0x01, 0x03], ids=["default", "extended"])
def test_supported_sessions(ecu, session):
    assert ecu.request(bytes([0x10, session])) == bytes([0x50, session])


@pytest.mark.parametrize("did", [0xF100, 0xF101, 0xF102, 0xF103, 0xF180],
                         ids=["RPM", "actual-coolant-C", "battery-mV", "session", "software"])
def test_read_dids_with_exact_lengths_and_units(ecu, did):
    request = b"\x22" + did.to_bytes(2, "big")
    response = ecu.request(request)
    assert response[:3] == b"\x62" + request[1:]
    value = response[3:]
    if did == 0xF100:
        assert len(value) == 2
        assert 1000 <= int.from_bytes(value, "big") <= 1500
    elif did == 0xF101:
        assert len(value) == 1
        assert 70 <= value[0] <= 80  # Actual Celsius, unlike the DBC offset byte.
    elif did == 0xF102:
        assert len(value) == 2
        assert 12500 <= int.from_bytes(value, "big") <= 12590
    elif did == 0xF103:
        assert value == b"\x01"
    else:
        assert value == b"\x01\x00\x00"


@pytest.mark.parametrize("payload", [
    b"\x10\x02", b"\x22\xDE\xAD", b"\x19\x01\xFF", b"\x3E\x01",
], ids=["unsupported-session", "unsupported-DID", "unsupported-DTC-sub", "unsupported-tester-sub"])
def test_unsupported_parameters_return_request_out_of_range(ecu, payload):
    assert_nrc(ecu, payload, 0x31)


def test_unsupported_service_returns_service_not_supported(ecu):
    assert_nrc(ecu, b"\x99", 0x11)


@pytest.mark.parametrize("args,mask,expected", [
    ((), 0xFF, b"\x59\x02\x09"),
    (("--dtc",), 0xFF, b"\x59\x02\x09\x12\x34\x56\x09"),
    (("--dtc",), 0x04, b"\x59\x02\x09"),
    (("--dtc",), 0x00, b"\x59\x02\x09"),
], ids=["clean-start", "startup-DTC-matched", "unmatched-status-mask", "zero-status-mask"])
def test_read_dtc_accepts_any_status_mask(ecu_factory, args, mask, expected):
    ecu = ecu_factory(*args)
    assert ecu.request(bytes([0x19, 0x02, mask])) == expected
    if mask == 0xFF and args:
        # A single matching status bit must also include the fixed DTC.
        assert ecu.request(b"\x19\x02\x01") == expected
        assert ecu.request(b"\x19\x02\x08") == expected


def test_clear_dtc_removes_record_and_is_idempotent(ecu_factory):
    ecu = ecu_factory("--dtc")
    assert ecu.request(b"\x19\x02\xFF") == b"\x59\x02\x09\x12\x34\x56\x09"
    assert ecu.request(b"\x14\xFF\xFF\xFF") == b"\x54"
    assert ecu.request(b"\x19\x02\xFF") == b"\x59\x02\x09"
    assert ecu.request(b"\x14\xFF\xFF\xFF") == b"\x54"


def test_invalid_clear_group_does_not_clear_dtc(ecu_factory):
    ecu = ecu_factory("--dtc")
    assert_nrc(ecu, b"\x14\x00\x00\x00", 0x31)
    assert ecu.request(b"\x19\x02\xFF") == b"\x59\x02\x09\x12\x34\x56\x09"


def test_tester_present_positive(ecu):
    assert ecu.request(b"\x3E\x00") == b"\x7E\x00"


def test_tester_present_suppressed_positive(ecu):
    ecu.request(b"\x3E\x80", expect_response=False)
    assert_no_response(ecu)
    assert ecu.request(b"\x22\xF1\x80") == b"\x62\xF1\x80\x01\x00\x00"


@pytest.mark.parametrize("valid", [
    b"\x10\x01", b"\x22\xF1\x00", b"\x19\x02\xFF",
    b"\x14\xFF\xFF\xFF", b"\x3E\x00",
], ids=["session-length", "DID-length", "DTC-length", "clear-length", "tester-length"])
def test_invalid_service_lengths_return_incorrect_length(ecu, valid):
    for invalid in (valid[:-1], valid + b"\x00"):
        assert_nrc(ecu, invalid, 0x13)


@pytest.mark.parametrize("data,service", [
    (b"\x00\x10" + bytes(6), 0x10),
    (b"\x08\x22\xF1\x00" + bytes(4), 0x22),
    (b"\x03\x22\xF1", 0x22),
    (b"\x01", 0x00),
    (b"", 0x00),
], ids=["SF-zero", "SF-over-seven", "declared-exceeds-frame", "no-service", "empty-frame"])
def test_malformed_single_frames_return_nrc_13(ecu, data, service):
    send_raw(ecu, data)
    with pytest.raises(NegativeResponse) as caught:
        ecu.receive(service)
    assert caught.value.service == service
    assert caught.value.nrc == 0x13


@pytest.mark.parametrize("flags", [
    {"arbitration_id": 0x7DF},
    {"arbitration_id": 0x7E1},
    {"is_extended_id": True},
    {"is_remote_frame": True, "data": b"", "dlc": 8},
    {"is_error_frame": True},
], ids=["functional-wrong-ID", "physical-wrong-ID", "extended", "remote", "error"])
def test_ignored_request_frames_do_not_get_a_response(ecu, flags):
    send_payload(ecu, b"\x10\x03", **flags)
    assert_no_response(ecu, timeout=0.1)
    assert ecu.request(b"\x10\x01") == b"\x50\x01"


@pytest.mark.parametrize("args,idle", [
    ((), 1.07),
    (("--session-timeout-ms", "80"), 0.12),
    (("--session-timeout-ms", "50"), 0.08),
], ids=["default-S3-1000ms", "custom-S3-80ms", "minimum-S3-50ms"])
def test_diagnostics_remain_responsive_after_s3_idle(ecu_factory, args, idle):
    ecu = ecu_factory(*args)
    assert ecu.request(b"\x10\x03") == b"\x50\x03"
    assert ecu.request(b"\x22\xF1\x03") == b"\x62\xF1\x03\x03"
    time.sleep(idle)  # Deliberate lifetime check, not a startup readiness sleep.
    assert ecu.request(b"\x22\xF1\x03") == b"\x62\xF1\x03\x01"
    assert ecu.request(b"\x22\xF1\x00")[:3] == b"\x62\xF1\x00"
    assert ecu.request(b"\x10\x01") == b"\x50\x01"


@pytest.mark.parametrize("subfunction", [0x00, 0x80], ids=["positive", "suppressed"])
def test_tester_keepalive_across_multiple_s3_periods(ecu_factory, subfunction):
    ecu = ecu_factory("--session-timeout-ms", "100")
    assert ecu.request(b"\x10\x03") == b"\x50\x03"
    started = time.monotonic()
    for _ in range(4):
        time.sleep(0.045)
        if subfunction == 0x80:
            ecu.request(b"\x3E\x80", expect_response=False)
            assert_no_response(ecu, timeout=0.02)
        else:
            assert ecu.request(b"\x3E\x00") == b"\x7E\x00"
    assert time.monotonic() - started > 0.1
    assert ecu.request(b"\x22\xF1\x03") == b"\x62\xF1\x03\x03"
    assert ecu.request(b"\x22\xF1\x80") == b"\x62\xF1\x80\x01\x00\x00"
