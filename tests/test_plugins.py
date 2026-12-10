"""1.68: plugins - finding, loading, edit filters, right-click commands, installing, the Settings page."""
import os
import textwrap
import zipfile

import numpy as np
import pytest

import facesort_plugin as api
import photoedit
import plugins

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HEADER = '''PLUGIN = {{"id": "{id}", "name": "{name}", "version": "1.0", "author": "T", "api": {api}}}
'''


def write(path, body, id="t-one", name="Test one", api_=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(HEADER.format(id=id, name=name, api=api_) + textwrap.dedent(body))


FILTER = """
from facesort_plugin import edit_filter, Slider, Check, Choice
@edit_filter("Invert", params=[Slider("amount", "Amount", 0, 100, 100), Check("red", "Red only"),
                               Choice("mode", "Mode", ["a", "b"])])
def invert(rgb, params, ctx):
    out = rgb.copy()
    if params["amount"]:
        out[..., 0] = 255 - out[..., 0]
    return out
"""


@pytest.fixture
def root(tmp_path):
    d = tmp_path / "plugins"
    d.mkdir()
    yield str(d)
    plugins._plugins.clear()
    plugins.generation += 1


def test_discover_reads_header_without_running(root, tmp_path):
    marker = tmp_path / "ran"
    write(os.path.join(root, "one.py"), f"open(r'{marker}', 'w').close()\n" + FILTER)
    write(os.path.join(root, "folder_one", "plugin.py"), FILTER, id="t-two", name="Two")
    with open(os.path.join(root, "nohead.py"), "w") as f:
        f.write("x = 1\n")
    write(os.path.join(root, "newer.py"), FILTER, id="t-new", api_=99)
    write(os.path.join(root, "dupe.py"), FILTER, id="t-one")
    write(os.path.join(root, "_skipped.py"), FILTER, id="t-skip")
    found = plugins.discover(root)
    assert not marker.exists()                                   # listing never runs a plugin
    assert found["t-one"].status == "off" and found["t-one"].single
    dupes = [p for k, p in found.items() if k.startswith("t-one@")]
    assert len(dupes) == 1 and "has the id 't-one'" in dupes[0].error
    assert found["t-two"].status == "off" and not found["t-two"].single
    assert "PLUGIN" in found["nohead"].error
    assert "update FaceSort" in found["t-new"].error
    assert "t-skip" not in found


def test_load_needs_permission_and_honours_off(root):
    write(os.path.join(root, "one.py"), FILTER)
    plugins.load_all({}, root=root)
    assert plugins.filters() == []                               # plugins not allowed
    plugins.load_all({"plugins_allowed": True, "plugins_off": ["t-one"]}, root=root)
    assert plugins.filters() == []
    plugins.load_all({"plugins_allowed": True}, root=root, safe=True)
    assert plugins.filters() == [] and plugins.safe_mode
    plugins.load_all({"plugins_allowed": True}, root=root)
    assert [f.id for f in plugins.filters()] == ["t-one:invert"]
    f = plugins.filters()[0]
    assert f.defaults() == {"amount": 100, "red": False, "mode": "a"}
    assert f.clean({"amount": 500, "mode": "zzz"}) == {"amount": 100, "red": False, "mode": "a"}


def test_failing_plugins_are_switched_off(root):
    write(os.path.join(root, "boom.py"), "raise RuntimeError('nope')\n", id="t-boom")
    write(os.path.join(root, "empty.py"), "x = 1\n", id="t-empty")
    found = plugins.load_all({"plugins_allowed": True}, root=root)
    assert found["t-boom"].status == "error" and "nope" in found["t-boom"].error
    assert found["t-empty"].status == "error" and "added no filters" in found["t-empty"].error


def test_filters_in_the_editor_math(root):
    write(os.path.join(root, "one.py"), FILTER + """
@edit_filter("Wrong size")
def wrong(rgb, params, ctx):
    return rgb[:10]

@edit_filter("Crash")
def crash(rgb, params, ctx):
    raise ZeroDivisionError("bad")
""")
    plugins.load_all({"plugins_allowed": True}, root=root)
    img = np.full((40, 60, 3), 10, np.uint8)
    p = photoedit.defaults()
    assert photoedit.render(img, p)[0, 0, 0] == 10
    p["fx"] = {"t-one:invert": {"amount": 100}}
    out = photoedit.render(img, p)
    assert out.shape == img.shape and out[0, 0, 0] == 245 and out[0, 0, 1] == 10
    assert img[0, 0, 0] == 10                                    # (the original is untouched)
    with pytest.raises(api.PluginError, match="should be"):
        photoedit.render(img, dict(p, fx={"t-one:wrong": {}}))
    assert plugins.all_plugins()[0].status == "on"               # a wrong result isn't a crash
    with pytest.raises(api.PluginError, match="switched off"):
        photoedit.render(img, dict(p, fx={"t-one:crash": {}}))
    assert plugins.all_plugins()[0].status == "error"
    # not loaded any more: skipped in the preview, refused when saving
    geo = photoedit.tone_color(img, p)
    assert photoedit.finish(geo, p, preview=True)[0, 0, 0] == 10
    with pytest.raises(plugins.FilterMissing):
        photoedit.render(img, p)


def test_actions(root, tmp_path):
    write(os.path.join(root, "acts.py"), """
from facesort_plugin import action, PluginError
@action("Count", on=("photos", "person"))
def count(ctx):
    ctx.progress(1, 2)
    return f"{ctx.kind}:{len(ctx.paths)}:{ctx.photos[0]['people']}"

@action("Refuse", on="folder")
def refuse(ctx):
    raise PluginError("Pick two")

@action("Crash", on="folder", background=True)
def crash(ctx):
    1 / 0
""", id="t-acts")
    plugins.load_all({"plugins_allowed": True}, root=root)
    assert [a.name for a in plugins.actions("person")] == ["Count"]
    assert sorted(a.name for a in plugins.actions("folder")) == ["Crash", "Refuse"]
    count = plugins.actions("photos")[0]
    ctx = plugins.make_action_ctx(count, "photos", "", [{"id": 1, "path": "/x/a.jpg", "people": ["Ann"]}])
    assert plugins.run_action(count, ctx) == (True, "photos:1:['Ann']")
    assert os.path.isdir(ctx.data_dir)
    refuse, crash = sorted(plugins.actions("folder"), key=lambda a: a.name)[::-1]
    assert plugins.run_action(refuse, ctx) == (False, "Pick two")
    assert refuse.plugin.status == "on"
    ok, msg = plugins.run_action(crash, ctx)
    assert not ok and "switched off" in msg and crash.plugin.status == "error"
    assert plugins.actions("folder") == []


def test_install_py_and_zip_and_remove(root, tmp_path):
    src = tmp_path / "src.py"
    write(str(src), FILTER, id="t-inst")
    dest = plugins.install(str(src), root=root)
    assert dest.endswith("t-inst.py") and os.path.exists(dest)
    z = tmp_path / "p.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("t-inst/plugin.py", HEADER.format(id="t-inst", name="Zipped", api=1) + FILTER)
        zf.writestr("t-inst/data.txt", "hi")
    dest = plugins.install(str(z), root=root)
    assert os.path.isdir(dest) and not os.path.exists(os.path.join(root, "t-inst.py"))   # (replaced)
    assert open(os.path.join(dest, "data.txt")).read() == "hi"
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("plugin.py", HEADER.format(id="t-bad", name="Bad", api=1) + FILTER)
        zf.writestr("../evil.txt", "x")
    with pytest.raises(api.PluginError, match="outside"):
        plugins.install(str(bad), root=root)
    assert not (tmp_path / "evil.txt").exists()
    notone = tmp_path / "n.zip"
    with zipfile.ZipFile(notone, "w") as zf:
        zf.writestr("readme.txt", "x")
    with pytest.raises(api.PluginError, match="isn't a FaceSort plugin"):
        plugins.install(str(notone), root=root)
    plugins.load_all({"plugins_allowed": True}, root=root)
    assert plugins.remove("t-inst", root=root) and not os.path.exists(dest)


def test_samples_load_and_work(root, monkeypatch):
    monkeypatch.setattr(plugins, "samples_dir", lambda: os.path.join(HERE, "sample_plugins"))
    added = plugins.add_samples(root)
    assert set(added) == {"duotone.py", "file_lists.py", "checksums", "library_tools.py"}
    assert plugins.add_samples(root) == []                       # never over a copy that's there
    found = plugins.load_all({"plugins_allowed": True}, root=root)
    assert found.pop("sample-library-tools").status == "needs_ok"      # (1.72: asks for permissions)
    assert all(p.status == "on" for p in found.values()), [p.error for p in found.values()]
    img = (np.random.default_rng(0).random((90, 120, 3)) * 255).astype(np.uint8)
    for f in plugins.filters():
        out = plugins.apply_filters(img, {f.id: f.defaults()}, scale=0.1, preview=True)
        assert out.shape == img.shape and out.dtype == np.uint8 and not np.array_equal(out, img)
        again = plugins.apply_filters(img, {f.id: f.defaults()}, scale=0.1, preview=False)
        assert np.array_equal(out, again)                        # the preview matches the save
    # the background sample: progress, its own module, output in data_dir
    a = [a for a in plugins.actions("folder") if a.plugin.id == "sample-checksums"][0]
    pic = os.path.join(root, "pic.bin")
    open(pic, "wb").write(b"abc")
    seen = []
    ctx = plugins.make_action_ctx(a, "folder", "Trips: 2024", [{"id": 1, "path": pic, "people": []}],
                                  progress=lambda d, t, text="": seen.append((d, t)))
    ok, msg = plugins.run_action(a, ctx)
    assert ok and seen == [(0, 1)], msg
    out = [n for n in os.listdir(ctx.data_dir) if n.endswith(".sha256")]
    assert out and out[0].startswith("Trips_ 2024")
    assert "ba7816bf" in open(os.path.join(ctx.data_dir, out[0])).read()


def test_edit_panel_section(root, qapp):
    write(os.path.join(root, "one.py"), FILTER)
    plugins.load_all({"plugins_allowed": True}, root=root)
    import edit_panel
    ep = edit_panel.EditPanel()
    assert not ep.fx_sec.isHidden()
    cb, ctl, box, f = ep.fx_rows["t-one:invert"]
    assert not box.isEnabled()
    commits = []
    ep.committed.connect(lambda: commits.append(dict(ep.p)))
    cb.setChecked(True)
    assert ep.p["fx"] == {"t-one:invert": {"amount": 100, "red": False, "mode": "a"}} and box.isEnabled()
    before = commits[-1]
    ctl["amount"].set_value(40)
    ctl["mode"].setCurrentText("b")
    assert ep.p["fx"]["t-one:invert"]["amount"] == 40 and ep.p["fx"]["t-one:invert"]["mode"] == "b"
    assert before["fx"]["t-one:invert"]["amount"] == 100         # Undo's copy wasn't changed under it
    assert photoedit.changed(ep.p).get("fx")
    ep.load(before, (10, 10))                                    # (Undo)
    assert ctl["amount"].value() == 100 and cb.isChecked()
    cb.setChecked(False)
    assert ep.p["fx"] is None
    plugins.load_all({}, root=root)                              # turned off: the section goes
    ep.refresh_plugins()
    assert ep.fx_sec.isHidden() and ep.fx_rows == {}


def test_menu_and_settings_page(root, window, qapp, monkeypatch):
    write(os.path.join(root, "acts.py"), """
from facesort_plugin import action
RAN = []
@action("Remember", on=("photos", "person", "folder"))
def remember(ctx):
    RAN.append((ctx.kind, ctx.name, len(ctx.paths), ctx.window is not None))
""", id="t-menu")
    plugins.load_all({"plugins_allowed": True}, root=root)
    import plugins_ui
    from PySide6.QtWidgets import QMenu
    w = window
    alice = w.conn.execute("SELECT id FROM persons WHERE name='Alice'").fetchone()[0]
    m = QMenu()
    w.file_tools_menu(m, "person", alice)
    sub = [a.menu() for a in m.actions() if a.menu() is not None and a.menu().title() == "Plugins"]
    assert sub and [a.text() for a in sub[0].actions()] == ["Remember"]
    sub[0].actions()[0].trigger()
    mod = plugins.all_plugins()[0].module
    n = len(w.person_file_ids(alice))
    assert mod.RAN == [("person", "Alice", n, True)] and n > 0
    # Settings page
    monkeypatch.setattr(plugins, "plugins_dir", lambda: root)
    page = plugins_ui.PluginsPage(w, {"plugins_allowed": True})
    assert page.tree.topLevelItemCount() == 1
    it = page.tree.topLevelItem(0)
    it.setCheckState(0, plugins_ui.Qt.Unchecked)
    s = {}
    page.save_to(s)
    assert s == {"plugins_allowed": True, "plugins_off": ["t-menu"], "plugins_grants": {}}
    page.allow.setChecked(False)
    page.save_to(s)
    assert s["plugins_allowed"] is False


from test_ui import window  # noqa: E402,F401  (fixture)
