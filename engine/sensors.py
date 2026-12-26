"""Reads machine load through the Windows API and NVML."""

import ctypes
import http.client
import json
import os
import re
import shutil
import struct
import threading
import time
import winreg
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass, field, fields, replace

from family import AGENT, Family

GB = 1024 ** 3
MB = 1024 ** 2
TOP_PROCS = 6
TOP_PROMISED = 4
WORK_MB = 20  # Many small ones fill the memory too, but below this they are not worth looking into.
IGNORED_PROCS = {"Idle", "System", "Memory Compression"}
# Shorter CPU windows give wild percentages.
MIN_CPU_WINDOW_S = 0.2

STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
SYSTEM_PROCESS_INFORMATION = 5
# x64 offsets within SYSTEM_PROCESS_INFORMATION.
_NEXT = struct.Struct("<I")             # 0
_PRIVATE_WS = struct.Struct("<q")       # 8
_TIMES = struct.Struct("<qqq")          # 32: create, user, kernel
_NAME = struct.Struct("<H6xQ")          # 56: UNICODE_STRING length, buffer
_PID = struct.Struct("<Q")              # 80, and the parent's at 88
# After each process come its threads, whose state is one of these while they wait for a processor.
_THREADS, _THREAD, _STATE = 256, 80, 68
READY = (1, 3, 7)  # Ready, standby, deferred ready.
WAITING_SAMPLES = 5  # Each is one instant, so it takes a few to mean something.

FILE_MAP_READ = 4

GPU_COUNTER = r"\GPU Engine(*)\Utilization Percentage"
PDH_FMT_DOUBLE = 0x200
PDH_MORE_DATA = 0x800007D2
_ENGINE = re.compile(r"pid_(\d+)_.*engtype_(.*)$")

LHM_HOST = "127.0.0.1"
LHM_PORT = 8085
LHM_POLL_S = 2.0
LHM_RETRY_S = 30.0
LHM_TIMEOUT_S = 0.5
# Windows retries a refused loopback connect for about 2 s; a shorter wait
# would make "nothing is listening" look like a slow answer.
LHM_CONNECT_TIMEOUT_S = 3.0
LHM_MAX_AGE_S = 6.0
NVML_RETRY_S = 30.0
NVML_REOPEN_S = 5.0

PAGING_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management"
_PAGE_FILE = re.compile(r"(.*?)(?:\s+(\d+)\s+(\d+))?$", re.DOTALL)
PAGE_FILES_POLL_S = 60.0
DISK_SPARE = 10 * GB  # What page files are not counted on to take of a disk.


@dataclass
class Proc:
    name: str
    count: int
    cpu: float
    ram_mb: float
    gpu: float = 0.0
    commit_mb: float = 0.0


def _no_top():
    return {"cpu": None, "gpu": None, "ram": None, "commit": None}


@dataclass
class Sample:
    t: float
    cpu: float | None = None
    cpu_temp: float | None = None
    cpu_threads: int | None = None
    cpu_waiting: float | None = None  # Threads with work to do and no processor to do it on, on average.
    gpu: float | None = None
    gpu_temp: float | None = None
    vram: float | None = None
    ram: float | None = None
    commit: float | None = None  # Of the most that Windows can come to promise.
    # What the programs that agents started hold, in the same units as `ram` and `commit`.
    work_ram: float | None = None
    work_commit: float | None = None
    work_promised: float | None = None  # As work_commit, but in the units of `ram`.
    # [(pid, name, private bytes, committed bytes)] of the agents' programs of WORK_MB or more.
    work: list = field(default_factory=list)
    ram_used_gb: float | None = None
    ram_total_gb: float | None = None
    vram_used_gb: float | None = None
    vram_total_gb: float | None = None
    gpu_watts: float | None = None
    gpu_watts_limit: float | None = None  # What it is allowed now, which other programs may change at any time.
    procs: list = field(default_factory=list)
    # The single biggest group of all for "cpu", "gpu", "ram" and "commit", or None.
    top: dict = field(default_factory=_no_top)
    promised: list = field(default_factory=list)  # The groups with the most committed memory.


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (name, ctypes.c_uint64) for name in (
            "total_phys", "avail_phys", "total_page", "avail_page",
            "total_virtual", "avail_virtual", "avail_extended")]


