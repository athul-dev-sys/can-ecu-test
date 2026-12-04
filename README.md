# CAN ECU Diagnostic & Cyclic Test Suite

A C++17 SocketCAN ECU simulator paired with a DBC specification and a Python `pytest` test suite covering classic CAN cyclic broadcasts, UDS-style single-frame diagnostics, and fault-injection handling.

## Project Layout

- `ecu_sim/main.cpp` — C++17 SocketCAN ECU simulator (`ecu_sim`)
- `dbc/ecu.dbc` — CAN database for cyclic frames `0x100` (`EngineStatus`) and `0x200` (`BatteryStatus`)
- `tests/diagnostic.py` — Classic CAN single-frame UDS-style `DiagnosticClient`
- `tests/support.py` — Shared frame capture, DBC decoding, and cycle-interval helpers
- `tests/conftest.py` — Backend selection (`auto`, `socketcan`, `virtual`), `ecu_sim` lifecycle fixtures, and DBC loading
- `tests/test_client.py` — Python-only `DiagnosticClient` tests over `python-can` virtual pairs
- `tests/test_dbc.py` — Python-only DBC encoding/decoding boundary and range checks
- `tests/test_ecu_cyclic.py` — Real C++ ECU cyclic broadcast and cycle-interval tests
- `tests/test_ecu_diag.py` — Real C++ ECU diagnostic service, NRC, framing, and S3 session timeout tests
- `tests/test_ecu_fault.py` — Real C++ ECU fault-injection tests (`drop`, `delay`, `malformed`)
- `scripts/setup_vcan.sh` — Idempotent Linux `vcan0` setup script
- `docs/LEARNING.md` — Detailed protocol and implementation walkthrough
- `.github/workflows/ci.yml` — GitHub Actions CI workflow

## Implemented Protocol Subset

### Cyclic Frames (`dbc/ecu.dbc`)

- `0x100` (`EngineStatus`, 100 ms nominal, DLC 3, little-endian):
  - `EngineSpeed`: 16-bit unsigned (`1000..1500` rpm in simulator)
  - `CoolantTemp`: 8-bit unsigned with `-40` offset (`70..80` degC in simulator)
- `0x200` (`BatteryStatus`, 500 ms nominal, DLC 3, little-endian):
  - `BatteryVoltage`: 16-bit unsigned with `0.001` scale (`12.500..12.590` V in simulator)
  - `SOC`: 8-bit unsigned (`75..80` % in simulator)

### Diagnostic Services (`0x7E0` -> `0x7E8`, 8-byte classic CAN single-frame)

- `0x10` DiagnosticSessionControl: `0x01` (default), `0x03` (extended)
- `0x22` ReadDataByIdentifier (big-endian DIDs and numeric values):
  - `0xF100`: Engine RPM (2 bytes)
  - `0xF101`: Coolant temperature in degC (1 byte)
  - `0xF102`: Battery voltage in mV (2 bytes)
  - `0xF103`: Active diagnostic session (1 byte)
  - `0xF180`: Software version (`01 00 00`)
- `0x19` ReadDTCInformation: subfunction `0x02` (`reportDTCByStatusMask`), seeded DTC `0x123456` with status `0x09` when `--dtc` is enabled
- `0x14` ClearDiagnosticInformation: group `FF FF FF`
- `0x3E` TesterPresent: `0x00` (positive response) and `0x80` (suppress positive response)

## Building the C++ ECU Simulator (Linux / WSL2)

SocketCAN requires Linux:

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Debug
cmake --build build --parallel 2
```

Run `ecu_sim --help` to inspect CLI options:

```text
ecu_sim [--interface vcan0] [--dtc]
        [--fault none|drop|delay|malformed] [--delay-ms 250]
        [--session-timeout-ms 1000]
```

## Running Tests

Install Python dependencies:

```bash
python -m pip install -r requirements.txt
```

### What Runs on Each Platform

- **Windows (or Linux without `vcan`)**: 24 Python-only tests run (`test_client.py` + `test_dbc.py`); all 46 `ecu` integration tests are skipped.
- **Linux with `vcan` (`vcan0`)**: all 70 tests run (24 Python-only + 46 C++ SocketCAN integration tests).

### Linux with `vcan0` (All 70 Tests)

```bash
sudo modprobe vcan
sudo bash scripts/setup_vcan.sh vcan0
python -m pytest -v --backend socketcan --channel vcan0
```

### Windows / No-`vcan` (24 Python-Only Tests)

```bash
python -m pytest -v
python -m pytest -v --backend virtual
python -m pytest -v -m python_only
```

### Options and Markers

- `--backend {auto,socketcan,virtual}` (or `ECU_TEST_BACKEND` env var)
- `--channel <iface>` (default: `vcan0`)
- `--dbc=<path>` (or pass `tests` before `--dbc <path>`, e.g. `python -m pytest -v tests --dbc dbc/ecu.dbc`)
- Markers (`-m`): `diag` (58), `cyclic` (8), `fault` (4), `ecu` (46), `python_only` (24)

> **Note:** On Windows or WSL2 kernels built without `CONFIG_CAN_VCAN`, `vcan0` is unavailable. In `--backend auto` (default) or `--backend virtual`, the 24 `python_only` tests run and the 46 `ecu` integration tests are skipped.
