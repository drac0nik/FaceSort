"""1.72: plugin permissions - reading the library, albums, smart groups, sidebar entries."""
import os

import numpy as np
import pytest

import plugin_library
import plugins
import store
from test_plugins import HERE, write, root  # noqa: F401  (fixture)

GRANTED = {"plugins_allowed": True, "plugins_grants": {}}


def _head(perms, id="t-lib"):
    return (f'PLUGIN = {{"id": "{id}", "name": "Lib", "version": "1", "api": 2, "permissions": {perms!r}}}\n')


def _write(root, body, perms, id="t-lib"):
    path = os.path.join(root, id + ".py")
    with open(path, "w") as f:
        f.write(_head(perms, id) + body)
    return path


GROUP = """
from facesort_plugin import smart_group, sidebar_entry, action
@smart_group("Odd ids")
def odd(ctx):
    return [p["id"] for p in ctx.library.photos() if p["id"] % 2]
"""


def test_permissions_must_be_okd(root):
    _write(root, GROUP, ["read_library", "smart_groups"])
    found = plugins.load_all(GRANTED, root=root)
    assert found["t-lib"].status == "needs_ok" and plugins.groups() == []
    found = plugins.load_all(dict(GRANTED, plugins_grants={"t-lib": ["read_library"]}), root=root)
    assert found["t-lib"].status == "needs_ok"                      # (not everything it asks for)
    found = plugins.load_all(dict(GRANTED, plugins_grants={"t-lib": ["read_library", "smart_groups"]}), root=root)
    assert found["t-lib"].status == "on" and [g.name for g in plugins.groups()] == ["Odd ids"]


def test_undeclared_or_unknown_permissions(root):
    _write(root, GROUP, ["read_library"])                            # a smart group without "smart_groups"
    found = plugins.load_all(dict(GRANTED, plugins_grants={"t-lib": ["read_library"]}), root=root)
    assert found["t-lib"].status == "error" and "smart_groups" in found["t-lib"].error
    _write(root, GROUP, ["read_library", "launch_rockets"], id="t-bad")
    assert plugins.discover(root)["t-bad"].status == "invalid"


@pytest.fixture
def lib(tmp_path):
    conn = store.connect(str(tmp_path / "l.db"))
    model = store.get_model(conn)
    ann = conn.execute("INSERT INTO persons(name) VALUES('Ann')").lastrowid
    rng = np.random.default_rng(0)
    ids = []
    for i in range(4):
        ph = conn.execute("INSERT INTO photos(path, size, taken) VALUES(?, ?, ?)",
                          (f"/l/{i}.jpg", (i + 1) * 11_000_000, 1.7e9 + i)).lastrowid
        ids.append(ph)
        e = rng.normal(size=128).astype(np.float32)
        conn.execute("INSERT INTO faces(photo_id, x, y, w, h, emb, person_id, confirmed, model, px, score) "
                     "VALUES(?, .1, .2, .3, .4, ?, ?, ?, ?, 200, .9)", (ph, e.tobytes(), ann if i < 2 else None,
                                                                         1 if i < 2 else 0, model))
    conn.execute("UPDATE photos SET sort_later=2 WHERE id=?", (ids[3],))      # in a locked vault
    conn.execute("INSERT INTO photo_people(photo_id, person_id) VALUES(?, ?)", (ids[2], ann))
    conn.commit()
    return conn, ids, ann


def test_library_reads(lib):
    conn, ids, ann = lib
    L = plugin_library.Library("t", conn=conn)
    assert L.people() == [{"id": ann, "name": "Ann", "folder": None, "photos": 3}]
    ph = L.photos()
    assert [p["id"] for p in ph] == ids[:3]                          # (the vault's photo isn't there)
    assert ph[2]["people"] == ["Ann"] and ph[0]["size"] == 11_000_000
    assert [p["id"] for p in L.photos(person="Ann")] == ids[:3]
    assert [p["id"] for p in L.photos(ids=[ids[2], ids[0], ids[3]])] == [ids[2], ids[0]]
    fs = L.faces(fingerprints=True)
    assert len(fs) == 3 and fs[0]["person"] == "Ann" and fs[2]["person"] is None
    assert abs(float(fs[0]["fingerprint"] @ fs[0]["fingerprint"]) - 1) < 1e-5
    assert L.fingerprints("Ann").shape == (2, 128)
    assert len(L.faces(confirmed=False)) == 1


