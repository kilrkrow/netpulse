"""UDP servers of a program, from the Windows kernel's own network events (ETW). Qt-free.

Windows has no table of UDP remote addresses, but its kernel reports every datagram to the provider
Microsoft-Windows-Kernel-Network. Listening needs administrator rights, so this runs as a small separate process that the
user approves in the normal Windows prompt: `NetPulse.exe --udp-helper <pipe>`. NetPulse itself stays unprivileged.

The helper reads process id, remote address and ports of UDP datagrams and nothing else (the events carry no contents). It
writes one line of JSON per new remote address to a local pipe and ends when NetPulse closes it.

  https://learn.microsoft.com/windows/win32/etw/event-tracing-portal
"""

from __future__ import annotations

import ctypes
import json
import socket
import struct
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from core.rc.conns import Conn, routable

SESSION = "NetPulseUdpTrace"
PROVIDER = "7dd42a49-5329-4832-8dfd-43d979153a88"     # Microsoft-Windows-Kernel-Network
UDP_V4 = (42, 43)           # datagram sent / received over IPv4
UDP_V6 = (58, 59)
STALE_S = 60.0              # a server not heard from for this long is no longer listed as connected
REPORT_EVERY_S = 5.0

Endpoint = Tuple[int, str, int, int]                  # pid, remote address, remote port, local port


def parse_udp(event_id: int, data: bytes, local: Callable[[str], bool]) -> Optional[Endpoint]:
    """Payload layout: PID u32, size u32, daddr, saddr, dport u16, sport u16 (addresses and ports in network order)."""
    alen = 4 if event_id in UDP_V4 else 16 if event_id in UDP_V6 else 0
    if not alen or len(data) < 8 + 2 * alen + 4:
        return None
    pid = struct.unpack_from("<I", data)[0]
    fam = socket.AF_INET if alen == 4 else socket.AF_INET6
    dst = socket.inet_ntop(fam, data[8:8 + alen])
    src = socket.inet_ntop(fam, data[8 + alen:8 + 2 * alen])
    dport, sport = struct.unpack_from(">HH", data, 8 + 2 * alen)
    # a received datagram may name either end first: the remote end is the one that is not this PC
    if local(dst) and not local(src):
        dst, dport, sport = src, sport, dport
    if not routable(dst) or local(dst):
        return None
    return pid, dst, dport, sport