class _Utilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_uint64), ("free", ctypes.c_uint64), ("used", ctypes.c_uint64)]


class _Nvml:
    def __init__(self):
        path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll")
        lib = ctypes.CDLL(path)
        handle = ctypes.c_void_p
        signatures = {
            "nvmlInit_v2": [],
            "nvmlShutdown": [],
            "nvmlDeviceGetHandleByIndex_v2": [ctypes.c_uint, ctypes.POINTER(handle)],
            "nvmlDeviceGetTemperature": [handle, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)],
            "nvmlDeviceGetUtilizationRates": [handle, ctypes.POINTER(_Utilization)],
            "nvmlDeviceGetMemoryInfo": [handle, ctypes.POINTER(_NvmlMemory)],
        }
        for name, argtypes in signatures.items():
            function = getattr(lib, name)
            function.argtypes = argtypes
            function.restype = ctypes.c_int
        self.lib = lib
        if lib.nvmlInit_v2() != 0:
            raise OSError("nvmlInit failed")
        self.device = handle()
        if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self.device)) != 0:
            lib.nvmlShutdown()
            raise OSError("no NVML device")

    def temperature(self):
        value = ctypes.c_uint()
        if self.lib.nvmlDeviceGetTemperature(self.device, 0, ctypes.byref(value)) != 0:
            return None
        return float(value.value)

    def utilization(self):
        value = _Utilization()
        if self.lib.nvmlDeviceGetUtilizationRates(self.device, ctypes.byref(value)) != 0:
            return None
        return float(value.gpu)

    def memory(self):
        value = _NvmlMemory()
        if (self.lib.nvmlDeviceGetMemoryInfo(self.device, ctypes.byref(value)) != 0
                or not value.total):
            return None
        return value.used, value.total

    def power(self):
        """Watts drawn and allowed, None for what it does not say: many laptops have no limit to tell."""
        return self._watts("nvmlDeviceGetPowerUsage"), self._watts("nvmlDeviceGetEnforcedPowerLimit") or None

    def _watts(self, name):
        value = ctypes.c_uint()
        try:  # Only shown: whatever goes wrong here must not cost the readings that hold work.
            if getattr(self.lib, name)(self.device, ctypes.byref(value)) != 0:
                return None
        except (AttributeError, OSError):
            return None
        return value.value / 1000

    def close(self):
        self.lib.nvmlShutdown()


def biggest(procs):
    """Sample.top for these groups. Nobody is named for using nothing."""
    top = _no_top()
    for kind, amount in (("cpu", "cpu"), ("gpu", "gpu"), ("ram", "ram_mb"), ("commit", "commit_mb")):
        leader = max(procs, key=lambda p: getattr(p, amount), default=None)
        if leader is not None and getattr(leader, amount) > 0:
            top[kind] = leader
    return top


def most_promised(procs):
    return sorted(procs, key=lambda proc: -proc.commit_mb)[:TOP_PROMISED]