def test_library_connection_cant_write(tmp_path, monkeypatch):
    conn = store.connect(str(tmp_path / "w.db"))
    conn.close()
    monkeypatch.setattr(store, "data_dir", lambda: str(tmp_path))
    os.replace(str(tmp_path / "w.db"), str(tmp_path / "library.db"))
    plugin_library._local.conn = None
    L = plugin_library.Library("t")
    assert L.photos() == []
    import dbgate
    sqlite3 = dbgate.sqlite3 if hasattr(dbgate, "sqlite3") else __import__("sqlite3")
    c = L._c()
    try:
        with pytest.raises(sqlite3.Error):
            c.execute("INSERT INTO persons(name) VALUES('x')")
    finally:
        c.rollback()
        c.close()
        plugin_library._local.conn = None


def test_albums(lib):
    conn, ids, ann = lib
    A = plugin_library.Albums("t", conn=conn)
    aid = A.create("Beach")
    assert A.create("Beach") == aid
    assert A.add("Beach", ids[:2]) == 2 and A.add(aid, ids[:3]) == 1
    A.remove("Beach", [ids[0]])
    assert A.list() == [{"id": aid, "name": "Beach", "photos": 2}]
    assert A.add("New one", [ids[0]]) == 1                           # (made when it isn't there)
    with pytest.raises(ValueError):
        A.remove("Nope", [ids[0]])


def test_smart_groups_saved_and_counted(root, lib):
    conn, ids, ann = lib
    _write(root, GROUP, ["read_library", "smart_groups"])
    plugins.load_all(dict(GRANTED, plugins_grants={"t-lib": ["read_library", "smart_groups"]}), root=root)
    plugin_library._local.conn = conn
    try:
        res = plugin_library.compute_groups()
    finally:
        plugin_library._local.conn = None
    assert res == {"t-lib:odd": sorted(i for i in ids[:3] if i % 2)}
    plugin_library.save_groups(conn, res)
    assert plugin_library.group_counts(conn) == {"t-lib:odd": len(res["t-lib:odd"])}
    plugin_library.save_groups(conn, {})                             # the plugin's gone: its group too
    assert plugin_library.group_counts(conn) == {}


def test_sample_library_tools(root, lib, monkeypatch):
    conn, ids, ann = lib
    monkeypatch.setattr(plugins, "samples_dir", lambda: os.path.join(HERE, "sample_plugins"))
    plugins.add_samples(root)
    grants = {"sample-library-tools": ["albums", "read_library", "sidebar", "smart_groups"]}
    found = plugins.load_all(dict(GRANTED, plugins_grants=grants), root=root)
    assert found["sample-library-tools"].status == "on", found["sample-library-tools"].error
    plugin_library._local.conn = conn
    try:
        res = plugin_library.compute_groups()
        assert res["sample-library-tools:big_files"] == [ids[1], ids[2]]   # 22 and 33 MB (the 44 MB one is in the vault)
        e = plugins.entries()[0]
        ctx = plugins.Ctx(library=plugin_library.Library("x", conn=conn))
        ok, text = plugins.run_action(e, ctx)
        assert ok and text.startswith("1 people · 3 photos · 3 faces (2 confirmed)")
    finally:
        plugin_library._local.conn = None


def test_sidebar_section_and_views(root, window, qapp):
    w = window
    _write(root, GROUP + """
RAN = []
@sidebar_entry("Say hi")
def hi(ctx):
    RAN.append(ctx.kind)
""", ["read_library", "sidebar", "smart_groups"])
    plugins.load_all(dict(GRANTED, plugins_grants={"t-lib": ["read_library", "sidebar", "smart_groups"]}), root=root)
    plugin_library.save_groups(w.conn, {"t-lib:odd": [r[0] for r in w.conn.execute("SELECT id FROM photos LIMIT 3")]})
    w.rebuild_tree()
    qapp.processEvents()
    it = w.find_tree_item(("plugin_group", "t-lib:odd"))
    assert it is not None and it.text(0).endswith("3")
    w.show_view(("plugin_group", "t-lib:odd"))
    qapp.processEvents()
    assert w.title.text() == "Odd ids"
    entry = w.find_tree_item(("plugin_entry", "t-lib:hi"))
    assert entry is not None
    entry.treeWidget().setCurrentItem(entry)
    entry.setSelected(True)
    for _ in range(5):
        qapp.processEvents()
    assert plugins.all_plugins()[0].module.RAN == ["sidebar"]
    assert w.view == ("plugin_group", "t-lib:odd")                   # (an entry runs; it isn't a view)


from test_ui import window  # noqa: E402,F401  (fixture)
