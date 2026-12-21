import json
import random
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flora import CompileError, compile_file, compile_text, load_model  # noqa: E402

EXAMPLES = sorted((ROOT / "examples").glob("*.flora"))


def src(body, attrs=""):
    return f'flora 0.3;\nprocess "t" {attrs} {{\n{body}\n}}\n'


def model(body, attrs=""):
    return load_model(src(body, attrs))[0]


def codes(body, attrs=""):
    try:
        return [d.code for d in load_model(src(body, attrs))[1].warnings]
    except CompileError as exc:
        return [d.code for d in exc.diagnostics]


LINE = "source A; pump P(flow=1 mL/min); coil C(volume=5 mL); collector Z; A -> P -> C -> Z;"


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
@pytest.mark.parametrize("fmt,style", [("svg", "publication"), ("svg", "cards"), ("dot", "cards"),
                                       ("json", "publication"), ("bom", "publication"),
                                       ("report", "publication")])
def test_examples_compile_cleanly_in_every_format(path, fmt, style):
    result, warnings = compile_file(path, format=fmt, style=style, strict=True)
    assert result and not warnings
    if fmt == "svg":
        ET.fromstring(result.encode())
    if fmt == "json":
        assert json.loads(result)["schema"] == "flora-ir/1"


def test_chain_auto_ports_and_names():
    m = model("source A; source B; mixer M; collector Z; s1: A -> M; B -> M -> Z;")
    assert [(s.name, s.target_port) for s in m.streams] == [("s1", "in1"), ("s2", "in2"), ("s3", "in")]


def test_explicit_port_wins_over_earlier_implicit_one():
    m = model("source A; source B; mixer M; collector Z; A -> M; B -> M.in1; M -> Z;")
    assert {s.source: s.target_port for s in m.streams}["A"] == "in2"


def test_units_are_converted():
    m = model(LINE.replace("1 mL/min", "500 µL/min"))
    assert m.computed["C"]["residence_time_min"] == pytest.approx(10)


def test_mfc_sets_and_propagates_gas_flow():
    from flora.registry import REGISTRY
    spec = REGISTRY["mfc"]
    assert spec.inputs == ("in",) and spec.outputs == ("out",)
    body = ("gas_source G(gas=\"N2\"); mfc MFC1(flow=50 sccm); coil C(volume=10 mL); collector Z; "
            "G -> MFC1 -> C -> Z;")
    m, bag = load_model(src(body))
    assert not bag.warnings
    assert m.stream_flows["s1"] is None          # gas_source has no declared flow of its own
    assert m.stream_flows["s2"] == (50.0, "gasflow")
    assert m.stream_flows["s3"] == (50.0, "gasflow")
    assert m.equipment["MFC1"].spec.colors == REGISTRY["valve"].colors


@pytest.mark.parametrize("body,code", [
    ("mfc F(flow=50);", "E204"),
    ("mfc F(flow=-5 sccm);", "E204"),
    ("mfc F(flow=1 bar);", "E204"),
    ("pump P(flow=1);", "E204"),
    ("pump P(flow=1 bar);", "E204"),
    ("pump P(flow=-1 mL/min);", "E204"),
    ("pump P(flow=1 gal);", "E102"),
    ("pumq P;", "E205"),
    ("pump P; pump P;", "E202"),
    ("pump P; P -> Q;", "E210"),
    ("pump P; P -> P;", "E301"),
    ("pump A; pump B; A -> B -> A;", "E302"),
    ("separator S; waste W; S -> W;", "E217"),
    ("source A; waste W; waste X; A -> W; A -> X;", "E218"),
    ("mixer M(inputs=9);", "E206"),
    ("zone Z(temp=1 °C) { coil C; } zone Y(temp=1 °C) { C; }", "E220"),
    ("zone Z(temp=80 °C) { coil C(temp=90 °C); }", "E221"),
    ("zone Z(temp=80 °C) { }", "E222"),
    ("pump true;", "E103"),
    ("pump P\uff08flow=1 mL/min\uff09;", "E101"),
])
def test_errors(body, code):
    assert code in codes(body)


def test_typo_is_reported_with_suggestion():
    _, bag = load_model(src(LINE.replace("volume=5 mL", "volme=5 mL")))
    warning = next(d for d in bag.warnings if d.code == "W201")
    assert "volume" in warning.hint


def test_all_syntax_errors_reported_in_one_run():
    with pytest.raises(CompileError) as info:
        load_model(src("pump P(flow=);\ncoil C\nbpr B;\nA -> ;"))
    assert len(info.value.diagnostics) == 3
    assert "<string>:3:" in str(info.value)


