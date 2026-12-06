"""Serialized, bounded TM-T88VI diagnostics and status cache."""
import threading
import time

from graphics import DPI


STATUS_TIMEOUT = .55
POLL_SECONDS = 25
COUNTERS = {148: "paper_feed_lines", 149: "head_strokes", 178: "cuts", 198: "power_on_hours"}
CONDITIONS = {
    "adapter_unavailable": "Printer Ethernet adapter unavailable. Ask the operator to check it.",
    "printer_unreachable": "Printer unreachable. Ask the operator to check power and Ethernet.",
    "cover_open": "Printer cover is open. Close it and try again.",
    "paper_empty": "Printer is out of paper. Ask the operator to replace the roll.",
    "printer_error": "Printer reports an error. Ask the operator to check it.",
    "printer_offline": "Printer is offline. Ask the operator to check it.",
    "recovery_required": "Printer needs recovery. Ask the operator to power-cycle it and acknowledge recovery.",
}


class PrinterError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(CONDITIONS[code])


class AdapterUnavailable(OSError):
    pass


def response_pair(value, mask):
    selected = value & mask
    return False if selected == 0 else True if selected == mask else None


def paper_status(value, near_mask, end_mask):
    near = response_pair(value, near_mask)
    end = response_pair(value, end_mask)
    return {"paper_out": end, "paper_near_end": near}


def asb_status(frame):
    first, error, paper, last = frame
    if first & 0x93 != 0x10 or any(value & 0x90 for value in (error, paper, last)):
        return {}
    return {"online": not bool(first & 8), "cover_open": bool(first & 0x20),
            "recoverable_error": bool(error & 4), "cutter_error": bool(error & 8),
            "unrecoverable_error": bool(error & 0x20),
            "auto_recoverable_error": bool(error & 0x40), **paper_status(paper, 3, 12)}


class Reader:
    """Consume known frames in wire order, including ASB between replies."""
    def __init__(self, connection):
        self.connection = connection
        self.buffer = bytearray()
        self.status = {}

    def _take(self, count, deadline, keep_reserve=False):
        while len(self.buffer) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Printer response timed out")
            self.connection.settimeout(remaining)
            chunk = self.connection.recv(128)
            if not isinstance(chunk, bytes) or not chunk:
                raise EOFError("Printer closed response stream")
            self.buffer.extend(chunk)
        data = bytes(self.buffer[:count])
        if not keep_reserve:
            del self.buffer[:count]
        return data

    def read(self, kind, timeout=STATUS_TIMEOUT):
        deadline = time.monotonic() + timeout
        for _ in range(32):
            first = self._take(1, deadline, keep_reserve=True)[0]
            if first & 0x93 == 0x10:
                frame = self._take(4, deadline)
                status = asb_status(frame)
                self.status.update(status)
                if kind == "asb" and status:
                    return None
                continue
            self._take(1, deadline)
            if first in (0x37, 0x3D, 0x5F):
                body = bytearray()
                for _ in range(81):
                    byte = self._take(1, deadline)[0]
                    if byte == 0:
                        break
                    body.append(byte)
                else:
                    raise ValueError("Oversized printer response")
                if kind == first:
                    return bytes(body)
            elif kind == "rt" and first & 0x93 == 0x12:
                return first
            elif kind == "id" and first & 0x90 == 0:
                return first
        raise ValueError("Unexpected printer response framing")

    def query(self, command, kind):
        self.connection.settimeout(STATUS_TIMEOUT)
        self.connection.sendall(command)
        return self.read(kind)


def realtime(reader):
    # Wait for each real-time reply before sending the next command.
    online = reader.query(b"\x10\x04\x01", "rt")
    reader.status["online"] = not bool(online & 8)
    offline = reader.query(b"\x10\x04\x02", "rt")
    reader.status["cover_open"] = bool(offline & 4)
    reader.status["paper_out"] = True if offline & 0x20 else None
    error = reader.query(b"\x10\x04\x03", "rt")
    reader.status.update(cutter_error=bool(error & 8), unrecoverable_error=bool(error & 0x20),
                         auto_recoverable_error=bool(error & 0x40))
    # Epson marks DLE EOT error bit 2 reserved on this model. Basic ASB
    # provides the separate recoverable-error bit.
    paper = reader.query(b"\x10\x04\x04", "rt")
    reader.status.update(paper_status(paper, 12, 0x60))


def is_t88vi(model):
    return (model or "").upper().removeprefix("EPSON ") == "TM-T88VI"


def confirm_process(connection, tag, timeout=18):
    reader = Reader(connection)
    deadline = time.monotonic() + timeout
    while True:
        response = reader.read(0x37, max(0, deadline - time.monotonic()))
        if response == b'"' + tag:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("Printer did not confirm the print")


