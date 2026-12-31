"""预设资源校验与回退测试。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from handwritesim.core.models import HandwritingParams, HandwritingRole, TextRegion
from handwritesim.core.preset_assets import (
    KIND_FALLBACK,
    KIND_MISSING,
    KIND_WRONG_TYPE,
    AssetFallback,
    AssetIssue,
    AssetReport,
    describe_issues,
    resolve_asset_fallbacks,
    validate_asset_references,
)


def _font(tmp_path: Path, name: str = "font.ttf") -> str:
    p = tmp_path / name
    p.write_bytes(b"fake font")
    return str(p)


def _image(tmp_path: Path, name: str = "bg.png") -> str:
    p = tmp_path / name
    p.write_bytes(b"fake image")
    return str(p)


def _pack_dir(tmp_path: Path, name: str = "sdt_pack") -> str:
    p = tmp_path / name
    p.mkdir()
    return str(p)


def _pack_zip(tmp_path: Path, name: str = "sdt.zip") -> str:
    p = tmp_path / name
    p.write_bytes(b"fake zip")
    return str(p)


def test_valid_files_and_pack_dir_reported_ok(tmp_path: Path) -> None:
    params = HandwritingParams(
        font_path=_font(tmp_path),
        background_path=_image(tmp_path),
        sdt_enabled=True,
        sdt_pack_path=_pack_dir(tmp_path),
        roles=[
            HandwritingRole(id=0, name="默认手写", font_path=""),
            HandwritingRole(id=2, name="手写1", font_path=_font(tmp_path, "role.ttf")),
        ],
        regions=[
            TextRegion(w=10, h=10, font_path=""),
            TextRegion(w=10, h=10, font_path=_font(tmp_path, "region.ttf")),
        ],
    )
    assert validate_asset_references(params) == []


def test_valid_pack_zip_is_accepted(tmp_path: Path) -> None:
    params = HandwritingParams(
        background_path=_image(tmp_path),
        sdt_enabled=True,
        sdt_pack_path=_pack_zip(tmp_path),
    )
    assert validate_asset_references(params) == []


def test_missing_font_reported(tmp_path: Path) -> None:
    missing = str(tmp_path / "nope.ttf")
    params = HandwritingParams(font_path=missing, background_path=_image(tmp_path))
    issues = validate_asset_references(params)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.field == "font_path"
    assert issue.kind == KIND_MISSING
    assert issue.path == missing
    assert missing in issue.message
    assert "主字体" in issue.message


def test_missing_background_reported(tmp_path: Path) -> None:
    missing = str(tmp_path / "nope.png")
    params = HandwritingParams(font_path=_font(tmp_path), background_path=missing)
    issues = validate_asset_references(params)
    assert [(i.field, i.kind, i.path) for i in issues] == [
        ("background_path", KIND_MISSING, missing)
    ]


def test_missing_background_pages_reported(tmp_path: Path) -> None:
    missing = str(tmp_path / "page2.png")
    params = HandwritingParams(
        background_path=_image(tmp_path, "page1.png"),
        background_pages=[_image(tmp_path, "page1.png"), missing],
    )
    issues = validate_asset_references(params)
    assert [(i.field, i.kind, i.path) for i in issues] == [
        ("background_pages[1]", KIND_MISSING, missing)
    ]
    assert "第 2 页" in issues[0].message


def test_sdt_not_checked_when_disabled(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing_sdt.zip")
    params = HandwritingParams(
        font_path=_font(tmp_path),
        background_path=_image(tmp_path),
        sdt_enabled=False,
        sdt_pack_path=missing,
    )
    assert validate_asset_references(params) == []


def test_sdt_checked_when_enabled(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing_sdt.zip")
    params = HandwritingParams(
        background_path=_image(tmp_path),
        sdt_enabled=True,
        sdt_pack_path=missing,
    )
    issues = validate_asset_references(params)
    assert [(i.field, i.kind, i.path) for i in issues] == [
        ("sdt_pack_path", KIND_MISSING, missing)
    ]
    assert "SDT" in issues[0].message


def test_role_font_missing_reported(tmp_path: Path) -> None:
    missing = str(tmp_path / "role_missing.ttf")
    params = HandwritingParams(
        background_path=_image(tmp_path),
        roles=[
            HandwritingRole(id=0, name="默认手写", font_path=""),
            HandwritingRole(id=2, name="批注", font_path=missing),
        ],
    )
    issues = validate_asset_references(params)
    assert len(issues) == 1
    assert issues[0].field == "roles[1].font_path"
    assert issues[0].kind == KIND_MISSING
    assert issues[0].path == missing
    assert "批注" in issues[0].message


def test_region_font_missing_reported(tmp_path: Path) -> None:
    missing = str(tmp_path / "region_missing.ttf")
    params = HandwritingParams(
        background_path=_image(tmp_path),
        regions=[
            TextRegion(w=10, h=10, font_path=""),
            TextRegion(w=10, h=10, font_path=missing),
        ],
    )
    issues = validate_asset_references(params)
    assert len(issues) == 1
    assert issues[0].field == "regions[1].font_path"
    assert issues[0].kind == KIND_MISSING
    assert issues[0].path == missing
    assert "文字区域 2" in issues[0].message


def test_directory_used_as_font_reports_wrong_type(tmp_path: Path) -> None:
    folder = tmp_path / "a_dir"
    folder.mkdir()
    params = HandwritingParams(font_path=str(folder), background_path=_image(tmp_path))
    issues = validate_asset_references(params)
    assert len(issues) == 1
    assert issues[0].kind == KIND_WRONG_TYPE
    assert issues[0].field == "font_path"
    assert issues[0].path == str(folder)


def test_empty_paths_are_never_reported() -> None:
    params = HandwritingParams(
        font_path="",
        background_path="",
        sdt_enabled=True,
        sdt_pack_path="",
        roles=[HandwritingRole(id=0, name="空", font_path="")],
        regions=[TextRegion(w=10, h=10, font_path="")],
    )
    assert validate_asset_references(params) == []


def test_resolve_no_issues_returns_equal_copy_untouched(tmp_path: Path) -> None:
    params = HandwritingParams(
        font_path=_font(tmp_path),
        background_path=_image(tmp_path),
        font_size=42,
        sdt_enabled=True,
        sdt_pack_path=_pack_zip(tmp_path),
    )
    resolved, report = resolve_asset_fallbacks(
        params,
        current_font_path=_font(tmp_path, "current.ttf"),
        current_background_path=_image(tmp_path, "current.png"),
        current_sdt_pack_path=_pack_dir(tmp_path),
    )
    assert report.ok
    assert report.issues == []
    assert report.fallbacks == []
    assert resolved == params
    assert resolved is not params


def test_resolve_font_and_keep_other_fields_without_mutating_input(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "missing.ttf")
    missing_bg = str(tmp_path / "missing.png")
    missing_sdt = str(tmp_path / "missing_sdt.zip")
    current_font = _font(tmp_path, "current.ttf")
    current_bg = _image(tmp_path, "current.png")
    current_sdt = _pack_zip(tmp_path, "current_sdt.zip")
    role_font = _font(tmp_path, "role.ttf")
    region_font = _font(tmp_path, "region.ttf")
    params = HandwritingParams(
        font_path=missing_font,
        background_path=missing_bg,
        text="要写的文字",
        font_size=42,
        word_spacing=7,
        red=10,
        green=20,
        blue=30,
        sdt_enabled=True,
        sdt_pack_path=missing_sdt,
        roles=[
            HandwritingRole(id=0, name="默认手写", font_path=""),
            HandwritingRole(id=2, name="批注", font_path=role_font, font_size=20),
        ],
        regions=[
            TextRegion(w=10, h=10, font_path=region_font, font_size=18),
        ],
    )
    original_snapshot = copy.deepcopy(params)

    resolved, report = resolve_asset_fallbacks(
        params,
        current_font_path=current_font,
        current_background_path=current_bg,
        current_sdt_pack_path=current_sdt,
    )

    assert resolved.font_path == current_font
    assert resolved.background_path == current_bg
    assert resolved.sdt_pack_path == current_sdt
    # 其它字段（含嵌套对象内容）原样保留
    assert resolved.text == "要写的文字"
    assert resolved.font_size == 42
    assert resolved.word_spacing == 7
    assert (resolved.red, resolved.green, resolved.blue) == (10, 20, 30)
    assert resolved.roles[1].font_path == role_font
    assert resolved.roles[1].font_size == 20
    assert resolved.regions[0].font_path == region_font
    assert resolved.regions[0].font_size == 18
    # 原对象未被修改
    assert params.font_path == missing_font
    assert params.background_path == missing_bg
    assert params.sdt_pack_path == missing_sdt
    assert params == original_snapshot
    # 深拷贝：嵌套对象不共享
    assert resolved is not params
    assert resolved.roles is not params.roles
    assert resolved.roles[1] is not params.roles[1]
    assert resolved.regions[0] is not params.regions[0]

    assert report.ok
    assert report.issues == []
    assert [(f.field, f.path, f.replacement) for f in report.fallbacks] == [
        ("font_path", missing_font, current_font),
        ("background_path", missing_bg, current_bg),
        ("sdt_pack_path", missing_sdt, current_sdt),
    ]
    assert all(f.kind == KIND_FALLBACK for f in report.fallbacks)


def test_resolve_without_any_fallback_reports_unresolved(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "missing.ttf")
    missing_bg = str(tmp_path / "missing.png")
    missing_sdt = str(tmp_path / "missing_sdt.zip")
    params = HandwritingParams(
        font_path=missing_font,
        background_path=missing_bg,
        sdt_enabled=True,
        sdt_pack_path=missing_sdt,
    )
    resolved, report = resolve_asset_fallbacks(
        params,
        current_font_path=str(tmp_path / "no_current.ttf"),
        current_background_path="",
        current_sdt_pack_path=str(tmp_path / "no_current_sdt.zip"),
    )
    assert not report.ok
    assert report.fallbacks == []
    assert [(i.field, i.kind, i.path) for i in report.issues] == [
        ("font_path", KIND_MISSING, missing_font),
        ("background_path", KIND_MISSING, missing_bg),
        ("sdt_pack_path", KIND_MISSING, missing_sdt),
    ]
    # 无可用回退时保留原值，且不修改入参
    assert resolved.font_path == missing_font
    assert resolved.background_path == missing_bg
    assert resolved.sdt_pack_path == missing_sdt
    assert params.font_path == missing_font


def test_resolve_partial_fallback_mixes_fallbacks_and_issues(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "missing.ttf")
    missing_bg = str(tmp_path / "missing.png")
    current_bg = _image(tmp_path, "current.png")
    params = HandwritingParams(font_path=missing_font, background_path=missing_bg)
    resolved, report = resolve_asset_fallbacks(
        params,
        current_font_path="",
        current_background_path=current_bg,
    )
    assert resolved.font_path == missing_font
    assert resolved.background_path == current_bg
    assert [(i.field, i.kind) for i in report.issues] == [("font_path", KIND_MISSING)]
    assert [(f.field, f.replacement) for f in report.fallbacks] == [
        ("background_path", current_bg)
    ]
    assert not report.ok


def test_resolve_role_and_region_fonts_use_current_font(tmp_path: Path) -> None:
    missing_role = str(tmp_path / "missing_role.ttf")
    missing_region = str(tmp_path / "missing_region.ttf")
    current_font = _font(tmp_path, "current.ttf")
    params = HandwritingParams(
        background_path=_image(tmp_path),
        roles=[HandwritingRole(id=2, name="批注", font_path=missing_role)],
        regions=[TextRegion(w=10, h=10, font_path=missing_region)],
    )
    resolved, report = resolve_asset_fallbacks(params, current_font_path=current_font)
    assert resolved.roles[0].font_path == current_font
    assert resolved.regions[0].font_path == current_font
    assert params.roles[0].font_path == missing_role
    assert params.regions[0].font_path == missing_region
    assert report.ok
    assert [(f.field, f.replacement) for f in report.fallbacks] == [
        ("roles[0].font_path", current_font),
        ("regions[0].font_path", current_font),
    ]


def test_resolve_role_and_region_fonts_clear_to_inherit_without_current(tmp_path: Path) -> None:
    missing_role = str(tmp_path / "missing_role.ttf")
    missing_region = str(tmp_path / "missing_region.ttf")
    main_font = _font(tmp_path, "main.ttf")
    params = HandwritingParams(
        font_path=main_font,
        background_path=_image(tmp_path),
        roles=[HandwritingRole(id=2, name="批注", font_path=missing_role)],
        regions=[TextRegion(w=10, h=10, font_path=missing_region)],
    )
    resolved, report = resolve_asset_fallbacks(params, current_font_path="")
    assert resolved.roles[0].font_path == ""
    assert resolved.regions[0].font_path == ""
    assert report.ok
    assert [(f.field, f.replacement) for f in report.fallbacks] == [
        ("roles[0].font_path", ""),
        ("regions[0].font_path", ""),
    ]
    assert main_font in report.fallbacks[0].message


def test_resolve_main_font_fallback_used_by_role_that_inherits(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "missing.ttf")
    missing_role = str(tmp_path / "missing_role.ttf")
    current_font = _font(tmp_path, "current.ttf")
    params = HandwritingParams(
        font_path=missing_font,
        background_path=_image(tmp_path),
        roles=[HandwritingRole(id=2, name="批注", font_path=missing_role)],
    )
    resolved, report = resolve_asset_fallbacks(params, current_font_path=current_font)
    assert resolved.font_path == current_font
    assert resolved.roles[0].font_path == current_font
    assert report.ok
    assert [(f.field, f.replacement) for f in report.fallbacks] == [
        ("font_path", current_font),
        ("roles[0].font_path", current_font),
    ]


def test_resolve_dir_font_falls_back(tmp_path: Path) -> None:
    folder = tmp_path / "font_dir"
    folder.mkdir()
    current_font = _font(tmp_path, "current.ttf")
    params = HandwritingParams(font_path=str(folder), background_path=_image(tmp_path))
    resolved, report = resolve_asset_fallbacks(params, current_font_path=current_font)
    assert resolved.font_path == current_font
    assert report.ok
    assert report.fallbacks[0].field == "font_path"


def test_resolve_pack_directory_fallback(tmp_path: Path) -> None:
    missing_sdt = str(tmp_path / "missing.zip")
    current_pack = _pack_dir(tmp_path, "current_pack")
    params = HandwritingParams(
        background_path=_image(tmp_path),
        sdt_enabled=True,
        sdt_pack_path=missing_sdt,
    )
    resolved, report = resolve_asset_fallbacks(
        params,
        current_sdt_pack_path=current_pack,
    )
    assert resolved.sdt_pack_path == current_pack
    assert report.ok
    assert [(f.field, f.replacement) for f in report.fallbacks] == [
        ("sdt_pack_path", current_pack)
    ]


def test_resolve_pack_not_checked_when_disabled(tmp_path: Path) -> None:
    missing_sdt = str(tmp_path / "missing.zip")
    params = HandwritingParams(
        background_path=_image(tmp_path),
        sdt_enabled=False,
        sdt_pack_path=missing_sdt,
    )
    resolved, report = resolve_asset_fallbacks(
        params,
        current_sdt_pack_path=_pack_zip(tmp_path),
    )
    assert resolved.sdt_pack_path == missing_sdt
    assert report.ok
    assert report.fallbacks == []
    assert report.issues == []


def test_resolve_all_empty_paths_no_error() -> None:
    params = HandwritingParams()
    resolved, report = resolve_asset_fallbacks(
        params,
        current_font_path="",
        current_background_path="",
        current_sdt_pack_path="",
    )
    assert resolved == params
    assert resolved is not params
    assert report.ok
    assert report.issues == []
    assert report.fallbacks == []


def test_resolve_missing_background_pages_stay_unresolved(tmp_path: Path) -> None:
    missing_page = str(tmp_path / "missing_page.png")
    current_bg = _image(tmp_path, "current.png")
    params = HandwritingParams(
        background_pages=[missing_page],
    )
    resolved, report = resolve_asset_fallbacks(
        params,
        current_background_path=current_bg,
    )
    assert resolved.background_pages == [missing_page]
    assert [(i.field, i.kind) for i in report.issues] == [
        ("background_pages[0]", KIND_MISSING)
    ]
    assert report.fallbacks == []


def test_resolve_does_not_swallow_validation_errors(tmp_path: Path) -> None:
    # 路径字段类型错误（而非缺失）必须抛出参数校验错误
    bad_font = HandwritingParams(font_path=123)  # type: ignore[arg-type]
    with pytest.raises(HandwritingParams.ValidationError):
        validate_asset_references(bad_font)
    with pytest.raises(HandwritingParams.ValidationError):
        resolve_asset_fallbacks(bad_font)

    bad_roles = HandwritingParams(background_path=_image(tmp_path), roles="oops")  # type: ignore[arg-type]
    with pytest.raises(HandwritingParams.ValidationError):
        validate_asset_references(bad_roles)

    bad_role_element = HandwritingParams(
        background_path=_image(tmp_path),
        roles=["not-a-role"],  # type: ignore[list-item]
    )
    with pytest.raises(HandwritingParams.ValidationError):
        validate_asset_references(bad_role_element)

    bad_region_font = HandwritingParams(
        background_path=_image(tmp_path),
        regions=[TextRegion(w=10, h=10, font_path=123)],  # type: ignore[arg-type]
    )
    with pytest.raises(HandwritingParams.ValidationError):
        resolve_asset_fallbacks(bad_region_font)

    with pytest.raises(HandwritingParams.ValidationError):
        validate_asset_references("not-params")  # type: ignore[arg-type]


def test_describe_issues_empty_returns_empty_string() -> None:
    assert describe_issues([]) == ""


def test_describe_issues_includes_field_path_and_suggestion(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "nope.ttf")
    params = HandwritingParams(
        font_path=missing_font,
        background_path=str(tmp_path / "nope.png"),
    )
    issues = validate_asset_references(params)
    text = describe_issues(issues)
    assert "font_path" in text
    assert "background_path" in text
    assert missing_font in text
    assert str(tmp_path / "nope.png") in text
    assert "建议" in text
    assert text.count("   建议：") == 2
    assert text.startswith("检测到以下资源问题")


def test_describe_issues_for_fallbacks_only(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "missing.ttf")
    current_font = _font(tmp_path, "current.ttf")
    params = HandwritingParams(font_path=missing_font, background_path=_image(tmp_path))
    _, report = resolve_asset_fallbacks(params, current_font_path=current_font)
    text = describe_issues(report.fallbacks)
    assert "font_path" in text
    assert missing_font in text
    assert current_font in text
    assert "建议" in text
    assert "已自动回退" in text


def test_describe_issues_mixed_report(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "missing.ttf")
    missing_bg = str(tmp_path / "missing.png")
    current_bg = _image(tmp_path, "current.png")
    params = HandwritingParams(font_path=missing_font, background_path=missing_bg)
    _, report = resolve_asset_fallbacks(
        params, current_font_path="", current_background_path=current_bg
    )
    text = describe_issues([*report.issues, *report.fallbacks])
    assert "font_path" in text
    assert "background_path" in text
    assert missing_font in text
    assert missing_bg in text
    assert current_bg in text
    assert "建议" in text


def test_describe_issues_handles_empty_message() -> None:
    issue = AssetIssue(field="font_path", kind=KIND_MISSING, path="/x/a.ttf", message="")
    text = describe_issues([issue])
    assert "font_path" in text
    assert "/x/a.ttf" in text
    assert "建议" in text


def test_serialization_roundtrip(tmp_path: Path) -> None:
    missing_font = str(tmp_path / "missing.ttf")
    missing_sdt = str(tmp_path / "missing.zip")
    current_font = _font(tmp_path, "current.ttf")
    params = HandwritingParams(
        font_path=missing_font,
        background_path=_image(tmp_path),
        sdt_enabled=True,
        sdt_pack_path=missing_sdt,
    )
    _, report = resolve_asset_fallbacks(
        params, current_font_path=current_font, current_sdt_pack_path=""
    )
    report.issues.append(
        AssetIssue(field="sdt_pack_path", kind=KIND_MISSING, path=missing_sdt, message="SDT 轨迹包不存在")
    )
    payload = json.loads(json.dumps(report.to_dict(), ensure_ascii=False))
    restored = AssetReport.from_dict(payload)
    assert restored.ok is False
    assert restored.issues == report.issues
    assert restored.fallbacks == report.fallbacks
    assert restored.fallbacks[0].field == "font_path"
    assert restored.fallbacks[0].replacement == current_font

    issue = AssetIssue(field="font_path", kind=KIND_WRONG_TYPE, path="/d", message="不是文件")
    assert AssetIssue.from_dict(issue.to_dict()) == issue
    fallback = AssetFallback(field="font_path", path="/a", replacement="/b", message="已回退")
    assert AssetFallback.from_dict(fallback.to_dict()) == fallback
    assert fallback.to_dict()["kind"] == KIND_FALLBACK
