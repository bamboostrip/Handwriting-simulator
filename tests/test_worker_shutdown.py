"""后台 worker 生命周期回归（PySide6 退出不崩溃、协作取消、测试隔离）。

背景：PySide6 下解释器退出时若仍在运行 QThread 被析构，Qt 会 qFatal；
旧实现没有在关闭窗口时取消/等待渲染线程，且更新检查无法在 1.5s 自动启动后安全退出。

退出职责的边界：库代码（gui/、core/）不得终止进程，硬退出只存在于入口层
app.main，且带可区分的非 0 退出码；嵌入 pytest 等宿主时关窗不得截断宿主会话。
"""

from __future__ import annotations

import gc
import os
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path

import pytest
from shiboken6 import isValid
from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QThread, QTimer
from PySide6.QtWidgets import QApplication

_SRC = str(Path(__file__).resolve().parents[1] / "src")
_ROOT = str(Path(__file__).resolve().parents[1])


def _child_env(tmp_path: Path) -> dict:
    """子进程环境：offscreen 平台、工作树 src、隔离的 QSettings / 输出 / 标记路径。

    子进程的标准流统一为 UTF-8，不随宿主的 locale / UTF-8 模式变化。
    """
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HWS_TEST_CFG"] = str(tmp_path / "cfg")
    env["HWS_TEST_OUT"] = str(tmp_path / "out")
    env["HWS_CANCEL_MARKER"] = str(tmp_path / "cancel.txt")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (_SRC, existing) if p)
    return env


def _run_child(args: list[str], *, env: dict, cwd: str = _ROOT, timeout: float = 60.0):
    """运行子进程并按 UTF-8 解码输出。

    Qt 的告警按本地代码页输出，含非 ASCII 文本（如中文系统错误描述）时不是
    合法 UTF-8；用替换字符解码，避免解码异常让整个 stderr 变成 None。
    """
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


def _run_subprocess(tmp_path: Path, script: str, timeout: float = 20.0):
    """在隔离进程中运行脚本，返回 (returncode, stdout, stderr, elapsed)。"""
    script_path = tmp_path / "scenario.py"
    script_path.write_text(script, encoding="utf-8")
    start = time.monotonic()
    result = _run_child(
        [sys.executable, str(script_path)], env=_child_env(tmp_path), timeout=timeout
    )
    return result, time.monotonic() - start


def test_conftest_isolates_startup_update_check() -> None:
    """测试会话默认不启用真实启动更新检查（conftest 补丁生效）。"""
    import handwritesim.gui.main_window as mw

    assert mw.is_auto_check_enabled() is False


def test_os_exit_is_a_tripwire_inside_the_test_process() -> None:
    """conftest 把测试进程内的 os._exit 换成显式失败：库代码一旦误用，用例变红，
    而不是让整个会话以退出码 0 静默截断（CI 假绿）。"""
    # 先确认绊线已装好再调用：否则这一句本身就会杀掉测试进程
    assert getattr(os._exit, "_hws_tripwire", False) is True, "conftest 的 os._exit 绊线未生效"
    with pytest.raises(AssertionError, match="os._exit"):
        os._exit(0)


@pytest.mark.skipif(sys.platform != "linux", reason="fork 只在 Linux 上是 multiprocessing 的默认启动方式")
def test_os_exit_tripwire_lets_forked_children_exit_normally() -> None:
    """绊线只拦测试进程自己。fork 出的子进程继承了这份替换，而它们正是靠 os._exit
    结束自己的：必须照常放行，否则 Linux 上任何用到 multiprocessing 的用例都会在
    子进程里报 AssertionError、以非 0 退出。"""
    import multiprocessing

    ctx = multiprocessing.get_context("fork")
    proc = ctx.Process(target=lambda: None)
    proc.start()
    proc.join(30)
    assert proc.exitcode == 0, f"fork 子进程应以 0 退出，实际退出码 {proc.exitcode}"


@pytest.fixture(scope="module")
def shared_top_level_widget():
    """模拟将来的模块级共享窗口夹具：在每条用例开始前就已存在。"""
    from PySide6.QtWidgets import QWidget

    QApplication.instance() or QApplication([])
    widget = QWidget()
    yield widget
    if isValid(widget):  # 若被逐用例清理误销毁，让上面用例的断言去报，而不是在这里报 teardown 错误
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