def test_version_header_optional():
    model, _ = load_model('process "t" { source A; pump P; A -> P; }')
    assert model.title == "t"
    model, _ = load_model('flora 0.3; process "t" { pump P; }')
    assert model.title == "t"
    with pytest.raises(CompileError) as info:
        load_model('flora 0.2; process "t" { pump P; }')
    assert info.value.diagnostics[0].code == "E104"


def test_headerless_include(tmp_path):
    lib = tmp_path / "lib.flora"
    lib.write_text('let q = 1 mL/min;\nunit U() { pump P(flow=q); port in = P.in; port out = P.out; }\n', encoding="utf-8")
    text = f'include "lib.flora";\nprocess "t" {{ source A; use U a; collector Z; A -> a -> Z; }}\n'
    model, bag = load_model(text, filename=str(tmp_path / "main.flora"), base=tmp_path)
    assert not bag.warnings
    assert {"a.P", "A", "Z"} <= set(model.equipment)


def test_bpr_rule_uses_solvent_bp():
    body = "source A; coil C(temp=70 °C); collector Z; A -> C -> Z;"
    assert "W305" in codes(body)
    assert "W305" not in codes(body, "(solvent_bp=100 °C)")


def test_bpr_reachability_through_recycle_is_directional():
    body = ("source A; mixer M; splitter S; coil R(temp=90 °C); bpr B; "
            "coil C(temp=90 °C); waste W; A -> M -> S; S -> B -> C -> W; "
            "S -> R; R -> M(recycle=true, flow=1 mL/min);")
    _, bag = load_model(src(body))
    warnings = [d.message for d in bag.warnings if d.code == "W305"]
    assert len(warnings) == 1 and warnings[0].startswith("C is heated")


def test_steady_flow_through_reactor_before_pump():
    body = ("source A; coil C(volume=5 mL); pump P(flow=500 uL/min); waste W; A -> C -> P -> W;")
    m = model(body)
    assert m.computed["C"]["residence_time_min"] == 10
    assert set(m.stream_flows.values()) == {(0.5, "flow")}


def test_pump_does_not_infer_across_split_or_explicit_flow():
    body = ("source A; splitter S; pump P(flow=1 mL/min); waste W; waste X; "
            "A -> S; S -> P -> W; S -> X;")
    assert model(body).stream_flows["s1"] is None
    body = ("source A; coil C(volume=5 mL); pump P(flow=1 mL/min); waste W; "
            "A -> C(flow=2 mL/min); C -> P -> W;")
    m, bag = load_model(src(body))
    assert m.computed["C"]["residence_time_min"] == 2.5
    assert [d.code for d in bag.warnings] == ["W306"]


@pytest.mark.parametrize("position", ["", '(position="unknown")', '(position="out2")'])
def test_switch_valve_does_not_duplicate_inlet_flow(position):
    body = (f"syringe_feed A(flow=2 mL/min); switch_valve V{position}; "
            "coil C(volume=6 mL); coil D(volume=6 mL); waste W; waste X; "
            "A -> V; left: V.out1 -> C; right: V.out2 -> D; C -> W; D -> X;")
    m = model(body)
    assert "residence_time_min" not in m.computed["C"]
    if "out2" in position:
        assert m.stream_flows["left"] == (0, "flow")
        assert m.stream_flows["right"] == (2, "flow")
        assert m.computed["D"]["residence_time_min"] == 3
    else:
        assert m.stream_flows["left"] is m.stream_flows["right"] is None
        assert "residence_time_min" not in m.computed["D"]


@pytest.mark.parametrize("body,code", [
    ("pump P(flow=1e308 L/min);", "E102"),
    ("coil C(volume=" + "9" * 5000 + " mL);", "E102"),
    ('splitter S(ratio="' + '9' * 400 + ':1");', "E303"),
    ("syringe_feed A(flow=1e308 mL/min); syringe_feed B(flow=1e308 mL/min); "
     "mixer M; A -> M; B -> M;", "E304"),
    ("syringe_feed A(flow=1e-200 mL/min); coil C(volume=1e200 mL); A -> C;", "E304"),
], ids=["conversion", "integer", "ratio", "combined_flow", "residence"])
def test_out_of_range_numbers_are_diagnostics(body, code):
    assert code in codes(body)


