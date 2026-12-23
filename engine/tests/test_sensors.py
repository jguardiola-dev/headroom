import ctypes
import json
import mmap
import os
import socket
import sys
import tempfile
import time
import unittest
from ctypes import wintypes
from unittest import mock

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)

import sensors  # noqa: E402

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
            print(f"\nread() took {elapsed * 1000:.1f} ms: {sample}")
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
        _, created, used, private, name = records[os.getpid()]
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

            write('{"cpu": 9')
            time.sleep(0.02)
            second = simulated.read()
            self.assertEqual(second.cpu, 42)
            self.assertGreater(second.t, first.t)

            os.remove(path)
            self.assertEqual(simulated.read().cpu, 42)
            simulated.close()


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


class NvmlRetryTest(unittest.TestCase):
    def setUp(self):
        self.sensors = sensors.Sensors()
        self.addCleanup(self.sensors.close)

    def test_reopens_soon_after_a_failed_read_but_not_after_a_failed_open(self):
        broken = mock.Mock()
        for method in (broken.temperature, broken.utilization, broken.memory):
            method.return_value = None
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


class CoreTempTest(unittest.TestCase):
    NAME = f"HeadroomTest-{os.getpid()}"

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
