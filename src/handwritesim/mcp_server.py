"""手写模拟器 MCP 服务（stdio，无状态）。

协议：JSON-RPC 2.0 over stdio，每行一条消息（MCP stdio transport）。
只实现本地 Agent 需要的最小子集：initialize、notifications/initialized（通知不回复）、
ping、tools/list、tools/call。工具实现在 handwritesim.agent_ops，本模块只负责协议与
参数校验 / 超时包装。

启动示例：
    handwrite-mcp --allow-read D:\\docs --allow-write D:\\out
缺省读写根目录均为当前工作目录；--overwrite 允许覆盖；单次工具调用可用
overwrite=true 显式允许覆盖。
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
import threading
from typing import Any

from . import __version__
from . import agent_ops
from .agent_ops import AgentError, FilePolicy

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "handwrite-sim"


# ---------------------------------------------------------------------------
# 工具定义（tools/list 的 inputSchema 与参数校验共用一份）
# ---------------------------------------------------------------------------
def _object_schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


_PARAMS_PROP = {
    "type": "object",
    "description": "与 HandwritingParams 同构的 snake_case JSON",
}
_SEED_PROP = {"type": "integer", "minimum": 0}
_OVERWRITE_PROP = {
    "type": "boolean",
    "description": "允许覆盖已有文件/非空输出目录（也可用服务启动参数 --overwrite）",
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "capabilities",
        "description": "获取接口能力、版本、平台与操作列表。",
        "inputSchema": _object_schema({}),
    },
    {
        "name": "validate_params",
        "description": "校验手写参数（snake_case，与 HandwritingParams 同构），返回规范化参数与 warnings。",
        "inputSchema": _object_schema({"params": _PARAMS_PROP}, ["params"]),
    },
    {
        "name": "render_preview",
        "description": "渲染第一页预览 PNG 到 out_dir（preview-{seed}-0.png），返回路径与尺寸。",
        "inputSchema": _object_schema(
            {
                "params": _PARAMS_PROP,
                "out_dir": {"type": "string", "description": "输出目录（须在 --allow-write 根内）"},
                "seed": _SEED_PROP,
                "overwrite": _OVERWRITE_PROP,
            },
            ["params", "out_dir"],
        ),
    },
    {
        "name": "export_png",
        "description": "全分辨率导出 PNG（0.png、1.png…）到 out_dir（目录需为空或允许覆盖）。",
        "inputSchema": _object_schema(
            {
                "params": _PARAMS_PROP,
                "out_dir": {"type": "string", "description": "输出目录（须在 --allow-write 根内）"},
                "seed": _SEED_PROP,
                "overwrite": _OVERWRITE_PROP,
            },
            ["params", "out_dir"],
        ),
    },
    {
        "name": "export_pdf",
        "description": "导出位图层 PDF 到 out_path（默认不覆盖已有文件）。",
        "inputSchema": _object_schema(
            {
                "params": _PARAMS_PROP,
                "out_path": {"type": "string", "description": "输出 PDF 文件路径（须在 --allow-write 根内）"},
                "seed": _SEED_PROP,
                "overwrite": _OVERWRITE_PROP,
            },
            ["params", "out_path"],
        ),
    },
    {
        "name": "measure_regions",
        "description": "复用引擎排版测量每个 region 所需高度（needed_h）与主文本所需页高（px）。",
        "inputSchema": _object_schema(
            {"params": _PARAMS_PROP, "seed": _SEED_PROP}, ["params"]
        ),
    },
    {
        "name": "list_fonts",
        "description": "列出系统字体与资产目录（assets/、fonts/）内的字体。",
        "inputSchema": _object_schema({}),
    },
    {
        "name": "detect_grid",
        "description": "识别背景稿纸的格子（格宽/行步进/原点/格数）；没有方格时返回 null。",
        "inputSchema": _object_schema(
            {
                "background_path": {
                    "type": "string",
                    "description": "稿纸背景图片路径（须在 --allow-read 根内）",
                }
            },
            ["background_path"],
        ),
    },
]

TOOLS_BY_NAME = {tool["name"]: tool for tool in TOOL_DEFINITIONS}


# ---------------------------------------------------------------------------
# 参数校验辅助
# ---------------------------------------------------------------------------
_TYPE_LABELS = {"object": "JSON 对象", "string": "字符串", "integer": "整数", "boolean": "布尔值"}


def _check_arguments(tool: dict[str, Any], args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise AgentError("arguments 必须是 JSON 对象")
    schema = tool["inputSchema"]
    allowed = set(schema.get("properties", {}))
    unknown = sorted(str(key) for key in args if key not in allowed)
    if unknown:
        raise AgentError(f"未知参数：{', '.join(unknown)}")
    for name in schema.get("required", []):
        if name not in args or args[name] is None:
            prop_type = schema["properties"][name].get("type", "value")
            label = _TYPE_LABELS.get(prop_type, prop_type)
            raise AgentError(f"缺少参数 {name}（{label}）")
    return args


def _arg_str(args: dict[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str):
        raise AgentError(f"参数 {name} 必须是字符串")
    return value


def _arg_seed(args: dict[str, Any], default: int) -> int:
    value = args.get("seed")
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AgentError("seed 需要非负整数")
    return value


def _arg_bool(args: dict[str, Any], name: str, default: bool = False) -> bool:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise AgentError(f"{name} 需要布尔值")
    return value


def _arg_params(args: dict[str, Any]) -> Any:
    value = args.get("params")
    if value is None:
        raise AgentError("缺少参数 params（HandwritingParams 对象）")
    if not isinstance(value, dict):
        raise AgentError("params 必须是 JSON 对象（与 HandwritingParams 同构）")
    return value


# ---------------------------------------------------------------------------
# 工具分发
# ---------------------------------------------------------------------------
def call_tool(
    policy: FilePolicy,
    name: str,
    args: Any,
    default_seed: int = 0,
    *,
    cancel_check=None,
) -> Any:
    """分发一个工具调用；失败抛 AgentError（MCP 层转成 isError: true）。"""
    if name not in TOOLS_BY_NAME:
        raise AgentError(f"未知工具：{name}")
    tool = TOOLS_BY_NAME[name]
    args = _check_arguments(tool, args if args is not None else {})
    call_policy = policy.with_overwrite(policy.overwrite or _arg_bool(args, "overwrite", False))
    if name == "capabilities":
        return agent_ops.capabilities()
    if name == "list_fonts":
        return agent_ops.list_fonts(call_policy)
    if name == "validate_params":
        params_data = _arg_params(args)
        params, warnings = agent_ops.parse_params_data(params_data)
        result = agent_ops.validate_params(
            params, policy=call_policy, warnings=warnings, require_text=False
        )
        if not result["ok"]:
            raise AgentError("参数错误：\n" + "\n".join(result["errors"]))
        return {
            "ok": True,
            "errors": [],
            "warnings": result["warnings"],
            "params": agent_ops.normalized_params(params),
        }
    if name == "detect_grid":
        return agent_ops.detect_grid(call_policy, _arg_str(args, "background_path"))
    if name == "render_preview":
        return agent_ops.render_preview(
            call_policy,
            _arg_params(args),
            _arg_str(args, "out_dir"),
            seed=_arg_seed(args, default_seed),
            cancel_check=cancel_check,
        )
    if name == "export_png":
        return agent_ops.export_png(
            call_policy,
            _arg_params(args),
            _arg_str(args, "out_dir"),
            seed=_arg_seed(args, default_seed),
            cancel_check=cancel_check,
        )
    if name == "export_pdf":
        return agent_ops.export_pdf(
            call_policy,
            _arg_params(args),
            _arg_str(args, "out_path"),
            seed=_arg_seed(args, default_seed),
            cancel_check=cancel_check,
        )
    if name == "measure_regions":
        return agent_ops.measure(
            call_policy, _arg_params(args), seed=_arg_seed(args, default_seed)
        )
    raise AgentError(f"未知工具：{name}")


# ---------------------------------------------------------------------------
# JSON-RPC 协议
# ---------------------------------------------------------------------------
def error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": int(code), "message": str(message)},
    }


def initialize_result(params: Any) -> dict[str, Any]:
    """握手：仅实现 2024-11-05 子集，不支持时按规范返回服务端支持的版本。"""
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": SERVER_NAME, "version": __version__},
    }


class MCPServer:
    """无状态 MCP 服务端：每次工具调用只依赖传入参数与文件策略。"""

    def __init__(self, policy: FilePolicy, *, seed: int = 0, timeout: float = 120.0) -> None:
        self.policy = policy
        self.seed = int(seed)
        self.timeout = float(timeout)
        # 超时后仍在收尾的线程：后续调用必须等它结束，避免并发写同一输出/缓存
        self._inflight: threading.Thread | None = None
        self._inflight_name = ""

    def handle(self, message: Any) -> dict[str, Any] | None:
        """处理一条 JSON-RPC 消息；通知（无 id）返回 None。"""
        if not isinstance(message, dict):
            return error_response(None, -32600, "无效的 JSON-RPC 请求：必须是 JSON 对象")
        if "id" not in message:
            # 通知（如 notifications/initialized）：不需要回复。
            return None
        req_id = message.get("id")
        if message.get("jsonrpc") != "2.0":
            return error_response(req_id, -32600, '无效的 JSON-RPC 请求：jsonrpc 必须为 "2.0"')
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return error_response(req_id, -32600, "缺少 method")
        params = message.get("params")
        if method == "initialize":
            result = initialize_result(params)
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOL_DEFINITIONS}
        elif method == "tools/call":
            if not isinstance(params, dict):
                return error_response(req_id, -32602, "tools/call 参数必须是 JSON 对象")
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name:
                return error_response(req_id, -32602, "tools/call 缺少 name")
            arguments = params.get("arguments", {})
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": "arguments 必须是 JSON 对象"}],
                        "isError": True,
                    },
                }
            result = self._call_tool_result(tool_name, arguments)
        else:
            return error_response(req_id, -32601, f"不支持的方法：{method}")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _call_tool_result(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            payload = self._call_with_timeout(name, arguments)
        except AgentError as exc:
            return {
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            }
        except Exception as exc:  # noqa: BLE001 - 协议层不崩溃，错误进 isError
            return {
                "content": [{"type": "text", "text": f"内部错误：{exc}"}],
                "isError": True,
            }
        try:
            text = json.dumps(payload, ensure_ascii=False, indent=2)
        except (TypeError, ValueError) as exc:
            return {
                "content": [{"type": "text", "text": f"工具结果序列化失败：{exc}"}],
                "isError": True,
            }
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def _call_with_timeout(self, name: str, arguments: dict[str, Any]) -> Any:
        previous = self._inflight
        if previous is not None:
            if previous.is_alive():
                raise AgentError(
                    f"上一次工具调用（{self._inflight_name}）已超时且仍在收尾，"
                    "请稍后重试或重启 MCP 服务"
                )
            self._inflight = None
            self._inflight_name = ""
        box: dict[str, Any] = {}
        cancel = threading.Event()

        def runner() -> None:
            try:
                box["value"] = call_tool(
                    self.policy, name, arguments, self.seed,
                    cancel_check=cancel.is_set,
                )
            except BaseException as exc:  # noqa: BLE001 - 传回主线程处理
                box["error"] = exc

        thread = threading.Thread(target=runner, name="handwrite-mcp-tool", daemon=True)
        thread.start()
        thread.join(self.timeout)
        if thread.is_alive():
            # 通知导出/预览在页间停止，避免已返回超时后仍继续写文件；
            # 线程无法被 Python 强行终止，故记录 inflight，阻止下一调用并发执行。
            cancel.set()
            self._inflight = thread
            self._inflight_name = name
            seconds = int(self.timeout) if float(self.timeout).is_integer() else self.timeout
            raise AgentError(f"操作超时（{seconds} 秒）")
        if "error" in box:
            exc = box["error"]
            if isinstance(exc, AgentError):
                raise exc
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise exc
            raise AgentError(f"工具执行失败：{exc}") from exc
        return box.get("value")


def serve(server: MCPServer, stdin: Any = None, stdout: Any = None) -> int:
    """按行读取 JSON-RPC 消息并写出响应；EOF 正常返回 0。"""
    in_stream = stdin if stdin is not None else getattr(sys.stdin, "buffer", sys.stdin)
    out_stream = stdout if stdout is not None else getattr(sys.stdout, "buffer", sys.stdout)
    while True:
        try:
            raw = in_stream.readline()
        except KeyboardInterrupt:
            break
        except OSError:
            break
        if not raw:
            break
        try:
            line = raw.decode("utf-8").strip() if isinstance(raw, (bytes, bytearray)) else str(raw).strip()
        except UnicodeDecodeError as exc:
            response: dict[str, Any] | None = error_response(None, -32700, f"JSON 解析失败：{exc}")
        else:
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                response = error_response(None, -32700, f"JSON 解析失败：{exc}")
            else:
                response = server.handle(message)
        if response is None:
            continue
        # ensure_ascii=True：把孤立代理项等非 UTF-8 可编码字符转义成 \\uXXXX，
        # 避免收到形如 {"id":"\\ud800"} 的请求时在写响应阶段编码失败退出。
        text = json.dumps(response, ensure_ascii=True, separators=(",", ":")) + "\n"
        try:
            if isinstance(out_stream, io.TextIOBase):
                out_stream.write(text)
            else:
                out_stream.write(text.encode("utf-8"))
            out_stream.flush()
        except (BrokenPipeError, OSError, UnicodeEncodeError):
            break
    return 0


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------
def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="handwrite-mcp",
        description="手写模拟器 MCP 服务（stdio，JSON-RPC 2.0，每行一条消息）；工具与 handwrite-cli 共用 agent_ops。",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--allow-read",
        action="append",
        default=None,
        metavar="DIR",
        help="允许读取的根目录（可重复；缺省为当前工作目录）",
    )
    parser.add_argument(
        "--allow-write",
        action="append",
        default=None,
        metavar="DIR",
        help="允许写入的根目录（可重复；缺省为当前工作目录）",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="允许覆盖已有文件/非空输出目录（默认拒绝；单次调用也可传 overwrite=true）",
    )
    parser.add_argument("--seed", type=int, default=0, help="默认随机种子（默认 0）")
    parser.add_argument(
        "--timeout-secs",
        type=float,
        default=120.0,
        help="单次工具调用超时秒数（默认 120）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.seed < 0:
        parser.error("--seed 需要非负整数")
    if not math.isfinite(args.timeout_secs) or args.timeout_secs < 0:
        parser.error("--timeout-secs 需要非负有限数值")
    try:
        policy = FilePolicy(
            args.allow_read,
            args.allow_write,
            overwrite=args.overwrite,
            default_cwd=True,
        )
    except AgentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    server = MCPServer(policy, seed=args.seed, timeout=args.timeout_secs)
    return serve(server)


if __name__ == "__main__":
    raise SystemExit(main())