def test_gas_liquid_residence_time_is_withheld_downstream():
    body = ("source A; pump P(flow=1 mL/min); gas_source G(flow=5 sccm); mixer M; heater H(temp=30 °C);"
            "coil C(volume=5 mL); collector Z; A -> P -> M; G -> M; M -> H -> C -> Z;")
    m, bag = load_model(src(body))
    assert "residence_time_min" not in m.computed["C"]
    assert "W307" in [d.code for d in bag.warnings]


def test_recycle_balance():
    m, bag = load_model((ROOT / "examples/features.flora").read_text(encoding="utf-8"))
    assert m.computed["R"]["residence_time_min"] == pytest.approx(1.6)
    assert not bag.warnings


def test_mfc_warns_when_setpoint_disagrees_with_upstream_flow():
    body = ("gas_source G(flow=20 sccm); mfc F(flow=50 sccm); waste W; G -> F -> W;")
    assert "W306" in codes(body)
    m, bag = load_model(src(body))
    assert m.stream_flows["s2"] == (50.0, "gasflow")


@pytest.mark.parametrize("style", ["publication", "cards"])
def test_mfc_renders_symbol_and_setpoint(style):
    body = ("gas_source G(gas=\"N2\"); mfc F(flow=50 sccm, label=\"N2 MFC\"); waste W; G -> F -> W;")
    svg, warnings = compile_text(src(body), format="svg", style=style)
    assert not warnings
    root = ET.fromstring(svg.encode())
    groups = [g for g in root.iter(f"{SVG_NS}g") if g.get("data-kind") == "mfc"]
    assert len(groups) == 1
    assert "50 sccm" in svg_group_texts(svg, "F")
    assert "N2 MFC" in svg_group_texts(svg, "F")


def test_units_and_include(tmp_path):
    result, _ = compile_file(ROOT / "examples/nitration.flora", format="json")
    data = json.loads(result)
    assert {"A.S", "A.P", "B.S", "B.P"} <= {e["name"] for e in data["equipment"]}
    a, b = tmp_path / "a.flora", tmp_path / "b.flora"
    a.write_text('flora 0.3; include "b.flora"; process "t" { pump P; }', encoding="utf-8")
    b.write_text('flora 0.3; include "a.flora";', encoding="utf-8")
    with pytest.raises(CompileError):
        compile_file(a, format="json")


def test_recursive_unit_is_rejected():
    text = 'flora 0.3; unit U() { use U x; } process "t" { use U a; pump P; }'
    with pytest.raises(CompileError) as info:
        load_model(text)
    assert any(d.code == "E207" for d in info.value.diagnostics)


def test_labels_are_escaped():
    result, _ = compile_text(src('source A(label="<x&\\"y>"); waste W; A -> W;'))
    ET.fromstring(result.encode())


def test_strict_and_allow():
    text = src("pump P;")
    with pytest.raises(CompileError):
        compile_text(text, format="json", strict=True)
    compile_text(text, format="json", strict=True, allow=["W301", "W302", "W303"])


def test_random_damage_never_crashes():
    """Deleting or duplicating characters must yield a result or CompileError, nothing else."""
    text = (ROOT / "examples/features.flora").read_text(encoding="utf-8")
    rng = random.Random(7)
    for _ in range(600):
        chars = list(text)
        for _ in range(rng.randint(1, 4)):
            i = rng.randrange(len(chars))
            chars[i] = rng.choice(["", chars[i] * 2, "{", "}", ";", ".", "->", "~>", '"', "x", "1 bar"])
        try:
            compile_text("".join(chars), format="json")
        except CompileError:
            pass


def test_random_topologies_render():
    rng = random.Random(3)
    for _ in range(40):
        lines, open_ends = ["source S0;"], ["S0"]
        for i in range(rng.randint(2, 9)):
            kind = rng.choice(["pump", "mfc", "coil", "mixer", "splitter", "bpr", "heater"])
            name = f"N{i}"
            lines.append(f"{kind} {name};")
            if kind == "mixer":
                lines += [f"source F{i};", f"F{i} -> {name};"]
            lines.append(f"{open_ends.pop(rng.randrange(len(open_ends)))} -> {name};")
            open_ends += [name, name] if kind == "splitter" else [name]
        for i, end in enumerate(open_ends):
            lines += [f"waste W{i};", f"{end} -> W{i};"]
        for style in ("publication", "cards"):
            result, _ = compile_text(src("\n".join(lines)), style=style)
            ET.fromstring(result.encode())


