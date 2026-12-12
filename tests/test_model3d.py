"""3D modelling: closed, outward-facing meshes; valid OBJ/MTL/STL; AI specs validated; routing; honest fallbacks."""
import json
import struct
from collections import Counter

import numpy as np
import pytest

from core import modeling3d as m3d


@pytest.fixture(autouse=True)
def _out(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXIE_3D_DIR", str(tmp_path))
    monkeypatch.setenv("FLEXIE_3D_AUTO_OPEN", "0")
    from core.features import model3d
    model3d._last.clear()
    return tmp_path


@pytest.mark.parametrize("shape", m3d.SHAPES)
def test_every_shape_is_closed_and_faces_outward(shape):
    extra = {"lathe": {"profile": [[0.6, 0], [1, 1], [0.8, 2.5], [0, 3.2]]},
             "extrude": {"points": [[0, 0], [3, 0], [3, 1], [1, 1], [1, 3], [0, 3]], "size": {"depth": 0.5}},
             "frustum": {"size": {"radius_bottom": 2, "radius_top": 0.5, "height": 3}},
             "rod": {"from": [0, 0, 0], "to": [2, 3, -1], "size": {"radius": 0.2}}}.get(shape, {})
    part = m3d.validate_spec({"parts": [{"shape": shape, "scale": [1.5, 1, 0.7], **extra}]})["parts"][0]
    v, f = m3d.build_part(part)
    directed = Counter((a, b) for t in f for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])))
    assert max(directed.values()) == 1                                    # consistent winding
    assert all((b, a) in directed for a, b in directed)                   # closed: every edge has its twin
    t = v[f]
    assert np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() > 0   # positive volume = outward


@pytest.mark.parametrize("name", [n for n in m3d.TEMPLATES if n != "cup"])
def test_templates_export_valid_files(name, tmp_path):
    res = m3d.export(m3d.template(name))
    obj = open(res["obj"], encoding="utf-8").read()
    assert obj.count("\nf ") == res["triangles"] and "mtllib" in obj
    assert "newmtl" in open(res["mtl"], encoding="utf-8").read()
    data = open(res["stl"], "rb").read()
    (n,) = struct.unpack("<I", data[80:84])
    assert n == res["triangles"] and len(data) == 84 + 50 * n


def test_export_never_overwrites(tmp_path):
    a = m3d.export(m3d.template("mug"))
    b = m3d.export(m3d.template("mug"))
    assert a["obj"] != b["obj"]


@pytest.mark.parametrize("bad", [
    None, {}, {"parts": []}, {"parts": "x"}, {"parts": [{"shape": "teapot"}]},
    {"parts": [{"shape": "box", "position": [1, 2]}]}, {"parts": [{"shape": "box", "size": {"width": "nan"}}]},
    {"parts": [{"shape": "box"}] * (m3d.MAX_PARTS + 1)},
])
def test_bad_specs_are_refused(bad):
    with pytest.raises(m3d.SpecError):
        m3d.validate_spec(bad)


def test_spec_values_are_clamped_and_cleaned():
    s = m3d.validate_spec({"name": "x<script>", "parts": [{"shape": "Cube", "size": {"width": 1e9, "height": -5},
                                                           "color": "javascript:alert(1)", "name": "../../evil"}]})
    p = s["parts"][0]
    assert p["shape"] == "box" and p["size"]["width"] == m3d.MAX_DIM and p["size"]["height"] == m3d.MIN_DIM
    assert p["color"].startswith("#") and "/" not in p["name"] and "<" not in s["name"]


def test_primitive_from_words():
    s = m3d.primitive_from_text("a red sphere of radius 3")
    p = m3d.validate_spec(s)["parts"][0]
    assert p["shape"] == "sphere" and p["size"]["radius"] == 3 and p["color"] == "#d32f2f"
    assert m3d.primitive_from_text("a happy dog") is None


