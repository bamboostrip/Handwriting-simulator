"""后台 worker 生命周期回归（PySide6 退出不崩溃、协作取消、测试隔离）。

背景：PySide6 下解释器退出时若仍在运行 QThread 被析构，Qt 会 qFatal；
旧实现没有在关闭窗口时取消/等待渲染线程，且更新检查无法在 1.5s 自动启动后安全退出。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

_SRC = str(Path(__file__).resolve().parents[1] / "src")
_ROOT = str(Path(__file__).resolve().parents[1])


def _run_subprocess(tmp_path: Path, script: str, timeout: float = 20.0):
    """在隔离进程中运行脚本，返回 (returncode, stdout, stderr, elapsed)。"""
    script_path = tmp_path / "scenario.py"
    script_path.write_text(script, encoding="utf-8")
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONUNBUFFERED"] = "1"
    env["HWS_TEST_CFG"] = str(tmp_path / "cfg")
    env["HWS_TEST_OUT"] = str(tmp_path / "out")
    env["HWS_CANCEL_MARKER"] = str(tmp_path / "cancel.txt")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (_SRC, existing) if p)
    start = time.monotonic()
    result = subprocess.run(
        [sys.executable, str(script_path)],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return result, time.monotonic() - start


def test_conftest_isolates_startup_update_check() -> None:
    """测试会话默认不启用真实启动更新检查（conftest 补丁生效）。"""
    import handwritesim.gui.main_window as mw

    assert mw.is_auto_check_enabled() is False


_UPDATE_CHECK_EXIT_SCRIPT = r"""
import os
import sys
import time

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication

QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(
    QSettings.Format.IniFormat, QSettings.Scope.UserScope, os.environ["HWS_TEST_CFG"]
)

import handwritesim.gui.about_dialog as about
import handwritesim.gui.main_window as mw

started = []


def slow_check(*args, **kwargs):
    # 模拟被阻塞的网络请求，无法响应 Qt 中断
    started.append(True)
    time.sleep(30)
    return None


about.check_for_updates = slow_check
mw.is_auto_check_enabled = lambda: True

app = QApplication(["worker-exit-test"])
win = mw.MainWindow(out_dir=os.environ["HWS_TEST_OUT"])
win.show()


def poll():
    if started:
        win.close()
        return
    QTimer.singleShot(10, poll)


QTimer.singleShot(0, poll)
rc = app.exec()
print(f"started={bool(started)} rc={rc}", flush=True)
sys.exit(rc)
"""


def test_exit_cleanly_when_startup_update_check_still_running(tmp_path: Path) -> None:
    """启动更新检查阻塞中关窗：进程必须正常退出（退出码 0）而非析构运行中线程。"""
    result, elapsed = _run_subprocess(tmp_path, _UPDATE_CHECK_EXIT_SCRIPT)
    assert result.returncode == 0, (
        f"退出码 {result.returncode}（elapsed={elapsed:.2f}s）\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "started=True rc=0" in result.stdout, result.stdout + result.stderr
    assert elapsed < 10.0, f"阻塞中的更新检查不应拖住退出：{elapsed:.2f}s"


_STUCK_RENDER_EXIT_SCRIPT = r"""
import os
import sys
import time

from PySide6.QtCore import QSettings, QThread, QTimer
from PySide6.QtWidgets import QApplication

QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(
    QSettings.Format.IniFormat, QSettings.Scope.UserScope, os.environ["HWS_TEST_CFG"]
)

import handwritesim.gui.main_window as mw

mw.is_auto_check_enabled = lambda: False
mw._WORKER_SHUTDOWN_TIMEOUT_MS = 600


class StuckWorker(QThread):
    def cancel(self):
        with open(os.environ["HWS_CANCEL_MARKER"], "w", encoding="utf-8") as f:
            f.write("cancelled")

    def run(self):
        time.sleep(30)