def most_commit(entries, ram, now, usage=shutil.disk_usage, size=lambda path: os.stat(path).st_size):
    """What Windows can promise once its page files have grown all they can, in bytes; `now` is what it can already.

    entries: the PagingFiles value: path, smallest and largest size in MB. With no sizes, or both 0,
    Windows manages it: it makes it grow, when 90 % is promised, up to three times the RAM or an eighth of the disk.
    """
    top, growth, left = ram, {}, {}
    for entry in entries:
        path, _, largest = _PAGE_FILE.match(entry.strip()).groups()
        if path[:1] == "?":  # Windows picks the disk: its own, unless told otherwise.
            path = os.environ.get("SystemDrive", "C:") + path[2:]
        drive = path[:2].upper()
        if not drive:
            continue
        try:
            disk = usage(drive + "\\")
        except OSError:
            continue  # A disk that is gone adds nothing.
        most = int(largest or 0) * MB or min(max(3 * ram, 4 * GB), disk.total // 8)
        try:
            has = size(path)
        except OSError:
            has = 0
        top += most
        growth[drive] = growth.get(drive, 0) + max(0, most - has)
        left[drive] = max(0, disk.free - DISK_SPARE)
    return max(now, min(top, now + sum(min(growth[drive], left[drive]) for drive in growth)))


def read_page_files():
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PAGING_KEY) as key:
        return winreg.QueryValueEx(key, "PagingFiles")[0]


def gpu_by_pid(readings):
    """{pid: percent} from [(instance name, percent)]: each process's busiest engine type."""
    engines = {}
    for name, value in readings:
        found = _ENGINE.match(name)
        if found:
            key = int(found[1]), found[2]
            engines[key] = engines.get(key, 0.0) + value
    busiest = {}
    for (pid, _), value in engines.items():
        busiest[pid] = max(value, busiest.get(pid, 0.0))
    return busiest


class _CounterValue(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("value", ctypes.c_double)]


class _CounterItem(ctypes.Structure):
    _fields_ = [("name", wintypes.LPWSTR), ("reading", _CounterValue)]


class _GpuEngines:
    """The GPU counters Task Manager shows, per process, through PDH."""

    def __init__(self):
        pdh = ctypes.WinDLL("pdh")
        handle = ctypes.c_void_p
        dword = ctypes.POINTER(wintypes.DWORD)
        signatures = {
            "PdhOpenQueryW": [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(handle)],
            "PdhAddEnglishCounterW": [handle, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(handle)],
            "PdhCollectQueryData": [handle],
            "PdhGetFormattedCounterArrayW": [handle, wintypes.DWORD, dword, dword, ctypes.c_void_p],
            "PdhCloseQuery": [handle],
        }
        for name, argtypes in signatures.items():
            function = getattr(pdh, name)
            function.argtypes = argtypes
            function.restype = wintypes.DWORD
        self.pdh = pdh
        self.query, self.counter = handle(), handle()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) != 0:
            raise OSError("PdhOpenQuery failed")
        if pdh.PdhAddEnglishCounterW(self.query, GPU_COUNTER, 0, ctypes.byref(self.counter)) != 0:
            self.close()
            raise OSError("no GPU counters")
        pdh.PdhCollectQueryData(self.query)  # A rate needs an earlier sample.

    def read(self):
        """{pid: percent} since the last read; empty when there is nothing to tell."""
        if self.pdh.PdhCollectQueryData(self.query) != 0:
            return {}
        size, count = wintypes.DWORD(), wintypes.DWORD()
        status = self.pdh.PdhGetFormattedCounterArrayW(
            self.counter, PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), None)
        if status != PDH_MORE_DATA:
            return {}
        buffer = ctypes.create_string_buffer(size.value)
        if self.pdh.PdhGetFormattedCounterArrayW(
                self.counter, PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), buffer) != 0:
            return {}
        items = (_CounterItem * count.value).from_buffer(buffer)
        # Status 0 and 1 are valid data; the rest is a process just born or gone.
        return gpu_by_pid((item.name, item.reading.value)
                          for item in items if item.reading.status in (0, 1))

    def close(self):
        self.pdh.PdhCloseQuery(self.query)


