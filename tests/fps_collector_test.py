# -*- coding: utf-8 -*-
"""server/fps_collector.py 单元测试。

纯标准库、纯内存 mock：不访问网络、不依赖管理员权限、不启动真实 PresentMon、
不依赖 live DeepLink 实例，可重复运行。

运行方式（任选其一，在仓库根目录执行）::

    .venv\\Scripts\\python.exe -m unittest discover -s tests -p "fps_collector_test.py" -v
    .venv\\Scripts\\python.exe -m unittest tests.fps_collector_test -v
    .venv\\Scripts\\python.exe tests\\fps_collector_test.py

覆盖：快照 schema、UTF-8/UTF-16 增量解码、PresentMon CSV 表头/行解析（默认/
v1/无时间列/损坏行）、1 秒窗口 FPS 计算（事件时间与到达时间两种模式）、前台
窗口分类（排除表/强候选/弱候选/白名单）、状态机（no_game → probing → running
→ blocked/error、游戏切换、alt-tab 保留、弱窗口误报放弃、权限被拒、PID→名称
回退、子进程退出/重试、目标退出/关闭清理）、子进程终止降级、跨进程互斥、
环境变量，以及与 sensor_helper / status_worker 的 FPS 字段集成。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import fps_collector as fc  # noqa: E402
from server import sensor_helper, status_worker  # noqa: E402

# 与 PresentMon 2.6.1 --no_track_* 输出一致的表头（TimeInMs 为毫秒相对时间）
HEADER_DEFAULT = (
    "Application,ProcessID,SwapChainAddress,PresentRuntime,SyncInterval,"
    "PresentFlags,TimeInMs,MsBetweenSimulationStart,MsBetweenPresents,"
    "MsInPresentAPI,MsRenderPresentLatency,CPUStartTimeInMs,MsBetweenAppStart,"
    "MsCPUBusy,MsCPUWait"
)
# PresentMon --v1_metrics 风格表头（TimeInSeconds 为秒相对时间）
HEADER_V1 = (
    "Application,ProcessID,SwapChainAddress,Runtime,SyncInterval,PresentFlags,"
    "AllowsTearing,PresentMode,TimeInSeconds,MsBetweenPresents,"
    "MsBetweenDisplayChange,MsInPresentAPI,MsUntilRenderComplete,MsUntilDisplayed"
)
# 没有任何时间列的未知格式（触发到达时间降级）
HEADER_NO_TIME = "Application,ProcessID,SwapChainAddress,PresentRuntime"

_FPS_ENV_KEYS = (
    "DEEPLINK_FPS_DISABLE",
    "DEEPLINK_PRESENTMON_PATH",
    "DEEPLINK_FPS_HOLD_SECONDS",
    "DEEPLINK_FPS_GAME_PROCESSES",
)


# ---------------------------------------------------------------------------
# 通用辅助
# ---------------------------------------------------------------------------

SCHEMA_KEYS = frozenset({"state", "fps", "game", "source", "detail"})


def assert_sample(tc, sample, state=None):
    """断言快照严格符合固定 schema 且可 JSON 序列化。"""
    tc.assertIsInstance(sample, dict)
    tc.assertEqual(set(sample.keys()), set(SCHEMA_KEYS))
    tc.assertIn(sample["state"], fc.STATES)
    tc.assertEqual(sample["source"], "presentmon")
    if state is not None:
        tc.assertEqual(sample["state"], state)
    if sample["fps"] is not None:
        tc.assertIsInstance(sample["fps"], float)
        tc.assertGreater(sample["fps"], 0.0)
    if sample["game"] is not None:
        tc.assertIsInstance(sample["game"], str)
        tc.assertTrue(sample["game"])
    if sample["detail"] is not None:
        tc.assertIsInstance(sample["detail"], str)
        tc.assertLessEqual(len(sample["detail"]), 64)
    dumped = json.dumps(sample, ensure_ascii=False)
    tc.assertEqual(json.loads(dumped), sample)


def wait_until(predicate, timeout=4.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def pm_row(app="Game.exe", pid=4242, time_ms=0.0):
    """默认表头的一行 present 事件（15 列）。"""
    return (
        "%s,%d,0x1,D3D11,1,0,%.3f,0.000,16.667,0.100,1.000,0.000,0.000,0.100,0.000"
        % (app, pid, time_ms)
    )


def pm_row_v1(app="Game.exe", pid=4242, time_s=0.0):
    """v1 表头的一行（14 列，TimeInSeconds 为秒）。"""
    return (
        "%s,%d,0x1,D3D11,1,0,0,0,%.6f,16.667,0.000,0.100,0.500,0.600"
        % (app, pid, time_s)
    )


def pm_frames(app="Game.exe", pid=4242, count=60, fps=60.0):
    """生成含表头 + count 帧的完整 stdout 字节流（UTF-8）。"""
    step_ms = 1000.0 / float(fps)
    lines = [HEADER_DEFAULT]
    for i in range(count):
        lines.append(pm_row(app, pid, i * step_ms))
    return ("\n".join(lines) + "\n").encode("utf-8")


def game_info(pid=4242, exe="Game.exe", fullscreen=True, maximized=False,
              area_ratio=None, hwnd=100):
    if area_ratio is None:
        area_ratio = 1.0 if fullscreen else 0.8
    return {
        "pid": pid,
        "exe": exe,
        "fullscreen": bool(fullscreen),
        "maximized": bool(maximized),
        "area_ratio": float(area_ratio),
        "hwnd": hwnd,
        "title": None,
    }


class _Base(unittest.TestCase):
    """清理 FPS 相关环境变量，避免宿主机环境干扰测试结果。"""

    def setUp(self):
        self._saved_env = {k: os.environ.get(k) for k in _FPS_ENV_KEYS}
        for key in _FPS_ENV_KEYS:
            os.environ.pop(key, None)
        super().setUp()

    def tearDown(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()


# ---------------------------------------------------------------------------
# 纯 mock：时钟 / 输出流 / 子进程 / 前台窗口
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self, start=0.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)


class FakeStream:
    """按预置块返回 stdout 的假管道；为空后返回 b""（等价 EOF）。"""

    def __init__(self, chunks=(), clock=None, clock_advance=0.0):
        self._chunks = list(chunks)
        self._clock = clock
        self._advance = float(clock_advance)
        self.closed = False

    def read(self, size=4096):
        if not self._chunks:
            return b""
        if self._clock is not None and self._advance:
            self._clock.advance(self._advance)
        return self._chunks.pop(0)

    def close(self):
        self.closed = True


class GatedStream:
    """先阻塞 reader 线程、release() 后才返回块的假管道。

    用于确定性地观察 probing 状态（真实 PresentMon 的 stdout 也要约 1 秒后
    才出帧，FakeStream 立即读完会让状态瞬间变成 running）。
    """

    def __init__(self, chunks=()):
        self._chunks = list(chunks)
        self._gate = threading.Event()
        self.closed = False

    def release(self):
        self._gate.set()

    def read(self, size=4096):
        self._gate.wait(5.0)
        if self.closed or not self._chunks:
            return b""
        return self._chunks.pop(0)

    def close(self):
        self.closed = True
        self._gate.set()


class FakeProc:
    def __init__(self, stream=None, returncode=None):
        self.stdout = stream if stream is not None else FakeStream()
        self.returncode = returncode
        self.terminated = False
        self.killed = False
        self.terminate_calls = 0
        self.kill_calls = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminate_calls += 1
        self.terminated = True
        if self.returncode is None:
            self.returncode = 1

    def kill(self):
        self.kill_calls += 1
        self.killed = True
        self.returncode = 9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class FakePopenFactory:
    def __init__(self):
        self.calls = []
        self.procs = []
        self.factory = None
        self.error = None

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), dict(kwargs)))
        if self.error is not None:
            raise self.error
        if self.factory is not None:
            proc = self.factory(cmd, kwargs)
        else:
            proc = FakeProc()
        self.procs.append(proc)
        return proc


class FakeForeground:
    def __init__(self, info=None):
        self.info = info

    def __call__(self):
        return self.info


class Harness:
    """FpsCollector 的确定性测试夹具：假时钟 + 假前台 + 假 PresentMon。"""

    def __init__(self, **overrides):
        self.clock = FakeClock()
        self.fg = FakeForeground(None)
        self.alive = {}
        self.sessions = []
        self.popen = FakePopenFactory()
        opts = dict(
            command_prefix=["fake-presentmon"],
            foreground_provider=self.fg,
            process_alive=self._is_alive,
            clock=self.clock,
            popen_factory=self.popen,
            session_stopper=self.sessions.append,
            use_mutex=False,
            poll_interval=0.05,
            hold_seconds=10.0,
            window_seconds=1.0,
            min_fps_span=0.45,
            stale_after=2.5,
            blocked_after=3.5,
            probe_seconds=2.2,
            retry_base=5.0,
            retry_max=30.0,
            dismiss_ttl=120.0,
            extra_games=(),
        )
        opts.update(overrides)
        self.collector = fc.FpsCollector(**opts)

    def _is_alive(self, pid):
        return self.alive.get(int(pid), True)

    def tick(self):
        self.collector.poll_once()

    def snapshot(self, timeout=None):
        return self.collector.snapshot(timeout=timeout)

    def close(self):
        self.collector.close()


class _StateBase(_Base):
    def make(self, **overrides):
        h = Harness(**overrides)
        self.addCleanup(h.close)
        return h


# ---------------------------------------------------------------------------
# 1. 快照 schema
# ---------------------------------------------------------------------------

class TestSchema(_Base):
    def test_default_sample(self):
        s = fc.default_sample()
        assert_sample(self, s, "no_game")
        self.assertIsNone(s["fps"])
        self.assertIsNone(s["game"])
        self.assertIsNone(s["detail"])

    def test_default_sample_returns_fresh_object(self):
        a = fc.default_sample()
        b = fc.default_sample()
        a["state"] = "error"
        a["fps"] = 1.0
        self.assertEqual(b["state"], "no_game")
        self.assertIsNone(b["fps"])

    def test_make_sample_states(self):
        assert_sample(self, fc.make_sample("no_game"), "no_game")
        assert_sample(self, fc.make_sample("probing", game="Game.exe"), "probing")
        s = fc.make_sample("blocked", game="Game.exe", detail="permission_denied")
        assert_sample(self, s, "blocked")
        self.assertEqual(s["detail"], "permission_denied")
        assert_sample(self, fc.make_sample("error", game="G", detail="spawn_failed"), "error")
        s = fc.make_sample("running", fps=59.94, game="Game.exe")
        assert_sample(self, s, "running")
        self.assertEqual(s["fps"], 59.94)
        self.assertEqual(s["game"], "Game.exe")
        # 非法状态归为 error
        assert_sample(self, fc.make_sample("weird"), "error")

    def test_running_without_valid_fps_degrades_to_probing(self):
        for bad in (None, 0, 0.0, -1, "abc", float("nan"), float("inf")):
            s = fc.make_sample("running", fps=bad, game="Game.exe")
            assert_sample(self, s, "probing")
            self.assertIsNone(s["fps"])
            self.assertEqual(s["game"], "Game.exe")
        # 数值字符串可转换
        s = fc.make_sample("running", fps="60", game="Game.exe")
        self.assertEqual(s["state"], "running")
        self.assertEqual(s["fps"], 60.0)

    def test_non_running_states_never_carry_fps(self):
        for state in ("no_game", "probing", "blocked", "error"):
            s = fc.make_sample(state, fps=60.0, game="Game.exe", detail="d")
            assert_sample(self, s, state)
            self.assertIsNone(s["fps"])

    def test_detail_truncated_and_empty_normalized(self):
        s = fc.make_sample("blocked", game="G", detail="x" * 200)
        self.assertIsNotNone(s["detail"])
        self.assertLessEqual(len(s["detail"]), 64)
        self.assertIsNone(fc.make_sample("blocked", game="G", detail="")["detail"])
        self.assertIsNone(fc.make_sample("blocked", game="G", detail=None)["detail"])

    def test_game_normalized_to_string_or_none(self):
        s = fc.make_sample("probing", game=123)
        self.assertEqual(s["game"], "123")
        self.assertIsNone(fc.make_sample("probing", game="")["game"])
        self.assertIsNone(fc.make_sample("probing", game=0)["game"])

    def test_fresh_collector_snapshot_schema(self):
        c = fc.FpsCollector(use_mutex=False, foreground_provider=lambda: None)
        try:
            s = c.snapshot()
            assert_sample(self, s, "no_game")
            self.assertIsNone(c.snapshot(timeout=0.01)["fps"])
        finally:
            c.close()

    def test_sensor_helper_default_sample_import(self):
        s = fc.default_sample()
        self.assertEqual(s, sensor_helper._fps_payload(None))


# ---------------------------------------------------------------------------
# 2. 增量解码（UTF-8 / UTF-16 / 损坏字节）
# ---------------------------------------------------------------------------

class TestDecoder(_Base):
    TEXT = "Application,ProcessID,TimeInMs\nGame.exe,4242,0.000\n"

    def test_utf8_plain(self):
        data = self.TEXT.encode("utf-8")
        d = fc.make_incremental_decoder(data[:10])
        self.assertEqual(d.decode(data[:10]) + d.decode(data[10:]), self.TEXT)

    def test_utf8_bom(self):
        data = b"\xef\xbb\xbf" + self.TEXT.encode("utf-8")
        d = fc.make_incremental_decoder(data[:8])
        self.assertEqual(d.decode(data[:8]) + d.decode(data[8:]), self.TEXT)

    def test_utf16le_with_bom(self):
        data = self.TEXT.encode("utf-16")
        self.assertTrue(data.startswith(b"\xff\xfe"))
        d = fc.make_incremental_decoder(data[:5])  # 故意在奇数边界切
        out = (d.decode(data[:5]) + d.decode(data[5:])
               + d.decode(b"", final=True))
        self.assertEqual(out, self.TEXT)

    def test_utf16le_without_bom(self):
        data = self.TEXT.encode("utf-16-le")
        d = fc.make_incremental_decoder(data[:8])
        out = (d.decode(data[:8]) + d.decode(data[8:13]) + d.decode(data[13:])
               + d.decode(b"", final=True))
        self.assertEqual(out, self.TEXT)

    def test_utf16be_without_bom(self):
        data = self.TEXT.encode("utf-16-be")
        d = fc.make_incremental_decoder(data[:8])
        out = d.decode(data[:8]) + d.decode(data[8:]) + d.decode(b"", final=True)
        self.assertEqual(out, self.TEXT)

    def test_utf8_non_ascii_app_name(self):
        head = b"Application,ProcessID,TimeInMs\n"
        tail = "游戏.exe,1,0\n".encode("utf-8")
        d = fc.make_incremental_decoder(head)
        # 在汉字中间切开，验证增量解码不破坏多字节字符
        out = d.decode(head) + d.decode(tail[:2]) + d.decode(tail[2:])
        self.assertEqual(out, "Application,ProcessID,TimeInMs\n游戏.exe,1,0\n")

    def test_broken_bytes_replaced_not_raised(self):
        d = fc.make_incremental_decoder(b"Application,ProcessID\n")
        out = d.decode(b"bad\xff\xfe\x00line\n")
        self.assertIn("bad", out)
        self.assertIn("line", out)

    def test_short_or_none_head_is_utf8(self):
        for head in (b"", b"Ap", b"Application,ProcessID\n"):
            d = fc.make_incremental_decoder(head)
            self.assertEqual(d.decode(b"X\n"), "X\n")


# ---------------------------------------------------------------------------
# 3. CSV 表头 / 行解析
# ---------------------------------------------------------------------------

class TestCsvParsing(_Base):
    def test_default_header(self):
        h = fc.parse_header(HEADER_DEFAULT)
        self.assertIsNotNone(h)
        self.assertEqual(len(h["columns"]), 15)
        self.assertEqual(h["app"], 0)
        self.assertEqual(h["pid"], 1)
        self.assertEqual(h["time"], 6)
        self.assertEqual(h["time_scale"], 0.001)
        self.assertFalse(h["time_absolute"])

    def test_v1_header_seconds(self):
        h = fc.parse_header(HEADER_V1)
        self.assertIsNotNone(h)
        self.assertEqual(h["time"], 8)
        self.assertEqual(h["time_scale"], 1.0)
        self.assertFalse(h["time_absolute"])

    def test_header_case_insensitive_reordered_and_bom(self):
        h = fc.parse_header("\ufefftimeinms,application,PROCESSID,extra")
        self.assertIsNotNone(h)
        self.assertEqual(h["app"], 1)
        self.assertEqual(h["pid"], 2)
        self.assertEqual(h["time"], 0)
        self.assertEqual(h["time_scale"], 0.001)

    def test_header_pid_alias_pid(self):
        h = fc.parse_header("Application,PID,TimeInSeconds,Extra")
        self.assertEqual(h["pid"], 1)
        self.assertEqual(h["time"], 2)
        self.assertEqual(h["time_scale"], 1.0)

    def test_header_time_priority(self):
        h = fc.parse_header("Application,ProcessID,CPUStartTimeInMs,TimeInMs,TimeInSeconds")
        self.assertEqual(h["time"], 3)  # TimeInMs 优先于 TimeInSeconds
        h = fc.parse_header("Application,ProcessID,CPUStartQPCTimeInMs,CPUStartTimeInMs")
        self.assertEqual(h["time"], 3)  # 相对 CPUStartTimeInMs 优先于 QPC
        self.assertFalse(h["time_absolute"])
        self.assertEqual(h["time_scale"], 0.001)

    def test_header_time_absolute_qpc(self):
        h = fc.parse_header("Application,ProcessID,CPUStartQPCTimeInMs")
        self.assertIsNotNone(h)
        self.assertTrue(h["time_absolute"])
        self.assertEqual(h["time_scale"], 0.001)

    def test_header_invalid(self):
        for line in ("", None, "hello,world", "ApplicationOnly", "Application,Foo",
                     "not,a,valid,header"):
            self.assertIsNone(fc.parse_header(line), repr(line))
        # 有 Application + ProcessID 但无时间列：接受，按到达时间降级
        h = fc.parse_header("Application,ProcessID")
        self.assertIsNotNone(h)
        self.assertEqual((h["app"], h["pid"], h["time"]), (0, 1, None))
        # 至少 4 列且含 Application 时接受（未来格式变化兜底）
        h = fc.parse_header("Application,Foo,Bar,Baz")
        self.assertIsNotNone(h)
        self.assertIsNone(h["pid"])
        self.assertIsNone(h["time"])

    def test_parse_row_default(self):
        h = fc.parse_header(HEADER_DEFAULT)
        row = fc.parse_row(pm_row("Game.exe", 4242, 123.5), h)
        self.assertEqual(row, {"app": "Game.exe", "pid": 4242, "time": 123.5})
        row = fc.parse_row(pm_row("Game.exe", 4242, 0.0), h)
        self.assertEqual(row["time"], 0.0)

    def test_parse_row_quoted_app_with_comma(self):
        h = fc.parse_header(HEADER_DEFAULT)
        line = pm_row('"Game, Inc.exe"', 7, 10.0)
        row = fc.parse_row(line, h)
        self.assertIsNotNone(row)
        self.assertEqual(row["app"], "Game, Inc.exe")
        self.assertEqual(row["pid"], 7)

    def test_parse_row_v1(self):
        h = fc.parse_header(HEADER_V1)
        row = fc.parse_row(pm_row_v1("Game.exe", 99, 1.25), h)
        self.assertEqual(row, {"app": "Game.exe", "pid": 99, "time": 1.25})

    def test_parse_row_missing_or_na_time(self):
        h = fc.parse_header(HEADER_DEFAULT)
        line = "Game.exe,4242,0x1,D3D11,1,0,NA,0,0,0,0,0,0,0,0"
        row = fc.parse_row(line, h)
        self.assertIsNotNone(row)
        self.assertIsNone(row["time"])
        for bad in ("N/A", "nan", "NULL", ""):
            line = "Game.exe,4242,0x1,D3D11,1,0,%s,0,0,0,0,0,0,0,0" % bad
            row = fc.parse_row(line, h)
            self.assertIsNotNone(row)
            self.assertIsNone(row["time"], bad)

    def test_parse_row_bad_time_and_pid(self):
        h = fc.parse_header(HEADER_DEFAULT)
        line = "Game.exe,notapid,0x1,D3D11,1,0,abc,0,0,0,0,0,0,0,0"
        row = fc.parse_row(line, h)
        self.assertIsNotNone(row)
        self.assertIsNone(row["pid"])
        self.assertIsNone(row["time"])
        line = "Game.exe,4242,0x1,D3D11,1,0,inf,0,0,0,0,0,0,0,0"
        self.assertIsNone(fc.parse_row(line, h)["time"])

    def test_parse_row_wrong_field_count_and_empty(self):
        h = fc.parse_header(HEADER_DEFAULT)
        self.assertIsNone(fc.parse_row("Game.exe,4242", h))
        self.assertIsNone(fc.parse_row("", h))
        self.assertIsNone(fc.parse_row(None, h))
        self.assertIsNone(fc.parse_row(pm_row() + ",extra", h))
        self.assertIsNone(fc.parse_row(pm_row(), None))

    def test_parse_row_no_time_header(self):
        h = fc.parse_header(HEADER_NO_TIME)
        self.assertIsNotNone(h)
        self.assertIsNone(h["time"])
        row = fc.parse_row("Game.exe,4242,0x1,D3D11", h)
        self.assertEqual(row, {"app": "Game.exe", "pid": 4242, "time": None})


# ---------------------------------------------------------------------------
# 4. FPS 计算
# ---------------------------------------------------------------------------

class TestComputeFps(_Base):
    def test_steady_60(self):
        events = [i / 60.0 for i in range(61)]
        self.assertEqual(fc.compute_fps(events), 60.0)

    def test_steady_30_with_partial_edges(self):
        events = [i / 30.0 for i in range(31)]
        self.assertEqual(fc.compute_fps(events), 30.0)

    def test_window_excludes_old_events(self):
        old = [i / 100.0 for i in range(11)]  # 0..0.10s，很密的旧数据
        new = [2.0 + i / 30.0 for i in range(31)]  # 2.0..3.0s，30fps
        self.assertEqual(fc.compute_fps(old + new), 30.0)

    def test_rounding_one_decimal(self):
        events = [i / 59.94 for i in range(60)]
        self.assertEqual(fc.compute_fps(events), 59.9)

    def test_insufficient_data(self):
        self.assertIsNone(fc.compute_fps([]))
        self.assertIsNone(fc.compute_fps(None))
        self.assertIsNone(fc.compute_fps([1.0]))
        self.assertIsNone(fc.compute_fps([0.0, 0.1]))  # 跨度 < min_span
        self.assertIsNone(fc.compute_fps([1.0, 1.0, 1.0]))  # span == 0
        self.assertIsNone(fc.compute_fps([0.0, 0.44]))  # 跨度 < 0.45
        self.assertEqual(fc.compute_fps([0.0, 0.45]), 2.2)

    def test_events_unsorted_uses_max_as_last(self):
        events = [0.5, 0.0, 0.25, 1.0, 0.75]
        # last=1.0; 窗口 [0,1] 全部；span=1.0 → 4/1.0
        self.assertEqual(fc.compute_fps(events), 4.0)

    def test_arrival_mode(self):
        events = [0.1 * i for i in range(1, 13)]  # 0.1..1.2
        # now=1.25 → 窗口 [0.25,1.25] → 0.3..1.2 共 10 帧 → 10.0
        self.assertEqual(fc.compute_fps(events, arrival=True, now=1.25), 10.0)

    def test_arrival_mode_insufficient_history(self):
        self.assertIsNone(fc.compute_fps([0.5, 0.6], arrival=True, now=0.8))
        self.assertIsNone(fc.compute_fps([], arrival=True, now=1.0))
        self.assertIsNone(fc.compute_fps([0.0], arrival=True, now=2.0))

    def test_arrival_mode_defaults_now_to_last_event(self):
        events = [0.1 * i for i in range(11)]  # 0.0..1.0
        # current=1.0; cut=0.0; 11 个事件 → 11.0
        self.assertEqual(fc.compute_fps(events, arrival=True), 11.0)


# ---------------------------------------------------------------------------
# 5. 进程名 / 前台窗口分类 / 权限线索 / 命令构造 / 路径解析
# ---------------------------------------------------------------------------

class TestClassify(_Base):
    def test_proc_key(self):
        self.assertEqual(fc._proc_key(r"C:\Games\My Game\Game.EXE"), "game")
        self.assertEqual(fc._proc_key("Game.exe"), "game")
        self.assertEqual(fc._proc_key("  Game  "), "game")
        self.assertEqual(fc._proc_key(""), "")
        self.assertEqual(fc._proc_key(None), "")
        self.assertEqual(fc._proc_key('"C:\\a b\\x.exe"'), "x")

    def test_fullscreen_game_is_strong(self):
        cand = fc.classify_foreground(game_info(pid=4242, exe="Game.exe"))
        self.assertEqual(cand, {"pid": 4242, "exe": "Game.exe", "strong": True,
                                "whitelisted": False, "hwnd": 100})

    def test_borderless_by_area(self):
        info = game_info(pid=1, exe="Game.exe", fullscreen=False, area_ratio=0.95)
        cand = fc.classify_foreground(info)
        self.assertTrue(cand["strong"])

    def test_maximized_normal_window_is_weak_candidate(self):
        info = game_info(pid=7777, exe="MyEditor.exe", fullscreen=False,
                         maximized=True, area_ratio=0.80)
        cand = fc.classify_foreground(info)
        self.assertIsNotNone(cand)
        self.assertFalse(cand["strong"])
        self.assertFalse(cand["whitelisted"])

    def test_small_window_ignored(self):
        info = game_info(pid=1, exe="MyEditor.exe", fullscreen=False,
                         maximized=False, area_ratio=0.10)
        self.assertIsNone(fc.classify_foreground(info))

    def test_excluded_desktop_processes(self):
        for exe in ("explorer.exe", "msedge.exe", "chrome.exe", "firefox.exe",
                    "Code.exe", "Discord.exe", "Spotify.exe", "vlc.exe",
                    "WeChat.exe", "QQ.exe", "telegram.exe", "steam.exe",
                    "msedgewebview2.exe", "DeepLink.exe", "DeepLink Helper.exe"):
            info = game_info(pid=10, exe=exe, fullscreen=True)
            self.assertIsNone(fc.classify_foreground(info), exe)

    def test_own_pid_ignored(self):
        info = game_info(pid=55, exe="Game.exe", fullscreen=True)
        self.assertIsNone(fc.classify_foreground(info, own_pid=55))

    def test_whitelist_makes_small_window_strong(self):
        info = game_info(pid=88, exe="MyIndie.exe", fullscreen=False,
                         maximized=False, area_ratio=0.05)
        self.assertIsNone(fc.classify_foreground(info))
        cand = fc.classify_foreground(info, extra_games={"myindie"})
        self.assertIsNotNone(cand)
        self.assertTrue(cand["strong"])
        self.assertTrue(cand["whitelisted"])

    def test_protected_process_without_name(self):
        info = game_info(pid=42, exe=None, fullscreen=True)
        cand = fc.classify_foreground(info)
        self.assertIsNotNone(cand)
        self.assertTrue(cand["strong"])
        self.assertIsNone(cand["exe"])
        # 非全屏且读不到进程名 → 不当作游戏
        info = game_info(pid=42, exe=None, fullscreen=False, maximized=True,
                         area_ratio=0.85)
        self.assertIsNone(fc.classify_foreground(info))

    def test_bad_inputs(self):
        self.assertIsNone(fc.classify_foreground(None))
        self.assertIsNone(fc.classify_foreground({}))
        self.assertIsNone(fc.classify_foreground({"pid": 0, "exe": "G.exe",
                                                  "fullscreen": True}))
        self.assertIsNone(fc.classify_foreground({"pid": "abc"}))
        # area_ratio 异常不崩溃
        info = {"pid": 9, "exe": "Game.exe", "fullscreen": False,
                "maximized": False, "area_ratio": "oops", "hwnd": 1}
        self.assertIsNone(fc.classify_foreground(info))
        info["area_ratio"] = float("inf")
        self.assertIsNone(fc.classify_foreground(info))

    def test_permission_hint(self):
        warning = ("warning: PresentMon requires elevated privilege in order to "
                   "query processes that are short-running or started on another "
                   "account")
        self.assertFalse(fc._permission_hint([]))
        self.assertFalse(fc._permission_hint([warning]))
        self.assertFalse(fc._permission_hint([warning, ""]))
        self.assertTrue(fc._permission_hint([warning, "Error: access denied"]))
        self.assertTrue(fc._permission_hint(["failed to start trace session"]))
        self.assertTrue(fc._permission_hint(["0x80070005"]))
        self.assertTrue(fc._permission_hint(["permission denied"]))
        self.assertFalse(fc._permission_hint(["some unrelated error"]))


class TestCommandAndPaths(_Base):
    def _vendor_exe(self):
        return os.path.join(ROOT, "vendor", "presentmon", "PresentMon-2.6.1-x64.exe")

    def test_build_command_pid_mode(self):
        c = fc.FpsCollector(use_mutex=False, command_prefix=["python", "fake.py"],
                            session_name="DeepLinkFPS")
        try:
            cmd = c._build_command("ignored.exe", 4242)
        finally:
            c.close()
        self.assertEqual(cmd[:2], ["python", "fake.py"])
        self.assertEqual(cmd[2:6], ["--output_stdout", "--no_console_stats",
                                    "--no_track_gpu", "--no_track_input"])
        self.assertIn("--no_track_display", cmd)
        self.assertEqual(cmd[cmd.index("--process_id") + 1], "4242")
        self.assertEqual(cmd[cmd.index("--session_name") + 1], "DeepLinkFPS")
        self.assertIn("--stop_existing_session", cmd)
        self.assertNotIn("--process_name", cmd)
        self.assertNotIn("--qpc_time_ms", cmd)
        self.assertNotIn("--v1_metrics", cmd)

    def test_build_command_name_mode(self):
        c = fc.FpsCollector(use_mutex=False, command_prefix=["fake"],
                            session_name="S1")
        try:
            cmd = c._build_command("ignored.exe", 4242, target_mode="name",
                                   game_exe="My Game.exe")
        finally:
            c.close()
        self.assertEqual(cmd[cmd.index("--process_name") + 1], "My Game.exe")
        self.assertNotIn("--process_id", cmd)
        self.assertEqual(cmd[cmd.index("--session_name") + 1], "S1")

    def test_build_command_direct_exe(self):
        c = fc.FpsCollector(use_mutex=False, session_name="S")
        try:
            cmd = c._build_command(r"C:\vendor\PresentMon.exe", 7)
        finally:
            c.close()
        self.assertEqual(cmd[0], r"C:\vendor\PresentMon.exe")
        self.assertEqual(cmd[cmd.index("--process_id") + 1], "7")

    def test_resolve_explicit_and_env(self):
        self.assertIsNone(fc.resolve_presentmon_executable(
            os.path.join(ROOT, "no-such-presentmon.exe")))
        vendor = self._vendor_exe()
        if not os.path.isfile(vendor):
            self.skipTest("vendor/presentmon 不存在")
        self.assertEqual(str(fc.resolve_presentmon_executable(vendor)), vendor)
        os.environ["DEEPLINK_PRESENTMON_PATH"] = vendor
        self.assertEqual(str(fc.resolve_presentmon_executable()), vendor)
        os.environ["DEEPLINK_PRESENTMON_PATH"] = os.path.join(ROOT, "nope.exe")
        self.assertIsNone(fc.resolve_presentmon_executable())

    def test_resolve_default_repo_vendor(self):
        vendor = self._vendor_exe()
        if not os.path.isfile(vendor):
            self.skipTest("vendor/presentmon 不存在")
        found = fc.resolve_presentmon_executable()
        self.assertIsNotNone(found)
        self.assertEqual(str(found), vendor)
        self.assertEqual(found.name, fc.PRESENTMON_EXE_NAME)


# ---------------------------------------------------------------------------
# 6. 状态机（假时钟 + 假前台 + 假 PresentMon，不启动真实进程）
# ---------------------------------------------------------------------------

class TestStateMachine(_StateBase):
    def test_no_game_is_idle_without_process(self):
        h = self.make()
        assert_sample(self, h.snapshot(), "no_game")
        h.tick()
        assert_sample(self, h.snapshot(), "no_game")
        self.assertEqual(h.popen.calls, [])
        self.assertEqual(h.sessions, [])
        # 普通小窗口不触发采集
        h.fg.info = game_info(pid=1, exe="notepad.exe", fullscreen=False,
                              maximized=False, area_ratio=0.1)
        h.tick()
        self.assertEqual(h.popen.calls, [])
        assert_sample(self, h.snapshot(), "no_game")

    def test_game_start_probing_running_and_close(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        stream = GatedStream([pm_frames("Game.exe", 4242)])
        h.popen.factory = lambda cmd, kw: FakeProc(stream)
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "probing")
        self.assertEqual(s["game"], "Game.exe")
        self.assertIsNone(s["fps"])

        self.assertEqual(len(h.popen.calls), 1)
        cmd, kw = h.popen.calls[0]
        self.assertEqual(cmd[0], "fake-presentmon")
        for flag in ("--output_stdout", "--no_console_stats", "--no_track_gpu",
                     "--no_track_input", "--no_track_display",
                     "--stop_existing_session"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--process_id") + 1], "4242")
        self.assertEqual(cmd[cmd.index("--session_name") + 1], "DeepLinkFPS")
        self.assertNotIn("--process_name", cmd)
        self.assertEqual(kw["stdout"], subprocess.PIPE)
        self.assertEqual(kw["stderr"], subprocess.STDOUT)
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["creationflags"], fc._CREATE_NO_WINDOW)
        if sys.platform == "win32":
            self.assertEqual(kw["creationflags"], 0x08000000)

        stream.release()  # 模拟约 1 秒后 PresentMon 才输出帧
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        h.clock.t = 1.05
        s = h.snapshot()
        assert_sample(self, s, "running")
        self.assertEqual(s["fps"], 60.0)
        self.assertEqual(s["game"], "Game.exe")
        self.assertEqual(h.sessions, [])

        proc = h.popen.procs[0]
        h.close()
        self.assertTrue(proc.terminated)
        self.assertEqual(h.sessions, ["DeepLinkFPS"])
        assert_sample(self, h.snapshot(), "no_game")
        h.close()  # 幂等，不抛异常

    def test_alt_tab_keeps_game_then_expires(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.popen.factory = lambda cmd, kw: FakeProc(
            FakeStream([pm_frames("Game.exe", 4242)]))
        h.tick()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        proc = h.popen.procs[0]

        # 切到手机/桌面（前台无候选窗口）：hold 内仍保留游戏与 FPS
        h.fg.info = None
        h.clock.t = 2.0
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "running")
        self.assertEqual(s["game"], "Game.exe")
        self.assertEqual(s["fps"], 60.0)
        self.assertFalse(proc.terminated)

        # 仍在 hold 内，但帧已 stale → blocked（不显示旧 FPS，但仍保留游戏名）
        h.clock.t = 3.0
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "blocked")
        self.assertEqual(s["detail"], "no_recent_frames")
        self.assertEqual(s["game"], "Game.exe")
        self.assertIsNone(s["fps"])
        self.assertFalse(proc.terminated)
        self.assertEqual(h.sessions, [])

        # 超过 hold → 真正无游戏，终止子进程并清理 ETW 会话
        h.clock.t = 10.5
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "no_game")
        self.assertIsNone(s["game"])
        self.assertTrue(proc.terminated)
        self.assertEqual(h.sessions, ["DeepLinkFPS"])

    def test_game_switch_replaces_target_and_fps(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        stream1 = GatedStream([pm_frames("Game.exe", 4242)])
        h.popen.factory = lambda cmd, kw: FakeProc(stream1)
        h.tick()
        stream1.release()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        h.clock.t = 1.05
        self.assertEqual(h.snapshot()["fps"], 60.0)
        proc1 = h.popen.procs[0]

        # 切到另一个全屏游戏（30fps）
        h.fg.info = game_info(pid=5151, exe="Game2.exe")
        stream2 = GatedStream([pm_frames("Game2.exe", 5151, count=31, fps=30.0)])
        h.popen.factory = lambda cmd, kw: FakeProc(stream2)
        h.clock.t = 1.2
        h.tick()

        self.assertEqual(len(h.popen.calls), 2)
        cmd2 = h.popen.calls[1][0]
        self.assertEqual(cmd2[cmd2.index("--process_id") + 1], "5151")
        self.assertTrue(proc1.terminated)
        self.assertEqual(h.sessions, [])  # 游戏间切换不清理会话，新进程会接管
        self.assertEqual(h.popen.procs[1].terminated, False)

        s = h.snapshot()
        assert_sample(self, s, "probing")
        self.assertEqual(s["game"], "Game2.exe")
        self.assertIsNone(s["fps"])

        stream2.release()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 31))
        h.clock.t = 1.25
        s = h.snapshot()
        assert_sample(self, s, "running")
        self.assertEqual(s["fps"], 30.0)
        self.assertEqual(s["game"], "Game2.exe")

    def test_maximized_normal_window_does_not_start_collection(self):
        """普通最大化窗口不再拉起 PresentMon（避免编辑器/Electron 等误报 FPS）。"""
        h = self.make(probe_seconds=2.0)
        h.fg.info = game_info(pid=7777, exe="MyEditor.exe", fullscreen=False,
                              maximized=True, area_ratio=0.8, hwnd=200)
        h.popen.factory = lambda cmd, kw: FakeProc(FakeStream([]))
        for t in (0.0, 0.5, 2.1, 2.2, 122.5):
            h.clock.t = t
            h.tick()
            self.assertEqual(h.popen.calls, [])
            s = h.snapshot()
            assert_sample(self, s, "no_game")
            self.assertIsNone(s["game"])
        self.assertEqual(h.sessions, [])

    def test_fullscreen_deepseek_harness_is_excluded(self):
        h = self.make(probe_seconds=2.0)
        h.fg.info = game_info(pid=5555, exe="DeepSeek Harness.exe",
                              fullscreen=True)
        h.tick()
        self.assertEqual(h.popen.calls, [])
        assert_sample(self, h.snapshot(), "no_game")

    def test_strong_candidate_no_frames_reports_blocked(self):
        h = self.make(probe_seconds=1000.0, blocked_after=3.5)
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.popen.factory = lambda cmd, kw: FakeProc(FakeStream([]))
        h.tick()
        assert_sample(self, h.snapshot(), "probing")
        proc = h.popen.procs[0]

        h.clock.t = 2.0
        h.tick()
        assert_sample(self, h.snapshot(), "probing")

        h.clock.t = 4.0
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "blocked")
        self.assertEqual(s["detail"], "no_frames")
        self.assertEqual(s["game"], "Game.exe")
        self.assertIsNone(s["fps"])
        self.assertFalse(proc.terminated)  # 仍保留进程等待出帧
        self.assertEqual(h.sessions, [])

    def test_pid_target_falls_back_to_process_name(self):
        h = self.make()  # probe_seconds=2.2
        h.fg.info = game_info(pid=4242, exe="Game.exe")

        def factory(cmd, kw):
            if "--process_name" in cmd:
                return FakeProc(FakeStream([pm_frames("Game.exe", 5555)]))
            return FakeProc(FakeStream([]))

        h.popen.factory = factory
        h.tick()
        p1 = h.popen.procs[0]
        self.assertIn("--process_id", h.popen.calls[0][0])
        h.clock.t = 0.5
        h.tick()
        assert_sample(self, h.snapshot(), "probing")

        h.clock.t = 2.3
        h.tick()
        self.assertEqual(len(h.popen.calls), 2)
        cmd2 = h.popen.calls[1][0]
        self.assertIn("--process_name", cmd2)
        self.assertEqual(cmd2[cmd2.index("--process_name") + 1], "Game.exe")
        self.assertNotIn("--process_id", cmd2)
        self.assertTrue(p1.terminated)
        self.assertEqual(h.sessions, [])

        # 按名称匹配到不同 PID（5555）的呈现进程也接受
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        h.clock.t = 2.35
        s = h.snapshot()
        assert_sample(self, s, "running")
        self.assertEqual(s["fps"], 60.0)
        self.assertEqual(s["game"], "Game.exe")

    def test_permission_denied_reports_blocked(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.popen.factory = lambda cmd, kw: FakeProc(
            FakeStream([b"failed to start trace session (access denied)\n"]))
        h.tick()
        proc = h.popen.procs[0]
        self.assertTrue(wait_until(
            lambda: any("access denied" in x for x in h.collector._stderr_tail)))
        proc.returncode = 1
        h.clock.t = 0.2
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "blocked")
        self.assertEqual(s["detail"], "permission_denied")
        self.assertEqual(s["game"], "Game.exe")
        self.assertEqual(h.sessions, ["DeepLinkFPS"])
        self.assertEqual(h.collector._target["retry_at"] > h.clock.t, True)

    def test_warning_only_exit_falls_back_to_name_not_blocked(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        calls = {"n": 0}

        def factory(cmd, kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeProc(FakeStream([
                    b"warning: PresentMon requires elevated privilege in order "
                    b"to query processes that are short-running or started on "
                    b"another account\n"]))
            return FakeProc(FakeStream([]))

        h.popen.factory = factory
        h.tick()
        proc1 = h.popen.procs[0]
        self.assertTrue(wait_until(
            lambda: any("requires elevated privilege" in x
                        for x in h.collector._stderr_tail)))
        proc1.returncode = 1
        h.clock.t = 0.2
        h.tick()  # 警告不算权限失败 → 改用 --process_name 立即重试
        s = h.snapshot()
        assert_sample(self, s, "probing")
        self.assertEqual(h.collector._exit_detail, None)

        h.clock.t = 0.3
        h.tick()
        self.assertEqual(len(h.popen.calls), 2)
        cmd2 = h.popen.calls[1][0]
        self.assertEqual(cmd2[cmd2.index("--process_name") + 1], "Game.exe")
        assert_sample(self, h.snapshot(), "probing")

    def test_stale_frames_report_blocked(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.popen.factory = lambda cmd, kw: FakeProc(
            FakeStream([pm_frames("Game.exe", 4242)]))
        h.tick()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        h.clock.t = 1.05
        assert_sample(self, h.snapshot(), "running")

        h.clock.t = 3.7  # 距最后一行 3.7s > stale_after 2.5s
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "blocked")
        self.assertEqual(s["detail"], "no_recent_frames")
        self.assertEqual(s["game"], "Game.exe")
        self.assertIsNone(s["fps"])

    def test_target_process_exit_cleans_up(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.popen.factory = lambda cmd, kw: FakeProc(
            FakeStream([pm_frames("Game.exe", 4242)]))
        h.tick()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        h.clock.t = 1.05
        assert_sample(self, h.snapshot(), "running")
        proc = h.popen.procs[0]

        h.alive[4242] = False
        h.clock.t = 1.2
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "no_game")
        self.assertIsNone(s["game"])
        self.assertTrue(proc.terminated)
        self.assertEqual(h.sessions, ["DeepLinkFPS"])

    def test_presentmon_exit_after_frames_reports_blocked_then_retries(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        calls = {"n": 0}

        def factory(cmd, kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeProc(FakeStream([pm_frames("Game.exe", 4242)]))
            return FakeProc(FakeStream([]))

        h.popen.factory = factory
        h.tick()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        h.clock.t = 1.05
        assert_sample(self, h.snapshot(), "running")
        proc1 = h.popen.procs[0]

        proc1.returncode = 1  # PresentMon 异常退出
        h.clock.t = 1.2
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "blocked")
        self.assertEqual(s["detail"], "presentmon_exited")
        self.assertEqual(s["game"], "Game.exe")
        self.assertEqual(h.sessions, ["DeepLinkFPS"])

        # 退避期内不重启；退避结束后重新拉起（仍探测同一游戏）
        h.clock.t = 6.0
        h.tick()
        self.assertEqual(len(h.popen.calls), 1)
        assert_sample(self, h.snapshot(), "blocked")

        h.clock.t = 11.5  # 退避 = retry_base * 2^1 = 10s
        h.tick()
        self.assertEqual(len(h.popen.calls), 2)
        s = h.snapshot()
        assert_sample(self, s, "probing")
        self.assertEqual(s["game"], "Game.exe")

    def test_presentmon_missing_reports_error(self):
        missing = os.path.join(ROOT, "vendor", "presentmon", "no-such-pm.exe")
        h = self.make(command_prefix=None, executable=missing)
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "error")
        self.assertEqual(s["detail"], "presentmon_missing")
        self.assertEqual(s["game"], "Game.exe")
        self.assertEqual(h.popen.calls, [])
        # 重试间隔内不反复尝试
        h.clock.t = 0.5
        h.tick()
        self.assertEqual(h.popen.calls, [])
        assert_sample(self, h.snapshot(), "error")

    def test_spawn_failure_reports_error(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.popen.error = OSError("spawn boom")
        h.tick()
        s = h.snapshot()
        assert_sample(self, s, "error")
        self.assertEqual(s["detail"], "spawn_failed")
        self.assertEqual(s["game"], "Game.exe")
        self.assertEqual(len(h.popen.calls), 1)
        # 退避内不反复尝试
        h.clock.t = 0.2
        h.tick()
        self.assertEqual(len(h.popen.calls), 1)

    def test_arrival_time_fallback_when_no_time_column(self):
        h = self.make(blocked_after=10.0)
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        chunks = [b"Application,ProcessID,SwapChainAddress,PresentRuntime\n"]
        chunks += [b"Game.exe,4242,0x1,D3D11\n"] * 12
        h.popen.factory = lambda cmd, kw: FakeProc(
            FakeStream(chunks, clock=h.clock, clock_advance=0.1))
        h.tick()
        # 表头在 t=0.1 被读，12 行在 t=0.2..1.3 被读
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 12))
        h.clock.t = 1.35
        s = h.snapshot()
        assert_sample(self, s, "running")
        # 窗口 [0.35, 1.35] 内到达 0.4..1.3 共 10 帧 → 10.0fps
        self.assertEqual(s["fps"], 10.0)
        self.assertEqual(s["game"], "Game.exe")
        self.assertEqual(h.collector._timeline, "arrival")

    def test_v1_seconds_metrics_are_accepted(self):
        h = self.make()
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        lines = [HEADER_V1] + [pm_row_v1("Game.exe", 4242, i / 60.0)
                               for i in range(61)]
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        h.popen.factory = lambda cmd, kw: FakeProc(FakeStream([payload]))
        h.tick()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 61))
        h.clock.t = 1.05
        s = h.snapshot()
        assert_sample(self, s, "running")
        self.assertEqual(s["fps"], 60.0)
        self.assertEqual(h.collector._timeline, "event")

    def test_garbage_and_truncated_output_does_not_crash(self):
        h = self.make(probe_seconds=1000.0, blocked_after=1.0)
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        garbage = (b"not a header at all\n\x00\xff broken\n"
                   + (HEADER_DEFAULT + "\n").encode("utf-8")
                   + b"Game.exe,4242,short\n"
                   + b"Game.exe,4242,0x1,D3D11,1,0,0,0,0,0,0,0,0,0,0\n")
        h.popen.factory = lambda cmd, kw: FakeProc(FakeStream([garbage]))
        h.tick()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 1))
        h.clock.t = 0.5
        s = h.snapshot()
        assert_sample(self, s, "probing")  # 只有 1 帧，不足以计算 FPS
        self.assertGreaterEqual(h.collector._format_errors, 1)
        # 超时后强候选无有效帧 → blocked
        h.clock.t = 1.2
        s = h.snapshot()
        assert_sample(self, s, "blocked")
        self.assertEqual(s["detail"], "no_valid_frames")

    def test_disabled_via_env(self):
        os.environ["DEEPLINK_FPS_DISABLE"] = "1"
        h = self.make()
        h.collector.start()
        self.assertTrue(h.collector.disabled)
        self.assertIsNone(h.collector._thread)
        s = h.snapshot()
        assert_sample(self, s, "no_game")
        self.assertEqual(s["detail"], "disabled")
        self.assertEqual(h.popen.calls, [])
        h.close()

    def test_env_extra_games_whitelist_enables_windowed_game(self):
        os.environ["DEEPLINK_FPS_GAME_PROCESSES"] = " MyIndie.exe ; OtherGame "
        h = self.make(extra_games=None)
        self.assertIn("myindie", h.collector._extra_games)
        self.assertIn("othergame", h.collector._extra_games)
        h.fg.info = game_info(pid=8888, exe="MyIndie.exe", fullscreen=False,
                              maximized=False, area_ratio=0.05)
        h.popen.factory = lambda cmd, kw: FakeProc(FakeStream([]))
        h.tick()
        self.assertEqual(len(h.popen.calls), 1)
        s = h.snapshot()
        assert_sample(self, s, "probing")
        self.assertEqual(s["game"], "MyIndie.exe")
        # 白名单窗口视为强候选：探测超时后不会被当成误报放弃，而是改按进程名重试
        h.clock.t = 3.0
        h.tick()
        self.assertIsNotNone(h.collector._target)
        self.assertEqual(len(h.popen.calls), 2)
        assert_sample(self, h.snapshot(), "probing")
        self.assertEqual(h.snapshot()["game"], "MyIndie.exe")

    def test_env_hold_seconds_controls_alt_tab_grace(self):
        os.environ["DEEPLINK_FPS_HOLD_SECONDS"] = "2"
        h = self.make(hold_seconds=None)
        self.assertEqual(h.collector._hold_seconds, 2.0)
        h.fg.info = game_info(pid=4242, exe="Game.exe")
        h.popen.factory = lambda cmd, kw: FakeProc(
            FakeStream([pm_frames("Game.exe", 4242)]))
        h.tick()
        self.assertTrue(wait_until(lambda: h.collector._frames_total >= 60))
        h.fg.info = None
        h.clock.t = 1.5
        h.tick()
        assert_sample(self, h.snapshot(), "running")
        h.clock.t = 2.5  # 超过 2 秒保留期
        h.tick()
        assert_sample(self, h.snapshot(), "no_game")

    def test_start_thread_runs_and_close_stops_it(self):
        h = self.make(poll_interval=0.05)
        self.assertFalse(h.collector.disabled)
        h.collector.start()
        try:
            self.assertTrue(wait_until(
                lambda: h.collector._thread is not None
                and h.collector._thread.is_alive()))
            thread = h.collector._thread
            h.collector.start()  # 幂等
            self.assertIs(h.collector._thread, thread)
            s = h.collector.snapshot(timeout=1.0)
            assert_sample(self, s, "no_game")
            self.assertEqual(h.popen.calls, [])
        finally:
            h.collector.close()
        self.assertIsNone(h.collector._thread)
        assert_sample(self, h.snapshot(), "no_game")
        h.collector.close()

    @unittest.skipUnless(sys.platform == "win32", "命名互斥锁仅 Windows")
    def test_second_instance_is_passive_via_named_mutex(self):
        h1 = self.make(use_mutex=True)
        h2 = self.make(use_mutex=True)
        h1.collector.start()
        if h1.collector.passive:
            self.skipTest("命名互斥锁在当前环境不可用")
        h2.collector.start()
        try:
            self.assertTrue(h2.collector.passive)
            self.assertIsNone(h2.collector._thread)
            assert_sample(self, h2.snapshot(), "no_game")
            self.assertEqual(h2.popen.calls, [])
        finally:
            h2.collector.close()
        # h1 仍持有互斥锁：新实例仍是备用的
        h3 = self.make(use_mutex=True)
        h3.collector.start()
        try:
            self.assertTrue(h3.collector.passive)
            self.assertIsNone(h3.collector._thread)
        finally:
            h3.collector.close()
        # h1 释放后，新实例可成为主实例并启动轮询线程
        h1.collector.close()
        h4 = self.make(use_mutex=True)
        h4.collector.start()
        try:
            self.assertFalse(h4.collector.passive)
            self.assertTrue(wait_until(
                lambda: h4.collector._thread is not None
                and h4.collector._thread.is_alive()))
        finally:
            h4.collector.close()


# ---------------------------------------------------------------------------
# 7. 子进程终止降级（terminate 超时 → kill）
# ---------------------------------------------------------------------------

class StubbornProc:
    def __init__(self):
        self.stdout = None
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.wait_calls = 0
        self.kill_calls = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True  # 故意不退出

    def kill(self):
        self.kill_calls += 1
        self.killed = True
        self.returncode = 9

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self.returncode is None:
            raise subprocess.TimeoutExpired(cmd="stubborn", timeout=timeout)
        return self.returncode


class TestProcessTermination(_Base):
    def test_terminate_then_kill(self):
        c = fc.FpsCollector(use_mutex=False, command_prefix=["fake"],
                            foreground_provider=lambda: None)
        try:
            proc = StubbornProc()
            c._terminate_proc(proc)
            self.assertTrue(proc.terminated)
            self.assertTrue(proc.killed)
            self.assertEqual(proc.kill_calls, 1)
            self.assertEqual(proc.wait_calls, 2)
            self.assertEqual(proc.returncode, 9)
        finally:
            c.close()

    def test_already_exited_not_terminated(self):
        c = fc.FpsCollector(use_mutex=False, command_prefix=["fake"],
                            foreground_provider=lambda: None)
        try:
            proc = FakeProc(returncode=0)
            c._terminate_proc(proc)
            self.assertFalse(proc.terminated)
            self.assertFalse(proc.killed)
        finally:
            c.close()


# ---------------------------------------------------------------------------
# 8. 与 sensor_helper / status_worker 的集成（不启动真实采集器）
# ---------------------------------------------------------------------------

class _FakeStatusCollector:
    def snapshot(self):
        return {"ts": 123.0, "cpu": 10.0, "gpu": 20.0}

    def sensors(self):
        return {
            "tempSources": [{"id": "cpu", "name": "CPU", "value": 55}],
            "fanSources": [{"id": "fan1", "name": "Fan", "value": 900}],
            "acpiOk": True,
            "current": {"a": 1},
        }


class _FakeFps:
    def __init__(self, sample=None, boom=False):
        self.sample = sample
        self.boom = boom

    def snapshot(self):
        if self.boom:
            raise RuntimeError("fps snapshot boom")
        return self.sample


class TestHelperIntegration(_Base):
    def test_build_payload_without_fps_adds_no_game_sample(self):
        payload = sensor_helper._build_payload(_FakeStatusCollector())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"]["ts"], 123.0)
        self.assertEqual(payload["status"]["cpu"], 10.0)
        assert_sample(self, payload["status"]["fps"], "no_game")
        # 旧字段保持兼容
        self.assertEqual(payload["fans"],
                         [{"id": "fan1", "name": "Fan", "rpm": 900}])
        self.assertEqual(payload["temps"],
                         [{"id": "cpu", "name": "CPU", "value": 55}])
        self.assertTrue(payload["sensors"]["acpiOk"])
        self.assertEqual(payload["sensors"]["current"], {"a": 1})

    def test_build_payload_keeps_running_fps(self):
        sample = fc.make_sample("running", fps=59.9, game="Game.exe")
        payload = sensor_helper._build_payload(_FakeStatusCollector(),
                                               _FakeFps(sample))
        assert_sample(self, payload["status"]["fps"], "running")
        self.assertEqual(payload["status"]["fps"]["fps"], 59.9)
        self.assertEqual(payload["status"]["fps"]["game"], "Game.exe")

    def test_build_payload_survives_fps_exception(self):
        payload = sensor_helper._build_payload(_FakeStatusCollector(),
                                               _FakeFps(boom=True))
        self.assertTrue(payload["ok"])
        assert_sample(self, payload["status"]["fps"], "no_game")
        self.assertEqual(payload["status"]["ts"], 123.0)

    def test_build_payload_non_dict_snapshot_tolerated(self):
        class BrokenCollector:
            def snapshot(self):
                return None

            def sensors(self):
                return {}

        payload = sensor_helper._build_payload(BrokenCollector(), None)
        self.assertTrue(payload["ok"])
        assert_sample(self, payload["status"]["fps"], "no_game")

    def test_fps_payload_with_working_and_broken_collector(self):
        self.assertEqual(sensor_helper._fps_payload(None),
                         fc.default_sample())
        sample = fc.make_sample("blocked", game="G", detail="permission_denied")
        self.assertEqual(sensor_helper._fps_payload(_FakeFps(sample)), sample)
        self.assertEqual(sensor_helper._fps_payload(_FakeFps(boom=True)),
                         fc.default_sample())
        self.assertEqual(sensor_helper._fps_payload(_FakeFps(sample=None)),
                         fc.default_sample())

    def test_status_worker_attach_fps(self):
        snap = {"ts": 5.0, "cpu": 1.0}
        out = status_worker._attach_fps(snap, None)
        assert_sample(self, out["fps"], "no_game")
        self.assertEqual(out["ts"], 5.0)
        self.assertEqual(snap, {"ts": 5.0, "cpu": 1.0})  # 不改原对象
        self.assertNotIn("fps", snap)

        sample = fc.make_sample("running", fps=120.0, game="Game.exe")
        out = status_worker._attach_fps(snap, _FakeFps(sample))
        assert_sample(self, out["fps"], "running")
        self.assertEqual(out["fps"]["fps"], 120.0)

        out = status_worker._attach_fps(snap, _FakeFps(boom=True))
        assert_sample(self, out["fps"], "no_game")
        out = status_worker._attach_fps(None, None)
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