class FakeOrch:
    def __init__(self, reply=None):
        self.said = []
        if reply is not None:
            outer = self

            class B:
                def ask(self, prompt, **kw):
                    outer.prompt = prompt
                    return reply
            self.brain = B()
        else:
            self.brain = None

    def speak(self, text, *a, **k):
        self.said.append(text)

    def send_to_ui(self, *a, **k):
        pass


def test_builtin_design_needs_no_ai():
    from core.features import model3d
    o = FakeOrch()
    model3d.handle_create(o, "make a 3d model of a mug")
    assert "built-in design" in o.said[-1] and model3d._last["obj"].endswith(".obj")


def test_ai_design_is_validated_then_built():
    from core.features import model3d
    spec = {"name": "lamp", "parts": [{"shape": "cylinder", "size": {"radius": 1, "height": 0.2}},
                                      {"shape": "cone", "size": {"radius": 2, "height": 2}, "position": [0, 5, 0]}]}
    o = FakeOrch(reply="```json\n" + json.dumps(spec) + "\n```")
    model3d.handle_create(o, "make a 3d model of a desk lamp")
    assert "designed by AI" in o.said[-1] and "2 parts" in o.said[-1]


def test_ai_garbage_falls_back_honestly():
    from core.features import model3d
    # a hostile AI reply, as inert text: it must be refused as "not a spec", never executed
    o = FakeOrch(reply="import os; os.system('del *')")
    model3d.handle_create(o, "make a 3d model of a spaceship dashboard")
    assert "couldn't design" in o.said[-1] and not model3d._last


def test_shape_request_skips_the_ai():
    from core.features import model3d
    o = FakeOrch(reply="should not be used")
    model3d.handle_create(o, "design a blue 3d cylinder radius 2 height 6")
    assert "basic shape" in o.said[-1] and not hasattr(o, "prompt")


@pytest.mark.parametrize("cmd,intent", [
    ("make a 3d model of a mug", "model3d_create"),
    ("create a 3d chair", "model3d_create"),
    ("generate a three dimensional rocket", "model3d_create"),
    ("model a car in 3d", "model3d_create"),
    ("open the 3d model", "model3d_open"),
    ("list my 3d models", "model3d_list"),
    ("open 3d viewer", "app_op"),
])
def test_routes(cmd, intent):
    from core.router import IntentRouter
    assert IntentRouter().route(cmd)[0] == intent


def test_flexie_knows_it_can_do_3d():
    from core.capability_answers import capability_answer
    assert capability_answer("do you have 3d modelling").startswith("Yes")


def test_viewer_page_is_self_contained_and_safe(tmp_path):
    from core.modeling3d_viewer import write_viewer
    spec = {"name": "evil</script><script>alert(1)", "parts": [{"shape": "box", "name": "</script>"}]}
    res = m3d.export(spec)
    html = open(write_viewer(spec, res), encoding="utf-8").read()
    assert html.count("</script>") == 1                       # only the page's own closing tag
    assert "http://" not in html and "https://" not in html   # no CDN, works offline
    assert "Content-Security-Policy" in html and "default-src 'none'" in html


def test_viewer_rebuilds_from_an_existing_obj(tmp_path):
    from core.modeling3d_viewer import viewer_from_obj
    res = m3d.export(m3d.template("car"))
    html = open(viewer_from_obj(res["obj"]), encoding="utf-8").read()
    assert '"name":"car"' in html and '"wheel0"' in html.replace(" ", "")


def test_create_opens_flexies_viewer(monkeypatch):
    from core.features import model3d
    monkeypatch.setenv("FLEXIE_3D_AUTO_OPEN", "1")
    opened = []
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    o = FakeOrch()
    model3d.handle_create(o, "make a 3d model of a tree")
    assert opened and opened[0].startswith("file:") and opened[0].endswith(".html")
    assert "my 3D viewer" in o.said[-1]