def parse_lhm(data):
    """CPU temperature from LibreHardwareMonitor's data.json, or None."""
    found = []  # (rank, value); lower rank is a better source

    def is_cpu(node):
        image = str(node.get("ImageURL", "")).lower()
        ids = f"{node.get('HardwareId', '')} {node.get('SensorId', '')}".lower()
        text = str(node.get("Text", ""))
        return (image.endswith("/cpu.png")
                or any(key in ids for key in ("/amdcpu", "/intelcpu", "/genericcpu"))
                or any(key in text for key in ("Ryzen", "Intel Core", "Xeon", "EPYC")))

    def walk(node, under_cpu):
        if not isinstance(node, dict):
            return
        under_cpu = under_cpu or is_cpu(node)
        text = str(node.get("Text", ""))
        value = str(node.get("Value", ""))
        if under_cpu and "°C" in value and "Distance" not in text:
            for rank, key in enumerate(("Tctl", "Tdie", "Package", "Core")):
                if key in text:
                    try:
                        number = float(value.replace("°C", "").strip().replace(",", "."))
                    except ValueError:
                        break
                    found.append((rank, number))
                    break
        children = node.get("Children")
        if isinstance(children, list):
            for child in children:
                walk(child, under_cpu)

    walk(data, False)
    if not found:
        return None
    best = min(rank for rank, _ in found)
    return max(value for rank, value in found if rank == best)


class _CoreTempData(ctypes.Structure):
    """Start of the block Core Temp shares, as its developer page documents it."""
    _fields_ = [
        ("load", ctypes.c_uint * 256), ("tj_max", ctypes.c_uint * 128),
        ("core_count", ctypes.c_uint), ("cpu_count", ctypes.c_uint),
        ("temp", ctypes.c_float * 256), ("vid", ctypes.c_float), ("cpu_speed", ctypes.c_float),
        ("fsb_speed", ctypes.c_float), ("multiplier", ctypes.c_float), ("cpu_name", ctypes.c_char * 100),
        ("fahrenheit", ctypes.c_ubyte), ("delta_to_tj_max", ctypes.c_ubyte)]