def test_command_line(tmp_path):
    out = tmp_path / "x.svg"
    run = subprocess.run([sys.executable, str(ROOT / "flora.py"), str(EXAMPLES[0]), "-o", str(out)],
                         capture_output=True, text=True)
    assert run.returncode == 0 and out.exists(), run.stderr


def test_cli_check_includes_source_context_and_skips_export(tmp_path, monkeypatch, capsys):
    from flora import cli, export
    monkeypatch.setattr(export, "to_report", lambda _: pytest.fail("unexpected report"))
    lib = tmp_path / "lib.flora"
    lib.write_text("unit U() { source A(typo=1); port out = A.out; }", encoding="utf-8-sig")
    main = tmp_path / "main.flora"
    main.write_text('include "lib.flora"; process "t" { use U u; waste W; u -> W; }', encoding="utf-8-sig")
    assert compile_file(main, format="json")[1][0].code == "W201"
    assert cli.main([str(main), "--check"]) == 0
    assert "source A(typo=1)" in capsys.readouterr().err
    assert cli.main([str(main), "--check", "--strict"]) == 1
    assert cli.main([str(main), "--check", "--strict", "--allow", "W201"]) == 0
    assert set(tmp_path.iterdir()) == {lib, main}
    for target in (main, lib):
        before = target.read_bytes()
        assert cli.main([str(main), "--format", "json", "-o", str(target)]) == 1
        assert target.read_bytes() == before


def test_cards_skips_relayout_when_port_order_is_unchanged():
    from flora.render import cards
    from flora.diagnostics import Bag
    m = model("source A; source B; mixer M; waste W; A -> M; B -> M; M -> W;")
    calls = []

    def layout(dot):
        calls.append(dot)
        return {"bb": "0,0,100,100", "objects": [
            {"name": name, "pos": f"0,{y}", "width": "1", "height": "1"}
            for name, y in zip(m.equipment, [100, 0, 50, 50])]}

    cards.render(m, layout, Bag())
    assert len(calls) == 1


def test_align_row_and_impossible_align():
    body = "source A; splitter S; collector Z; waste W; A -> S; S -> Z; S -> W;"
    plain, _ = compile_text(src(body))
    moved, _ = compile_text(src(body + " align row S, Z;"))
    assert plain != moved
    with pytest.raises(CompileError) as info:
        compile_text(src(body + " align row Z, W;"))
    assert info.value.diagnostics[-1].code == "E401"


SVG_NS = "{http://www.w3.org/2000/svg}"


def svg_texts(svg):
    return [el.text or "" for el in ET.fromstring(svg.encode()).iter(f"{SVG_NS}text")]


def svg_group_texts(svg, eq_name):
    root = ET.fromstring(svg.encode())
    group = next(g for g in root.iter(f"{SVG_NS}g") if g.get("id") == f"equipment-{eq_name}")
    return [el.text or "" for el in group.iter(f"{SVG_NS}text")]


@pytest.mark.parametrize("style", ["publication", "cards"])
def test_svg_only_shows_declared_params_not_unit_defaults_or_tau(style):
    svg, _ = compile_file(ROOT / "examples/nitration.flora", format="svg", style=style)
    texts = svg_texts(svg)
    assert svg_group_texts(svg, "A.S") == ["HNO3", "2 M"]       # conc=2 M explicitly passed
    assert svg_group_texts(svg, "B.S") == ["Toluene"]              # conc omitted -> default 1 M not drawn
    assert svg_group_texts(svg, "A.P") == ["pump", "0.5 mL/min"]  # rate=q explicitly passed
    assert "1 M" not in texts
    assert not any("τ" in t for t in texts)                     # computed residence time not drawn
    # Full data (including defaults and tau) is still exported.
    p = ROOT / "examples/nitration.flora"
    m, _ = load_model(p.read_text(encoding="utf-8"), filename=str(p), base=p.parent)
    assert str(m.equipment["B.S"].attrs["conc"]) == "1 M"
    assert m.computed["C1"]["residence_time_min"] == 10


@pytest.mark.parametrize("style", ["publication", "cards"])
def test_svg_equipment_caption_is_label_only_without_identifier(style):
    body = ('source A(label="Substrate"); pump P(flow=1 mL/min); mixer M1; '
            'coil C1(volume=5 mL, label="Reaction Coil"); collector Z; A -> P -> M1 -> C1 -> Z;')
    svg, _ = compile_text(src(body), style=style)
    texts = svg_texts(svg)
    assert svg_group_texts(svg, "A") == ["Substrate"]
    for eq, expected_title in (("A", "Substrate"), ("P", "pump"), ("M1", "mixer"),
                               ("C1", "Reaction Coil"), ("Z", "collector")):
        group_texts = svg_group_texts(svg, eq)
        assert expected_title in group_texts
        assert not any(t.startswith(eq + ":") or t == eq for t in group_texts)
    for ident in ("A", "P", "M1", "C1", "Z"):
        assert f'id="equipment-{ident}"' in svg