_owned_widget_from_previous_test: dict = {}


def test_dispose_only_touches_widgets_created_by_the_test(shared_top_level_widget) -> None:
    from PySide6.QtWidgets import QWidget

    own = QWidget()
    own.show()
    shared_top_level_widget.show()
    _owned_widget_from_previous_test["widget"] = own


def test_shared_widget_survives_disposal_but_owned_widget_is_gone(shared_top_level_widget) -> None:
    """逐用例清理只针对用例期间新建的控件；夹具共享的窗口不得被误清理。"""
    assert isValid(shared_top_level_widget), "用例开始前已存在的控件不应被清理"
    own = _owned_widget_from_previous_test.get("widget")
    if own is None:
        pytest.skip("需与上一条用例一起运行，才能观察到用例自己创建的控件被释放")
    assert not isValid(own), "用例自己创建的控件应被释放"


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


# 经真实入口 app.main() 退出的场景共用：隔离 QSettings 与启动更新检查、缩短
# 宽限期，并由 show() 钩子给主窗口挂上指定 QThread（正常路径由 _start_worker 创建）。
_APP_ENTRY_PREAMBLE = r'''
import os
import sys
import time

from PySide6.QtCore import QSettings, QThread, QTimer

QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(
    QSettings.Format.IniFormat, QSettings.Scope.UserScope, os.environ["HWS_TEST_CFG"]
)

import handwritesim.app as app_entry
import handwritesim.gui.main_window as mw

mw.is_auto_check_enabled = lambda: False
mw._WORKER_SHUTDOWN_TIMEOUT_MS = 600

_original_init = mw.MainWindow.__init__
_original_show = mw.MainWindow.show
state = {"close_results": []}


def run_app(worker_factory, closes, confirm_after=None, mode=None):
    """worker_factory 为 None 时，由窗口自己的 _start_worker 按 mode 启动真实的
    RenderWorker（连同它建立的 succeeded / preview_ready / deleteLater 等信号连接）。"""

    def init(self, *args, **kwargs):
        kwargs.setdefault("out_dir", os.environ["HWS_TEST_OUT"])
        _original_init(self, *args, **kwargs)

    def show(self):
        _original_show(self)
        if worker_factory is not None:
            worker = worker_factory()
            self._worker = worker
            worker.start()
        else:
            self._ui.checkBox_bounds.setChecked(False)
            assert self._start_worker(
                HandwritingParams(), mode, out_pdf=os.path.join(os.environ["HWS_TEST_OUT"], "out.pdf")
            ), "_start_worker 拒绝启动"

        def request_close():
            state["close_results"].append(self.close())
            if confirm_after is not None:
                # 等忽略窗口过去之后的"确认关闭"：相对上一次关闭返回的时刻计时，
                # 不受机器快慢影响
                def confirm_close():
                    state["close_results"].append(self.close())
                    state["confirmed_at"] = time.time()
                    print(f"confirmed_at={state['confirmed_at']}", flush=True)

                QTimer.singleShot(int(confirm_after * 1000), confirm_close)

        for delay in closes:
            QTimer.singleShot(delay, request_close)

    mw.MainWindow.__init__ = init
    mw.MainWindow.show = show
    rc = app_entry.main()
    print(f"main returned rc={rc} closes={state['close_results']}", flush=True)
    return rc
'''


_FORCED_EXIT_SCRIPT = _APP_ENTRY_PREAMBLE + r'''

mw._WORKER_SHUTDOWN_TIMEOUT_MS = 1500  # 拉大与 1s 重复关闭忽略窗口的间隔

class StuckWorker(QThread):
    def cancel(self):
        with open(os.environ["HWS_CANCEL_MARKER"], "w", encoding="utf-8") as f:
            f.write("cancelled")

    def run(self):
        time.sleep(30)


sys.exit(run_app(StuckWorker, closes=[50], confirm_after=1.5))  # 停顿后的第二次关闭 = 放弃等待
'''


