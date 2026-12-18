"""预设读写测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from handwritesim.core import presets
from handwritesim.core.models import HandwritingParams, Paragraph, parse_color


def test_json_roundtrip(tmp_path: Path) -> None:
    params = HandwritingParams(font_size=42, word_spacing=7, red=10, font_path="a.ttf")
    path = tmp_path / "p.json"
    presets.save(path, params)
    loaded = presets.load(path)
    assert loaded.font_size == 42
    assert loaded.word_spacing == 7
    assert loaded.red == 10
    assert loaded.font_path == "a.ttf"


def test_json_saves_hex_color(tmp_path: Path) -> None:
    """新格式预设保存 #RRGGBB 颜色值，不再保存 red/green/blue 数字。"""
    params = HandwritingParams(red=255, green=128, blue=0, font_path="a.ttf")
    path = tmp_path / "p.json"
    presets.save(path, params)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["params"]["color"] == "#ff8000"
    assert "red" not in raw["params"]
    assert "green" not in raw["params"]
    assert "blue" not in raw["params"]
    loaded = presets.load(path)
    assert (loaded.red, loaded.green, loaded.blue) == (255, 128, 0)


def test_preset_excludes_text_and_paragraphs(tmp_path: Path) -> None:
    """预设只保存排版参数，text/paragraphs 不属于预设范围。"""
    params = HandwritingParams(
        text="正文内容",
        paragraphs=[Paragraph(text="段落", align="center")],
        font_path="a.ttf",
    )
    path = tmp_path / "p.json"
    presets.save(path, params)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert "text" not in raw["params"]
    assert "paragraphs" not in raw["params"]
    loaded = presets.load(path)
    assert loaded.text == ""
    assert loaded.paragraphs is None


def test_load_legacy_rgb_json(tmp_path: Path) -> None:
    """旧版预设（red/green/blue 数字）仍可正常载入。"""
    path = tmp_path / "old.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "params": {
                    "red": 10,
                    "green": 20,
                    "blue": 30,
                    "font_path": "a.ttf",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = presets.load(path)
    assert (loaded.red, loaded.green, loaded.blue) == (10, 20, 30)


def test_parse_color() -> None:
    assert parse_color("#ff8000") == (255, 128, 0)
    assert parse_color("FF8000") == (255, 128, 0)
    assert parse_color("  #4ca6a6  ") == (76, 166, 166)
    with pytest.raises(ValueError):
        parse_color("#ff80")
    with pytest.raises(ValueError):
        parse_color("#gg8000")
    with pytest.raises(ValueError):
        parse_color("")


def test_color_property() -> None:
    params = HandwritingParams(red=255, green=128, blue=0)
    assert params.color == "#ff8000"
    params.color = "#00ff00"
    assert (params.red, params.green, params.blue) == (0, 255, 0)


def test_legacy_roundtrip(tmp_path: Path) -> None:
    params = HandwritingParams(font_size=42, word_spacing=7, perturb_theta_sigma=0.05)
    path = tmp_path / "p.preset"
    presets.save(path, params)
    loaded = presets.load(path)
    assert loaded.font_size == 42
    assert loaded.word_spacing == 7
    assert abs(loaded.perturb_theta_sigma - 0.05) < 1e-9


def test_legacy_roundtrip_accepts_gui_integer_valued_floats(tmp_path: Path) -> None:
    """GUI 新读回的 2.0 等整数值必须能按旧格式写出、读回。"""
    params = HandwritingParams(
        word_spacing_sigma=0.0,
        line_spacing_sigma=3.0,
        font_size_sigma=2.0,
        perturb_x_sigma=4.0,
        perturb_y_sigma=5.0,
        perturb_theta_sigma=0.05,
    )
    for suffix in (".txt", ".preset"):
        path = tmp_path / f"p{suffix}"
        presets.save(path, params)
        raw = path.read_text(encoding="utf-8").splitlines()
        assert raw[6] == "0" and raw[8] == "3" and raw[10] == "2"
        assert raw[11] == "4" and raw[12] == "5" and raw[13] == "0.05"
        loaded = presets.load(path)
        assert (
            loaded.word_spacing_sigma,
            loaded.line_spacing_sigma,
            loaded.font_size_sigma,
            loaded.perturb_x_sigma,
            loaded.perturb_y_sigma,
        ) == (0, 3, 2, 4, 5)
        assert loaded.perturb_theta_sigma == pytest.approx(0.05)