app = QApplication(["worker-stuck-test"])
win = mw.MainWindow(out_dir=os.environ["HWS_TEST_OUT"])
win.show()
worker = StuckWorker()
win._worker = worker
worker.start()
QTimer.singleShot(50, win.close)
rc = app.exec()
sys.exit(rc)
"""


def test_bounded_shutdown_when_render_thread_ignores_cancel(tmp_path: Path) -> None:
    """渲染线程不响应取消时：先 cancel，等待宽限后兜底快速退出且退出码为 0。"""
    result, elapsed = _run_subprocess(tmp_path, _STUCK_RENDER_EXIT_SCRIPT)
    assert result.returncode == 0, (
        f"退出码 {result.returncode}（elapsed={elapsed:.2f}s）\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert (tmp_path / "cancel.txt").exists(), "closeEvent 应先调用 worker.cancel()"
    assert elapsed < 8.0, f"不应无限等待卡死线程：{elapsed:.2f}s"


def test_render_worker_cancel_between_pages(monkeypatch) -> None:
    """RenderWorker 收到取消后应在页间停止，不发送预览/成功/失败信号。"""
    from PySide6.QtWidgets import QApplication

    from handwritesim.core.models import HandwritingParams
    import handwritesim.gui.workers as workers_mod

    _app = QApplication.instance() or QApplication([])
    started = threading.Event()

    class FakeEngine:
        def __init__(self, seed=None) -> None:
            pass

        def generate(self, params):
            for _ in range(5):
                started.set()
                time.sleep(0.03)
                yield Image.new("RGB", (8, 8), "white")

    monkeypatch.setattr(workers_mod, "HandwritingEngine", FakeEngine)
    worker = workers_mod.RenderWorker(HandwritingParams(), "preview")
    events: list[tuple] = []
    worker.preview_ready.connect(lambda pages: events.append(("preview", len(pages))))
    worker.succeeded.connect(lambda files: events.append(("succeeded", files)))
    worker.failed.connect(lambda msg: events.append(("failed", msg)))
    worker.start()
    assert started.wait(2.0), "渲染未启动"
    worker.cancel()
    assert worker.wait(2000), "RenderWorker 未在取消后及时退出"
    assert events == [], f"取消后不应发出任何终态信号：{events}"


def test_check_update_worker_cancel_suppresses_result(monkeypatch) -> None:
    """CheckUpdateWorker.cancel() 会置位取消事件并阻止结果回传。"""
    from PySide6.QtWidgets import QApplication

    import handwritesim.gui.about_dialog as about

    _app = QApplication.instance() or QApplication([])
    seen: list[object] = []

    def fake_check(*args, cancel_event=None, **kwargs):
        assert cancel_event is not None
        seen.append(cancel_event)
        cancel_event.wait(5.0)
        return None

    monkeypatch.setattr(about, "check_for_updates", fake_check)
    worker = about.CheckUpdateWorker("0.0.0")
    emitted: list[object] = []
    worker.finished.connect(emitted.append)
    worker.start()
    worker.cancel()
    assert worker.wait(2000), "更新检查线程未在取消后及时退出"
    assert seen and seen[0].is_set()
    assert emitted == []


def test_dialogs_cancel_workers_on_close_and_buttons() -> None:
    """关于/更新对话框的 X 关闭、取消、确定路径都会取消己方 worker。"""
    from PySide6.QtWidgets import QApplication

    import handwritesim.gui.about_dialog as about
    import handwritesim.gui.update_dialog as update_dialog
    from handwritesim.core.updater import UpdateInfo

    _app = QApplication.instance() or QApplication([])

    class DummyWorker:
        def __init__(self) -> None:
            self.cancelled = False

        def isRunning(self) -> bool:
            return True

        def cancel(self) -> None:
            self.cancelled = True

    for how in ("close", "reject", "accept"):
        dialog = about.AboutDialog()
        worker = DummyWorker()
        dialog._worker = worker
        getattr(dialog, how)()
        assert worker.cancelled, f"AboutDialog.{how} 未取消 worker"

    info = UpdateInfo(
        version="9.9.9",
        tag_name="v9.9.9",
        title="test",
        body="test",
        html_url="https://example.com",
    )
    for how in ("close", "reject"):
        dialog = update_dialog.UpdateDialog(info, "0.0.0")
        worker = DummyWorker()
        dialog._worker = worker
        getattr(dialog, how)()
        assert worker.cancelled, f"UpdateDialog.{how} 未取消 worker"


def test_closed_dialogs_ignore_stale_worker_callbacks(monkeypatch) -> None:
    """对话框已关闭后，队列中迟到的 worker 信号不得再弹窗或触发更新应用。"""
    from PySide6.QtWidgets import QApplication

    import handwritesim.gui.about_dialog as about
    import handwritesim.gui.update_dialog as update_dialog
    from handwritesim.core.updater import UpdateInfo

    _app = QApplication.instance() or QApplication([])
    warned: list[object] = []
    applied: list[object] = []
    monkeypatch.setattr(
        about.QtWidgets.QMessageBox,
        "warning",
        lambda *a, **k: warned.append(a),
    )
    monkeypatch.setattr(
        update_dialog, "apply_portable_update_and_restart", lambda p: applied.append(p)
    )
    about_dlg = about.AboutDialog()
    about_dlg.close()
    about_dlg._on_check_finished(None)
    assert warned == [], "关闭后的关于对话框不应再弹出更新检查失败提示"

    info = UpdateInfo(
        version="9.9.9",
        tag_name="v9.9.9",
        title="test",
        body="test",
        html_url="https://example.com",
    )
    update_dlg = update_dialog.UpdateDialog(info, "0.0.0")
    update_dlg.close()
    update_dlg._on_download_finished(True, "some-path")
    assert applied == [], "关闭后的更新对话框不应再应用已取消的下载"