def read_core_temp(kernel32, names=("CoreTempMappingObjectEx", "CoreTempMappingObject")):
    """Hottest core in °C while Core Temp runs, or None."""
    for name in names:
        # Opened anew each time: a handle kept open would keep the last
        # temperatures alive after Core Temp exits.
        mapping = kernel32.OpenFileMappingW(FILE_MAP_READ, False, name)
        if not mapping:
            continue
        try:
            view = kernel32.MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, ctypes.sizeof(_CoreTempData))
            if not view:
                continue
            try:
                data = _CoreTempData.from_buffer_copy(
                    ctypes.string_at(view, ctypes.sizeof(_CoreTempData)))
            finally:
                kernel32.UnmapViewOfFile(view)
        finally:
            kernel32.CloseHandle(mapping)
        cores = data.core_count * max(1, data.cpu_count)
        if not 0 < cores <= 256:
            continue
        hottest = None
        for index in range(cores):
            value = data.temp[index]
            if data.delta_to_tj_max:
                value = data.tj_max[index // data.core_count] - value
            elif data.fahrenheit:
                value = (value - 32) / 1.8
            if 0 < value < 130 and (hottest is None or value > hottest):
                hottest = value
        if hottest is not None:
            return hottest
    return None


class _LhmPoller(threading.Thread):
    def __init__(self):
        super().__init__(name="headroom-lhm", daemon=True)
        self.stop_event = threading.Event()
        self._reading = None  # (value, time) swapped whole, so no lock is needed

    def run(self):
        while not self.stop_event.is_set():
            self.stop_event.wait(self._poll_once())

    def _poll_once(self):
        """Takes one reading and returns how long to wait before the next."""
        try:
            value = self._fetch()
            if value is not None:
                self._reading = (value, time.monotonic())
        except TimeoutError:
            # Slow under load, which is when the temperature matters most.
            pass
        except Exception:
            # Nothing listening or unexpected content; neither may end the thread.
            return LHM_RETRY_S
        return LHM_POLL_S

    def _fetch(self):
        # http.client ignores system proxy settings, unlike urllib.
        connection = http.client.HTTPConnection(LHM_HOST, LHM_PORT, timeout=LHM_CONNECT_TIMEOUT_S)
        try:
            connection.connect()
            connection.sock.settimeout(LHM_TIMEOUT_S)
            connection.request("GET", "/data.json")
            response = connection.getresponse()
            if response.status != 200:
                raise OSError("unexpected status")
            return parse_lhm(json.loads(response.read().decode("utf-8-sig", "replace")))
        finally:
            connection.close()

    def value(self):
        reading = self._reading
        if reading is None or time.monotonic() - reading[1] > LHM_MAX_AGE_S:
            return None
        return reading[0]


class Sensors:
    def __init__(self, family=None):
        self.family = Family() if family is None else family
        try:
            self._engines = _GpuEngines()
        except (OSError, AttributeError):
            self._engines = None
        self._ncpu = os.cpu_count() or 1
        self._ready = 0
        self._waiting = deque(maxlen=WAITING_SAMPLES)
        self._kernel32 = None
        self._query = None
        self._buffer = None
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            filetime = ctypes.POINTER(wintypes.FILETIME)
            kernel32.GetSystemTimes.argtypes = [filetime, filetime, filetime]
            kernel32.GetSystemTimes.restype = wintypes.BOOL
            kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MemoryStatus)]
            kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
            kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.OpenFileMappingW.restype = wintypes.HANDLE
            kernel32.MapViewOfFile.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
            kernel32.MapViewOfFile.restype = ctypes.c_void_p
            kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self._kernel32 = kernel32
        except (OSError, AttributeError):
            pass
        try:
            query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
            query.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                              ctypes.POINTER(wintypes.ULONG)]
            query.restype = wintypes.LONG
            self._query = query
            self._buffer = ctypes.create_string_buffer(MB)
        except (OSError, AttributeError):
            pass

        self._nvml = None
        self._nvml_retry_at = 0.0  # Opened by the first reading: it can hang, and there has to be a panel by then.

        self._cpu_base = self._system_times()
        self._commit_limit = None
        self._most_commit, self._most_commit_at = 0, None
        self._promised = []
        self._proc_times = {}
        self._proc_total = None
        self._read_procs(self._cpu_base, None)

        self._lhm = _LhmPoller()
        self._lhm.start()

    def read(self):
        sample = Sample(t=time.monotonic())
        times = self._system_times()
        sample.cpu = self._cpu(times)
        total_ram = self._read_memory(sample)
        self._read_gpu(sample)
        sample.procs, sample.top = self._read_procs(times, total_ram)
        sample.work_ram, sample.work_commit, sample.work_promised = self._work
        sample.promised = self._promised
        sample.work = self._big
        sample.cpu_threads = self._ncpu
        if self._waiting:
            sample.cpu_waiting = sum(self._waiting) / len(self._waiting)
        # Windows itself offers no CPU temperature; these two programs do.
        if self._kernel32 is not None:
            sample.cpu_temp = read_core_temp(self._kernel32)
        if sample.cpu_temp is None:
            sample.cpu_temp = self._lhm.value()
        return sample

    def close(self):
        self._lhm.stop_event.set()
        self._lhm.join(timeout=2)
        self._close_nvml()
        if self._engines is not None:
            self._engines.close()
            self._engines = None

    # -- CPU and memory

    def _system_times(self):
        """(total, idle) in 100 ns units across all processors."""
        if self._kernel32 is None:
            return None
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not self._kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None

        def ticks(value):
            return (value.dwHighDateTime << 32) | value.dwLowDateTime

        # Kernel time already includes idle time.
        return ticks(kernel) + ticks(user), ticks(idle)

    def _window_too_short(self, total):
        return total < MIN_CPU_WINDOW_S * 1e7 * self._ncpu

    def _cpu(self, times):
        if times is None:
            return None
        if self._cpu_base is None:
            self._cpu_base = times
            return None
        total = times[0] - self._cpu_base[0]
        idle = times[1] - self._cpu_base[1]
        if self._window_too_short(total):
            return None
        self._cpu_base = times
        return min(100.0, max(0.0, 100.0 * (total - idle) / total))

    def _read_memory(self, sample):
        """Fills the RAM fields and returns total physical bytes, or None."""
        if self._kernel32 is None:
            return None
        status = _MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not self._kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) or not status.total_phys:
            return None
        used = status.total_phys - status.avail_phys
        sample.ram = 100.0 * used / status.total_phys
        sample.ram_used_gb = used / GB
        sample.ram_total_gb = status.total_phys / GB
        if status.total_page:
            t = time.monotonic()
            if self._most_commit_at is None or t - self._most_commit_at >= PAGE_FILES_POLL_S:
                self._most_commit_at = t
                try:
                    self._most_commit = most_commit(read_page_files(), status.total_phys, status.total_page)
                except (OSError, ValueError, TypeError, AttributeError):
                    self._most_commit = 0
            # It only makes them grow at 90 % of what it can promise now: a share of that would not tell of running out.
            self._commit_limit = max(status.total_page, self._most_commit)
            sample.commit = 100.0 * (status.total_page - status.avail_page) / self._commit_limit
        return status.total_phys

    # -- GPU

    def _open_nvml(self):
        try:
            self._nvml = _Nvml()
        except (OSError, AttributeError):
            self._nvml = None
            self._nvml_retry_at = time.monotonic() + NVML_RETRY_S

    def _close_nvml(self):
        if self._nvml is not None:
            try:
                self._nvml.close()
            except OSError:
                pass
            self._nvml = None

    def _read_gpu(self, sample):
        if self._nvml is None:
            if time.monotonic() < self._nvml_retry_at:
                return
            self._open_nvml()
            if self._nvml is None:
                return
        try:
            sample.gpu_temp = self._nvml.temperature()
            sample.gpu = self._nvml.utilization()
            memory = self._nvml.memory()
            sample.gpu_watts, sample.gpu_watts_limit = self._nvml.power()
        except OSError:
            memory = None
        if memory is not None:
            used, total = memory
            sample.vram = 100.0 * used / total
            sample.vram_used_gb = used / GB
            sample.vram_total_gb = total / GB
        elif sample.gpu is None and sample.gpu_temp is None:
            # A driver reset invalidates the handle; reopen later.
            self._close_nvml()
            self._nvml_retry_at = time.monotonic() + NVML_REOPEN_S

    # -- processes

    def _process_snapshot(self):
        """Yields (pid, create_time, cpu_time, private_bytes, name, parent, committed_bytes)
        for every process."""
        needed = wintypes.ULONG()
        for _ in range(5):
            status = self._query(SYSTEM_PROCESS_INFORMATION, self._buffer,
                                 len(self._buffer), ctypes.byref(needed)) & 0xFFFFFFFF
            if status != STATUS_INFO_LENGTH_MISMATCH:
                break
            self._buffer = ctypes.create_string_buffer(
                max(needed.value, len(self._buffer)) + 64 * 1024)
        if status != 0:
            raise OSError(f"NtQuerySystemInformation failed: {status:#x}")

        buffer = self._buffer
        base = ctypes.addressof(buffer)
        view = memoryview(buffer).cast("B")
        offset = ready = 0
        while True:
            step = _NEXT.unpack_from(view, offset)[0]
            private = _PRIVATE_WS.unpack_from(view, offset + 8)[0]
            committed = _PRIVATE_WS.unpack_from(view, offset + 200)[0]
            created, user, kernel = _TIMES.unpack_from(view, offset + 32)
            length, pointer = _NAME.unpack_from(view, offset + 56)
            pid = _PID.unpack_from(view, offset + 80)[0]
            parent = _PID.unpack_from(view, offset + 88)[0]
            if pid:
                threads = _NEXT.unpack_from(view, offset + 4)[0]
                first = offset + _THREADS + _STATE
                states = bytes(view[first:first + threads * _THREAD:_THREAD])
                ready += sum(states.count(state) for state in READY)
            if pid == 0:
                name = "Idle"
            elif pointer:
                start = pointer - base
                name = bytes(view[start:start + length]).decode("utf-16-le", "replace")
            else:
                name = "?"
            yield pid, created, user + kernel, private, name, parent, committed
            if not step:
                self._ready = ready
                return
            offset += step

    def _read_procs(self, times, total_ram):
        """(the heaviest groups, Sample.top)."""
        self._work, self._promised, self._big = (None, None, None), [], []
        if self._query is None:
            return [], _no_top()
        total = None
        if times is not None and self._proc_total is not None:
            total = times[0] - self._proc_total
            if self._window_too_short(total):
                total = None
        # The baseline only moves once the window is long enough to measure.
        advance = total is not None or self._proc_total is None
        try:
            processes = list(self._process_snapshot())
        except (OSError, struct.error):
            self._waiting.clear()
            return [], _no_top()
        self._waiting.append(self._ready)
        self.family.update([(pid, parent, created, name)
                            for pid, created, _, _, name, parent, _ in processes])
        work = self.family.agent_work()
        self._big = [(row[0], row[4], row[3], row[6]) for row in processes
                     if row[0] in work and max(row[3], row[6]) >= WORK_MB * MB]
        if total_ram and self._commit_limit:
            held = [(row[3], row[6]) for row in processes if row[0] in work]
            promised = 100.0 * sum(committed for _, committed in held)
            self._work = (100.0 * sum(private for private, _ in held) / total_ram,
                          promised / self._commit_limit, promised / total_ram)
        gpu = self._engines.read() if self._engines is not None else {}
        groups = {}
        seen = {}
        for pid, created, cpu_time, private, name, _, committed in processes:
            key = (pid, created)
            seen[key] = cpu_time
            if name in IGNORED_PROCS:
                continue
            percent = 0.0
            if total and key in self._proc_times:
                percent = 100.0 * max(0, cpu_time - self._proc_times[key]) / total
            wanted = self.family.group_of(pid) or name.lower()
            group = groups.get(wanted)
            if group is None:
                shown = name + AGENT if wanted.endswith(AGENT) else name
                group = groups[wanted] = Proc(shown, 0, 0.0, 0.0)
            group.count += 1
            group.cpu += percent
            group.ram_mb += private / MB
            group.commit_mb += committed / MB
            group.gpu = min(100.0, group.gpu + gpu.get(pid, 0.0))
        if advance and times is not None:
            self._proc_times = seen
            self._proc_total = times[0]
        total_mb = total_ram / MB if total_ram else None

        def weight(proc):
            return max(proc.cpu / 100, proc.gpu / 100, proc.ram_mb / total_mb if total_mb else 0.0)

        heaviest = sorted(groups.values(), key=weight, reverse=True)[:TOP_PROCS]
        self._promised = most_promised(groups.values())
        return heaviest, biggest(groups.values())


class SimulatedSensors:
    """Readings taken from a JSON file, for demos and tests."""

    def __init__(self, path):
        self.path = path
        self._last = Sample(t=time.monotonic())

    def read(self):
        try:
            with open(self.path, encoding="utf-8-sig") as handle:
                data = json.load(handle)
            self._last = self._parse(data)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        return replace(self._last, t=time.monotonic(), procs=list(self._last.procs),
                       top=dict(self._last.top))

    @staticmethod
    def _parse(data):
        def number(value):
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
            return value if valid else None

        values = {f.name: number(data.get(f.name))
                  for f in fields(Sample) if f.name not in ("t", "procs", "top", "promised", "work")}
        procs = [Proc(str(p["name"]), int(p.get("count", 1)),
                      float(p.get("cpu", 0)), float(p.get("ram_mb", 0)), float(p.get("gpu", 0)), float(p.get("commit_mb", 0)))
                 for p in data.get("procs") or []]
        return Sample(t=time.monotonic(), procs=procs, top=biggest(procs), promised=most_promised(procs), **values)

    def close(self):
        pass