def test_legacy_accepts_integral_float_spelling_but_rejects_fraction(tmp_path: Path) -> None:
    raw = HandwritingParams().to_lines()
    raw[6] = "2.0"
    assert HandwritingParams.from_lines(raw).word_spacing_sigma == 2
    raw[6] = "2.5"
    with pytest.raises(HandwritingParams.ValidationError, match="int"):
        HandwritingParams.from_lines(raw)
    raw[6] = "nan"
    with pytest.raises(HandwritingParams.ValidationError, match="int"):
        HandwritingParams.from_lines(raw)


def test_legacy_export_rejects_fractional_sigma_without_creating_file(tmp_path: Path) -> None:
    """新界面合法小数不能无损进旧格式：明确拒绝并提示改存 JSON，不静默截断。"""
    params = HandwritingParams(word_spacing_sigma=0.5)
    with pytest.raises(HandwritingParams.ValidationError, match=r"JSON"):
        params.to_lines()
    path = tmp_path / "fraction.preset"
    with pytest.raises(HandwritingParams.ValidationError, match=r"word_spacing_sigma"):
        presets.save(path, params)
    assert not path.exists()
    json_path = tmp_path / "fraction.json"
    presets.save(json_path, params)
    assert presets.load(json_path).word_spacing_sigma == 0.5


def test_to_from_lines() -> None:
    params = HandwritingParams(font_size=42, perturb_theta_sigma=0.05, font_path="a.ttf")
    rebuilt = HandwritingParams.from_lines(params.to_lines())
    assert rebuilt.font_size == 42
    assert abs(rebuilt.perturb_theta_sigma - 0.05) < 1e-9
    assert rebuilt.font_path == "a.ttf"


def test_from_lines_rejects_short() -> None:
    with pytest.raises(HandwritingParams.ValidationError):
        HandwritingParams.from_lines(["1", "2"])


# ----------------------------------------------------------------------
# 便携模式：相对路径按资产根目录（exe 旁）双向转换
# ----------------------------------------------------------------------


def _make_assets(tmp_path: Path) -> Path:
    """在 tmp_path 下构造便携目录结构并返回资产根。"""
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    (fonts / "a.ttf").write_bytes(b"fake font")
    backgrounds = tmp_path / "backgrounds"
    backgrounds.mkdir()
    (backgrounds / "paper.jpg").write_bytes(b"fake bg")
    (tmp_path / "presets").mkdir()
    return tmp_path


@pytest.fixture()
def portable_root(tmp_path: Path, monkeypatch) -> Path:
    """将资产根目录重定向到临时目录，避免污染项目根。"""
    root = _make_assets(tmp_path)
    monkeypatch.setattr(presets, "assets_root", lambda: str(root))
    return root


def test_to_portable_inside_assets(portable_root: Path) -> None:
    """资产根目录内的绝对路径应转为相对路径。"""
    font = str(portable_root / "fonts" / "a.ttf")
    assert presets.to_portable_path(font) == "fonts/a.ttf"


def test_to_portable_outside_assets(portable_root: Path, tmp_path: Path) -> None:
    """资产根目录外的绝对路径保持绝对路径（本机引用）。"""
    external = str(tmp_path.parent / "elsewhere" / "b.ttf")
    assert presets.to_portable_path(external) == external


def test_from_portable_resolves_to_assets(portable_root: Path) -> None:
    """相对路径按资产根目录解析为绝对路径。"""
    assert presets.from_portable_path("fonts/a.ttf") == str(
        portable_root / "fonts" / "a.ttf"
    )


def test_from_portable_absolute_kept(portable_root: Path) -> None:
    """绝对路径原样返回。"""
    absolute = str(portable_root / "fonts" / "a.ttf")
    assert presets.from_portable_path(absolute) == absolute


def test_from_portable_missing_falls_back(portable_root: Path) -> None:
    """相对路径对应文件不存在时回退原字符串，交由校验提示用户。"""
    assert presets.from_portable_path("fonts/not-exist.ttf") == "fonts/not-exist.ttf"


