# Interview learning guide

## 1. What this project proves

The C++ process is an ECU connected to a Linux CAN interface. Python is the tester. Both send and receive real classic CAN frames through SocketCAN when `vcan0` is available. No vehicle, adapter, or external ECU is required.

There are two protocols on the same bus:

- **Cyclic application data:** two broadcast IDs, described by the hand-written DBC.
- **Diagnostics:** request/response IDs carrying a small UDS-style subset with single-frame ISO-TP-style framing.

The Python virtual backend only tests the Python client and DBC. It cannot connect to the raw SocketCAN C++ binary and is not equivalent integration coverage.

## 2. Read a frame by hand

A classic CAN frame has an arbitration ID, format flags, a data length (DLC), and up to eight data bytes. The ID is not a destination IP address. Receivers choose which IDs to consume. Lower numeric CAN IDs win arbitration on physical CAN; vcan does not model that timing.

### Cyclic engine frame

```text
ID: 0x100, DLC: 3
Data: E8 03 6E
```

`E8 03` is a little-endian unsigned integer: `0x03E8 = 1000 rpm`. `6E` is 110 decimal. The DBC's coolant offset is -40, so the physical temperature is `110 - 40 = 70 degC`.

In `0|16@1+`, `0` is the starting bit, `16` is the width, `@1` means Intel/little-endian, and `+` means unsigned. `(factor, offset)` converts raw to physical: `physical = raw * factor + offset`. `16|8@1+` puts coolant in the third byte.

The DBC uses decimal message IDs: 256 is hexadecimal 0x100; 512 is 0x200. It describes cyclic frames only, not diagnostics. DBC legal ranges are encoding/application limits; the simulator intentionally uses a narrower range.

### Cyclic battery frame

```text
ID: 0x200, DLC: 3
Data: D4 30 50
```

`0x30D4 = 12500`; the voltage factor is 0.001, giving 12.5 V. SOC is `0x50 = 80%`.

### Diagnostic request and positive response

```text
Request ID 0x7E0: 03 22 F1 00 00 00 00 00
Response ID 0x7E8: 05 62 F1 00 03 E8 00 00
```

The leading `03` is the number of following UDS payload bytes, not the CAN DLC. The request payload is `22 F1 00`: service 0x22 and DID 0xF100. The response payload is five bytes: `62 F1 00 03 E8`. `0x62` is `0x22 + 0x40`; the DID is echoed, and `03 E8` is big-endian 1000 rpm. The zero bytes outside the declared payload are padding.

Diagnostic DID values deliberately use big-endian byte order. DBC cyclic values use little-endian. Never apply the cyclic decoder to a diagnostic response.

### Negative response

```text
03 7F 22 31 00 00 00 00
```

The payload is `7F 22 31`: negative-response indicator, original service, and request-out-of-range NRC. A negative response is a protocol result, not a timeout or broken transport.

Only the single-frame layout is supported. A PCI byte of 0, 8, or a first/consecutive/flow-control frame is not supported. There is no segmentation or reassembly.

## 3. C++ walkthrough: `ecu_sim/main.cpp`

Read the file from top to bottom. Each function has one job.

### Includes, aliases, and constants

The Linux headers supply `can_frame`, SocketCAN constants, `ifreq`, `pollfd`, socket operations, and `read`/`write`/`close`. Standard headers supply containers, integer types, strings, exceptions, clocks, and signal handling. There are no framework dependencies.

`Clock` is a steady clock: it cannot jump when wall-clock time is changed. `Milliseconds` makes timer units explicit. `Payload` is a vector of unsigned bytes, not a string. Fixed-width integer types make wire-field widths visible.

`request_id` and `response_id` define the physical-addressing pair. `running` is `volatile sig_atomic_t`; the signal handler only changes this flag. It does not log, allocate memory, or call complex code from a signal context.

### Configuration and error handling

`Options` contains CLI values and defaults. `positive_integer` uses `stoi` plus its consumed-character count, so `100junk`, zero, negative values, and overflow are rejected instead of partially accepted. The `next` lambda moves to the next CLI argument and rejects a missing value. Interface-name length is bounded by the Linux interface buffer.

`require` converts failed operating-system operations into exceptions containing the current `errno` message. `send_frame` writes the entire Linux `can_frame` structure, not just its data bytes; short or failed writes are errors. Fatal socket failures exit the process instead of silently pretending to transmit.

### State and diagnostic services

