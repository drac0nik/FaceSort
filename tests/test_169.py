"""1.69: batched reads, portraits without tiles, references (no retouched faces), collages."""
import numpy as np

import collage
import store


# ------------------------------------------------------------------ speed
def test_embed_found_batches_per_picture():
    import engine
    a, b = np.zeros((4, 4, 3), np.uint8), np.ones((4, 4, 3), np.uint8)
    calls = []

    def fn(pic, faces):
        calls.append((pic is a, list(faces)))
        return [(f, int(pic is a)) for f in faces]
    found = [("f1", a, None), ("f2", b, 1), ("f3", a, None), ("f4", b, 1)]
    assert engine.embed_found(fn, found) == [("f1", 1), ("f2", 0), ("f3", 1), ("f4", 0)]
    assert calls == [(True, ["f1", "f3"]), (False, ["f2", "f4"])]


def _hq(faces):
    import engine_hq
    e = object.__new__(engine_hq.HQFaceEngine)
    e.gpu, e.min_face_px, e.threshold = object(), 20, 0.5
    passes = []

    def scaled(bgr, side):
        passes.append(side)
        return np.array(faces if len(passes) <= 2 else [], np.float32).reshape(-1, 15)
    e._detect_scaled = scaled
    return e, passes


def _face(x, y, s, score):
    f = np.zeros(15, np.float32)
    f[:4] = (x, y, s, s)
    pts = [(x + .3 * s, y + .4 * s), (x + .7 * s, y + .4 * s), (x + .5 * s, y + .6 * s), (x + .35 * s, y + .8 * s),
           (x + .65 * s, y + .8 * s)]
    f[4:14] = np.array(pts).ravel()
    f[14] = score
    return f


def test_close_up_portrait_skips_the_tiles():
    img = np.zeros((2000, 1500, 3), np.uint8)
    e, passes = _hq([_face(500, 400, 700, 0.9)])
    e.detect(img)
    assert len(passes) == 2                               # one big sure face: no tiles
    e, passes = _hq([_face(500, 400, 700, 0.6)])          # not sure enough
    e.detect(img)
    assert len(passes) == 6
    e, passes = _hq([_face(500, 400, 250, 0.9)])          # a face, but not a close-up
    e.detect(img)
    assert len(passes) == 6


def test_hair_model_reads_in_batches(monkeypatch):
    import looks
    p = object.__new__(looks.Parser)
    sizes = []

    class Sess:
        def run(self, _o, feed):
            x = next(iter(feed.values()))
            sizes.append(len(x))
            return [np.zeros((len(x), 19, 512, 512), np.float32)]
    p.sess, p.inp = Sess(), "x"
    out = p.parse_many([np.zeros((40, 40, 3), np.uint8)] * 10)
    assert len(out) == 10 and out[0].shape == (512, 512) and sizes == [8, 2]


# ------------------------------------------------------------------ a small library
def _unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


class Lib:
    def __init__(self, conn):
        self.conn, self.model, self.rng = conn, store.get_model(conn), np.random.default_rng(5)
        self.photo_n = 0
        collage.ready(conn)

    def person(self, name):
        return self.conn.execute("INSERT INTO persons(name) VALUES(?)", (name,)).lastrowid

    def photo(self, path=None):
        self.photo_n += 1
        return self.conn.execute("INSERT INTO photos(path) VALUES(?)",
                                 (path or f"/lib/p{self.photo_n}.jpg",)).lastrowid

    def face(self, photo, emb, person=None, confirmed=0):
        return self.conn.execute("INSERT INTO faces(photo_id, x, y, w, h, emb, person_id, confirmed, model, px, score, "
                                 "clarity) VALUES(?, .1, .1, .2, .2, ?, ?, ?, ?, 200, 0.9, 1.0)",
                                 (photo, _unit(emb).tobytes(), person, confirmed, self.model)).lastrowid

    def near(self, base, sim):
        """A fingerprint with about this similarity to base."""
        o = self.rng.normal(size=base.shape)
        o -= o.dot(base) * base
        o /= np.linalg.norm(o)
        return sim * base + np.sqrt(1 - sim ** 2) * o


def _lib(tmp_path):
    import looks
    conn = store.connect(str(tmp_path / "c.db"))
    looks.ready(conn)
    return Lib(conn)


def _no_hints(monkeypatch):
    monkeypatch.setattr(store, "name_hints", lambda conn, ids, cols: (np.array([], np.int64), np.array([], np.int64)))


