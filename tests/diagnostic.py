import time

import can


class ProtocolError(ValueError):
    """A response has invalid framing or does not echo the requested service."""


class NegativeResponse(Exception):
    def __init__(self, service: int, nrc: int):
        self.service = service
        self.nrc = nrc
        super().__init__(f"Service 0x{service:02X}: NRC 0x{nrc:02X}")


def frame_payload(message: can.Message) -> bytes:
    """Diagnostics use exactly eight bytes, including single-frame padding."""
    if message.is_fd or message.dlc != 8 or len(message.data) != 8:
        raise ProtocolError("Expected an eight-byte classic CAN response")
    length = message.data[0]
    if not 1 <= length <= 7 or length > len(message.data) - 1:
        raise ProtocolError(f"Invalid single-frame payload length: {length}")
    return bytes(message.data[1 : 1 + length])


class DiagnosticClient:
    def __init__(self, bus: can.BusABC, timeout: float = 0.2):
        self.bus = bus
        self.timeout = timeout

    def request(
        self, payload: bytes, *, timeout: float | None = None,
        expect_response: bool = True,
    ) -> bytes | None:
        payload = bytes(payload)
        if not 1 <= len(payload) <= 7:
            raise ValueError("Request payload must contain 1..7 bytes")
        timeout = self.timeout if timeout is None else timeout
        if timeout <= 0:
            raise ValueError("Timeout must be positive")
        # One deadline covers sending AND receiving; unrelated traffic cannot reset P2.
        deadline = time.monotonic() + timeout
        data = bytes([len(payload)]) + payload + bytes(7 - len(payload))
        self.bus.send(
            can.Message(arbitration_id=0x7E0, is_extended_id=False, data=data),
            timeout=timeout,
        )
        if not expect_response:
            return None  # For 3E 80; callers can separately assert response silence.
        return self._receive(payload[0], deadline)

    def receive(self, service: int, *, timeout: float | None = None) -> bytes:
        """Receive after a raw test request or a response delayed beyond P2."""
        timeout = self.timeout if timeout is None else timeout
        if timeout <= 0:
            raise ValueError("Timeout must be positive")
        return self._receive(service, time.monotonic() + timeout)

    def _receive(self, service: int, deadline: float) -> bytes:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"P2 timeout for service 0x{service:02X}")
            message = self.bus.recv(timeout=remaining)
            if message is None:
                raise TimeoutError(f"P2 timeout for service 0x{service:02X}")
            if (
                message.arbitration_id != 0x7E8
                or message.is_extended_id
                or message.is_remote_frame
                or message.is_error_frame
            ):
                continue
            payload = frame_payload(message)
            if payload[0] == 0x7F:
                if len(payload) != 3 or payload[1] != service:
                    raise ProtocolError("Negative response does not echo the service")
                raise NegativeResponse(payload[1], payload[2])
            if payload[0] != service + 0x40:
                raise ProtocolError("Positive response does not echo the service")
            return payload
