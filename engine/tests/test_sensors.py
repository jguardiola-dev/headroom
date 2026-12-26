import ctypes
import json
import mmap
import os
import socket
import struct
import sys
import tempfile
import time
import unittest
from ctypes import wintypes
from unittest import mock

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)

import sensors  # noqa: E402
from family import Family  # noqa: E402

LHM_FIXTURE = {"Text": "Sensor", "Children": [{"Text": "PC", "Children": [
    {"Text": "AMD Ryzen 7 5800X", "ImageURL": "images_icon/cpu.png", "Children": [
        {"Text": "Load", "Children": [{"Text": "CPU Core #1", "Value": "99,0 %"}]},
        {"Text": "Temperatures", "Children": [
            {"Text": "Core (Tctl/Tdie)", "Value": "61,5 °C"},
            {"Text": "CCD1 (Tdie)", "Value": "55,0 °C"}]}]},
    {"Text": "NVIDIA GeForce RTX 3070", "ImageURL": "images_icon/nvidia.png", "Children": [
        {"Text": "Temperatures", "Children": [{"Text": "GPU Core", "Value": "90,0 °C"}]}]},
]}]}


class RealSensorsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sensors = sensors.Sensors()

    @classmethod
    def tearDownClass(cls):
        cls.sensors.close()

    def test_two_reads_are_sane_and_fast(self):
        for _ in range(2):
            time.sleep(0.3)
            start = time.perf_counter()
            sample = self.sensors.read()
            elapsed = time.perf_counter() - start
            print(f"\nread() took {elapsed * 1000:.1f} ms")
            self.assertLess(elapsed, 0.05)
            for name in ("cpu", "gpu", "vram", "ram", "commit"):
                value = getattr(sample, name)
                self.assertIsNotNone(value, name)
                self.assertTrue(0 <= value <= 100, (name, value))
            self.assertTrue(10 <= sample.gpu_temp <= 110)
            self.assertTrue(0 < sample.ram_used_gb < sample.ram_total_gb)
            self.assertTrue(0 < sample.vram_used_gb < sample.vram_total_gb)
            self.assertTrue(0 < len(sample.procs) <= 6)
            for proc in sample.procs:
                self.assertNotIn(proc.name, sensors.IGNORED_PROCS)
                self.assertGreaterEqual(proc.count, 1)
                self.assertTrue(0 <= proc.cpu <= 101, proc)
                self.assertTrue(0 <= proc.ram_mb < sample.ram_total_gb * 1024, proc)
                self.assertTrue(0 <= proc.gpu <= 100, proc)
            self.assertEqual(set(sample.top), {"cpu", "gpu", "ram", "commit"})
            self.assertGreaterEqual(sample.top["ram"].ram_mb, max(p.ram_mb for p in sample.procs))

    def test_what_agents_started_holds_a_part_of_the_memory(self):
        family = self.sensors.family
        work, family.agent_work = family.agent_work, lambda: {os.getpid()}
        self.addCleanup(setattr, family, "agent_work", work)
        sample = self.sensors.read()
        self.assertLess(0, sample.work_ram)
        self.assertLess(sample.work_ram, sample.ram)
        self.assertLess(0, sample.work_commit)
        self.assertAlmostEqual(sample.work_promised * sample.ram_total_gb, sample.work_commit * self.sensors._commit_limit / sensors.GB, places=3)
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.VirtualAlloc.restype = ctypes.c_void_p
        kernel32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]
        block = kernel32.VirtualAlloc(None, ctypes.c_size_t(200 * sensors.MB), 0x3000, 4)
        self.assertTrue(block)
        self.addCleanup(kernel32.VirtualFree, block, 0, 0x8000)
        after = self.sensors.read()
        grown = (after.work_commit - sample.work_commit) * self.sensors._commit_limit / 100
        self.assertAlmostEqual(grown / sensors.MB, 200, delta=30)
        self.assertLess((after.work_ram - sample.work_ram) * after.ram_total_gb * 10.24, 100)

    def test_the_big_programs_of_the_agents_are_listed(self):
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.VirtualAlloc.restype = ctypes.c_void_p
        kernel32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]
        family = self.sensors.family
        work, family.agent_work = family.agent_work, lambda: {os.getpid()}
        self.addCleanup(setattr, family, "agent_work", work)
        # Promised and never touched: it fills no memory.
        block = kernel32.VirtualAlloc(None, ctypes.c_size_t(250 * sensors.MB), 0x3000, 4)
        self.assertTrue(block)
        self.addCleanup(kernel32.VirtualFree, block, 0, 0x8000)
        [(pid, name, private, committed)] = self.sensors.read().work
        self.assertEqual((pid, name.lower()), (os.getpid(), os.path.basename(sys.executable).lower()))
        self.assertGreaterEqual(committed, 250 * sensors.MB)
        self.assertLess(private, committed)
        floor = sensors.WORK_MB
        self.addCleanup(setattr, sensors, "WORK_MB", floor)
        sensors.WORK_MB = 1 << 20
        self.assertEqual(self.sensors.read().work, [])

    def test_family_sees_every_process(self):
        self.sensors.read()
        own = os.path.basename(sys.executable).lower()
        self.assertEqual(self.sensors.family.group_of(os.getpid()), own)

    def test_process_record_offsets_match_this_process(self):
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [
            ctypes.POINTER(wintypes.FILETIME)] * 4
        times = [wintypes.FILETIME() for _ in range(4)]

        def ticks(value):
            return (value.dwHighDateTime << 32) | value.dwLowDateTime

        def cpu_time():
            self.assertTrue(kernel32.GetProcessTimes(
                kernel32.GetCurrentProcess(), *map(ctypes.byref, times)))
            return ticks(times[2]) + ticks(times[3])

        before = cpu_time()
        records = {r[0]: r for r in self.sensors._process_snapshot()}
        after = cpu_time()
        _, created, used, private, name, parent, _ = records[os.getpid()]
        self.assertEqual(parent, os.getppid())
        self.assertEqual(name.lower(), os.path.basename(sys.executable).lower())
        self.assertEqual(created, ticks(times[0]))
        self.assertTrue(before <= used <= after, (before, used, after))
        self.assertTrue(1024 ** 2 < private < 1024 ** 3, private)

    def test_small_buffer_grows(self):
        self.sensors._buffer = ctypes.create_string_buffer(64)
        self.assertGreater(len(list(self.sensors._process_snapshot())), 5)
        self.assertGreater(len(self.sensors._buffer), 64)