def identify(reader, result):
    for n, key in ((67, "model"), (65, "firmware"), (66, "manufacturer")):
        data = reader.query(b"\x1dI" + bytes([n]), 0x5F)
        result[key] = data.decode("ascii") if data and all(32 <= c < 127 for c in data) else None
    result["model_id"] = reader.query(b"\x1dI\x01", "id")
    if not is_t88vi(result.get("model")):
        return
    for counter, key in COUNTERS.items():
        data = reader.query(b"\x1dg2\0" + bytes([counter, 0]), 0x5F)
        if 1 <= len(data) <= 10 and data.isdigit():
            result["counters"][key] = int(data)



def read_density(reader):
    """Read monochrome density customized value 5 on the TM-T88VI."""
    reply = reader.query(b"\x1d(E\x02\x00\x06\x05", 0x37)
    if not reply.startswith(b"'5\x1f"):
        return None
    value = reply[3:]
    if not 1 <= len(value) <= 5 or not value.isdigit():
        return None
    percent = int(value)
    return percent if 70 <= percent <= 130 and percent % 5 == 0 else None

def classify(status):
    if status.get("cover_open") is True:
        return "cover_open"
    if status.get("paper_out") is True:
        return "paper_empty"
    if any(status.get(k) is True for k in ("recoverable_error", "unrecoverable_error", "cutter_error", "auto_recoverable_error")):
        return "printer_error"
    if status.get("online") is False:
        return "printer_offline"
    if all(status.get(key) is value for key, value in
           (("online", True), ("cover_open", False), ("paper_out", False))):
        return "ready"
    return "unknown"


class Monitor:
    def __init__(self):
        self.wire = threading.RLock()
        self.data = {"connection": "unknown", "counters": {}}
        self.checked = 0
        self.target = None
        self.full_checked = -POLL_SECONDS

    def refresh(self, connect, target, full=False):
        if not self.wire.acquire(blocking=False):
            return {**self.data, "connection": "busy"}
        try:
            changed = self.target != target
            now = time.monotonic()
            if not changed and (now - self.full_checked < 5 if full else now - self.checked < POLL_SECONDS):
                return self.data
            if full:
                self.full_checked = now
            expected = {"model", "model_id", "manufacturer", "firmware", "counters", "configured_density"}
            result = ({k: v for k, v in self.data.items() if k in expected} if not changed else {})
            result.setdefault("counters", {})
            if full:
                result["counters"] = {}
            for key in ("last_communication", "last_print", "last_sent"):
                result[key] = self.data.get(key)
            self.target = target
            try:
                connection, details = connect()
            except AdapterUnavailable:
                result["connection"] = "adapter_unavailable"
            except (OSError, RuntimeError, ValueError):
                result["connection"] = "printer_unreachable"
            else:
                result.update(details)
                result["reachable"] = True
                result["asb"] = None
                if result.get("ip") != self.data.get("ip"):
                    for key in ("model", "model_id", "firmware", "manufacturer", "paper_feed_m", "configured_density"):
                        result.pop(key, None)
                    result["counters"] = {}
                with connection:
                    reader = Reader(connection)
                    safe_to_identify = False
                    try:
                        realtime(reader)
                        safe_to_identify = True
                        reader.query(b"\x1da\x0e", "asb")
                        result["asb"] = True
                        # ASB is an ephemeral subscription on this diagnostic
                        # session. Disable it before releasing the wire.
                        connection.sendall(b"\x1da\0")
                    except (OSError, EOFError, ValueError):
                        if safe_to_identify:
                            # Disable the session option even if the ASB timed out.
                            try:
                                connection.settimeout(STATUS_TIMEOUT)
                                connection.sendall(b"\x1da\0")
                            except OSError:
                                pass
                    if safe_to_identify and (full or not result.get("model")) and reader.status.get("online") is True:
                        try:
                            identify(reader, result)
                            if full and is_t88vi(result.get("model")):
                                result["configured_density"] = read_density(reader)
                        except (OSError, EOFError, ValueError):
                            pass
                    if reader.status.get("cover_open") is True:
                        reader.status.update(paper_out=None, paper_near_end=None)
                    result.update(reader.status)
                    if reader.status:
                        result["last_communication"] = time.time()
                    result["connection"] = classify(reader.status)
                    if result["connection"] == "ready" and self.data.get("connection") in CONDITIONS:
                        result["recovered_at"] = time.time()
                    else:
                        result["recovered_at"] = self.data.get("recovered_at")
            if "paper_feed_lines" in result["counters"]:
                result["paper_feed_m"] = round(result["counters"]["paper_feed_lines"] * 30 * .0254 / DPI, 2)
            self.checked = time.monotonic()
            self.data = result
            return result

        finally:
            self.wire.release()

    def print_submitted(self, confirmed):
        now = time.time()
        self.data = {**self.data, "last_sent": now}
        if confirmed:
            self.data.update(last_print=now, last_communication=now)