def test_save_store_portable_paths(portable_root: Path) -> None:
    """保存预设时，资产根内的字体/背景路径应写成相对路径。"""
    params = HandwritingParams(
        font_path=str(portable_root / "fonts" / "a.ttf"),
        background_path=str(portable_root / "backgrounds" / "paper.jpg"),
    )
    path = portable_root / "presets" / "p.json"
    presets.save(path, params)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["params"]["font_path"] == "fonts/a.ttf"
    assert raw["params"]["background_path"] == "backgrounds/paper.jpg"


def test_load_resolves_portable_paths(portable_root: Path) -> None:
    """载入预设时，相对路径应按资产根目录解析回绝对路径。"""
    path = portable_root / "presets" / "p.json"
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "params": {
                    "font_path": "fonts/a.ttf",
                    "background_path": "backgrounds/paper.jpg",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = presets.load(path)
    assert loaded.font_path == str(portable_root / "fonts" / "a.ttf")
    assert loaded.background_path == str(portable_root / "backgrounds" / "paper.jpg")


def test_load_resolves_portable_directory_sdt_pack(portable_root: Path) -> None:
    """SDT 支持目录包，资产根内的目录路径也必须按便携相对路径往返。"""
    pack_dir = portable_root / "assets" / "sdt-pack-dir"
    pack_dir.mkdir(parents=True)
    params = HandwritingParams(
        font_path=str(portable_root / "fonts" / "a.ttf"),
        sdt_pack_path=str(pack_dir),
        sdt_enabled=True,
    )
    path = portable_root / "presets" / "sdt.json"
    presets.save(path, params)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["params"]["sdt_pack_path"] == "assets/sdt-pack-dir"
    loaded = presets.load(path)
    assert loaded.sdt_pack_path == str(pack_dir)
    assert Path(loaded.sdt_pack_path).is_dir()


def test_save_does_not_mutate_caller(portable_root: Path) -> None:
    """保存预设不得改写调用方传入的参数对象。"""
    params = HandwritingParams(font_path=str(portable_root / "fonts" / "a.ttf"))
    path = portable_root / "presets" / "p.json"
    presets.save(path, params)
    assert params.font_path == str(portable_root / "fonts" / "a.ttf")


def test_sample_grid_preset_is_loadable_and_valid() -> None:
    """仓库内置的红作文格子对齐示例：grid 有效、新字段可载入、旧字段仍兼容。"""
    from handwritesim.core.grid import GridLayout
    from handwritesim.core.models import HandwritingParams

    path = Path(__file__).resolve().parent.parent / "presets" / "楷书 红作文格子 对齐.json"
    assert path.is_file()
    params = presets.load_json(path)
    assert isinstance(params.grid, GridLayout)
    assert params.grid.is_valid()
    assert (params.grid.cols, params.grid.rows) == (20, 20)
    assert params.grid.cell_w > 170 and params.grid.row_step > 280
    assert params.sdt_enabled is False and params.sdt_pack_path == ""
    assert params.ink is None
    assert params.font_path.endswith("汉呈吴红生钢笔楷书.ttf")
    assert params.background_path.endswith("红作文 格子.webp")
    assert isinstance(params, HandwritingParams)


def test_every_bundled_preset_loads_and_validates() -> None:
    """自带预设都应是可直接预览的有效数据（含历史遗留的楷书红作文纸）。"""
    preset_dir = Path(__file__).resolve().parent.parent / "presets"
    paths = sorted(preset_dir.glob("*.json"))
    assert len(paths) >= 12
    for path in paths:
        params = presets.load(path)
        params.validate(require_text=False)


def test_bundled_sdt_pack_path_is_saved_portably_and_resolved(tmp_path: Path) -> None:
    from handwritesim.core.paths import bundled_sdt_pack_path

    bundled = bundled_sdt_pack_path()
    assert Path(bundled).is_file()
    params = HandwritingParams(sdt_enabled=True, sdt_pack_path=bundled)
    path = tmp_path / "with_sdt.json"
    presets.save(path, params)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["params"]["sdt_pack_path"] == "assets/sdt_trajectories.zip"
    loaded = presets.load(path)
    assert Path(loaded.sdt_pack_path) == Path(bundled)