class SimulatedTest(unittest.TestCase):
    def test_file_half_written_and_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "sim.json")
            simulated = sensors.SimulatedSensors(path)
            self.assertIsNone(simulated.read().cpu)

            def write(text):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)

            write(json.dumps({"cpu": 42, "gpu_temp": 70.5, "procs": [
                {"name": "a.exe", "count": 2, "cpu": 3.5, "ram_mb": 100}]}))
            first = simulated.read()
            self.assertEqual((first.cpu, first.gpu_temp, first.ram), (42, 70.5, None))
            self.assertEqual(first.procs, [sensors.Proc("a.exe", 2, 3.5, 100.0)])
            self.assertEqual(first.top, {"cpu": first.procs[0], "gpu": None, "ram": first.procs[0], "commit": None})

            write('{"cpu": 9')
            time.sleep(0.02)
            second = simulated.read()
            self.assertEqual(second.cpu, 42)
            self.assertGreater(second.t, first.t)

            os.remove(path)
            self.assertEqual(simulated.read().cpu, 42)
            simulated.close()


class GroupsTest(unittest.TestCase):
    """Grouping with made-up processes: nothing is read from the PC."""

    def test_groups_gpu_and_top(self):
        without_lhm(self)
        family = Family({11: "chrome.exe --headless"}.get, lambda pid: False, lambda pid: False)
        real = sensors.Sensors(family=family)
        self.addCleanup(real.close)
        self.assertIs(real.family, family)
        rows = [(0, 0, 0, 0, "Idle", 0, 0),
                (10, 1, 0, 50 * sensors.MB, "Chrome.exe", 1, 0),
                (11, 2, 0, 80 * sensors.MB, "Chrome.exe", 1, 0),
                (12, 3, 0, 10 * sensors.MB, "Chrome.exe", 11, 0),
                (13, 4, 0, 900 * sensors.MB, "big.exe", 1, 0),
                (14, 6, 0, sensors.MB, "promised.exe", 1, 4000 * sensors.MB)]
        rows += [(20 + i, 5, 0, sensors.MB, "game.exe", 1, 0) for i in range(2)]
        engines = mock.Mock()
        engines.read.return_value = {20: 70.0, 21: 60.0, 10: 5.0}
        real._engines = engines
        with mock.patch.object(real, "_process_snapshot", return_value=rows), \
                mock.patch.object(sensors, "TOP_PROCS", 3):
            procs, top = real._read_procs(None, 1000 * sensors.MB)
        self.assertEqual([(p.name, p.count) for p in procs], 
                         [("game.exe", 2), ("big.exe", 1), ("Chrome.exe|agent", 2)])
        self.assertEqual((top["gpu"].name, top["gpu"].gpu), ("game.exe", 100.0))
        self.assertEqual(top["ram"].name, "big.exe")
        self.assertEqual((top["commit"].name, top["commit"].commit_mb), ("promised.exe", 4000))
        self.assertEqual(real._promised[0].name, "promised.exe")  # Though it is not among the heaviest.
        self.assertIsNone(top["cpu"])

    def test_gpu_takes_each_process_busiest_engine_type(self):
        name = "pid_{}_luid_0x0_0x1_phys_0_eng_{}_engtype_{}".format
        readings = [(name(7, 0, "3D"), 20.0), (name(7, 1, "3D"), 15.0), (name(7, 2, "Copy"), 30.0),
                    (name(8, 0, "Compute 0"), 4.0), ("_Total", 99.0)]
        self.assertEqual(sensors.gpu_by_pid(readings), {7: 35.0, 8: 4.0})

    def test_counter_item_layout(self):
        self.assertEqual(ctypes.sizeof(sensors._CounterItem), 24)

    def test_simulated_gpu_and_top(self):
        sample = sensors.SimulatedSensors._parse({"procs": [
            {"name": "a.exe", "cpu": 9}, {"name": "b.exe", "gpu": 40}]})
        self.assertEqual((sample.top["cpu"].name, sample.top["gpu"].name, sample.top["ram"]),
                         ("a.exe", "b.exe", None))