`State` holds current simulated signals, session, DTC presence, and last accepted diagnostic activity. Its defaults allow reads immediately after startup. All state belongs to one process and one tester context; restarting resets it.

`negative` builds the three-byte negative payload. `diagnostic_response` checks framing before accessing service parameters. For malformed framing, it echoes the service byte if present, otherwise 0x00. It returns a UDS payload, not a complete CAN frame.

The local `accepted` lambda refreshes diagnostic activity and returns the payload. This keeps the S3 policy visible: supported requests renew the session; rejected requests do not. It also renews activity when a suppressed positive response produces an empty payload.

The `switch` selects the service:

- `0x10`: exactly two bytes; supports default (0x01) and extended (0x03) sessions; echoes the selected session.
- `0x22`: exactly three bytes; combines DID bytes with `(high << 8) | low`. It starts a response with the echoed DID, then appends the value. `>> 8` extracts the high byte; casting to `uint8_t` keeps the low byte. F103 exposes session state so timeout behavior is externally testable.
- `0x19`: supports `reportDTCByStatusMask` (subfunction 0x02). Status availability is 0x09. Bitwise `&` checks whether the requested mask intersects the stored status. A matching record is a three-byte DTC plus one status byte; the longest response has seven payload bytes.
- `0x14`: accepts only the all-DTC group `FF FF FF`, clears the in-memory flag, and returns 0x54.
- `0x3E`: accepts 0x00 and 0x80. The latter suppresses the positive response but still keeps an extended session alive.
- Any other service returns NRC 0x11.

Lengths are checked before service-specific arguments. Unsupported known parameters return 0x31. Bad lengths return 0x13. These are deliberate project rules, not a claim that every OEM uses this exact NRC policy.

`response_frame` zero-initializes the Linux structure, sets response ID and DLC 8, stores payload length, and copies bytes after it. The malformed fault changes the length byte to 8, which cannot fit after a PCI byte in classic CAN.

### Signal generation

`broadcast_engine` uses a small triangle wave: RPM increases and decreases in 25-rpm steps, without randomness. Integer division slows coolant changes. `broadcast_battery` stores millivolts and slowly changes SOC. These are demonstration values, not a physical engine or battery model.

Shifts and byte casts encode little-endian cyclic data. Adding 40 reverses the coolant DBC offset. Battery millivolts directly represent the DBC raw voltage because its scaling factor is 0.001 V.

Unsigned ticks only control the simulated progression. They are not timestamps or measured performance counters.

### Main loop and fault injection

`PendingResponse` holds a frame and its scheduled send time. A delay fault queues a response instead of sleeping inside the diagnostic handler, so cyclic broadcasts can continue.

`run` initializes state and periodic deadlines. Each iteration:

1. Reverts an inactive extended session to default after the S3 deadline.
2. Broadcasts any due cyclic frames.
3. Sends due delayed responses, removing them from the vector.
4. Polls for a request, waiting at most 10 ms.
5. Reads one frame, checks its ID/flags, dispatches it, and either sends, drops, or schedules its response.

Adding periods to deadlines avoids continually accumulating normal loop overhead. After a long stall, the code schedules a new future deadline instead of replaying a burst of old frames. This is a soft real-time loop, not a hard real-time scheduler.

When vector `erase` removes an item, its returned iterator points to the next item. Incrementing only when nothing was erased avoids invalid-iterator use.

`POLLIN` means input is available. `EINTR` means a signal interrupted an operation; the loop can safely retry or stop. `EAGAIN` means a nonblocking socket currently has no input. Other socket failures abort visibly.

The exact CAN-ID comparison also rejects frames carrying extended/remote/error flags. The kernel filter already rejects those formats, but the explicit check keeps dispatch independent of filter assumptions.

Faults affect diagnostic responses only. The server processes a valid request even when its response is dropped; for example, a clear-DTC request can succeed in the ECU while the tester times out. A timeout does not prove a request had no side effects.

### `main` and SocketCAN initialization

`--help` prints usage without opening a socket. Normal startup parses options, installs signal handlers, and creates a nonblocking `PF_CAN` raw socket.

`SIOCGIFINDEX` translates `vcan0` into the kernel's interface index. The zero-initialized `ifreq` provides a terminating zero after the copied name. `CAN_RAW_FILTER` compares the request ID and format flags. `sockaddr_can` specifies the CAN address family and chosen interface. `bind` attaches the socket to that interface.

SocketCAN raw sockets normally receive other sockets' locally looped-back traffic, but do not receive their own transmissions unless explicitly configured to do so. This lets the tester see ECU broadcasts without the ECU re-processing its own responses.