def test_svg_nested_unit_defaults_not_treated_as_explicit():
    lib = (
        "unit Inner(conc = 1 M) { source S(label=\"s\", conc=conc); port out = S.out; }\n"
        "unit Outer(conc = 2 M) { use Inner inner(conc=conc); port out = inner.out; }\n"
    )
    text = ("flora 0.3;\n" + lib +
            "process \"t\" { use Outer a; use Outer b(conc=3 M); mixer M; collector Z; "
            "a -> M; b -> M; M -> Z; }\n")
    m, _ = load_model(text)
    assert "conc" in m.equipment["a.inner.S"].attrs and "conc" not in m.equipment["a.inner.S"].explicit
    assert "conc" in m.equipment["b.inner.S"].explicit
    for style in ("publication", "cards"):
        svg, _ = compile_text(text, style=style)
        assert svg_group_texts(svg, "a.inner.S") == ["s"]
        assert svg_group_texts(svg, "b.inner.S") == ["s", "3 M"]


def svg_group(svg, group_id):
    root = ET.fromstring(svg.encode())
    return next(g for g in root.iter(f"{SVG_NS}g") if g.get("id") == group_id)


def assert_orthogonal_paths(root):
    import re
    for g in root.iter(f"{SVG_NS}g"):
        if not (g.get("id") or "").startswith("stream-"):
            continue
        for path in g.findall(f"{SVG_NS}path"):
            d = path.get("d") or ""
            cur = None
            for cmd, argstr in re.findall(r"([MLQ])([^MLQ]*)", d):
                nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", argstr)]
                if cmd in ("M", "L"):
                    nxt = (nums[0], nums[1])
                    if cur is not None and cmd == "L":
                        assert abs(cur[0] - nxt[0]) < 1e-3 or abs(cur[1] - nxt[1]) < 1e-3, f"diagonal pipe: {d}"
                    cur = nxt
                elif cmd == "Q":
                    cur = (nums[2], nums[3])


def test_signal_routes_have_no_staircase_or_collinear_kinks():
    import re
    body = ('source A; pump P(flow=1 mL/min); coil C(volume=5 mL, temp=60 °C); '
            'bpr B(pressure=5 bar); collector Z; A -> P -> C -> B -> Z; '
            'probe flow FL on C; FL ~> B; probe pressure PT on C; PT ~> P;')
    svg, warnings = compile_text(src(body), format="svg", style="publication")
    assert not warnings
    root = ET.fromstring(svg.encode())
    paths = [g.find(f"{SVG_NS}path").get("d") for g in root.iter(f"{SVG_NS}g")
             if g.get("class") == "signal"]
    assert len(paths) == 2
    for d in paths:
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", d)]
        pts = list(zip(nums[::2], nums[1::2]))
        assert len(pts) <= 4
        for (x0, y0), (x1, y1), (x2, y2) in zip(pts, pts[1:], pts[2:]):
            assert not (x0 == x1 == x2 or y0 == y1 == y2), f"collinear kink in {d}"
        # Final segment enters the target vertically from above (downward arrow).
        assert pts[-2][0] == pts[-1][0] and pts[-1][1] > pts[-2][1]


def test_stream_label_below_pipe_keeps_probe_signal_above():
    import re
    body = ('source A(label="Crude Solution"); pump P(flow=1 mL/min); bpr B(pressure=7 bar); collector Z; '
            'A -> P; s1: P.out -> B.in (label="Crude Product"); B -> Z; '
            'probe pressure PT on s1; PT ~> B (label="Interlock");')
    svg, warnings = compile_text(src(body), format="svg", style="publication")
    assert not warnings
    root = ET.fromstring(svg.encode())
    probe_g = svg_group(svg, "probe-PT")
    nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", probe_g.find(f"{SVG_NS}path").get("d"))]
    pipe_y, probe_cy = nums[1], nums[3]
    assert probe_cy < pipe_y
    label_rect = next(r for r in root.iter(f"{SVG_NS}rect") if r.get("stroke") == "#dce5e9")
    assert float(label_rect.get("y")) > pipe_y
    sig_g = next(g for g in root.iter(f"{SVG_NS}g") if g.get("class") == "signal")
    d = sig_g.find(f"{SVG_NS}path").get("d")
    nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", d)]
    pts = list(zip(nums[::2], nums[1::2]))
    assert len(pts) <= 4
    assert all(y < pipe_y for _, y in pts)