class PageFilesTest(unittest.TestCase):
    """How far Windows can go with what it promises, not just what it can promise now. In GB."""

    def most(self, *entries, now=46, ram=32, total=1000, free=500, sizes={}):
        def usage(drive):
            if drive not in free_of:
                raise OSError
            return mock.Mock(total=total * sensors.GB, free=free_of[drive] * sensors.GB)

        def size(path):
            if path.lower() not in sizes:
                raise OSError
            return sizes[path.lower()] * sensors.GB

        free_of = free if isinstance(free, dict) else {"C:\\": free, "D:\\": free}
        return sensors.most_commit(entries, ram * sensors.GB, now * sensors.GB, usage, size) / sensors.GB

    def test_managed_by_windows(self):
        for entry in ("?:\\pagefile.sys", "C:\\pagefile.sys", "c:\\pagefile.sys 0 0"):
            self.assertEqual(self.most(entry, sizes={"c:\\pagefile.sys": 14}), 128, entry)
        self.assertEqual(self.most("?:\\pagefile.sys", total=400), 82)  # An eighth of the disk.
        self.assertEqual(self.most("?:\\pagefile.sys", ram=1, now=2), 5)

    def test_sizes_set_by_hand(self):
        self.assertEqual(self.most("C:\\pagefile.sys 2048 20480", now=34, sizes={"c:\\pagefile.sys": 2}), 52)
        self.assertEqual(self.most("C:\\in 2 parts\\pagefile.sys 2048 20480", now=34), 52)

    def test_none(self):
        self.assertEqual((self.most(), self.most("")), (46, 46))

    def test_what_fits_on_the_disk(self):
        self.assertEqual(self.most("?:\\pagefile.sys", free=30), 66)
        self.assertEqual(self.most("?:\\pagefile.sys", free=3), 46)

    def test_the_room_of_one_disk_is_of_no_use_to_another(self):
        full = {"C:\\": 500, "D:\\": 5}
        self.assertEqual(self.most("C:\\pagefile.sys 1024 1024", "D:\\pagefile.sys 0 0", now=33, free=full,
                                   sizes={"c:\\pagefile.sys": 1}), 33)
        self.assertEqual(self.most("C:\\pagefile.sys 1024 1024", "D:\\pagefile.sys 0 0", now=33,
                                   sizes={"c:\\pagefile.sys": 1}), 129)

    def test_two_on_the_same_disk_share_its_room(self):
        self.assertEqual(self.most("C:\\a.sys 1024 30720", "c:\\b.sys 1024 30720", now=32, free=40), 62)

    def test_a_disk_that_is_gone_does_not_hide_the_rest(self):
        self.assertEqual(self.most("E:\\pagefile.sys 0 0", "C:\\pagefile.sys 0 0"), 128)

    def test_it_is_what_the_reading_is_a_share_of(self):
        without_lhm(self)
        real = sensors.Sensors(family=Family())
        self.addCleanup(real.close)
        status = sensors._MemoryStatus()
        status.length = ctypes.sizeof(status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        used, clock = status.total_page - status.avail_page, [100.0]
        with mock.patch.object(sensors, "read_page_files", return_value=[]) as read, \
                mock.patch.object(sensors, "most_commit", return_value=status.total_page * 4) as most, \
                mock.patch.object(sensors.time, "monotonic", lambda: clock[0]):
            for clock[0] in (100.0, 101.0, 159.0):
                sample = real.read()
                self.assertAlmostEqual(sample.commit, 25 * used / status.total_page, delta=2)
            self.assertEqual(read.call_count, 1)  # Not every second.
            for clock[0], failure in ((161.0, OSError), (222.0, AttributeError)):
                most.side_effect = failure
                self.assertAlmostEqual(real.read().commit, 100 * used / status.total_page, delta=8)
            self.assertEqual(read.call_count, 3)


class LhmTest(unittest.TestCase):
    def test_decimal_comma_and_cpu_node_only(self):
        self.assertEqual(sensors.parse_lhm(LHM_FIXTURE), 61.5)

    def test_no_cpu_sensor(self):
        gpu_only = {"Children": [LHM_FIXTURE["Children"][0]["Children"][1]]}
        self.assertIsNone(sensors.parse_lhm(gpu_only))
        self.assertIsNone(sensors.parse_lhm({}))


class LhmRetryTest(unittest.TestCase):
    def delay_against(self, port):
        with mock.patch.object(sensors, "LHM_PORT", port):
            return sensors._LhmPoller()._poll_once()

    def test_slow_answer_retries_at_the_normal_pace(self):
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            self.assertEqual(self.delay_against(silent.getsockname()[1]), sensors.LHM_POLL_S)

    def test_refused_connection_backs_off(self):
        with socket.socket() as closed:
            # Bound but not listening, so the port is refused and nobody else can take it.
            closed.bind(("127.0.0.1", 0))
            self.assertEqual(self.delay_against(closed.getsockname()[1]), sensors.LHM_RETRY_S)

    def test_unexpected_content_backs_off(self):
        poller = sensors._LhmPoller()
        with mock.patch.object(poller, "_fetch", side_effect=ValueError):
            self.assertEqual(poller._poll_once(), sensors.LHM_RETRY_S)


def without_lhm(case):
    """Closing a real poller can wait 2 s on a refused connection."""
    patch = mock.patch.object(sensors, "_LhmPoller")
    patch.start()
    case.addCleanup(patch.stop)


class NvmlRetryTest(unittest.TestCase):
    def setUp(self):
        without_lhm(self)
        self.sensors = sensors.Sensors()
        self.addCleanup(self.sensors.close)

    def test_reopens_soon_after_a_failed_read_but_not_after_a_failed_open(self):
        broken = mock.Mock()
        for method in (broken.temperature, broken.utilization, broken.memory):
            method.return_value = None
        broken.power.return_value = None, None
        self.sensors._close_nvml()
        self.sensors._nvml = broken
        sample = sensors.Sample(t=0.0)
        with mock.patch.object(sensors.time, "monotonic", return_value=1000.0):
            self.sensors._read_gpu(sample)
            self.assertEqual(self.sensors._nvml_retry_at, 1005.0)
        with mock.patch.object(sensors, "_Nvml", side_effect=OSError) as opening, \
                mock.patch.object(sensors.time, "monotonic", return_value=1005.0):
            self.sensors._read_gpu(sample)
            opening.assert_called_once()
            self.assertEqual(self.sensors._nvml_retry_at, 1035.0)


class PowerTest(unittest.TestCase):
    def nvml(self, drawn=172000, allowed=180000, code=0):
        def give(value):
            def call(device, to):
                to._obj.value = value
                return code
            return call
        one = object.__new__(sensors._Nvml)
        one.device = None
        one.lib = mock.Mock(nvmlDeviceGetPowerUsage=give(drawn), nvmlDeviceGetEnforcedPowerLimit=give(allowed))
        return one

    def test_the_watts_drawn_and_allowed(self):
        self.assertEqual(self.nvml().power(), (172.0, 180.0))
        self.assertEqual(self.nvml(allowed=0).power(), (172.0, None))
        self.assertEqual(self.nvml(code=3).power(), (None, None))  # Not supported.
        one = self.nvml()
        one.lib = mock.Mock(spec=["nvmlDeviceGetPowerUsage"], nvmlDeviceGetPowerUsage=mock.Mock(side_effect=OSError))
        self.assertEqual(one.power(), (None, None))  # An old driver, and one that fails.

    def test_a_card_that_does_not_say_keeps_the_rest(self):
        without_lhm(self)
        one = sensors.Sensors()
        self.addCleanup(one.close)
        one._nvml = mock.Mock(temperature=lambda: 60.0, utilization=lambda: 99.0, memory=lambda: (1, 2), power=lambda: (None, None))
        sample = sensors.Sample(t=0.0)
        one._read_gpu(sample)
        self.assertEqual((sample.gpu, sample.vram, sample.gpu_watts, sample.gpu_watts_limit), (99.0, 50.0, None, None))
        one._nvml.power = lambda: (172.0, 180.0)
        one._read_gpu(sample)
        self.assertEqual((sample.gpu_watts, sample.gpu_watts_limit), (172.0, 180.0))


class WaitingTest(unittest.TestCase):
    def setUp(self):
        without_lhm(self)
        self.sensors = sensors.Sensors()
        self.addCleanup(self.sensors.close)

    def windows_tells(self, *processes):
        """processes: (pid, the state of each thread)."""
        raw = b""
        for index, (pid, states) in enumerate(processes):
            size = 256 + 80 * len(states)
            head = bytearray(256)
            struct.pack_into("<II", head, 0, size if index < len(processes) - 1 else 0, len(states))
            struct.pack_into("<Q", head, 80, pid)
            raw += bytes(head) + b"".join(bytes(68) + struct.pack("<II", state, 1) + bytes(4) for state in states)

        def query(kind, buffer, size, needed):
            buffer[:len(raw)] = raw
            return 0
        self.sensors._query = query

    def test_only_threads_waiting_for_a_processor_count(self):
        self.windows_tells((0, [1, 1, 2]), (40, [1, 5, 2, 7]), (44, []), (48, [5, 3, 1, 5, 5]))
        list(self.sensors._process_snapshot())
        self.assertEqual(self.sensors._ready, 4)

    def test_windows_lays_the_threads_out_like_that(self):
        list(self.sensors._process_snapshot())
        data, offset, seen = self.sensors._buffer.raw, 0, 0
        while True:
            step, threads = struct.unpack_from("<II", data, offset)
            pid = struct.unpack_from("<Q", data, offset + 80)[0]
            for first in range(offset + 256, offset + 256 + 80 * threads, 80):
                self.assertEqual(struct.unpack_from("<Q", data, first + 40)[0], pid)
                self.assertLess(struct.unpack_from("<I", data, first + 68)[0], 10)
                seen += 1
            if not step:
                break
            offset += step
        self.assertGreater(seen, 50)

    def test_it_is_the_average_of_the_last_few(self):
        self.sensors._waiting.clear()
        for waiting in (900, 0, 10, 20, 30, 40):
            self.windows_tells((40, [1] * waiting))
            self.sensors._read_procs(None, None)
        sample = self.sensors.read()  # It sees 40 more, and forgets the 0.
        self.assertEqual((sample.cpu_threads, sample.cpu_waiting), (os.cpu_count(), 28))

    def test_nothing_old_is_told_when_windows_does_not_answer(self):
        self.sensors._query = lambda *a: 0xC0000001
        self.assertIsNone(self.sensors.read().cpu_waiting)


class CoreTempTest(unittest.TestCase):
    NAME = f"HeadroomTest-{os.getpid()}"

    def setUp(self):
        without_lhm(self)

    def test_layout_matches_the_documented_offsets(self):
        data = sensors._CoreTempData
        self.assertEqual((data.core_count.offset, data.temp.offset, data.fahrenheit.offset), (1536, 1544, 2684))

    def make(self, temps, **flags):
        real = sensors.Sensors()
        self.addCleanup(real.close)
        data = sensors._CoreTempData(core_count=len(temps), cpu_count=1, **flags)
        data.tj_max[0] = 95
        for index, value in enumerate(temps):
            data.temp[index] = value
        with mmap.mmap(-1, ctypes.sizeof(data), tagname=self.NAME) as block:
            block.write(bytes(data))
            return sensors.read_core_temp(real._kernel32, (self.NAME,))

    def test_units(self):
        self.assertAlmostEqual(self.make([61, 74.5, 70]), 74.5)
        self.assertAlmostEqual(self.make([140, 167], fahrenheit=1), 75, places=3)
        self.assertAlmostEqual(self.make([30, 15], delta_to_tj_max=1), 80)

    def test_gone_once_core_temp_exits(self):
        self.make([60])
        real = sensors.Sensors()
        self.addCleanup(real.close)
        self.assertIsNone(sensors.read_core_temp(real._kernel32, (self.NAME,)))


if __name__ == "__main__":
    unittest.main()