def test_leader_cluster_same_photo_rule():
    rng = np.random.default_rng(1)
    a = _unit(rng.normal(size=128))
    o = rng.normal(size=128)
    o -= o.dot(a) * a
    b = _unit(0.47 * a + np.sqrt(1 - 0.47 ** 2) * _unit(o))      # 0.47 alike: above the 0.42 line
    E = np.stack([a, b])
    order = [0, 1]
    res, _, _ = store.leader_cluster(E, order, 0.42)
    assert res[0] == res[1]                                       # (as before)
    res, _, _ = store.leader_cluster(E, order, 0.42, photo_of=np.array([7, 7]), collage=np.array([False, False]))
    assert res[0] != res[1]                                       # same photo: two people
    res, _, _ = store.leader_cluster(E, order, 0.42, photo_of=np.array([7, 8]), collage=np.array([False, False]))
    assert res[0] == res[1]
    c = _unit(0.38 * a + np.sqrt(1 - 0.38 ** 2) * _unit(o))      # below the line...
    E = np.stack([a, c])
    res, _, _ = store.leader_cluster(E, order, 0.42, photo_of=np.array([7, 7]), collage=np.array([True, True]))
    assert res[0] == res[1]                                       # ...but repeats on a collage


# ------------------------------------------------------------------ references
def test_retouched_faces_arent_references(tmp_path, monkeypatch):
    _no_hints(monkeypatch)
    L = _lib(tmp_path)
    rng = L.rng
    alice, other = _unit(rng.normal(size=128)), _unit(rng.normal(size=128))
    pa = L.person("Alice")
    for _ in range(5):
        L.face(L.photo(), L.near(alice, 0.9), pa, 1)
    glam = _unit(L.near(other, 0.0))                              # an "AI-enhanced" look
    for _ in range(3):
        fid = L.face(L.photo(), L.near(glam, 0.95), pa, 1)
        L.conn.execute("INSERT INTO face_look(face_id, smooth) VALUES(?, 1.0)", (fid,))
    cand = L.face(L.photo(), L.near(glam, 0.9))                   # someone else, run through the same enhancer
    L.conn.commit()
    store.regroup(L.conn, 0.42, sync=False)
    assert L.conn.execute("SELECT person_id FROM faces WHERE id=?", (cand,)).fetchone()[0] is None
    s = store.load_settings()
    monkeypatch.setattr(store, "load_settings", lambda: dict(s, look_check=False))
    store.regroup(L.conn, 0.42, sync=False)
    assert L.conn.execute("SELECT person_id FROM faces WHERE id=?", (cand,)).fetchone()[0] == pa   # (the old way)


def test_references_keep_a_spread(tmp_path, monkeypatch):
    import known
    calls = []
    real = known._diverse
    monkeypatch.setattr(known, "_diverse", lambda embs, cap: calls.append((len(embs), cap)) or real(embs, cap))
    _no_hints(monkeypatch)
    L = _lib(tmp_path)
    p = L.person("Big shoot")
    base = _unit(L.rng.normal(size=128))
    for _ in range(store.REF_CAP + 20):
        L.face(L.photo(), L.near(base, 0.8), p, 1)
    L.face(L.photo(), L.near(base, 0.8))
    L.conn.commit()
    store.regroup(L.conn, 0.42, sync=False)
    assert calls == [(store.REF_CAP + 20, store.REF_CAP)]


# ------------------------------------------------------------------ collages
def test_collage_names_and_panels():
    assert collage.by_name("C:/x/Anna collage 3.jpg") and collage.by_name("before and after.png")
    assert collage.by_name("set_grid_2.jpg") and collage.by_name("4in1.jpg") and collage.by_name("clip - collage (2).jpg")
    assert not collage.by_name("IMG_2041.jpg") and not collage.by_name("grider family.jpg")
    rng = np.random.default_rng(0)
    pic = lambda: (rng.random((300, 300, 3)) * 255).astype(np.uint8)
    two = np.hstack([pic(), np.full((300, 10, 3), 255, np.uint8), pic()])
    faces = [(0.1, 0.2, 0.25, 0.3), (0.6, 0.2, 0.25, 0.3)]
    assert collage.detect(two, faces)
    assert not collage.detect(two, faces[:1])                     # one face: nothing to repeat
    assert not collage.detect(two, [(0.1, 0.2, 0.25, 0.3), (0.15, 0.6, 0.2, 0.2)])   # both in one panel
    assert not collage.detect(two, [(0.4, 0.2, 0.25, 0.3), (0.6, 0.6, 0.2, 0.2)])    # a face across the gap
    assert not collage.detect(pic(), faces)                       # no panels


def _collage_photo(L, sim_repeat, is_collage=True, path=None):
    alice = _unit(L.rng.normal(size=128))
    pa = L.person("Alice")
    ph = L.photo(path)
    named = L.face(ph, alice, pa, 1)
    rep = L.face(ph, L.near(alice, sim_repeat))
    if is_collage:
        collage.set_manual(L.conn, [ph], True)
    L.conn.commit()
    return pa, ph, named, rep