def test_probe_label_only_when_declared():
    body = ("source A; pump P(flow=1 mL/min); coil C(volume=5 mL); collector Z; A -> P -> C -> Z; "
            "probe pressure PT1 on C; probe flow FT1 on C (label=\"Outlet Flow\");")
    svg, _ = compile_text(src(body))
    texts = svg_texts(svg)
    assert "Outlet Flow" in texts
    assert not any("PT1" in t for t in texts)
    assert not any("FT1" in t for t in texts)
    assert 'id="probe-PT1"' in svg and "PT1: pressure" in svg


def _stream_points(sg):
    import re
    d = sg.find(f"{SVG_NS}path").get("d")
    pts = []
    for cmd, argstr in re.findall(r"([MLQ])([^MLQ]*)", d):
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", argstr)]
        pts.append((nums[0], nums[1]) if cmd in ("M", "L") else (nums[2], nums[3]))
    return pts


@pytest.mark.parametrize("branch_side", ["top", "bottom"])
def test_two_input_mixer_is_orthogonal_junction_without_fitting(branch_side):
    if branch_side == "bottom":
        body = ("source A; pump PA(flow=1 mL/min); source B; pump PB(flow=1 mL/min); mixer M; "
                "coil C(volume=5 mL); collector Z; A -> PA -> M; B -> PB -> M; M -> C -> Z; "
                "align row A, PA, M; align row PB, B;")
    else:
        body = ("source A; pump PA(flow=1 mL/min); source B; pump PB(flow=1 mL/min); mixer M; "
                "coil C(volume=5 mL); collector Z; A -> PA -> M; B -> PB -> M; M -> C -> Z; "
                "align row B, PB, M;")
    svg, _ = compile_text(src(body))
    root = ET.fromstring(svg.encode())
    assert_orthogonal_paths(root)
    g = svg_group(svg, "equipment-M")
    # No physical tee fitting symbol: only junction dot(s) and caption text.
    assert not list(g.iter(f"{SVG_NS}path"))
    assert not list(g.findall(f"{SVG_NS}g"))
    dots = list(g.findall(f"{SVG_NS}circle"))
    assert len(dots) == 1
    cx, cy = float(dots[0].get("cx")), float(dots[0].get("cy"))

    incoming, outgoing = [], []
    for sg in root.iter(f"{SVG_NS}g"):
        if not (sg.get("id") or "").startswith("stream-"):
            continue
        title = sg.find(f"{SVG_NS}title").text or ""
        if "→ M." in title:
            incoming.append(_stream_points(sg))
        elif ": M." in title:
            outgoing.append(_stream_points(sg))
    assert len(incoming) == 2 and len(outgoing) == 1
    for pts in incoming:
        assert abs(pts[-1][0] - cx) < 1e-3 and abs(pts[-1][1] - cy) < 1e-3
    # One feed runs straight in horizontally, the other enters perpendicularly from its own side.
    vert = [p for p in incoming if abs(p[-2][0] - cx) < 1e-3 and abs(p[-2][1] - cy) > 20]
    horiz = [p for p in incoming if abs(p[-2][1] - cy) < 1e-3 and abs(p[-2][0] - cx) > 20]
    assert len(vert) == 1 and len(horiz) == 1
    if branch_side == "bottom":
        assert vert[0][-2][1] > cy
    else:
        assert vert[0][-2][1] < cy
    out = outgoing[0]
    assert abs(out[0][0] - cx) < 1e-3 and abs(out[0][1] - cy) < 1e-3
    assert out[1][1] == cy and out[1][0] > cx

    # Label text must not sit on the vertical branch pipe when branch enters from below.
    texts = [el for el in g.iter(f"{SVG_NS}text")]
    if branch_side == "bottom":
        assert all(t.get("text-anchor") == "start" for t in texts)
    else:
        assert all(t.get("text-anchor") == "middle" for t in texts)