The ready message is informational; tests establish readiness by receiving a cyclic frame. Normal exit and the exception path both close the socket. Exit code 1 means startup or runtime failure.

## 4. Python test design

`tests/diagnostic.py` separates transport validation from individual test expectations. A request is serialized into a single frame; the client sends it, then waits until a monotonic P2 deadline. Cyclic or unrelated frames must not restart that deadline. Only a standard, non-remote, non-error response on 0x7E8 is considered.

The client rejects inconsistent lengths and unexpected service responses. A valid negative response raises a dedicated exception carrying service and NRC. Timeout, malformed response, and negative response are different failure categories.

`tests/conftest.py` owns resource lifetimes. The real backend opens a SocketCAN bus and starts the C++ binary. Readiness comes from bus traffic, not a blind startup sleep. Tests get isolated ECU state; teardown terminates and waits for processes and shuts down buses even if an assertion fails.

Virtual client tests use two endpoints on one uniquely named python-can channel. A prepared peer response is deliberately just test input; it is not a second ECU implementation. This catches client parsing/deadline errors independently of the server.

Cyclic tests load the actual DBC with cantools, decode incoming frames, check physical ranges, and compare successive frame timestamps. Tolerance assertions are functional acceptance criteria, not published measurements of latency, jitter, or throughput. A virtual bus or an overloaded VM cannot establish physical-CAN performance.

Parametrization reuses one readable assertion pattern for independent input cases. Pytest reports each parameter as its own case. `diag`, `cyclic`, and `fault` markers let an interviewer run one category with `-m`. HTML and JUnit reports are generated from actual results, including skips.

## 5. Build, setup, and CI files

The root CMake file declares a C++ project and rejects non-Linux builds. The subdirectory adds one executable, requires C++17, disables compiler-specific language extensions, and enables warning flags. The documented build puts the binary at `build/ecu_sim/ecu_sim`.

`setup_vcan.sh` validates the interface name, elevates when necessary, attempts to load the driver, creates the link if absent, and brings it up. It is safe to rerun. It refuses to repurpose a same-named non-vcan interface. A failed `modprobe` is not automatically fatal because vcan may be built into a kernel; actual link creation determines availability.

GitHub Actions installs dependencies, builds the real binary, attempts vcan setup, and explicitly selects a test backend. It always uploads any generated reports. A fallback run can pass Python-only checks while marking C++ integration cases skipped; that is not an all-integration pass.

## 6. Questions to practice

- Why does a seven-byte UDS payload consume an eight-byte CAN frame?
- Why are cyclic and diagnostic integers encoded in different byte orders?
- What is the difference between a negative response and a P2 timeout?
- Why must unrelated traffic not extend a response deadline?
- How does tester present affect S3, and what does suppress-positive-response mean?
- Can a timed-out clear-DTC request still change ECU state?
- Why use `steady_clock`, `poll`, and a scheduled-delay queue instead of blocking sleeps?
- Which tests actually exercise C++, and which still run without SocketCAN?
- What would full ISO-TP require? First frames, consecutive frames, flow control, sequence checks, and reassembly timeouts.
- Why are these results not evidence of behavior on a real vehicle CAN bus?

## 7. Assumptions and limitations

This is a teaching subset of UDS/ISO-TP, not standards-certified firmware. Session-control replies omit standard timing-parameter fields. All supported DIDs and DTC operations are accessible in both sessions. The F1xx DID choices are project-local, not asserted OEM assignments. Tester present is the only implemented suppress-positive-response subfunction.

There is one seeded, in-memory DTC and no persistence, automatic fault detection, security access, ECU reset, download/flashing, functional addressing, multiple tester arbitration, CAN FD, or multi-frame transport. Fault injection has no hardware safety meaning and is intended only for this local simulator.

The default P2 expectation is a test/client policy, not negotiated from the session response. S3 defaults to 1000 ms to keep demonstrations short. A delayed-response queue has no load-management guarantees; issue one outstanding diagnostic request at a time. Late responses have no transaction identifier and can be mistaken for a later request of the same service, as with simple physical single-frame diagnostics.

Linux SocketCAN and a usable vcan driver are required for C++ integration. Windows-native Python can run Python-only checks. WSL kernels may include CAN support but disable vcan; creating the interface then requires a matching module or another suitable Linux kernel. Installing a module is environment provisioning, not something CI or the setup script silently does.