def test_lathe_and_extrude_inputs_are_validated():
    for bad in ({"shape": "lathe"}, {"shape": "lathe", "profile": [[1, 0]]},
                {"shape": "lathe", "profile": [[1, 0]] * 65}, {"shape": "extrude", "points": [[0, 0], [1, 1]]},
                {"shape": "extrude", "points": [[0, 0], ["x", 1], [1, 0]]}):
        with pytest.raises(m3d.SpecError):
            m3d.validate_spec({"parts": [bad]})
    with pytest.raises(m3d.SpecError):                          # a bow-tie outline crosses itself
        m3d.build_part(m3d.validate_spec({"parts": [{"shape": "extrude", "points": [[0, 0], [2, 2], [2, 0], [0, 2]]}]})["parts"][0])


def test_realistic_rocket_template():
    spec = m3d.validate_spec(m3d.template("rocket"))
    shapes = {p["shape"] for p in spec["parts"]}
    assert {"lathe", "extrude", "frustum"} <= shapes and len(spec["parts"]) >= 15


def test_viewer_file_is_compact(tmp_path):
    from core.modeling3d_viewer import write_viewer
    spec = m3d.template("snowman")
    res = m3d.export(spec)
    assert __import__("os").path.getsize(write_viewer(spec, res)) < 200_000      # indexed mesh, no stored normals


@pytest.mark.parametrize("cmd,default", [
    ("make a 3d model of a rocket", True), ("create a realistic 3d rocket", True), ("make a 3d space rocket", True),
    ("make a 3d model of a rocket launcher", False), ("make a 3d rocket with three boosters", False),
])
def test_rocket_uses_the_approved_design(cmd, default):
    from core.features import model3d
    o = FakeOrch(reply=json.dumps({"name": "x", "parts": [{"shape": "box"}, {"shape": "sphere", "position": [0, 1, 0]}]}))
    model3d.handle_create(o, cmd)
    assert ("your default rocket design" in o.said[-1]) is default, o.said[-1]
    assert (not hasattr(o, "prompt")) is default                      # the default rocket never asks the AI


# ───────────── editing an existing model ─────────────
def _made(cmd="make a 3d model of a rocket"):
    from core.features import model3d
    o = FakeOrch()
    model3d.handle_create(o, cmd)
    return model3d, o, model3d._last["obj"]


def test_create_saves_the_design_for_editing():
    model3d, _o, obj = _made()
    spec, history = model3d.load_design(obj)
    assert spec and len(spec["parts"]) == 17 and history == []


def test_follow_up_recolours_the_same_model_in_place():
    from core.model3d_edit import color_family
    model3d, o, obj = _made()
    before = set(__import__("os").listdir(__import__("os").path.dirname(obj)))
    assert model3d.handle_contextual(o, "change the colour white to black") == "executed"
    after = set(__import__("os").listdir(__import__("os").path.dirname(obj)))
    assert before == after                                            # edited in place, no new model files
    spec, history = model3d.load_design(obj)
    assert not [p for p in spec["parts"] if color_family(p["color"]) == "white"] and len(history) == 1
    assert "Changed 4 white parts to black" in o.said[-1]
    assert "1a1a1a" in open(obj.replace(".obj", ".mtl")).read()


def test_part_edits_size_remove_and_undo():
    model3d, o, obj = _made()
    model3d.handle_contextual(o, "make the fins red")
    model3d.handle_contextual(o, "make it twice as big")
    model3d.handle_contextual(o, "remove the engines")
    spec, history = model3d.load_design(obj)
    assert all(p["color"] == "#d32f2f" for p in spec["parts"] if p["name"].startswith("fin"))
    assert not any(p["name"].startswith("engine") and p["name"][-1].isdigit() for p in spec["parts"])
    assert len(history) == 3
    model3d.handle_contextual(o, "undo that")
    spec, history = model3d.load_design(obj)
    assert sum(p["name"].startswith("engine") for p in spec["parts"]) == 6 and len(history) == 2


