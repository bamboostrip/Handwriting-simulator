"""Agent 子命令 / 文件策略 / 打包入口测试（CLI 侧）。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

import handwritesim
from handwritesim import agent_ops, cli
from handwritesim.agent_ops import AgentError, FilePolicy, check_params_files
from handwritesim.core import presets
from handwritesim.core.models import (
    HandwritingParams,
    HandwritingRole,
    Paragraph,
    TextRegion,
    TextRun,
)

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


def _font_copy(tmp_path: Path) -> Path:
    src = _source_font()
    dst = tmp_path / "fonts" / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copyfile(src, dst)
    return dst


def _make_bg(tmp_path: Path, size: tuple[int, int] = (420, 360), name: str = "bg.png") -> Path:
    bg = tmp_path / name
    bg.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "white").save(bg)
    return bg


def _base_params(tmp_path: Path, **overrides) -> dict:
    font = _font_copy(tmp_path)
    bg = _make_bg(tmp_path)
    data = {
        "font_path": str(font),
        "background_path": str(bg),
        "font_size": 36,
        "line_spacing": 48,
        "word_spacing": 5,
    }
    data.update(overrides)
    return data


def _json_out(capsys) -> dict:
    captured = capsys.readouterr()
    return json.loads(captured.out)


# ---------------------------------------------------------------------------
# capabilities / validate / measure / list-fonts
# ---------------------------------------------------------------------------
def test_capabilities_cli_json(capsys) -> None:
    assert cli.main(["capabilities"]) == 0
    data = _json_out(capsys)
    assert {"name", "version", "protocols", "operations", "notes"} <= set(data)
    assert data["version"] == handwritesim.__version__
    assert "cli" in data["protocols"] and "mcp-stdio" in data["protocols"]
    for tool in (
        "capabilities",
        "validate_params",
        "render_preview",
        "export_png",
        "export_pdf",
        "measure_regions",
        "list_fonts",
        "detect_grid",
    ):
        assert tool in data["operations"]
    assert data["notes"] and all(isinstance(note, str) for note in data["notes"])


def test_validate_cli_preset_params_and_errors(tmp_path: Path, capsys) -> None:
    font = _font_copy(tmp_path)
    bg = _make_bg(tmp_path)
    params_dict = {
        "font_path": str(font),
        "background_path": str(bg),
        "font_size": 36,
        "line_spacing": 48,
        "word_spacing": 5,
        "text": "校验测试",
        "regions": [{"x": 10, "y": 10, "w": 120, "h": 50, "text": "区域", "page": 1}],
    }
    preset = tmp_path / "preset.json"
    presets.save_json(HandwritingParams(font_path=str(font), background_path=str(bg)), preset)

    # --preset：与现有预设同构（不含文本），应通过并给出无内容警告
    rc = cli.main(["validate", "--preset", str(preset)])
    data = _json_out(capsys)
    assert rc == 0
    assert data["ok"] is True and data["errors"] == []
    assert isinstance(data["warnings"], list) and data["warnings"]

    # --params 内联 JSON（含 regions）
    rc = cli.main(["validate", "--params", json.dumps(params_dict, ensure_ascii=False)])
    data = _json_out(capsys)
    assert rc == 0 and data["ok"] is True and data["errors"] == []

    # --params 为预设包装的 JSON 文件
    param_file = tmp_path / "params.json"
    param_file.write_text(
        json.dumps({"version": 2, "params": params_dict}, ensure_ascii=False), encoding="utf-8"
    )
    rc = cli.main(["validate", "--params", str(param_file)])
    data = _json_out(capsys)
    assert rc == 0 and data["ok"] is True

    # 未知字段只告警不失败
    unknown = dict(params_dict, unknown_field=1)
    rc = cli.main(["validate", "--params", json.dumps(unknown, ensure_ascii=False)])
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert rc == 0 and data["ok"] is True
    assert any("未知字段" in warning for warning in data["warnings"])

    # 字体文件不存在 → errors + 退出码 2
    bad = dict(params_dict, font_path=str(tmp_path / "missing.ttf"))
    rc = cli.main(["validate", "--params", json.dumps(bad, ensure_ascii=False)])
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert rc == 2 and data["ok"] is False and data["errors"]
    assert "字体文件不存在" in "\n".join(data["errors"])
    assert captured.err.strip()

    # 非法 JSON → 结构化错误 + stderr + 退出码 2
    rc = cli.main(["validate", "--params", "{not json"])
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert rc == 2 and data["ok"] is False and "JSON" in data["errors"][0]
    assert captured.err.strip()


def test_validate_cli_allow_read_rejects_outside_files(tmp_path: Path, capsys) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    font_src = _source_font()
    outside_font = outside / font_src.name
    shutil.copyfile(font_src, outside_font)
    outside_bg = _make_bg(outside)
    params_dict = {
        "font_path": str(outside_font),
        "background_path": str(outside_bg),
        "text": "越界测试",
    }
    rc = cli.main([
        "validate",
        "--params",
        json.dumps(params_dict, ensure_ascii=False),
        "--allow-read",
        str(allowed),
    ])
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    joined = "\n".join(data["errors"])
    assert rc == 2 and data["ok"] is False
    assert "拒绝读取" in joined
    assert "font_path" in joined and "background_path" in joined
    assert "拒绝读取" in captured.err

    # 将 outside 纳入读根后通过
    rc = cli.main([
        "validate",
        "--params",
        json.dumps(params_dict, ensure_ascii=False),
        "--allow-read",
        str(tmp_path),
    ])
    data = _json_out(capsys)
    assert rc == 0 and data["ok"] is True


def test_measure_cli_regions_and_document(tmp_path: Path, capsys) -> None:
    font = _font_copy(tmp_path)
    bg = _make_bg(tmp_path)
    long_text = "区域文字很长很长，需要换行多次才能放下的测试内容。"
    params_dict = {
        "font_path": str(font),
        "background_path": str(bg),
        "text": "这是一段用于测量排版高度的主文本，看看需要多高。",
        "font_size": 36,
        "line_spacing": 48,
        "word_spacing": 5,
        "regions": [
            {"x": 10, "y": 10, "w": 150, "h": 40, "text": long_text, "page": 1},
            {"x": 10, "y": 200, "w": 300, "h": 150, "text": "短区域", "page": 1},
        ],
    }
    rc = cli.main(["measure", "--params", json.dumps(params_dict, ensure_ascii=False)])
    data = _json_out(capsys)
    assert rc == 0 and data["ok"] is True
    assert data["page_width"] == 420 and data["page_height"] == 360
    regions = data["regions"]
    assert [r["index"] for r in regions] == [0, 1]
    narrow, short = regions
    assert narrow["has_text"] is True and narrow["fits"] is False
    assert narrow["needed_h"] > 40 and narrow["truncated"] is False
    assert short["needed_h"] > 0 and short["needed_h"] <= 150 and short["fits"] is True
    doc = data["document"]
    assert doc["mode"] == "text"
    assert doc["page_width"] == 420 and doc["page_height"] == 360
    assert doc["needed_height"] > 0 and doc["pages"] >= 1
    assert set(doc) >= {"mode", "needed_height", "fits", "pages", "truncated"}

    # 同一内容在更宽区域所需高度更小（测量来自真实排版而非硬编码）
    wide = dict(
        params_dict,
        regions=[{"x": 10, "y": 10, "w": 380, "h": 40, "text": long_text, "page": 1}],
    )
    rc = cli.main(["measure", "--params", json.dumps(wide, ensure_ascii=False)])
    wide_data = _json_out(capsys)
    assert rc == 0
    assert wide_data["regions"][0]["needed_h"] < narrow["needed_h"]

    # --preset 也可含 regions（手写 JSON 预设）且结果与 --params 一致
    preset_file = tmp_path / "measure_preset.json"
    preset_file.write_text(
        json.dumps({"version": 2, "params": params_dict}, ensure_ascii=False), encoding="utf-8"
    )
    rc = cli.main(["measure", "--preset", str(preset_file)])
    preset_data = _json_out(capsys)
    assert rc == 0
    assert [r["needed_h"] for r in preset_data["regions"]] == [r["needed_h"] for r in regions]
    assert preset_data["document"]["needed_height"] == doc["needed_height"]

    # 区域/文档测量不产生输出文件
    assert sorted(p.name for p in tmp_path.glob("measure_preset*")) == ["measure_preset.json"]


def test_measure_cli_paragraphs_and_errors(tmp_path: Path, capsys) -> None:
    font = _font_copy(tmp_path)
    bg = _make_bg(tmp_path)
    params_dict = {
        "font_path": str(font),
        "background_path": str(bg),
        "font_size": 36,
        "line_spacing": 48,
        "paragraphs": [
            {"text": "第一段文字比较长，需要换行几次来观察文档排版高度。" * 2},
            {"text": "第二段。"},
        ],
    }
    rc = cli.main(["measure", "--params", json.dumps(params_dict, ensure_ascii=False)])
    data = _json_out(capsys)
    assert rc == 0 and data["document"]["mode"] == "paragraphs"
    assert data["document"]["needed_height"] > 360
    assert data["document"]["fits"] is False and data["document"]["pages"] >= 1

    # 缺字体（有文本）→ 参数错误 exit 2，stderr 给出原因
    bad = dict(params_dict, font_path="")
    rc = cli.main(["measure", "--params", json.dumps(bad, ensure_ascii=False)])
    captured = capsys.readouterr()
    assert rc == 2 and captured.out == ""
    assert "参数错误" in captured.err and "未指定字体文件" in captured.err

    # --allow-read 越界 → 拒绝读取 exit 2
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    rc = cli.main([
        "measure",
        "--params",
        json.dumps(params_dict, ensure_ascii=False),
        "--allow-read",
        str(allowed),
    ])
    captured = capsys.readouterr()
    assert rc == 2 and captured.out == ""
    assert "拒绝读取" in captured.err


def test_list_fonts_cli_json_and_text(tmp_path: Path, capsys, monkeypatch) -> None:
    asset_root = tmp_path / "asset_root"
    (asset_root / "assets").mkdir(parents=True)
    (asset_root / "fonts").mkdir(parents=True)
    (asset_root / "assets" / "alpha.ttf").write_bytes(b"not a real font")
    (asset_root / "fonts" / "beta.otf").write_bytes(b"not a real font")
    monkeypatch.setattr(agent_ops, "assets_root", lambda: str(asset_root))

    assert cli.main(["list-fonts", "--json"]) == 0
    data = _json_out(capsys)
    fonts = data["fonts"]
    assert data["count"] == len(fonts)
    for item in fonts:
        assert set(item) == {"name", "path", "source"}
        assert item["source"] in ("system", "assets")
    asset_names = {item["name"] for item in fonts if item["source"] == "assets"}
    assert {"alpha", "beta"} <= asset_names

    assert cli.main(["list-fonts"]) == 0
    text_out = capsys.readouterr().out
    assert "alpha" in text_out and "beta" in text_out
    assert "共 " in text_out and "个字体" in text_out


def test_list_fonts_allow_read_filters_system_fonts(tmp_path: Path, capsys, monkeypatch) -> None:
    asset_root = tmp_path / "asset_root"
    (asset_root / "assets").mkdir(parents=True)
    (asset_root / "assets" / "alpha.ttf").write_bytes(b"not a real font")
    monkeypatch.setattr(agent_ops, "assets_root", lambda: str(asset_root))
    assert cli.main(["list-fonts", "--json", "--allow-read", str(asset_root)]) == 0
    data = _json_out(capsys)
    assert data["fonts"]
    for item in data["fonts"]:
        assert Path(item["path"]).resolve().is_relative_to(asset_root.resolve())
        assert item["source"] == "assets"


def test_utf8_bom_params_and_preset_accepted(tmp_path: Path, capsys) -> None:
    params = _base_params(tmp_path)
    params_file = tmp_path / "params_bom.json"
    params_file.write_bytes(
        b"\xef\xbb\xbf" + json.dumps(params, ensure_ascii=False).encode("utf-8")
    )
    assert cli.main(["validate", "--params", str(params_file), "--allow-read", str(tmp_path)]) == 0
    assert _json_out(capsys)["ok"] is True

    preset_file = tmp_path / "preset_bom.json"
    preset_file.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps({"version": 3, "params": params}, ensure_ascii=False).encode("utf-8")
    )
    assert cli.main(["validate", "--preset", str(preset_file), "--allow-read", str(tmp_path)]) == 0
    assert _json_out(capsys)["ok"] is True


def test_region_paragraph_validation_rejects_bad_align_and_indent(tmp_path: Path, capsys) -> None:
    params = _base_params(
        tmp_path,
        regions=[
            {
                "x": 10,
                "y": 10,
                "w": 200,
                "h": 100,
                "page": 1,
                "paragraphs": [{"text": "区域段落", "align": "bogus", "first_line_indent": "x"}],
            }
        ],
    )
    raw = json.dumps(params, ensure_ascii=False)
    assert cli.main(["validate", "--params", raw, "--allow-read", str(tmp_path)]) == 2
    data = _json_out(capsys)
    assert data["ok"] is False
    assert any("文字区域 1 的段落 1" in err for err in data["errors"])

    assert cli.main(["measure", "--params", raw, "--allow-read", str(tmp_path)]) == 2
    assert "文字区域 1 的段落 1" in capsys.readouterr().err

    # 合法区域段落仍应通过

    ok = _base_params(
        tmp_path,
        regions=[
            {
                "x": 10,
                "y": 10,
                "w": 200,
                "h": 100,
                "page": 1,
                "paragraphs": [{"text": "区域段落", "align": "center", "first_line_indent": 2}],
            }
        ],
    )
    assert cli.main(["validate", "--params", json.dumps(ok, ensure_ascii=False), "--allow-read", str(tmp_path)]) == 0
    assert _json_out(capsys)["ok"] is True


def test_measure_document_pages_honours_per_page_top_margins(tmp_path: Path) -> None:
    from handwritesim.core.engine_fast import FastEngine

    params = HandwritingParams.from_dict(
        _base_params(tmp_path, text="测" * 100, page_top_margins=[30, 200, 200, 200])
    )
    params.validate()
    measured = agent_ops.measure_params(FilePolicy([str(tmp_path)]), params, seed=0)
    expected = sum(1 for _ in FastEngine(seed=0).generate_pages(params))
    assert measured["document"]["pages"] == expected

    bare = HandwritingParams.from_dict(_base_params(tmp_path, text="测" * 100))
    bare.validate()
    bare_pages = agent_ops.measure_params(FilePolicy([str(tmp_path)]), bare, seed=0)["document"]["pages"]
    assert expected > bare_pages


def test_measure_grid_invalid_page_margin_reports_error_not_single_page(tmp_path: Path) -> None:
    params = _base_params(
        tmp_path,
        text="测试文本" * 50,
        font_size=28,
        page_top_margins=[50, 1000],
        grid={
            "x0": 20, "y0": 50, "cell_w": 40, "row_step": 49,
            "cell_h": 42, "cols": 9, "rows": 6, "center": True,
        },
    )
    with pytest.raises(AgentError) as exc:
        agent_ops.measure(FilePolicy([str(tmp_path)]), params)
    assert "上边距" in str(exc.value) or "格子" in str(exc.value)


def test_detect_grid_does_not_create_write_root(tmp_path: Path) -> None:
    bg = _make_bg(tmp_path)
    write_root = tmp_path / "should_not_exist"
    rc = cli.main([
        "detect-grid", "--background", str(bg),
        "--allow-read", str(tmp_path), "--allow-write", str(write_root),
    ])
    assert rc == 1
    assert not write_root.exists()


def test_export_png_rejects_symlink_target_outside_write_root(tmp_path: Path, capsys) -> None:
    root = tmp_path / "root"
    root.mkdir()
    font = _font_copy(root)
    bg = _make_bg(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "evil.png"
    outside_file.write_bytes(b"ORIGINAL")

    out = root / "out"
    out.mkdir()
    try:
        os.symlink(outside_file, out / "0.png")
    except (OSError, NotImplementedError):
        pytest.skip("当前环境无法创建符号链接")

    params = {
        "font_path": str(font),
        "background_path": str(bg),
        "text": "Hi",
    }
    policy = FilePolicy([str(root)], [str(root)], overwrite=True)
    with pytest.raises(AgentError) as exc:
        agent_ops.export_png(policy, params, str(out))
    assert "拒绝写入" in str(exc.value) or "允许写入" in str(exc.value)
    assert outside_file.read_bytes() == b"ORIGINAL"

    # 默认生成入口同样不能跟随输出目录内的符号链接写到写根之外
    cli_out = root / "cli_out"
    cli_out.mkdir()
    os.symlink(outside_file, cli_out / "0.png")
    rc = cli.main([
        "Hi", "--font", str(font), "--background", str(bg), "--out", str(cli_out),
        "--overwrite", "--allow-read", str(root), "--allow-write", str(root),
    ])
    assert rc == 2
    assert outside_file.read_bytes() == b"ORIGINAL"


@pytest.mark.parametrize(
    ("name", "needle"),
    [
        ("capabilities", "capabilities"),
        ("validate", "--preset"),
        ("measure", "--params"),
        ("list-fonts", "--json"),
        ("detect-grid", "--background"),
    ],
)
def test_subcommand_help(name: str, needle: str, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main([name, "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "usage:" in out.lower()
    assert needle in out


def test_default_help_does_not_expose_new_security_flags(capsys) -> None:
    """默认生成入口 --help 保持旧参数集合/顺序；安全参数仅隐藏兼容或由新子命令公开。"""
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    # 不再作为选项列出（仅在说明文字里提示用法）
    for flag in ("--allow-read", "--allow-write", "--overwrite"):
        assert f"  {flag}" not in out


def test_subcommand_argument_error_goes_to_stderr(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["validate"])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip()


# ---------------------------------------------------------------------------
# 默认生成用法 / overwrite / 文件策略
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("word", ["capabilities", "validate", "measure", "list-fonts"])
def test_subcommand_words_still_render_as_text(tmp_path: Path, word: str, capsys) -> None:
    """首参数恰好是子命令名，但带有生成选项时仍走默认生成（不劫持文本）。"""
    font = _font_copy(tmp_path)
    out = tmp_path / f"gen_{word}"
    rc = cli.main([
        word,
        "--font",
        str(font),
        "--out",
        str(out),
        "--preview-only",
        "--width",
        "180",
        "--height",
        "120",
    ])
    assert rc == 0
    assert (out / "preview.png").is_file()


def test_cli_overwrite_and_nonempty_dir_protection(tmp_path: Path, capsys) -> None:
    font = _font_copy(tmp_path)
    out = tmp_path / "preview_out"
    base = [
        "预览测试",
        "--font",
        str(font),
        "--out",
        str(out),
        "--preview-only",
        "--width",
        "180",
        "--height",
        "120",
    ]
    assert cli.main(base) == 0
    preview = out / "preview.png"
    first = preview.read_bytes()
    capsys.readouterr()
    assert cli.main(base) == 2
    err = capsys.readouterr().err
    assert "已存在" in err and "--overwrite" in err
    assert preview.read_bytes() == first
    assert cli.main([*base, "--overwrite"]) == 0
    assert (out / "preview.png").is_file()
    capsys.readouterr()

    batch = tmp_path / "batch_out"
    batch_args = [
        "批量测试",
        "--font",
        str(font),
        "--out",
        str(batch),
        "--width",
        "180",
        "--height",
        "120",
    ]
    assert cli.main(batch_args) == 0
    assert (batch / "0.png").is_file()
    capsys.readouterr()
    assert cli.main(batch_args) == 2
    err = capsys.readouterr().err
    assert "非空" in err and "--overwrite" in err
    assert cli.main([*batch_args, "--overwrite"]) == 0
    assert (batch / "0.png").is_file()


def test_cli_generation_allow_read_and_write_roots(tmp_path: Path, capsys) -> None:
    font = _font_copy(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    out = root / "out"
    # 字体在 allow-read 根之外 → 拒绝读取
    rc = cli.main([
        "文字",
        "--font",
        str(font),
        "--out",
        str(out),
        "--preview-only",
        "--width",
        "180",
        "--height",
        "120",
        "--allow-read",
        str(root),
    ])
    err = capsys.readouterr().err
    assert rc == 2 and "拒绝读取" in err
    assert not out.exists()

    # 输出在 allow-write 根之外 → 拒绝写入
    write_root = tmp_path / "write_root"
    write_root.mkdir()
    other_out = tmp_path / "other_out"
    rc = cli.main([
        "文字",
        "--font",
        str(font),
        "--out",
        str(other_out),
        "--preview-only",
        "--width",
        "180",
        "--height",
        "120",
        "--allow-read",
        str(tmp_path),
        "--allow-write",
        str(write_root),
    ])
    err = capsys.readouterr().err
    assert rc == 2 and "拒绝写入" in err
    assert not other_out.exists()

    # 根目录内正常生成
    ok_out = write_root / "ok_out"
    rc = cli.main([
        "文字",
        "--font",
        str(font),
        "--out",
        str(ok_out),
        "--preview-only",
        "--width",
        "180",
        "--height",
        "120",
        "--allow-read",
        str(tmp_path),
        "--allow-write",
        str(write_root),
    ])
    assert rc == 0
    assert (ok_out / "preview.png").is_file()


def test_file_policy_units(tmp_path: Path) -> None:
    root = tmp_path / "root"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    (other / "b.txt").write_text("x", encoding="utf-8")
    policy = FilePolicy([root], [root])
    assert policy.read_path(str(root / "a.txt")) == (root / "a.txt").resolve()
    with pytest.raises(AgentError, match="拒绝读取"):
        policy.read_path(str(other / "b.txt"))
    with pytest.raises(AgentError, match="无法访问"):
        policy.read_path(str(root / "missing.txt"))

    target = policy.write_file(str(root / "sub" / "new.txt"))
    assert target == (root / "sub" / "new.txt").resolve() and target.parent.is_dir()
    target.write_text("old", encoding="utf-8")
    with pytest.raises(AgentError, match="已存在"):
        policy.write_file(str(target))
    assert policy.with_overwrite(True).write_file(str(target)) == target.resolve()
    with pytest.raises(AgentError, match="拒绝写入"):
        policy.write_file(str(other / "new.txt"))
    with pytest.raises(AgentError, match="拒绝写入"):
        policy.write_file(str(root / ".." / "other" / "new.txt"))

    created = policy.write_dir(str(root / "a" / "b"))
    assert created.is_dir() and created == (root / "a" / "b").resolve()
    with pytest.raises(AgentError, match="拒绝写入"):
        policy.write_dir(str(other / "x" / "y"))
    assert not (other / "x").exists()

    empty = root / "empty"
    empty.mkdir()
    policy.ensure_dir_usable(empty)
    (empty / "f.txt").write_text("x", encoding="utf-8")
    with pytest.raises(AgentError, match="非空"):
        policy.ensure_dir_usable(empty)
    policy.with_overwrite(True).ensure_dir_usable(empty)

    cwd_policy = FilePolicy(default_cwd=True)
    assert cwd_policy.read_roots == (Path.cwd().resolve(),)
    assert cwd_policy.write_roots == (Path.cwd().resolve(),)
    with pytest.raises(AgentError, match="读取根目录不可用"):
        FilePolicy([tmp_path / "does_not_exist"], None)


def test_check_params_files_covers_role_region_run_and_pages(tmp_path: Path) -> None:
    root = tmp_path / "root"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    inside_font = root / "f.ttf"
    inside_font.write_bytes(b"x")
    inside_bg = root / "bg.png"
    inside_bg.write_bytes(b"x")
    outside_font = other / "bad.ttf"
    outside_font.write_bytes(b"x")
    outside_bg = other / "bad.png"
    outside_bg.write_bytes(b"x")
    policy = FilePolicy([root], [root])
    params = HandwritingParams(
        font_path=str(inside_font),
        background_path=str(outside_bg),
        roles=[HandwritingRole(id=0, name="默认", font_path=str(outside_font))],
        regions=[
            TextRegion(
                x=0,
                y=0,
                w=10,
                h=10,
                text="x",
                font_path=str(outside_font),
                paragraphs=[Paragraph(runs=[TextRun(text="x", font_file=str(outside_font))])],
            )
        ],
        paragraphs=[Paragraph(runs=[TextRun(text="x", font_file=str(outside_font))])],
        background_pages=[str(outside_bg)],
    )
    joined = "\n".join(check_params_files(policy, params))
    for needle in (
        "font_path",
        "background_path",
        "role 0 font_path",
        "region 0 font_path",
        "region 0 paragraph 0 run 0 font_file",
        "paragraph 0 run 0 font_file",
        "background_pages[0]",
    ):
        assert needle in joined
    assert "拒绝读取" in joined
    result = agent_ops.validate_params(params, policy=policy)
    assert result["ok"] is False
    assert result["errors"] and all("拒绝读取" in err for err in result["errors"])

    inside = HandwritingParams(font_path=str(inside_font), background_path=str(inside_bg))
    assert check_params_files(policy, inside) == []


def test_cli_subprocess_help_and_validate_exit_code(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    help_proc = subprocess.run(
        [sys.executable, "-m", "handwritesim.cli", "validate", "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=90,
    )
    assert help_proc.returncode == 0
    assert "--preset" in help_proc.stdout and "--params" in help_proc.stdout

    bad_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "handwritesim.cli",
            "validate",
            "--params",
            json.dumps({"font_path": "missing.ttf", "background_path": "missing.png"}),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=90,
    )
    assert bad_proc.returncode == 2
    assert bad_proc.stderr.strip()
    payload = json.loads(bad_proc.stdout)
    assert payload["ok"] is False and payload["errors"]


# ---------------------------------------------------------------------------
# 打包入口声明（不实际运行 PyInstaller）
# ---------------------------------------------------------------------------
def test_packaging_declares_cli_and_mcp_entries() -> None:
    pyproject = (_REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert 'handwrite-cli = "handwritesim.cli:main"' in pyproject
    assert 'handwrite-mcp = "handwritesim.mcp_server:main"' in pyproject

    spec_text = (_REPO / "HandWriteSim.spec").read_text(encoding="utf-8")
    # spec 必须是合法 Python 语法（PyInstaller 以 exec 执行 spec）
    compile(spec_text, "HandWriteSim.spec", "exec")
    assert "handwrite-cli" in spec_text and "handwrite-mcp" in spec_text
    assert "cli_entry.py" in spec_text and "mcp_entry.py" in spec_text
    assert "packaging" in spec_text

    build_ps1 = (_REPO / "build.ps1").read_text(encoding="utf-8-sig")
    assert "handwrite-cli.exe" in build_ps1 and "handwrite-mcp.exe" in build_ps1
    assert "function Copy-AgentExes" in build_ps1
    assert "Copy-AgentExes $staging" in build_ps1
    assert "Copy-AgentExes $fast" not in build_ps1
    # 只保留 GUI 单文件流程与产物名
    assert "HandWriteSim.exe" in build_ps1
    assert "HANDWRITESIM_ONEDIR" not in build_ps1
    assert "HANDWRITESIM_ONEDIR" not in spec_text
    assert "COLLECT(" not in spec_text

    for entry in ("packaging/cli_entry.py", "packaging/mcp_entry.py"):
        path = _REPO / entry
        assert path.is_file(), entry
        compile(path.read_text(encoding="utf-8"), entry, "exec")
    assert "handwritesim.cli" in (_REPO / "packaging" / "cli_entry.py").read_text(encoding="utf-8")
    assert "handwritesim.mcp_server" in (_REPO / "packaging" / "mcp_entry.py").read_text(encoding="utf-8")


def test_generated_white_background_uses_output_dir_and_is_cleaned(tmp_path, monkeypatch, capsys) -> None:
    """无背景时自动白纸：PDF 模式写到 PDF 所在允许目录、成功后可清理、不依赖 cwd 写权限。"""
    font = _source_font()
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    pdf_out = allowed / "out.pdf"
    ret = cli.main([
        "--font", str(font), "纯白纸张 PDF", "--pdf", str(pdf_out),
        "--allow-write", str(allowed),
    ])
    assert ret == 0, capsys.readouterr().err
    assert pdf_out.is_file()
    assert not (allowed / "__background__.png").exists()
    assert not (cwd / "output").exists()

    out_dir = tmp_path / "png_out"
    ret = cli.main(["--font", str(font), "纯白纸张图片", "--out", str(out_dir)])
    assert ret == 0
    assert (out_dir / "0.png").is_file()
    assert not (out_dir / "__background__.png").exists()

    preview_dir = tmp_path / "preview_out"
    ret = cli.main(["--font", str(font), "纯白纸张预览", "--preview-only", "--out", str(preview_dir)])
    assert ret == 0
    assert (preview_dir / "preview.png").is_file()
    assert not (preview_dir / "__background__.png").exists()


def test_measure_grid_multipage_reports_not_fitting(tmp_path) -> None:
    """格子模式跨页时 measure 的 document.fits 必须为 False（此前恒为 True）。"""
    data = _base_params(
        tmp_path,
        text="春风得意马蹄疾一日看尽长安花天街小雨润如酥草色遥看近却无最是一年春好处",
        font_size=28,
        grid={
            "x0": 10, "y0": 10, "cell_w": 40, "row_step": 36,
            "cell_h": 36, "cols": 5, "rows": 2, "center": True,
        },
    )
    result = agent_ops.measure(FilePolicy(None, None, overwrite=True), data, seed=0)
    doc = result["document"]
    assert doc["mode"] == "grid"
    assert doc["pages"] > 1
    assert doc["fits"] is False
    assert doc["needed_height"] == doc["page_height"] * doc["pages"]


def test_preset_with_subcommand_words_keeps_generation_compat(tmp_path, monkeypatch) -> None:
    """正文为 capabilities/list-fonts 且带 --preset 时仍按默认生成；validate/measure 保持子命令。"""
    assert cli._resolve_subcommand(["capabilities", "--preset", "p.json"]) is None
    assert cli._resolve_subcommand(["list-fonts", "--preset", "p.json"]) is None
    assert cli._resolve_subcommand(["validate", "--preset", "p.json"]) == "validate"
    assert cli._resolve_subcommand(["measure", "--preset", "p.json"]) == "measure"
    assert cli._resolve_subcommand(["capabilities"]) == "capabilities"

    # 真实走默认生成路径：预设提供字体/背景，正文为 "capabilities"
    class _FakeEngine:
        def __init__(self, *a, **k):
            pass

        def render_preview(self, params):
            assert params.text == "capabilities"
            return Image.new("RGB", (8, 8), "white")

    monkeypatch.setattr(cli, "HandwritingEngine", _FakeEngine)
    preset = tmp_path / "preset.json"
    presets.save_json(
        HandwritingParams(
            font_path=str(_font_copy(tmp_path)),
            background_path=str(_make_bg(tmp_path)),
        ),
        preset,
    )
    out = tmp_path / "out"
    rc = cli.main([
        "capabilities", "--preset", str(preset),
        "--preview-only", "--out", str(out),
    ])
    assert rc == 0 and (out / "preview.png").is_file()