def test_stacked_mixer_feeds_enter_vertically_without_early_drop():
    """With no feed on the mixer's row, both feeds stay horizontal until above/below the dot."""
    body = ("source A; pump PA(flow=1 mL/min); source B; pump PB(flow=1 mL/min); mixer M; "
            "coil C(volume=5 mL); collector Z; A -> PA -> M; B -> PB -> M; M -> C -> Z;")
    svg, _ = compile_text(src(body))
    root = ET.fromstring(svg.encode())
    assert_orthogonal_paths(root)
    dot = svg_group(svg, "equipment-M").find(f"{SVG_NS}circle")
    cx, cy = float(dot.get("cx")), float(dot.get("cy"))
    incoming, outgoing = [], []
    for sg in root.iter(f"{SVG_NS}g"):
        title = sg.find(f"{SVG_NS}title").text or "" if sg.find(f"{SVG_NS}title") is not None else ""
        if "→ M." in title:
            incoming.append(_stream_points(sg))
        elif ": M." in title:
            outgoing.append(_stream_points(sg))
    assert len(incoming) == 2 and len(outgoing) == 1
    assert {pts[-2][1] < cy for pts in incoming} == {True, False}
    for pts in incoming:
        assert pts[-1] == (cx, cy)
        assert abs(pts[-2][0] - cx) < 1e-3       # final segment is vertical at the junction
        assert abs(pts[-2][1] - cy) > 20
        assert all(abs(y - pts[0][1]) < 1e-3 for x, y in pts[1:-2]
                   if abs(x - pts[-2][0]) > 1e-3)  # no early vertical drop followed by a jog
    out = outgoing[0]
    assert out[0] == (cx, cy) and out[1][1] == cy and out[1][0] > cx


def test_splitter_is_orthogonal_junction_without_fitting():
    body = "source A; splitter S(ratio=\"3:1\"); collector Z; waste W; A -> S; S -> Z; S -> W;"
    svg, _ = compile_text(src(body))
    root = ET.fromstring(svg.encode())
    assert_orthogonal_paths(root)
    g = svg_group(svg, "equipment-S")
    assert not list(g.iter(f"{SVG_NS}path"))
    assert not list(g.findall(f"{SVG_NS}g"))
    dots = list(g.findall(f"{SVG_NS}circle"))
    assert dots
    centre = (float(dots[0].get("cx")), float(dots[0].get("cy")))
    incoming, outgoing = [], []
    for sg in root.iter(f"{SVG_NS}g"):
        title = sg.find(f"{SVG_NS}title").text or "" if sg.find(f"{SVG_NS}title") is not None else ""
        if "→ S." in title:
            incoming.append(_stream_points(sg))
        elif ": S." in title:
            outgoing.append(_stream_points(sg))
    assert len(incoming) == 1 and len(outgoing) == 2
    entry = incoming[0]
    assert entry[-1] == centre and entry[-2][1] == centre[1] and entry[-2][0] < centre[0]
    for pts in outgoing:
        assert pts[0] == centre
        if abs(pts[1][1] - centre[1]) > 1e-3:
            assert abs(pts[1][0] - centre[0]) < 1e-3  # off-row branches leave vertically
        else:
            assert abs(pts[1][0] - centre[0]) > 1e-3  # same-row branch leaves horizontally
    assert svg_group_texts(svg, "S") == ["splitter", "3:1"]


def test_multi_input_mixer_is_junction_without_fitting():
    svg, _ = compile_file(ROOT / "examples/features.flora", format="svg")
    root = ET.fromstring(svg.encode())
    assert_orthogonal_paths(root)
    g = svg_group(svg, "equipment-M")
    assert not list(g.iter(f"{SVG_NS}path"))
    assert not list(g.findall(f"{SVG_NS}g"))
    assert list(g.findall(f"{SVG_NS}circle"))


def assert_junctions_connected(svg):
    """Every stream that meets a mixer/splitter must be joined to that junction's other dots."""
    root = ET.fromstring(svg.encode())
    junctions = 0
    for group in root.iter(f"{SVG_NS}g"):
        if group.get("data-kind") not in ("mixer", "splitter"):
            continue
        junctions += 1
        dots = [(float(c.get("cx")), float(c.get("cy"))) for c in group.findall(f"{SVG_NS}circle")]
        xs = sorted(x for x, _ in dots)
        if len(xs) > 1:
            spans = [(float(n.get("x1")), float(n.get("x2"))) for n in group.findall(f"{SVG_NS}line")]
            assert any(a <= xs[0] and b >= xs[-1] for a, b in spans), f"floating dot in {group.get('id')}"
        name = group.get("id").removeprefix("equipment-")
        for stream in root.iter(f"{SVG_NS}g"):
            title = stream.findtext(f"{SVG_NS}title") or ""
            if not (stream.get("id") or "").startswith("stream-"):
                continue
            source, target = title.split(": ", 1)[1].split(" → ")
            points = _stream_points(stream)
            if source.rsplit(".", 1)[0] == name:
                assert points[0] in dots, title
            if target.rsplit(".", 1)[0] == name:
                assert points[-1] in dots, title
    assert junctions