def test_ai_edit_for_anything_else():
    from core.features import model3d
    model3d_mod, _o, obj = _made()
    spec, _h = model3d.load_design(obj)
    edited = json.loads(json.dumps(spec))
    edited["parts"].append({"name": "window", "shape": "sphere", "size": {"radius": 0.4}, "position": [0, 18, 1.5],
                            "color": "#4fc3f7"})
    o = FakeOrch(reply=json.dumps(edited))
    model3d.handle_edit(o, "add a round window near the top")
    spec2, history = model3d.load_design(obj)
    assert len(spec2["parts"]) == 18 and len(history) == 1 and "Done" in o.said[-1]


def test_follow_ups_only_while_a_model_is_in_focus():
    from core.features import model3d
    model3d._last.clear()
    assert model3d.handle_contextual(FakeOrch(), "make the fins red") is None
    _m, o, _obj = _made()
    for other in ("make the volume louder", "delete the file report.pdf", "change the wallpaper to blue",
                  "make a 3d model of a mug", "open notepad"):
        assert model3d.handle_contextual(o, other) is None, other
    model3d._last["at"] = 0                                            # focus expired
    assert model3d.handle_contextual(o, "make the fins red") is None


def test_built_in_rocket_saved_before_designs_can_still_be_edited(tmp_path):
    from core.features import model3d
    res = m3d.export(m3d.template("rocket"))                          # no .json beside it, like the old rocket_2
    spec, history = model3d.load_design(res["obj"])
    assert spec is not None and len(spec["parts"]) == 17



# ───────────── small / local model robustness ─────────────
def test_messy_small_model_json_is_repaired():
    messy = """Sure! Here it is:
```json
{ name: 'chair', // a chair
  parts: [ {type: 'box', size: [5, 0.5, 5], pos: [0, 4.5, 0], colour: 'brown',},
           {shape: 'rod', start: [-2, 0, -2], end: [-2, 4.5, -2], r: 0.25},
           {shape: 'cylinder', diameter: 2, height: 3, position: [0, 6, 0], axis: 'x', solid: True}, ], }
```"""
    spec = m3d.validate_spec(m3d.parse_json(messy))
    box, rod, cyl = spec["parts"]
    assert box["shape"] == "box" and box["size"] == {"width": 5.0, "height": 0.5, "depth": 5.0} and box["color"] == "#795548"
    assert rod["from"] == [-2.0, 0.0, -2.0] and rod["size"]["radius"] == 0.25
    assert cyl["size"]["radius"] == 1.0 and cyl["axis"] == "x"


def test_prompt_is_compact_and_has_examples():
    assert len(m3d.SPEC_PROMPT) < 4000 and m3d.SPEC_PROMPT.count("EXAMPLE") == 2 and '"rod"' not in m3d.SPEC_PROMPT[:50]
    json.loads(m3d.SPEC_PROMPT.split("EXAMPLE 1 - a table:")[1].split("EXAMPLE 2")[0])     # the example itself is valid


def test_wheels_are_turned_to_roll():
    spec = m3d.validate_spec({"parts": [
        {"shape": "box", "name": "body", "size": {"width": 4, "height": 1, "depth": 10}},
        {"shape": "cylinder", "name": "wheel_fl", "size": {"radius": 1, "height": 0.5}, "position": [2, 0, 3]}]})
    assert m3d.tidy(spec)["parts"][1]["axis"] == "x"                  # long along z -> axle along x


# ───────────── molecules ─────────────
rdkit = pytest.importorskip("rdkit")


def test_molecule_from_smiles_is_chemically_right():
    from core import molecule3d as mol3d
    spec, how = mol3d.build("CC(=O)Nc1ccc(O)cc1")                     # paracetamol, offline via RDKit
    s = spec["_summary"]
    assert s["formula"] == "C8H9NO2" and s["atoms"] == {"C": 8, "H": 9, "N": 1, "O": 2} and s["bonds"] == 20
    atoms = [p for p in spec["parts"] if p["shape"] == "sphere"]
    assert len(atoms) == 20 and {p["label"] for p in atoms} >= {"C1", "N1", "O1", "O2", "H9"}
    sticks = [p for p in spec["parts"] if p["shape"] == "rod"]
    assert len(sticks) == 2 * (16 + 2 * 4)                            # 16 single + 4 double bonds, two halves each
    v = m3d.validate_spec(spec)
    assert v["info"]["labels"] and not v["info"]["floor"] and [g["key"] for g in v["info"]["legend"]] == ["C", "H", "N", "O"]