def test_forced_exit_is_distinguishable_when_render_thread_ignores_cancel(tmp_path: Path) -> None:
    """渲染线程不响应取消：先 cancel；暂缓后（停顿片刻）再次关闭即放弃等待，入口层以
    可区分的非 0 退出码终止进程并输出告警，而不是像正常退出那样报 0。

    首次 closeEvent 已经等过宽限期；放弃等待后的入口层收尾不得再重复整段等待。"""
    from handwritesim import app as app_entry

    result, elapsed = _run_subprocess(tmp_path, _FORCED_EXIT_SCRIPT)
    finished_at = time.time()
    assert result.returncode == app_entry.EXIT_FORCED_SHUTDOWN != 0, (
        f"退出码 {result.returncode}（elapsed={elapsed:.2f}s）\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert (tmp_path / "cancel.txt").exists(), "closeEvent 应先调用 worker.cancel()"
    assert "main returned" not in result.stdout, "被迫终止应发生在 app.main 内部"
    # 只断言 ASCII 片段：stderr 编码不了中文时告警退化为 \uXXXX 转义，含义不变
    assert "handwritesim:" in result.stderr, result.stderr
    assert f"exit code {app_entry.EXIT_FORCED_SHUTDOWN}" in result.stderr, result.stderr
    confirmed = next(
        (line for line in result.stdout.splitlines() if line.startswith("confirmed_at=")), ""
    )
    assert confirmed, result.stdout
    exit_delay = finished_at - float(confirmed.split("=", 1)[1])
    assert exit_delay < 1.0, (
        f"放弃等待后入口层不应再等完整宽限期：确认关闭到进程结束 {exit_delay:.2f}s"
    )
    # 上限只为兜住"卡死线程被无限等待"（那个线程睡 30s）；慢机器上启动与宽限等待都可能变慢
    assert elapsed < 12.0, f"不应无限等待卡死线程：{elapsed:.2f}s"


def test_forced_shutdown_warning_survives_unencodable_stderr(tmp_path: Path) -> None:
    """告警写入编码不了中文、且不做转义的 stderr（errors="strict"，部分 IDE 控制台
    如此）时退化为转义而不是被吞掉；windowed 打包模式下 stderr 为 None 时静默。"""
    script = (
        "import io, sys\n"
        "from handwritesim import app as app_entry\n"
        "sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='cp1252', errors='strict')\n"
        "app_entry._warn('handwritesim: 后台线程未结束，被迫终止进程（exit code 3）')\n"
        "sys.stderr = None\n"
        "app_entry._warn('must not raise')\n"
        "print('survived')\n"
    )
    env = _child_env(tmp_path)
    result = _run_child([sys.executable, "-c", script], env=env)
    assert result.returncode == 0 and "survived" in result.stdout, result.stderr
    assert "handwritesim:" in result.stderr and "exit code 3" in result.stderr, result.stderr
    assert "\\u" in result.stderr, "中文应退化为转义而非丢失"


_GRACEFUL_CLOSE_SCRIPT = _APP_ENTRY_PREAMBLE + r'''

import tempfile

from PIL import Image

import handwritesim.gui.workers as workers_mod
from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.models import HandwritingParams

MODE = os.environ["HWS_TEST_MODE"]
OUT = os.environ["HWS_TEST_OUT"]
os.makedirs(OUT, exist_ok=True)
TMP_BEFORE = set(os.listdir(tempfile.gettempdir()))


class SlowEngine:
    """每页 2.0s：长过宽限期（0.6s）以触发暂缓；页结束后的自动关闭即使已过
    "忽略重复关闭"的窗口，也必须由 _on_pending_worker_finished 显式清掉暂缓
    时间戳而正常完成。"""

    def __init__(self, seed=None):
        pass

    def generate(self, params):
        for _ in range(50):
            time.sleep(2.0)
            yield Image.new("RGB", (16, 16), "white")

    # 两个导出入口都走真实的页间取消逻辑
    save_all = HandwritingEngine.save_all
    save_pdf = HandwritingEngine.save_pdf


workers_mod.HandwritingEngine = SlowEngine

# 两个关闭请求同时到期：第一个把界面卡住一个宽限期后暂缓，第二个紧随其后送达——
# 等同于用户在界面卡住期间补点的那次关闭，必须被当作重复请求，而不是放弃等待
rc = run_app(None, closes=[50, 50], mode=MODE)
out_files = sorted(os.listdir(OUT))
leftover = sorted(
    n for n in set(os.listdir(tempfile.gettempdir())) - TMP_BEFORE if n.startswith("tmp")
)
print(f"out_files={out_files} leftover_tmp={leftover}", flush=True)
sys.exit(rc)
'''


@pytest.mark.parametrize("mode", ["export", "preview", "pdf"])
def test_app_exits_normally_when_page_outlasts_shutdown_grace(tmp_path: Path, mode: str) -> None:
    """真实的 RenderWorker（由 _start_worker 启动，带齐它的信号连接）渲染中途关窗：
    当前页超过宽限期则关闭被暂缓而不硬退出，紧随其后的重复关闭请求被忽略，页结束
    （响应取消）后自动关闭，app.main 正常返回 0；被取消的任务不留下输出文件，
    PDF 的临时目录也随异常展开被清理，而不是像硬退出那样残留在磁盘上。"""
    script_path = tmp_path / "scenario.py"
    script_path.write_text(_GRACEFUL_CLOSE_SCRIPT, encoding="utf-8")
    env = _child_env(tmp_path)
    env["HWS_TEST_MODE"] = mode
    result = _run_child([sys.executable, str(script_path)], env=env, timeout=20)
    assert result.returncode == 0, (
        f"[{mode}] 退出码 {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "closes=[False, False]" in result.stdout, (
        f"[{mode}] 两次关闭都应被暂缓：第二次是界面卡住期间排队的重复请求，不得视为放弃等待"
    )
    assert "main returned rc=0" in result.stdout, result.stdout
    assert "out_files=[] leftover_tmp=[]" in result.stdout, (
        f"[{mode}] 取消落在页间：不应留下输出文件或 PDF 临时目录"
    )
    assert "被迫终止进程" not in result.stderr, result.stderr
    assert "QThread" not in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# 嵌入宿主：库类不得终止进程
# ---------------------------------------------------------------------------

_HOST_SESSION_TEST = r'''
"""宿主 pytest 会话：第一条用例给主窗口挂上不响应取消的 QThread，关窗由 conftest 收尾完成。"""
import gc
import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QThread
from PySide6.QtWidgets import QApplication

import handwritesim.gui.main_window as mw

OUT = Path(os.environ["HWS_TEST_OUT"])
OUT.mkdir(parents=True, exist_ok=True)
mw._WORKER_SHUTDOWN_TIMEOUT_MS = 300
done = threading.Event()


class SlowWorker(QThread):
    def run(self):
        time.sleep(3.0)
        done.set()


def test_first_window_closed_with_running_thread():
    QApplication.instance() or QApplication([])
    win = mw.MainWindow(out_dir=OUT)
    win.show()
    worker = SlowWorker()
    win._worker = worker
    worker.start()
    assert win.close() is False, "线程未在宽限期内结束：关闭应被暂缓"
    # 不保留任何引用：模拟宿主用完即弃，线程只能靠库保活


def test_second_still_runs():
    (OUT / "second_ran.marker").write_text("ran", encoding="utf-8")
    assert done.wait(10.0), "被放弃的线程应自行结束"
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.instance().processEvents()  # 派发 finished：保活登记随之解除
    gc.collect()
    assert not mw._ABANDONED_WORKERS
'''


def _run_host_pytest(tmp_path: Path):
    """在子进程里跑一段宿主 pytest 会话（沿用仓库 conftest），返回 (结果, junit 路径)。"""
    scenario = tmp_path / "host_session"
    scenario.mkdir()
    conftest = Path(_ROOT) / "tests" / "conftest.py"
    (scenario / "conftest.py").write_text(conftest.read_text(encoding="utf-8"), encoding="utf-8")
    (scenario / "test_host.py").write_text(_HOST_SESSION_TEST, encoding="utf-8")
    # 显式指定配置文件，rootdir / confcutdir 随之钉在场景目录。不指定时 rootdir 兜底为调用
    # 目录（仓库根），pytest 会把场景目录的各级父目录直至盘根逐级当作收集路径去枚举，其中
    # 就有系统临时目录：别的进程恰好在"列目录"与"lstat"之间删掉条目，收集阶段即中断。
    (scenario / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    junit = tmp_path / "junit.xml"
    result = _run_child(
        [
            sys.executable, "-m", "pytest", str(scenario), "-v",
            "-c", str(scenario / "pytest.ini"),
            "-p", "no:cacheprovider", "--junitxml", str(junit),
        ],
        env=_child_env(tmp_path),
        timeout=90,
    )
    return result, junit


def test_host_pytest_session_is_not_truncated_by_closing_window(tmp_path: Path) -> None:
    """回归：MainWindow.closeEvent 曾直接 os._exit(0)，宿主 pytest 会话在第一条用例的
    teardown 里就以 0 退出——后续用例不跑、无汇总、无 junit，CI 假绿。"""
    result, junit = _run_host_pytest(tmp_path)
    assert "2 passed" in result.stdout, (
        f"宿主会话被截断（returncode={result.returncode}）\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    # rootdir 钉在场景目录：收集链不向上蔓延到系统临时目录（见 _run_host_pytest）
    assert f"rootdir: {tmp_path / 'host_session'}" in result.stdout, result.stdout
    assert (tmp_path / "out" / "second_ran.marker").exists(), "第二条用例未执行"
    assert junit.exists(), "会话未走到生成 junit 的 sessionfinish"
    assert junit.read_text(encoding="utf-8").count("<testcase ") == 2
    assert result.returncode == 0, f"宿主应以 0 正常退出：{result.returncode}"
    assert "QThread: Destroyed" not in result.stderr, result.stderr


_ABANDONED_WORKER_SCRIPT = r'''
"""宿主销毁并丢弃窗口后，被放弃的线程仍需活到 run() 返回（那正是析构崩溃点）。"""
import gc
import os
import sys
import threading
import time
import weakref

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QThread
from PySide6.QtWidgets import QApplication

QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(
    QSettings.Format.IniFormat, QSettings.Scope.UserScope, os.environ["HWS_TEST_CFG"]
)

import handwritesim.gui.main_window as mw

mw.is_auto_check_enabled = lambda: False
OUTLIVES_BODY = os.environ.get("HWS_OUTLIVES_BODY") == "1"
# 关窗用短宽限期；解释器退出时的等待另行放宽
mw._WORKER_SHUTDOWN_TIMEOUT_MS = 100
done = threading.Event()


class SlowWorker(QThread):
    def run(self):
        if OUTLIVES_BODY:
            time.sleep(0.8)  # 脚本先结束，线程稍后才结束
        else:
            time.sleep(0.4)
            done.set()  # 发出信号后 run() 立即返回：线程对象失去 run() 帧的引用


app = QApplication(["abandoned-worker"])
win = mw.MainWindow(out_dir=os.environ["HWS_TEST_OUT"])
win.show()
worker = SlowWorker()
win._worker = worker
worker.start()
assert win.shutdown_workers() is False
win.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents()
ref = weakref.ref(worker)
del win, worker  # 宿主丢弃全部引用
gc.collect()
print("window dropped, worker alive:", ref() is not None and ref().isRunning(), flush=True)
if not OUTLIVES_BODY:
    assert done.wait(5000)
    # 主线程不持有线程对象、只等一小会儿：没有保活的话，run() 一返回进程就在这里中止
    time.sleep(0.3)
    print("survived run() return", flush=True)
    app.processEvents()  # 派发 finished：保活登记随之解除
    print("released:", ref() not in mw._ABANDONED_WORKERS, flush=True)
else:
    # 脚本到此结束，线程还要再跑约 0.7s：只能靠解释器退出前的等待收尾
    mw._WORKER_SHUTDOWN_TIMEOUT_MS = 5000
sys.exit(0)
'''


@pytest.mark.parametrize("outlives_body", [False, True], ids=["thread-ends-first", "outlives-script"])
def test_abandoned_worker_never_crashes_the_host(tmp_path: Path, outlives_body: bool) -> None:
    """放弃等待的线程被保活到结束：窗口销毁、引用丢弃后线程 run() 返回（线程对象被
    析构的临界点）、乃至解释器退出（退出前再等一个宽限期），宿主进程都以 0 正常退出。"""
    script_path = tmp_path / "scenario.py"
    script_path.write_text(_ABANDONED_WORKER_SCRIPT, encoding="utf-8")
    env = _child_env(tmp_path)
    env["HWS_OUTLIVES_BODY"] = "1" if outlives_body else "0"
    result = _run_child([sys.executable, str(script_path)], env=env, timeout=60)
    assert result.returncode == 0, (
        f"宿主进程异常结束：{result.returncode}（0x{result.returncode & 0xFFFFFFFF:08X}）\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "window dropped, worker alive: True" in result.stdout, result.stdout
    assert "QThread" not in result.stderr, result.stderr
    if not outlives_body:
        assert "survived run() return" in result.stdout, result.stdout
        assert "released: True" in result.stdout, result.stdout


def test_hard_exit_lives_only_in_the_app_entry() -> None:
    """os._exit 只允许出现在入口层；库模块不得具备终止宿主进程的能力。

    唯一例外是更新对话框在拉起新版本进程后的交接退出，那是刻意的立即让位。
    """
    src = Path(_SRC) / "handwritesim"
    allowed = {"app.py", str(Path("gui") / "update_dialog.py")}
    offenders = [
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if "os._exit(" in path.read_text(encoding="utf-8")
        and str(path.relative_to(src)) not in allowed
    ]
    assert offenders == [], f"库代码不得调用 os._exit：{offenders}"


# ---------------------------------------------------------------------------
# 窗口级行为（进程内）
# ---------------------------------------------------------------------------


class _SleepingThread(QThread):
    """不响应 Qt 中断、睡满给定秒数才结束的 QThread。"""

    def __init__(self, seconds: float) -> None:
        super().__init__()
        self._seconds = seconds
        self.cancelled = threading.Event()

    def cancel(self) -> None:
        self.cancelled.set()

    def run(self) -> None:
        time.sleep(self._seconds)


def _pump_events() -> None:
    """同步 pytest 没有事件循环：显式派发排队信号与 DeferredDelete。"""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.instance().processEvents()


@pytest.fixture()
def isolated_settings(tmp_path: Path, monkeypatch) -> None:
    """界面偏好（QSettings）指向临时 INI，不碰开发者真实注册表。"""
    import handwritesim.gui.theme as theme_module

    ini = tmp_path / "panel-settings.ini"
    monkeypatch.setattr(
        theme_module, "_panel_settings", lambda: QSettings(str(ini), QSettings.Format.IniFormat)
    )


def _window_with_slow_worker(tmp_path: Path, monkeypatch, seconds: float):
    QApplication.instance() or QApplication([])
    import handwritesim.gui.main_window as mw

    monkeypatch.setattr(mw, "_WORKER_SHUTDOWN_TIMEOUT_MS", 100)
    win = mw.MainWindow(out_dir=tmp_path / "out")
    win.show()
    worker = _SleepingThread(seconds)
    win._worker = worker
    worker.start()
    return win, worker


def test_close_is_deferred_while_render_thread_is_busy(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """当前页未渲染完时关窗：不硬退出，先暂缓，线程结束后自动关闭。

    这里的线程在"忽略重复关闭请求"的窗口（1s）之内就结束了：窗口自己发起的
    自动关闭不得被那道忽略窗口吞掉，否则窗口再也不会关上。
    """
    win, worker = _window_with_slow_worker(tmp_path, monkeypatch, seconds=0.8)
    assert win.close() is False, "关闭应被暂缓（事件被忽略）"
    assert win.isVisible()
    assert win._close_pending is True
    assert worker.cancelled.is_set(), "暂缓前应先请求取消"
    assert worker.wait(5000)
    _pump_events()
    assert not win.isVisible(), "线程结束后应自动完成关闭"


def test_second_close_request_gives_up_waiting(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """暂缓停顿片刻后再次请求关闭：放弃等待、照常关闭；仍在运行的线程被登记保活，
    shutdown_workers 返回 False 供入口层决定带可区分的退出码终止。"""
    import handwritesim.gui.main_window as mw

    win, worker = _window_with_slow_worker(tmp_path, monkeypatch, seconds=1.2)
    assert win.close() is False
    assert win.close() is False, "紧随暂缓的重复请求应被忽略"
    assert win.isVisible()
    win._close_deferred_at = None  # 等同于停顿超过忽略窗口之后
    assert win.close() is True
    assert not win.isVisible()
    assert worker.isRunning()
    assert worker in mw._ABANDONED_WORKERS
    assert win.shutdown_workers(0) is False
    assert worker.wait(5000)


def test_close_queued_during_shutdown_wait_is_not_taken_as_giving_up(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """关窗前的有界等待会让界面卡住；用户在这期间补点的关闭排在事件队列里，界面
    一恢复就送达。它是同一次关闭请求的重复，不能被当成"放弃等待"（否则大页渲染时
    稍一点两次 X 就走强退，暂缓形同虚设）。"""
    win, worker = _window_with_slow_worker(tmp_path, monkeypatch, seconds=1.2)
    queued: list[bool] = []
    QTimer.singleShot(0, lambda: queued.append(win.close()))  # 卡住期间排队的第二次关闭
    assert win.close() is False
    _pump_events()  # 界面恢复：排队的关闭请求此刻送达
    assert queued == [False], "排队的重复关闭请求应被忽略"
    assert win.isVisible() and win._close_pending
    assert worker.wait(5000)
    _pump_events()
    assert not win.isVisible(), "线程结束后仍应自动关闭"


def test_worker_finishing_right_before_watch_is_not_waited_on(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """竞态：线程恰在"确认仍在运行"与"挂接 finished"之间结束。挂接后要复查——这条
    连接等不到已经发出的 finished，若仍算进待等列表，窗口就永远不会自动关闭。"""
    import handwritesim.gui.main_window as mw

    class _FinishesDuringWatch(QThread):
        """真实 QThread（不启动）：第一次询问"仍在运行"，挂接后再询问已结束。"""

        def isRunning(self) -> bool:  # noqa: N802
            self.asked = getattr(self, "asked", 0) + 1
            return self.asked == 1

    _app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(mw, "_WORKER_SHUTDOWN_TIMEOUT_MS", 50)
    win = mw.MainWindow(out_dir=tmp_path / "out")
    win._worker = _FinishesDuringWatch()
    assert win._watch_running_workers() is False
    assert win._pending_workers == []
    # 被跳过的线程不能还留着刚挂上的一次性槽：连接由 worker 的 C++ 对象持有，
    # 槽又持有窗口绑定方法，不断开就会把窗口对象钉到 worker 释放为止
    ref = weakref.ref(win)
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    del win
    gc.collect()
    assert ref() is None, "竞态分支应断开 finished 连接，不得钉住窗口对象"


def test_result_dialogs_suppressed_while_close_is_pending(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """暂缓关闭期间 worker 的结果不得再弹框：取消恰好落在最后一页时仍会发 succeeded。"""
    import handwritesim.gui.main_window as mw

    win, _ = _window_with_slow_worker(tmp_path, monkeypatch, seconds=1.0)
    shown: list[str] = []
    monkeypatch.setattr(mw.QMessageBox, "information", lambda *a, **k: shown.append("info"))
    monkeypatch.setattr(mw.QMessageBox, "warning", lambda *a, **k: shown.append("warning"))
    assert win.close() is False
    win._on_success([str(tmp_path / "0.png")])
    win._on_failure("渲染失败")
    win._on_preview_ready([Image.new("RGB", (4, 4))])
    assert shown == []
    # 非暂缓态行为不变
    win._close_pending = False
    win._on_failure("渲染失败")
    win._on_success([str(tmp_path / "0.png")])
    # 失败提示改走错误横幅（不再弹模态框）；完成提示仍走原有信息框
    assert shown == ["info"]
    assert "渲染失败" in win._ui.label_error_message.text()
    win._close_pending = True  # 恢复暂缓态，teardown 不再走完整关窗等待


def test_no_new_background_work_while_close_is_pending(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """暂缓关闭期间不接新任务、也不启动启动项更新检查（窗口多活一会儿时定时器可能到点）。"""
    import handwritesim.gui.about_dialog as about
    import handwritesim.gui.main_window as mw
    from handwritesim.core.models import HandwritingParams

    win, worker = _window_with_slow_worker(tmp_path, monkeypatch, seconds=1.0)
    # 守卫若失效：worker 忙时会弹模态框（offscreen 下无人可点，用例会挂死而不是失败），
    # 更新检查会真的联网——两处都替换成可观察的空操作
    shown: list[str] = []
    monkeypatch.setattr(mw.QMessageBox, "information", lambda *a, **k: shown.append("info"))
    monkeypatch.setattr(about, "check_for_updates", lambda *a, **k: None)
    assert win.close() is False
    assert win._start_worker(HandwritingParams(), "preview") is False
    assert shown == [], "暂缓期间不得弹出「任务进行中」等模态提示"
    assert win._worker is worker, "暂缓期间不得替换正在收尾的 worker"
    win._check_update_on_startup()
    assert win._update_check_worker is None, "暂缓期间不得启动更新检查"


def test_startup_update_result_ignored_while_close_is_pending(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """暂缓关闭期间启动更新检查的结果即使迟到也不得弹出更新提示框。"""
    import handwritesim.gui.main_window as mw
    from handwritesim.core.updater import UpdateInfo

    win, _ = _window_with_slow_worker(tmp_path, monkeypatch, seconds=1.0)
    shown: list[object] = []

    class FakeUpdateDialog:
        def __init__(self, info, current_version, parent) -> None:
            shown.append(info)

        def show(self) -> None:
            shown.append("shown")

    monkeypatch.setattr(mw, "UpdateDialog", FakeUpdateDialog)
    monkeypatch.setattr(mw, "get_skipped_version", lambda: "")
    info = UpdateInfo(
        version="99.0.0",
        tag_name="v99.0.0",
        title="test",
        body="test",
        html_url="https://example.com",
    )
    assert win.close() is False
    win._on_startup_update_checked(info)
    assert shown == [], "暂缓关闭期间不得弹出更新提示框"
    # 非暂缓态行为不变
    win._close_pending = False
    win._on_startup_update_checked(info)
    assert shown == [info, "shown"]
    win._close_pending = True


def test_abandon_worker_does_not_keep_already_finished_thread() -> None:
    """竞态：决定保活到挂接 finished 之间线程已结束（信号不会再发），应立刻解除登记。"""
    import handwritesim.gui.main_window as mw

    _app = QApplication.instance() or QApplication([])
    worker = QThread()  # 未启动即已结束
    mw._abandon_worker(worker)
    assert worker not in mw._ABANDONED_WORKERS, "已结束的线程不得永久留在保活集合里"


def test_abandoned_worker_is_released_after_it_finishes(
    tmp_path: Path, monkeypatch, isolated_settings
) -> None:
    """被放弃的线程结束后解除保活登记并断开信号连接：线程对象可被回收，不随次数累积。

    回归：一次性回调若用普通 lambda 挂接 finished，连接（由线程的 C++ 对象持有）
    与闭包互相引用，GC 看不穿 C++ 一侧，线程结束后包装对象永远无法回收。
    """
    import handwritesim.gui.main_window as mw

    _app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(mw, "_WORKER_SHUTDOWN_TIMEOUT_MS", 50)
    win = mw.MainWindow(out_dir=tmp_path / "out")
    worker = _SleepingThread(0.3)
    win._worker = worker
    worker.start()
    ref = weakref.ref(worker)
    assert win.shutdown_workers() is False
    # 宿主销毁窗口并丢弃全部引用（未销毁的顶层窗口会经子对象钉住自己的包装对象）
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    del win, worker
    assert ref() is not None and ref().wait(5000)  # 临时强引用只存在于这一次调用期间
    _pump_events()  # 派发 finished：解除登记并断开连接
    gc.collect()
    assert ref() is None, "线程结束后其包装对象应可回收"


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
