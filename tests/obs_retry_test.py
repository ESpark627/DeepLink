# -*- coding: utf-8 -*-
"""CamHub OBS 虚拟摄像头重试单元测试（不连接真实 OBS，用假 pyvirtualcam 注入）。

验证：
1. 启动失败后关闭句柄并记录退避，不会永久放弃；
2. 发送失败后释放旧句柄，下一次可重建；
3. 在退避时间生效前不会重复尝试；
4. 分辨率变化时先关旧输出、稍后按新尺寸重开；
5. 切换控制对象且新对象已有视频轨时，重置 OBS 重试时间。
"""
import sys
import time
import types
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.cam import CamHub  # noqa: E402


class FakeImage:
    def __init__(self, width, height):
        self.width = width
        self.height = height
        self._arr = np.zeros((height, width, 3), dtype=np.uint8)

    def __array__(self, dtype=None):
        if dtype is None:
            return self._arr
        return self._arr.astype(dtype)


class FakeCamera:
    open_attempts = 0
    fail_open = 0
    fail_send = 0
    created = []
    closed = 0

    @classmethod
    def reset(cls):
        cls.open_attempts = 0
        cls.fail_open = 0
        cls.fail_send = 0
        cls.created = []
        cls.closed = 0

    def __init__(self, width, height, fps, backend, print_fps):
        FakeCamera.open_attempts += 1
        if FakeCamera.fail_open > 0:
            FakeCamera.fail_open -= 1
            raise RuntimeError("'obs' backend: virtual camera output could not be started")
        self.width = width
        self.height = height
        self.sent = 0
        FakeCamera.created.append((width, height, fps, backend, print_fps))

    def send(self, arr):
        if FakeCamera.fail_send > 0:
            FakeCamera.fail_send -= 1
            raise OSError("simulated virtual camera send failure")
        assert arr.shape[2] == 3 and arr.dtype == np.uint8
        self.sent += 1

    def close(self):
        FakeCamera.closed += 1


fake_mod = types.ModuleType("pyvirtualcam")
fake_mod.Camera = FakeCamera
sys.modules["pyvirtualcam"] = fake_mod

passed = 0


def check(name, cond, detail=""):
    global passed
    if not cond:
        raise AssertionError(f"{name}: {detail}")
    passed += 1
    print(f"PASS {name}", flush=True)


def new_hub():
    hub = CamHub()
    hub._obs_checked = True
    return hub


def test_open_failure_then_retry():
    FakeCamera.reset()
    FakeCamera.fail_open = 1
    hub = new_hub()
    img = FakeImage(64, 48)
    hub._maybe_vcam(img)
    check("open-fail-no-vcam", hub._vcam is None and not hub.obs_ok)
    check("open-fail-count", hub._obs_failures == 1, str(hub._obs_failures))
    check("open-fail-future-retry", hub._obs_retry_at > time.monotonic())
    hub._obs_retry_at = 0.0
    hub._maybe_vcam(img)
    check("open-retry-success", hub.obs_ok and hub._vcam is not None)
    check("open-retry-clears-failures", hub._obs_failures == 0 and hub._obs_logged_failure is False)
    check("open-retry-size", FakeCamera.created[-1][:2] == (64, 48), str(FakeCamera.created))


def test_retry_is_not_immediate():
    FakeCamera.reset()
    FakeCamera.fail_open = 1
    hub = new_hub()
    img = FakeImage(64, 48)
    hub._maybe_vcam(img)
    attempts = FakeCamera.open_attempts
    hub._obs_retry_at = time.monotonic() + 60
    hub._maybe_vcam(img)
    check("retry-backoff-blocks", FakeCamera.open_attempts == attempts,
          f"{FakeCamera.open_attempts} != {attempts}")


def test_send_failure_releases_and_retries():
    FakeCamera.reset()
    FakeCamera.fail_send = 1
    hub = new_hub()
    img = FakeImage(32, 24)
    hub._maybe_vcam(img)
    check("send-fail-releases", hub._vcam is None and FakeCamera.closed == 1)
    check("send-fail-obstacles", not hub.obs_ok and hub._obs_failures == 1)
    hub._obs_retry_at = 0.0
    hub._maybe_vcam(img)
    check("send-retry-success", hub.obs_ok and FakeCamera.open_attempts == 2,
          f"attempts={FakeCamera.open_attempts}")


def test_resize_reopens_after_delay():
    FakeCamera.reset()
    hub = new_hub()
    hub._maybe_vcam(FakeImage(64, 48))
    check("resize-initial", hub.obs_ok and hub._vcam.width == 64)
    hub._maybe_vcam(FakeImage(32, 24))
    check("resize-closes-old", hub._vcam is None and FakeCamera.closed == 1 and not hub.obs_ok)
    check("resize-delays", hub._obs_retry_at > time.monotonic())
    hub._maybe_vcam(FakeImage(32, 24))
    check("resize-still-delayed", FakeCamera.open_attempts == 1,
          f"attempts={FakeCamera.open_attempts}")
    hub._obs_retry_at = 0.0
    hub._maybe_vcam(FakeImage(32, 24))
    check("resize-reopens", hub.obs_ok and hub._vcam.width == 32 and hub._vcam.height == 24,
          str((hub._vcam.width, hub._vcam.height)) if hub._vcam else "no vcam")


def test_target_switch_resets_retry():
    hub = new_hub()
    hub._target = "dev-old"
    hub._sources["dev-new"] = object()
    hub._obs_failures = 2
    hub._obs_logged_failure = True
    hub._obs_retry_at = time.monotonic() + 60
    hub.set_target("dev-new")
    check("target-switch-resets-retry", hub._obs_retry_at == 0.0 and hub._target == "dev-new",
          f"retry_at={hub._obs_retry_at}")


def main():
    tests = [
        test_open_failure_then_retry,
        test_retry_is_not_immediate,
        test_send_failure_releases_and_retries,
        test_resize_reopens_after_delay,
        test_target_switch_resets_retry,
    ]
    for fn in tests:
        try:
            fn()
        except Exception as e:
            print(f"FAIL {fn.__name__}: {e}", flush=True)
            return 1
    print(f"PASS {passed} checks / 0 failed", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