def test_molecule_uses_pubchem_then_ai_smiles(monkeypatch):
    from core import molecule3d as mol3d
    monkeypatch.setattr(mol3d, "from_pubchem", lambda name: None)     # offline
    class B:
        def ask(self, prompt, **kw):
            return "CCO"
    spec, how = mol3d.build("ethanol", B())
    assert spec["_summary"]["formula"] == "C2H6O" and "RDKit" in how
    class Bad:
        def ask(self, prompt, **kw):
            return "UNKNOWN"
    with pytest.raises(mol3d.MoleculeError):
        mol3d.build("flibbertigibbet", Bad())


def test_molecule_voice_command(monkeypatch):
    from core import molecule3d as mol3d
    from core.features import model3d
    monkeypatch.setattr(mol3d, "from_pubchem", lambda name: mol3d.from_smiles("CN1C=NC2=C1C(=O)N(C(=O)N2C)C"))
    o = FakeOrch()
    model3d.handle_molecule(o, "show me the caffeine molecule in 3d")
    assert "C8H10N4O2" in o.said[-1] and "4 nitrogen" in o.said[-1]
    html = open(model3d._last["obj"].replace(".obj", ".html"), encoding="utf-8").read()
    assert '"labels":true' in html and "Nitrogen" in html


@pytest.mark.parametrize("cmd,subject", [
    ("create a 3d molecule of paracetamol", "paracetamol"), ("show me the caffeine molecule in 3d", "caffeine"),
    ("3d structure of aspirin", "aspirin"), ("draw a glucose molecule", "glucose")])
def test_molecule_routing(cmd, subject):
    from core.features.model3d import _molecule_subject
    from core.router import IntentRouter
    assert IntentRouter().route(cmd)[0] == "model3d_molecule" and _molecule_subject(cmd) == subject


def test_window_part_edit_vs_desktop_window():
    _m, o, _obj = _made()
    from core.features import model3d
    assert model3d._NOT_3D.search("add a round window near the top") is None
    for desk in ("close the window", "minimize this window", "snap the chrome window left"):
        assert model3d.handle_contextual(o, desk) is None, desk


def test_one_viewer_tab_follows_new_models_and_edits(tmp_path, monkeypatch):
    """The first model opens a tab; later builds/edits update flexie_live.js so that tab switches; 'open it' forces a tab."""
    import json
    import webbrowser

    from core.features import model3d as f
    from core.modeling3d_viewer import publish_live
    monkeypatch.setenv("FLEXIE_3D_AUTO_OPEN", "1")
    monkeypatch.setattr(f, "_viewer_mode", lambda: "flexie")
    monkeypatch.setattr(f, "_viewer_tab", {"opened": 0.0, "folder": ""})
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    for name in ("a", "b"):
        (tmp_path / f"{name}.obj").write_text("o x\n", encoding="utf-8")
        (tmp_path / f"{name}.html").write_text("<html></html>", encoding="utf-8")
    assert f._open(str(tmp_path / "a.obj")) == "flexie" and len(opened) == 1
    assert f._open(str(tmp_path / "b.obj")) == "reused" and len(opened) == 1          # same tab, no new one
    live = (tmp_path / "flexie_live.js").read_text(encoding="utf-8")
    data = json.loads(live.split("=", 1)[1].strip().rstrip(";"))
    assert data["page"].endswith("/b.html") and data["v"] > 0
    assert f._open(str(tmp_path / "a.obj"), new_tab=True) == "flexie" and len(opened) == 2
    publish_live(str(tmp_path / "a.html"))
    assert "/a.html" in (tmp_path / "flexie_live.js").read_text(encoding="utf-8")
