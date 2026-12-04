import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

import can
import cantools
import pytest

from tests.diagnostic import DiagnosticClient


ROOT = Path(__file__).resolve().parents[1]


def pytest_addoption(parser):
    group = parser.getgroup("ECU harness")
    group.addoption(
        "--backend", choices=("auto", "socketcan", "virtual"),
        default=os.environ.get("ECU_TEST_BACKEND", "auto"),
        help="auto probes SocketCAN; virtual skips real C++ tests",
    )
    group.addoption("--channel", default="vcan0", help="SocketCAN interface name")
    group.addoption("--dbc", default=None, help="Path to DBC file (default: single dbc/*.dbc)")


def pytest_configure(config):
    requested = config.getoption("backend")
    if requested not in ("auto", "socketcan", "virtual"):
        raise pytest.UsageError("ECU_TEST_BACKEND must be auto, socketcan, or virtual")
    channel = config.getoption("channel")
    reason = "explicit virtual backend"
    selected = "virtual"
    if requested != "virtual":
        if not sys.platform.startswith("linux"):
            reason = "SocketCAN requires Linux"
        else:
            try:
                probe = can.Bus(interface="socketcan", channel=channel)
                probe.shutdown()
            except (can.CanError, OSError, ValueError, AttributeError, ImportError) as exc:
                reason = f"SocketCAN {channel!r} unavailable: {exc}"
            else:
                selected = "socketcan"
                reason = f"probed SocketCAN interface {channel!r}"
        if requested == "socketcan" and selected != "socketcan":
            raise pytest.UsageError(f"--backend socketcan cannot run: {reason}")
    config._ecu_backend = selected
    config._ecu_backend_reason = reason


def pytest_report_header(config):
    return [
        f"ECU backend: {config._ecu_backend} ({config._ecu_backend_reason})",
        "virtual: Python client/DBC tests only; real C++ cases explicitly skipped",
        "Cycle assertions are functional tolerances, not measured benchmarks.",
    ]


@pytest.fixture
def virtual_pair():
    """Two real python-can virtual endpoints, never an emulated ECU."""
    channel = f"client-test-{uuid.uuid4()}"
    bus = can.Bus(interface="virtual", channel=channel, receive_own_messages=False)
    peer = can.Bus(interface="virtual", channel=channel, receive_own_messages=False)
    try:
        yield DiagnosticClient(bus), peer
    finally:
        peer.shutdown()
        bus.shutdown()


@pytest.fixture(scope="session")
def ecu_binary(pytestconfig):
    if pytestconfig._ecu_backend != "socketcan":
        pytest.skip(
            "Real C++ ECU requires SocketCAN; " + pytestconfig._ecu_backend_reason
            + ". No Python ECU simulator is substituted."
        )
    binary = Path(os.environ.get("ECU_BINARY", str(ROOT / "build/ecu_sim/ecu_sim")))
    if not binary.is_absolute():
        binary = ROOT / binary
    binary = binary.resolve()
    if not binary.is_file():
        pytest.fail(
            f"C++ ECU binary missing: {binary}. Build from the project root with "
            "'cmake -S . -B build' and 'cmake --build build', or set ECU_BINARY "
            "to the built executable. SocketCAN is available; refusing a fallback."
        )
    return binary


@pytest.fixture
def ecu_factory(ecu_binary, pytestconfig):
    """Start a fresh C++ process for each test; optional args configure its faults."""
    resources = []

    def start(*extra_args):
        bus = can.Bus(interface="socketcan", channel=pytestconfig.getoption("channel"))
        log = tempfile.TemporaryFile(mode="w+b")
        command = [
            str(ecu_binary), "--interface", pytestconfig.getoption("channel"),
            *map(str, extra_args),
        ]
        try:
            process = subprocess.Popen(
                command, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=log,
            )
        except OSError as exc:
            log.close()
            bus.shutdown()
            pytest.fail(f"Cannot launch {ecu_binary}: {exc}")
        resources.append((process, bus, log))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if process.poll() is not None:
                log.seek(0)
                pytest.fail(
                    f"ECU exited during startup ({process.returncode}): "
                    + log.read(8192).decode(errors="replace")
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            message = bus.recv(timeout=min(0.1, remaining))
            if (
                message is not None
                and message.arbitration_id in (0x100, 0x200)
                and not message.is_extended_id
                and not message.is_remote_frame
                and not message.is_error_frame
                and not message.is_fd
                and message.dlc == 3
                and len(message.data) == 3
            ):
                return DiagnosticClient(bus)
        log.seek(0)
        pytest.fail(
            "ECU did not produce a cyclic readiness frame within 3 seconds. "
            + log.read(8192).decode(errors="replace")
        )

    try:
        yield start
    finally:
        failures = []
        for process, bus, log in reversed(resources):
            try:
                exited_before_cleanup = process.poll()
                if exited_before_cleanup is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
                elif exited_before_cleanup != 0:
                    log.seek(0)
                    failures.append(
                        f"ECU exited ({exited_before_cleanup}): "
                        + log.read(8192).decode(errors="replace")
                    )
            finally:
                bus.shutdown()
                log.close()
        if failures:
            pytest.fail("\n".join(failures))


@pytest.fixture
def ecu(ecu_factory):
    return ecu_factory()


@pytest.fixture(scope="session")
def project_dbc(pytestconfig):
    supplied = pytestconfig.getoption("dbc")
    if supplied:
        path = Path(supplied)
        if not path.is_absolute():
            path = ROOT / path
    else:
        candidates = sorted((ROOT / "dbc").glob("*.dbc"))
        if len(candidates) != 1:
            pytest.fail("Provide exactly one dbc/*.dbc file or select it with --dbc PATH")
        path = candidates[0]
    if not path.is_file():
        pytest.fail(f"Project DBC missing: {path.resolve()}")
    return cantools.database.load_file(str(path.resolve()))