def test_repeat_on_a_collage_is_suggested(tmp_path, monkeypatch):
    _no_hints(monkeypatch)
    L = _lib(tmp_path)
    pa, ph, named, rep = _collage_photo(L, 0.36)                  # too blurry to match normally (0.45 needed)
    store.regroup(L.conn, 0.42, sync=False)
    assert L.conn.execute("SELECT person_id, confirmed FROM faces WHERE id=?", (rep,)).fetchone() == (pa, 0)
    collage.set_manual(L.conn, [ph], False)
    store.regroup(L.conn, 0.42, sync=False)
    assert L.conn.execute("SELECT person_id FROM faces WHERE id=?", (rep,)).fetchone()[0] is None


def test_naming_on_a_collage_tags_the_repeats(tmp_path):
    L = _lib(tmp_path)
    alice = _unit(L.rng.normal(size=128))
    bob = _unit(L.rng.normal(size=128))
    pa, pb = L.person("Alice"), L.person("Bob")
    ph = L.photo()
    a1, a2, a3 = L.face(ph, alice), L.face(ph, L.near(alice, 0.4)), L.face(ph, L.near(alice, 0.35))
    b1 = L.face(ph, bob)
    stranger = L.face(ph, L.rng.normal(size=128))
    collage.set_manual(L.conn, [ph], True)
    L.conn.execute("INSERT INTO rejects(face_id, person_id) VALUES(?, ?)", (a3, pa))      # "not Alice"
    L.conn.commit()
    store.assign(L.conn, [a1], pa)
    got = dict(L.conn.execute("SELECT id, person_id FROM faces WHERE confirmed=1"))
    assert got == {a1: pa, a2: pa}                                # a3: you said it isn't her
    store.assign(L.conn, [b1], pb)
    assert L.conn.execute("SELECT person_id FROM faces WHERE id=?", (stranger,)).fetchone()[0] is None
    # not a collage: nothing tagged along
    ph2 = L.photo()
    c1, c2 = L.face(ph2, alice), L.face(ph2, L.near(alice, 0.4))
    L.conn.commit()
    store.assign(L.conn, [c1], pa)
    assert L.conn.execute("SELECT confirmed FROM faces WHERE id=?", (c2,)).fetchone()[0] == 0


def test_collage_job_and_cleanup(tmp_path, monkeypatch):
    L = _lib(tmp_path)
    pa, ph, named, rep = _collage_photo(L, 0.4, is_collage=False, path="/lib/Anna collage.jpg")
    other = L.photo("/lib/missing.jpg")
    L.face(other, L.rng.normal(size=128))
    L.face(other, L.rng.normal(size=128))
    L.conn.commit()
    assert {r[0] for r in collage.todo(L.conn)} == {ph, other}
    found = collage.run(L.conn)
    assert found == [ph] and collage.todo(L.conn) == []            # (a file that can't be read: not a collage)
    assert collage.repeats(L.conn, [ph, other], 0.42) == [(rep, pa)]
    assert collage.mates(L.conn, [named]) == [rep]
    assert store.tag_collage_repeats(L.conn, found) == 1
    assert L.conn.execute("SELECT person_id, confirmed FROM faces WHERE id=?", (rep,)).fetchone() == (pa, 1)
    collage.set_manual(L.conn, [ph], False)                       # you said no: that wins
    assert collage.is_collage(L.conn, [ph]) == {ph: False}


def test_collage_menu_and_history(window, qapp):
    import history
    from PySide6.QtWidgets import QMenu
    w = window
    c = w.conn
    pid = c.execute("SELECT photo_id FROM faces GROUP BY photo_id HAVING COUNT(*) >= 1 LIMIT 1").fetchone()[0]
    alice = c.execute("SELECT id FROM persons WHERE name='Alice'").fetchone()[0]
    e = store.emb_from_blob(c.execute("SELECT emb FROM faces WHERE person_id=? AND confirmed=1 LIMIT 1",
                                      (alice,)).fetchone()[0])
    c.execute("DELETE FROM faces WHERE photo_id=?", (pid,))
    model = store.get_model(c)
    f1 = c.execute("INSERT INTO faces(photo_id, x, y, w, h, emb, person_id, confirmed, model, px, score) "
                   "VALUES(?, .1, .1, .2, .2, ?, ?, 1, ?, 200, .9)", (pid, e.tobytes(), alice, model)).lastrowid
    f2 = c.execute("INSERT INTO faces(photo_id, x, y, w, h, emb, confirmed, model, px, score) "
                   "VALUES(?, .6, .1, .2, .2, ?, 0, ?, 200, .9)", (pid, e.tobytes(), model)).lastrowid
    c.commit()
    w.set_collage([pid], True)
    assert c.execute("SELECT person_id, confirmed FROM faces WHERE id=?", (f2,)).fetchone() == (alice, 1)
    history.flush(c)
    last = history.entries(c, limit=1)[0]
    assert "Collages" in last["text"]
    history.undo(c, last["id"])
    assert c.execute("SELECT confirmed FROM faces WHERE id=?", (f2,)).fetchone()[0] == 0
    assert f1


from test_ui import window  # noqa: E402,F401  (fixture)