class UdpTable:
    """What the helper has reported so far, as connections."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._seen: Dict[Endpoint, List[float]] = {}     # first, last

    def feed(self, line: str) -> None:
        try:
            d = json.loads(line)
            key = (int(d["pid"]), str(d["ip"]), int(d["port"]), int(d["lport"]))
        except (ValueError, KeyError, TypeError):
            return
        if not routable(key[1]):
            return
        now = self.clock()
        with self._lock:
            self._seen.setdefault(key, [now, now])[1] = now
            if len(self._seen) > 4000:
                for k in [k for k, v in self._seen.items() if now - v[1] > STALE_S]:
                    del self._seen[k]

    def conns(self) -> List[Conn]:
        now = self.clock()
        with self._lock:
            return [Conn(pid, ip, port, "UDP", lport, first, last) for (pid, ip, port, lport), (first, last) in
                    self._seen.items() if now - last <= STALE_S]

    def programs_heard(self) -> int:
        """How many processes sent or received UDP lately: proof that the trace works when one of them is quiet."""
        return len({c.pid for c in self.conns()})


class TraceError(RuntimeError):
    pass


if sys.platform == "win32":
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                    ("Data4", ctypes.c_ubyte * 8)]

    def _guid(text: str) -> _GUID:
        import uuid
        return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)

    class _WNODE_HEADER(ctypes.Structure):
        _fields_ = [("BufferSize", ctypes.c_uint32), ("ProviderId", ctypes.c_uint32),
                    ("HistoricalContext", ctypes.c_uint64), ("TimeStamp", ctypes.c_int64), ("Guid", _GUID),
                    ("ClientContext", ctypes.c_uint32), ("Flags", ctypes.c_uint32)]

    class _EVENT_TRACE_PROPERTIES(ctypes.Structure):
        _fields_ = [("Wnode", _WNODE_HEADER), ("BufferSize", ctypes.c_uint32), ("MinimumBuffers", ctypes.c_uint32),
                    ("MaximumBuffers", ctypes.c_uint32), ("MaximumFileSize", ctypes.c_uint32),
                    ("LogFileMode", ctypes.c_uint32), ("FlushTimer", ctypes.c_uint32), ("EnableFlags", ctypes.c_uint32),
                    ("AgeLimit", ctypes.c_int32), ("NumberOfBuffers", ctypes.c_uint32), ("FreeBuffers", ctypes.c_uint32),
                    ("EventsLost", ctypes.c_uint32), ("BuffersWritten", ctypes.c_uint32),
                    ("LogBuffersLost", ctypes.c_uint32), ("RealTimeBuffersLost", ctypes.c_uint32),
                    ("LoggerThreadId", wintypes.HANDLE), ("LogFileNameOffset", ctypes.c_uint32),
                    ("LoggerNameOffset", ctypes.c_uint32)]

    class _EVENT_DESCRIPTOR(ctypes.Structure):
        _fields_ = [("Id", ctypes.c_uint16), ("Version", ctypes.c_ubyte), ("Channel", ctypes.c_ubyte),
                    ("Level", ctypes.c_ubyte), ("Opcode", ctypes.c_ubyte), ("Task", ctypes.c_uint16),
                    ("Keyword", ctypes.c_uint64)]

    class _EVENT_HEADER(ctypes.Structure):
        _fields_ = [("Size", ctypes.c_uint16), ("HeaderType", ctypes.c_uint16), ("Flags", ctypes.c_uint16),
                    ("EventProperty", ctypes.c_uint16), ("ThreadId", ctypes.c_uint32), ("ProcessId", ctypes.c_uint32),
                    ("TimeStamp", ctypes.c_int64), ("ProviderId", _GUID), ("EventDescriptor", _EVENT_DESCRIPTOR),
                    ("ProcessorTime", ctypes.c_uint64), ("ActivityId", _GUID)]

    class _EVENT_RECORD(ctypes.Structure):
        _fields_ = [("EventHeader", _EVENT_HEADER), ("BufferContext", ctypes.c_uint32),
                    ("ExtendedDataCount", ctypes.c_uint16), ("UserDataLength", ctypes.c_uint16),
                    ("ExtendedData", ctypes.c_void_p), ("UserData", ctypes.c_void_p), ("UserContext", ctypes.c_void_p)]

    _RECORD_CB = ctypes.WINFUNCTYPE(None, ctypes.POINTER(_EVENT_RECORD))

    class _EVENT_TRACE(ctypes.Structure):               # only its size matters: 88 bytes on 64-bit, 84 on 32-bit
        _fields_ = [("Header", ctypes.c_ubyte * 48), ("InstanceId", ctypes.c_uint32),
                    ("ParentInstanceId", ctypes.c_uint32), ("ParentGuid", _GUID), ("MofData", ctypes.c_void_p),
                    ("MofLength", ctypes.c_uint32), ("ClientContext", ctypes.c_uint32)]

    class _TIME_ZONE_INFORMATION(ctypes.Structure):
        _fields_ = [("Bias", ctypes.c_long), ("StandardName", ctypes.c_wchar * 32), ("StandardDate", ctypes.c_uint16 * 8),
                    ("StandardBias", ctypes.c_long), ("DaylightName", ctypes.c_wchar * 32),
                    ("DaylightDate", ctypes.c_uint16 * 8), ("DaylightBias", ctypes.c_long)]

    class _TRACE_LOGFILE_HEADER(ctypes.Structure):
        _fields_ = [("BufferSize", ctypes.c_uint32), ("Version", ctypes.c_uint32), ("ProviderVersion", ctypes.c_uint32),
                    ("NumberOfProcessors", ctypes.c_uint32), ("EndTime", ctypes.c_int64),
                    ("TimerResolution", ctypes.c_uint32), ("MaximumFileSize", ctypes.c_uint32),
                    ("LogFileMode", ctypes.c_uint32), ("BuffersWritten", ctypes.c_uint32),
                    ("LogInstanceGuid", _GUID), ("LoggerName", ctypes.c_void_p), ("LogFileName", ctypes.c_void_p),
                    ("TimeZone", _TIME_ZONE_INFORMATION), ("BootTime", ctypes.c_int64), ("PerfFreq", ctypes.c_int64),
                    ("StartTime", ctypes.c_int64), ("ReservedFlags", ctypes.c_uint32), ("BuffersLost", ctypes.c_uint32)]

    class _EVENT_TRACE_LOGFILEW(ctypes.Structure):
        _fields_ = [("LogFileName", ctypes.c_wchar_p), ("LoggerName", ctypes.c_wchar_p),
                    ("CurrentTime", ctypes.c_int64), ("BuffersRead", ctypes.c_uint32),
                    ("ProcessTraceMode", ctypes.c_uint32), ("CurrentEvent", _EVENT_TRACE),
                    ("LogfileHeader", _TRACE_LOGFILE_HEADER), ("BufferCallback", ctypes.c_void_p),
                    ("BufferSize", ctypes.c_uint32), ("Filled", ctypes.c_uint32), ("EventsLost", ctypes.c_uint32),
                    ("EventRecordCallback", _RECORD_CB), ("IsKernelTrace", ctypes.c_uint32),
                    ("Context", ctypes.c_void_p)]

    _adv = ctypes.WinDLL("advapi32")
    _adv.StartTraceW.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.c_wchar_p, ctypes.c_void_p]
    _adv.StartTraceW.restype = ctypes.c_ulong
    _adv.ControlTraceW.argtypes = [ctypes.c_uint64, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_ulong]
    _adv.ControlTraceW.restype = ctypes.c_ulong
    _adv.EnableTraceEx2.argtypes = [ctypes.c_uint64, ctypes.POINTER(_GUID), ctypes.c_ulong, ctypes.c_ubyte,
                                    ctypes.c_uint64, ctypes.c_uint64, ctypes.c_ulong, ctypes.c_void_p]
    _adv.EnableTraceEx2.restype = ctypes.c_ulong
    _adv.OpenTraceW.argtypes = [ctypes.POINTER(_EVENT_TRACE_LOGFILEW)]
    _adv.OpenTraceW.restype = ctypes.c_uint64
    _adv.ProcessTrace.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
    _adv.ProcessTrace.restype = ctypes.c_ulong
    _adv.CloseTrace.argtypes = [ctypes.c_uint64]
    _adv.CloseTrace.restype = ctypes.c_ulong

    class UdpTrace:
        """A real-time ETW session that calls on_endpoint for every UDP datagram with a remote address."""

        def __init__(self, on_endpoint: Callable[[Endpoint], None]):
            self.on_endpoint = on_endpoint
            self._session = ctypes.c_uint64(0)
            self._trace = None
            self._thread: Optional[threading.Thread] = None
            self._locals = set()
            self._locals_ts = 0.0

        def _props(self):
            size = ctypes.sizeof(_EVENT_TRACE_PROPERTIES) + 2 * 512
            buf = ctypes.create_string_buffer(size)
            p = ctypes.cast(buf, ctypes.POINTER(_EVENT_TRACE_PROPERTIES)).contents
            p.Wnode.BufferSize = size
            p.Wnode.Flags = 0x00020000                   # WNODE_FLAG_TRACED_GUID
            p.Wnode.ClientContext = 1
            p.LogFileMode = 0x00000100                   # EVENT_TRACE_REAL_TIME_MODE
            p.FlushTimer = 1
            p.LoggerNameOffset = ctypes.sizeof(_EVENT_TRACE_PROPERTIES)
            return buf

        def _is_local(self, ip: str) -> bool:
            now = time.monotonic()
            if not self._locals or now - self._locals_ts > 30.0:
                self._locals_ts = now
                try:
                    infos = socket.getaddrinfo(socket.gethostname(), None)
                    self._locals = {i[4][0].split("%")[0] for i in infos} | {"127.0.0.1", "::1"}
                except OSError:
                    self._locals = {"127.0.0.1", "::1"}
            return ip in self._locals

        def start(self) -> None:
            buf = self._props()
            rc = _adv.StartTraceW(ctypes.byref(self._session), SESSION, buf)
            if rc == 183:                                # left over from a helper that was killed
                _adv.ControlTraceW(0, SESSION, self._props(), 1)
                buf = self._props()
                rc = _adv.StartTraceW(ctypes.byref(self._session), SESSION, buf)
            if rc:
                raise TraceError("administrator rights are needed" if rc == 5 else f"StartTrace error {rc}")
            guid = _guid(PROVIDER)
            rc = _adv.EnableTraceEx2(self._session, ctypes.byref(guid), 1, 5, 0, 0, 0, None)
            if rc:
                self.stop()
                raise TraceError(f"EnableTraceEx2 error {rc}")

            def on_record(rec):
                try:
                    r = rec.contents
                    eid = r.EventHeader.EventDescriptor.Id
                    if eid in UDP_V4 or eid in UDP_V6:
                        ep = parse_udp(eid, ctypes.string_at(r.UserData, r.UserDataLength), self._is_local)
                        if ep:
                            self.on_endpoint(ep)
                except Exception:                        # never let an error cross back into Windows
                    pass

            self._cb = _RECORD_CB(on_record)
            log = _EVENT_TRACE_LOGFILEW(LoggerName=SESSION)
            log.ProcessTraceMode = 0x00000100 | 0x10000000      # real time, EVENT_RECORD callbacks
            log.EventRecordCallback = self._cb
            self._log = log
            h = _adv.OpenTraceW(ctypes.byref(log))
            if h in (0xFFFFFFFFFFFFFFFF, 0xFFFFFFFF):
                self.stop()
                raise TraceError("OpenTrace failed")
            self._trace = ctypes.c_uint64(h)
            self._thread = threading.Thread(target=lambda: _adv.ProcessTrace(ctypes.byref(self._trace), 1, None, None),
                                            name="np-etw", daemon=True)
            self._thread.start()

        def stop(self) -> None:
            if self._session.value:
                _adv.ControlTraceW(self._session, None, self._props(), 1)
                self._session = ctypes.c_uint64(0)
            if self._trace is not None:
                _adv.CloseTrace(self._trace)
                self._trace = None
            if self._thread:
                self._thread.join(timeout=3)
else:
    class UdpTrace:
        def __init__(self, on_endpoint):
            self.on_endpoint = on_endpoint

        def start(self) -> None:
            raise TraceError("only available on Windows")

        def stop(self) -> None:
            pass


def run_helper(pipe: str) -> int:
    """Entry point of the elevated process. Ends when the pipe closes."""
    try:
        out = open(r"\\.\pipe" + "\\" + pipe, "wb", buffering=0)
    except OSError:
        return 3
    lock = threading.Lock()
    last: Dict[Endpoint, float] = {}

    def emit(ep: Endpoint) -> None:
        now = time.monotonic()
        with lock:
            if now - last.get(ep, -1e9) < REPORT_EVERY_S:
                return
            if len(last) > 4000:
                last.clear()
            last[ep] = now
            queue.append(ep)

    queue: List[Endpoint] = []
    trace = UdpTrace(emit)
    try:
        trace.start()
        out.write(b'{"ready": true}\n')
    except (TraceError, OSError) as exc:
        try:
            out.write((json.dumps({"error": str(exc)}) + "\n").encode("ascii"))
        except OSError:
            pass
        return 4
    try:
        while True:
            time.sleep(0.5)
            with lock:
                batch, queue[:] = list(queue), []
            lines = [json.dumps({"pid": p, "ip": ip, "port": port, "lport": lp}) for p, ip, port, lp in batch]
            out.write(("\n".join(lines or ["{}"]) + "\n").encode("ascii"))      # the empty line notices a closed pipe
    except OSError:
        return 0
    finally:
        trace.stop()