@pytest.mark.parametrize("path", ["examples/complex.flora", "examples/features.flora"])
def test_example_junctions_are_connected(path):
    svg, _ = compile_file(ROOT / path)
    assert_junctions_connected(svg)


@pytest.mark.parametrize("case", ["feedback", "parallel", "photo", "recycle"])
def test_publication_showcase(case):
    svg, _ = compile_file(ROOT / "examples/showcase" / f"{case}.flora", show_title=True, strict=True)
    root = ET.fromstring(svg.encode())
    assert_orthogonal_paths(root)
    assert_junctions_connected(svg)
    labels = svg_texts(svg)
    assert "Process" in labels
    assert ("Signal" in labels) == (case in {"feedback", "photo"})
    assert ("Recycle" in labels) == (case in {"photo", "recycle"})
    if case == "parallel":
        assert len(root.findall(f".//{SVG_NS}rect[@class='zone']")) == 2
    if case in {"photo", "recycle"}:
        stream = next(g for g in root.iter(f"{SVG_NS}g") if g.find(f"{SVG_NS}polygon") is not None)
        pts = _stream_points(stream)
        assert pts[0][0] > pts[-1][0]
        assert pts[-2][1] > pts[-1][1]
        assert stream.find(f"{SVG_NS}path").get("d").count("Q") == (2 if case == "photo" else 1)
        if case == "recycle":
            pump = svg_group(svg, "equipment-PR").find(f"{SVG_NS}g")
            assert "scale(-1 1)" in pump.get("transform")
            assert pts[1][0] < pts[0][0]


def test_explicit_alignment_keeps_recycle_pump_pinned():
    body = ("source A; mixer M; coil C; splitter S; pump P(flow=1 mL/min); waste W; "
            "A -> M -> C -> S; S -> P; S -> W; P -> M(recycle=true); align column W, P;")
    svg, _ = compile_text(src(body))
    pump = svg_group(svg, "equipment-P").find(f"{SVG_NS}g")
    assert "scale(" not in pump.get("transform")


def test_splitter_with_several_outlets_is_connected():
    body = ("source A; pump P(flow=3 mL/min); splitter S(outputs=4); waste W1; waste W2; waste W3; waste W4; "
            "A -> P -> S; S.out1 -> W1; S.out2 -> W2; S.out3 -> W3; S.out4 -> W4;")
    svg, _ = compile_text(src(body))
    assert_junctions_connected(svg)


def test_recycle_line_has_a_direction_arrow():
    svg, _ = compile_file(ROOT / "examples/complex.flora")
    found = [(g, a) for g in ET.fromstring(svg.encode()).iter(f"{SVG_NS}g")
             for a in g.findall(f"{SVG_NS}polygon")]
    assert len(found) == 1
    stream, arrow = found[0]
    corners = [tuple(map(float, c.split(","))) for c in arrow.get("points").split()]
    cx = sum(x for x, _ in corners) / 3
    cy = sum(y for _, y in corners) / 3
    points = _stream_points(stream)
    (ax, ay), (bx, by) = max(zip(points, points[1:]), key=lambda s: abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1]))
    assert abs(cx - (ax + bx) / 2) < 8 and abs(cy - (ay + by) / 2) < 8, "arrow is not mid-run"
    assert any(min(x1, x2) - 2 <= cx <= max(x1, x2) + 2 and min(y1, y2) - 2 <= cy <= max(y1, y2) + 2
               for (x1, y1), (x2, y2) in zip(points, points[1:])), "arrow is not on its line"


def test_pump_setpoint_fills_its_suction_line():
    m, _ = load_model(src("source A; pump P(flow=2 mL/min); collector Z; A -> P -> Z;"))
    assert m.stream_flows["s1"] == (2.0, "flow")


def test_only_flora_files_can_be_included(tmp_path):
    (tmp_path / "secret.txt").write_text("do-not-print", encoding="utf-8")
    main = tmp_path / "main.flora"
    main.write_text('include "secret.txt"; process "t" { pump P; }', encoding="utf-8")
    with pytest.raises(CompileError) as exc:
        compile_file(main)
    assert "E201" in str(exc.value)
    assert "do-not-print" not in str(exc.value)
