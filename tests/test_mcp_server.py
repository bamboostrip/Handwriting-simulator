"""MCP stdio 服务端测试：真实子进程按行收发 JSON-RPC。"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from PIL import Image

import handwritesim

_REPO = Path(__file__).resolve().parent.parent
_SYSTEM_FONTS = (
    Path(r"C:\Windows\Fonts\simhei.ttf"),
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/System/Library/Fonts/PingFang.ttc"),
)


def _source_font() -> Path:
    local = _REPO / "fonts"
    candidates = (
        sorted(local.glob("*.ttf"), key=lambda p: p.stat().st_size) if local.is_dir() else []
    )
    candidates = list(candidates) + [p for p in _SYSTEM_FONTS if p.is_file()]
    if not candidates:
        pytest.skip("未找到可用字体（fonts/ 或系统字体）")
    return candidates[0]


def _font_copy(root: Path) -> Path:
    src = _source_font()
    dst = root / "fonts" / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copyfile(src, dst)
    return dst


def _make_bg(root: Path, size: tuple[int, int] = (420, 360), name: str = "bg.png") -> Path:
    bg = root / name
    bg.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "white").save(bg)
    return bg


def _make_params(root: Path, **overrides) -> dict:
    font = _font_copy(root)
    bg = _make_bg(root)
    data = {
        "font_path": str(font),
        "background_path": str(bg),
        "text": "MCP 测试文本 Hello",
        "font_size": 36,
        "line_spacing": 48,
        "word_spacing": 5,
        "regions": [
            {
                "x": 10,
                "y": 10,
                "w": 150,
                "h": 40,
                "text": "区域文字比较长需要换行才能放下的测试内容。",
                "page": 1,
            }
        ],
    }
    data.update(overrides)
    return data


class McpSession:
    """启动真实的 ``python -m handwritesim.mcp_server`` 并按行收发 JSON-RPC。"""

    def __init__(self, args: list[str], cwd: Path) -> None:
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "handwritesim.mcp_server", *args],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._stderr: list[str] = []
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()

    def _pump_stdout(self) -> None:
        try:
            for line in self.proc.stdout:  # type: ignore[union-attr]
                self._lines.put(line)
        finally:
            self._lines.put(None)

    def _pump_stderr(self) -> None:
        for chunk in self.proc.stderr:  # type: ignore[union-attr]
            self._stderr.append(chunk)

    def stderr_text(self) -> str:
        return "".join(self._stderr)

    def send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")  # type: ignore[union-attr]
        self.proc.stdin.flush()  # type: ignore[union-attr]

    def send_raw(self, raw: str) -> None:
        self.proc.stdin.write(raw + "\n")  # type: ignore[union-attr]
        self.proc.stdin.flush()  # type: ignore[union-attr]

    def recv(self, timeout: float = 90.0) -> dict:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty as exc:
            raise AssertionError(f"等待 MCP 响应超时；stderr={self.stderr_text()!r}") from exc
        if line is None:
            raise AssertionError(f"MCP 服务没有回复就退出了；stderr={self.stderr_text()!r}")
        return json.loads(line)

    def close(self, timeout: float = 30.0) -> int:
        if self.proc.poll() is not None:
            return self.proc.returncode
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait(timeout=10)

    def __enter__(self) -> "McpSession":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _initialize(session: McpSession, req_id: int = 1) -> dict:
    session.send(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        }
    )
    return session.recv()


def _call(session: McpSession, req_id: int, name: str, arguments: dict) -> dict:
    session.send(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    response = session.recv()
    assert response.get("id") == req_id, response
    result = response["result"]
    assert isinstance(result["content"], list) and result["content"]
    assert result["content"][0]["type"] == "text"
    return result


def _payload(result: dict) -> object:
    assert result["isError"] is False, result["content"][0]["text"]
    return json.loads(result["content"][0]["text"])


def _error_text(result: dict) -> str:
    assert result["isError"] is True, result["content"][0]["text"]
    return result["content"][0]["text"]


# ---------------------------------------------------------------------------
# 协议
# ---------------------------------------------------------------------------
def test_mcp_stdio_handshake_protocol_and_errors(tmp_path: Path) -> None:
    with McpSession([], tmp_path) as session:
        resp = _initialize(session)
        assert resp["jsonrpc"] == "2.0" and resp["id"] == 1
        result = resp["result"]
        assert result["protocolVersion"] == "2024-11-05"
        assert isinstance(result["capabilities"].get("tools"), dict)
        assert result["serverInfo"]["name"] == "handwrite-sim"
        assert result["serverInfo"]["version"] == handwritesim.__version__

        # 客户端请求较新协议时，服务端按规范返回自己支持的版本（不盲目回显）
        session.send(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        assert session.recv()["result"]["protocolVersion"] == "2024-11-05"

        # 通知不回复：notifications/initialized 后紧跟 ping，读到的必须是 ping 的回复
        session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        session.send({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        ping = session.recv()
        assert ping["id"] == 2 and ping["result"] == {}

        # id 类型原样回显
        for req_id in (0, "abc", {"k": 1}):
            session.send({"jsonrpc": "2.0", "id": req_id, "method": "ping"})
            echo = session.recv()
            assert echo["id"] == req_id and echo["result"] == {}

        # initialize 无 params 使用默认协议版本
        session.send({"jsonrpc": "2.0", "id": 3, "method": "initialize"})
        assert session.recv()["result"]["protocolVersion"] == "2024-11-05"

        # tools/list：至少包含所需 8 个工具，schema 为 snake_case
        session.send({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        tools = session.recv()["result"]["tools"]
        names = {tool["name"] for tool in tools}
        assert {
            "capabilities",
            "validate_params",
            "render_preview",
            "export_png",
            "export_pdf",
            "measure_regions",
            "list_fonts",
            "detect_grid",
        } <= names
        by_name = {tool["name"]: tool for tool in tools}
        for tool in tools:
            assert isinstance(tool["inputSchema"], dict)
            assert tool["inputSchema"]["type"] == "object"
        assert by_name["validate_params"]["inputSchema"]["required"] == ["params"]
        for key in ("params", "out_dir", "seed", "overwrite"):
            assert key in by_name["render_preview"]["inputSchema"]["properties"]
        assert "out_path" in by_name["export_pdf"]["inputSchema"]["properties"]
        assert "background_path" in by_name["detect_grid"]["inputSchema"]["properties"]
        schema_text = json.dumps(tools)
        for camel in ("fontPath", "outDir", "outPath", "backgroundPath"):
            assert camel not in schema_text

        # tools/call：capabilities 成功
        payload = _payload(_call(session, 5, "capabilities", {}))
        assert payload["version"] == handwritesim.__version__
        assert "render_preview" in payload["operations"]

        # 未知工具 → isError 结果
        text = _error_text(_call(session, 6, "nope", {}))
        assert "未知工具" in text

        # tools/call 缺少 name → JSON-RPC -32602
        session.send({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {}})
        err = session.recv()
        assert err["error"]["code"] == -32602

        # 未知方法 → -32601
        session.send({"jsonrpc": "2.0", "id": 8, "method": "nope"})
        err = session.recv()
        assert err["error"]["code"] == -32601

        # 非法 JSON → -32700，且服务仍可继续响应
        session.send_raw("this is not json")
        err = session.recv()
        assert err["error"]["code"] == -32700 and err["id"] is None
        session.send({"jsonrpc": "2.0", "id": 9, "method": "ping"})
        assert session.recv()["id"] == 9

        # arguments 不是对象 → isError
        session.send(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "capabilities", "arguments": []},
            }
        )
        result = session.recv()["result"]
        assert result["isError"] is True

        # 请求本身不是对象 → -32600
        session.send_raw("[1, 2]")
        assert session.recv()["error"]["code"] == -32600

        # EOF → 正常退出 0
        assert session.close() == 0


def test_mcp_isolated_surrogate_and_invalid_jsonrpc_do_not_crash(tmp_path: Path) -> None:
    """孤立代理项 id 不能让服务在写响应时编码失败退出；jsonrpc 字段必须校验。"""
    with McpSession([], tmp_path) as session:
        _initialize(session)
        session.send_raw(r'{"jsonrpc": "2.0", "id": "\ud800", "method": "ping"}')
        resp = session.recv()
        assert "result" in resp and resp["result"] == {}
        assert resp["id"] == "\ud800"

        session.send_raw(r'{"id": 10, "method": "ping"}')
        assert session.recv()["error"]["code"] == -32600
        session.send_raw(r'{"jsonrpc": "1.0", "id": 11, "method": "ping"}')
        assert session.recv()["error"]["code"] == -32600

        session.send({"jsonrpc": "2.0", "id": 12, "method": "ping"})
        assert session.recv() == {"jsonrpc": "2.0", "id": 12, "result": {}}
        assert session.close() == 0


# ---------------------------------------------------------------------------
# 工具调用：真实渲染 / 导出 / 测量 / 字体 / 网格 + overwrite 保护
# ---------------------------------------------------------------------------
def test_mcp_tools_render_export_measure_fonts_and_overwrite(tmp_path: Path) -> None:
    params = _make_params(tmp_path)
    args = ["--allow-read", str(tmp_path), "--allow-write", str(tmp_path)]
    paper = _REPO / "backgrounds" / "红作文 格子.webp"
    if paper.is_file():
        args += ["--allow-read", str(_REPO / "backgrounds")]
    with McpSession(args, tmp_path) as session:
        _initialize(session)

        # validate_params：合法参数返回规范化 params
        payload = _payload(_call(session, 10, "validate_params", {"params": params}))
        assert payload["ok"] is True and payload["errors"] == []
        assert Path(payload["params"]["font_path"]).resolve() == Path(params["font_path"]).resolve()
        assert payload["params"]["font_size"] == 36
        assert isinstance(payload["warnings"], list)

        # validate_params：空参数 / 非对象参数 → isError
        text = _error_text(_call(session, 11, "validate_params", {"params": {}}))
        assert "参数错误" in text
        text = _error_text(_call(session, 12, "validate_params", {"params": []}))
        assert "params" in text
        text = _error_text(_call(session, 13, "validate_params", {}))
        assert "params" in text

        # 参数类型 / 未知参数校验发生在渲染前，不产生目录
        text = _error_text(
            _call(
                session,
                14,
                "render_preview",
                {"params": params, "out_dir": str(tmp_path / "x"), "bogus": 1},
            )
        )
        assert "未知参数" in text and "bogus" in text
        text = _error_text(
            _call(
                session,
                15,
                "render_preview",
                {"params": params, "out_dir": str(tmp_path / "x"), "seed": "x"},
            )
        )
        assert "seed" in text
        assert not (tmp_path / "x").exists()

        # render_preview：写出 PNG 并返回尺寸
        out = tmp_path / "preview_out"
        payload = _payload(_call(session, 16, "render_preview", {"params": params, "out_dir": str(out)}))
        page = payload["pages"][0]
        assert page["width"] == 420 and page["height"] == 360
        assert Path(page["path"]).is_file() and Path(page["path"]).parent == out.resolve()
        assert (out / "preview-0-0.png").is_file()
        assert payload["warnings"] == []

        # 默认拒绝覆盖；显式 overwrite=true 允许
        text = _error_text(_call(session, 17, "render_preview", {"params": params, "out_dir": str(out)}))
        assert "已存在" in text and "overwrite" in text
        payload = _payload(
            _call(session, 18, "render_preview", {"params": params, "out_dir": str(out), "overwrite": True})
        )
        assert Path(payload["pages"][0]["path"]).is_file()

        # export_png：默认要求空目录，非空目录拒绝；overwrite=true 允许
        png_out = tmp_path / "png_out"
        payload = _payload(_call(session, 19, "export_png", {"params": params, "out_dir": str(png_out)}))
        assert payload["files"] and all(Path(f).is_file() for f in payload["files"])
        text = _error_text(_call(session, 20, "export_png", {"params": params, "out_dir": str(png_out)}))
        assert "非空" in text
        payload = _payload(
            _call(session, 21, "export_png", {"params": params, "out_dir": str(png_out), "overwrite": True})
        )
        assert payload["files"] and all(Path(f).is_file() for f in payload["files"])

        # export_pdf：写 PDF，默认不覆盖已有文件
        pdf = tmp_path / "doc.pdf"
        payload = _payload(_call(session, 22, "export_pdf", {"params": params, "out_path": str(pdf)}))
        assert Path(payload["path"]) == pdf.resolve()
        assert pdf.read_bytes().startswith(b"%PDF")
        text = _error_text(_call(session, 23, "export_pdf", {"params": params, "out_path": str(pdf)}))
        assert "已存在" in text
        payload = _payload(
            _call(session, 24, "export_pdf", {"params": params, "out_path": str(pdf), "overwrite": True})
        )
        assert Path(payload["path"]).is_file()

        # measure_regions：返回区域所需高度与主文本所需页高
        payload = _payload(_call(session, 25, "measure_regions", {"params": params, "seed": 0}))
        assert payload["ok"] is True
        region = payload["regions"][0]
        assert region["has_text"] is True and region["needed_h"] > region["h"]
        assert region["fits"] is False and region["truncated"] is False
        assert payload["document"]["mode"] == "text"
        assert payload["document"]["needed_height"] > 0 and payload["document"]["pages"] >= 1

        # list_fonts
        payload = _payload(_call(session, 26, "list_fonts", {}))
        assert isinstance(payload["fonts"], list) and payload["count"] == len(payload["fonts"])
        for item in payload["fonts"]:
            assert set(item) == {"name", "path", "source"}
            assert item["source"] in ("system", "assets")
        local_fonts = _REPO / "fonts"
        if local_fonts.is_dir() and any(local_fonts.glob("*.ttf")):
            assert any(item["source"] == "assets" for item in payload["fonts"])

        # detect_grid：纯白背景返回 null（不是错误）；真实稿纸返回网格
        assert _payload(_call(session, 27, "detect_grid", {"background_path": params["background_path"]})) is None
        if paper.is_file():
            grid = _payload(_call(session, 28, "detect_grid", {"background_path": str(paper)}))
            assert grid["cols"] == 20 and grid["rows"] == 20
            assert 0.0 <= grid["confidence"] <= 1.0
            assert grid["image_size"] == list(Image.open(paper).size)

        assert session.close() == 0


# ---------------------------------------------------------------------------
# 路径越界 / 参数文件校验 / 默认 cwd / overwrite 启动参数 / 超时
# ---------------------------------------------------------------------------
def test_mcp_path_escape_and_params_file_checks(tmp_path: Path, tmp_path_factory) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path_factory.mktemp("outside")
    font = _font_copy(root)
    bg = _make_bg(root)
    outside_font = outside / "evil.ttf"
    shutil.copyfile(font, outside_font)
    outside_bg = _make_bg(outside, name="evil.png")
    base = {
        "font_path": str(font),
        "background_path": str(bg),
        "text": "越界测试",
        "font_size": 36,
    }
    with McpSession(["--allow-read", str(root), "--allow-write", str(root)], root) as session:
        _initialize(session)
        _payload(_call(session, 10, "validate_params", {"params": base}))

        # 字体在允许读根之外
        bad_font = dict(base, font_path=str(outside_font))
        text = _error_text(_call(session, 11, "validate_params", {"params": bad_font}))
        assert "拒绝读取" in text and "font_path" in text
        text = _error_text(
            _call(session, 12, "render_preview", {"params": bad_font, "out_dir": str(root / "o1")})
        )
        assert "拒绝读取" in text and not (root / "o1").exists()

        # 背景在允许读根之外（含包含 .. 的路径穿越）
        bad_bg = dict(base, background_path=str(outside_bg))
        text = _error_text(_call(session, 13, "validate_params", {"params": bad_bg}))
        assert "拒绝读取" in text and "background_path" in text
        traversal_bg = dict(base, background_path=str(root / os.path.relpath(outside_bg, root)))
        text = _error_text(_call(session, 14, "validate_params", {"params": traversal_bg}))
        assert "拒绝读取" in text

        # 角色字体 / 区域字体在允许读根之外
        bad_role = dict(base, roles=[{"id": 0, "name": "默认", "font_path": str(outside_font)}])
        text = _error_text(_call(session, 15, "validate_params", {"params": bad_role}))
        assert "拒绝读取" in text and "role 0 font_path" in text
        bad_region = dict(
            base,
            regions=[
                {
                    "x": 0,
                    "y": 0,
                    "w": 100,
                    "h": 40,
                    "text": "区域",
                    "page": 1,
                    "font_path": str(outside_font),
                }
            ],
        )
        text = _error_text(_call(session, 16, "validate_params", {"params": bad_region}))
        assert "拒绝读取" in text and "region 0 font_path" in text

        # 输出目录在允许写根之外（绝对路径 / .. 穿越）
        text = _error_text(
            _call(session, 17, "render_preview", {"params": base, "out_dir": str(outside / "out")})
        )
        assert "拒绝写入" in text and not (outside / "out").exists()
        trav = str(root / os.path.relpath(outside / "trav_out", root))
        text = _error_text(_call(session, 18, "render_preview", {"params": base, "out_dir": trav}))
        assert "拒绝写入" in text and not (outside / "trav_out").exists()

        text = _error_text(
            _call(session, 19, "export_png", {"params": base, "out_dir": str(outside / "png")})
        )
        assert "拒绝写入" in text and not (outside / "png").exists()
        text = _error_text(
            _call(session, 20, "export_pdf", {"params": base, "out_path": str(outside / "evil.pdf")})
        )
        assert "拒绝写入" in text and not (outside / "evil.pdf").exists()
        text = _error_text(
            _call(session, 21, "detect_grid", {"background_path": str(outside_bg)})
        )
        assert "拒绝读取" in text

        # 允许根内正常写入
        payload = _payload(
            _call(session, 22, "render_preview", {"params": base, "out_dir": str(root / "ok")})
        )
        assert Path(payload["pages"][0]["path"]).is_file()
        assert session.close() == 0


def test_mcp_default_roots_are_cwd(tmp_path: Path, tmp_path_factory) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path_factory.mktemp("outside")
    font = _font_copy(root)
    bg = _make_bg(root)
    outside_font = outside / "evil.ttf"
    shutil.copyfile(font, outside_font)
    params = {
        "font_path": str(font),
        "background_path": str(bg),
        "text": "默认根目录",
        "font_size": 36,
    }
    with McpSession([], root) as session:
        _initialize(session)
        payload = _payload(
            _call(session, 10, "render_preview", {"params": params, "out_dir": "rel_out"})
        )
        assert Path(payload["pages"][0]["path"]).is_file()
        assert (root / "rel_out" / "preview-0-0.png").is_file()
        text = _error_text(
            _call(session, 11, "render_preview", {"params": params, "out_dir": str(outside / "x")})
        )
        assert "拒绝写入" in text
        text = _error_text(
            _call(session, 12, "validate_params", {"params": dict(params, font_path=str(outside_font))})
        )
        assert "拒绝读取" in text
        assert session.close() == 0


def test_mcp_server_overwrite_flag(tmp_path: Path) -> None:
    params = _make_params(tmp_path)
    args = [
        "--allow-read",
        str(tmp_path),
        "--allow-write",
        str(tmp_path),
        "--overwrite",
    ]
    with McpSession(args, tmp_path) as session:
        _initialize(session)
        out = tmp_path / "ow_out"
        first = _payload(_call(session, 10, "render_preview", {"params": params, "out_dir": str(out)}))
        second = _payload(_call(session, 11, "render_preview", {"params": params, "out_dir": str(out)}))
        assert Path(first["pages"][0]["path"]) == Path(second["pages"][0]["path"])
        png_out = tmp_path / "ow_png"
        _payload(_call(session, 12, "export_png", {"params": params, "out_dir": str(png_out)}))
        third = _payload(_call(session, 13, "export_png", {"params": params, "out_dir": str(png_out)}))
        assert third["files"] and all(Path(f).is_file() for f in third["files"])
        assert session.close() == 0


def test_mcp_timeout_is_reported(tmp_path: Path) -> None:
    params = _make_params(tmp_path)
    args = [
        "--allow-read",
        str(tmp_path),
        "--allow-write",
        str(tmp_path),
        "--timeout-secs",
        "0",
    ]
    with McpSession(args, tmp_path) as session:
        _initialize(session)
        result = _call(
            session,
            10,
            "render_preview",
            {"params": params, "out_dir": str(tmp_path / "timeout_out")},
        )
        assert "超时" in _error_text(result)
        assert session.close() == 0


def test_mcp_startup_help_and_argument_errors(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "handwritesim.mcp_server", *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=90,
        )

    help_proc = run("--help")
    assert help_proc.returncode == 0
    for flag in ("--allow-read", "--allow-write", "--overwrite", "--seed", "--timeout-secs"):
        assert flag in help_proc.stdout

    bad = run("--nope")
    assert bad.returncode == 2 and bad.stderr.strip() and bad.stdout == ""

    missing = run("--allow-read")
    assert missing.returncode == 2 and missing.stderr.strip()

    nonexistent = run("--allow-read", str(tmp_path / "no_such_dir"))
    assert nonexistent.returncode == 2 and nonexistent.stderr.strip()
    assert nonexistent.stdout == ""

    negative_seed = run("--seed", "-1")
    assert negative_seed.returncode == 2 and "--seed" in negative_seed.stderr

    negative_timeout = run("--timeout-secs", "-1")
    assert negative_timeout.returncode == 2 and "--timeout-secs" in negative_timeout.stderr


def test_mcp_timeout_blocks_concurrent_next_call_until_finished(monkeypatch) -> None:
    """超时后在途线程仍存活时拒绝下一调用，线程结束后恢复（避免并发写同一输出）。"""
    import time

    import handwritesim.mcp_server as mcp
    from handwritesim.agent_ops import FilePolicy

    release = threading.Event()

    def slow_call(policy, name, args, default_seed=0, *, cancel_check=None):
        release.wait(2.0)
        return {"ok": True}

    monkeypatch.setattr(mcp, "call_tool", slow_call)
    server = mcp.MCPServer(FilePolicy(None, None, overwrite=True), timeout=0.02)
    first = server._call_tool_result("capabilities", {})
    assert first["isError"] is True and "超时" in first["content"][0]["text"]
    second = server._call_tool_result("capabilities", {})
    assert second["isError"] is True
    assert "仍在收尾" in second["content"][0]["text"]
    release.set()
    time.sleep(0.15)
    third = server._call_tool_result("capabilities", {})
    assert third["isError"] is False
