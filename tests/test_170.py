"""1.70: split groups joined, videos sampled by length, upside-down faces, shoot evidence."""
import numpy as np

import store
from test_169 import _lib, _no_hints, _unit


def test_merge_groups():
    rng = np.random.default_rng(2)
    a = _unit(rng.normal(size=128))
    E = np.stack([_unit(a + rng.normal(scale=0.09, size=128)) for _ in range(8)]).astype(np.float32)
    cl = np.array([0, 0, 0, 0, 1, 1, 1, 1])                     # one person, split in two
    rows = np.arange(8)
    assert set(store.merge_groups(E, cl, rows, 0.42)) == {0}
    photo = np.arange(8)
    photo[5] = photo[1]                                          # the two groups share a photo...
    assert set(store.merge_groups(E, cl, rows, 0.42, photo_of=photo, collage=np.zeros(8, bool))) == {0, 1}
    assert set(store.merge_groups(E, cl, rows, 0.42, photo_of=photo, collage=np.ones(8, bool))) == {0}   # (a collage)
    b = _unit(rng.normal(size=128))
    E2 = np.vstack([E[:4], [_unit(b + rng.normal(scale=0.09, size=128)) for _ in range(4)]]).astype(np.float32)
    assert set(store.merge_groups(E2, cl, rows, 0.42)) == {0, 1}                    # two people stay two
    assert set(store.merge_groups(E, cl, rows, 0.42, extra=np.full(8, 0.5, np.float32))) == {0, 1}   # retouched


def test_video_spots():
    import engine
    assert engine.video_spots(30) == engine.VIDEO_SPOTS           # short: as before
    s = engine.video_spots(5 * 60)
    assert len(s) == 25 and s[0] < 0.03 and s[-1] > 0.97
    assert len(engine.video_spots(3 * 3600)) == engine.VIDEO_MAX_FRAMES


def test_upside_down_box_maps_back():
    import cv2
    import engine
    W, H = 400, 300
    img = np.zeros((H, W), np.uint8)
    img[50:90, 30:80] = 255                                      # x 30, y 50, w 50, h 40
    t = cv2.rotate(img, cv2.ROTATE_180)
    ys, xs = np.nonzero(t)
    box = (xs.min(), ys.min(), xs.max() - xs.min() + 1, ys.max() - ys.min() + 1)
    assert engine._unrotate_box(*box, cv2.ROTATE_180, W, H) == (30, 50, 50, 40)


def _shoot(tmp_path, monkeypatch, taken=1.7e9, folder="/lib/Beach 2024", gap_h=1.0, sim=0.44):
    _no_hints(monkeypatch)
    L = _lib(tmp_path)
    alice = _unit(L.rng.normal(size=128))
    pa = L.person("Alice")
    for i in range(6):                                           # her references, elsewhere
        L.face(L.photo(f"/lib/alice/{i}.jpg"), L.near(alice, 0.9), pa, 1)
    for i in range(2):                                           # confirmed in this shoot
        ph = L.photo(f"{folder}/{i}.jpg")
        L.conn.execute("UPDATE photos SET taken=? WHERE id=?", (taken and taken + i * 600, ph))
        L.face(ph, L.near(alice, 0.9), pa, 1)
    ph = L.photo(f"{folder}/x.jpg")
    L.conn.execute("UPDATE photos SET taken=? WHERE id=?", (taken and taken + gap_h * 3600, ph))
    cand = L.face(ph, L.near(alice, sim))
    L.conn.commit()
    store.regroup(L.conn, 0.42, sync=False)
    return L.conn.execute("SELECT person_id FROM faces WHERE id=?", (cand,)).fetchone()[0], pa


def test_shoot_evidence_tips_a_borderline_match(tmp_path, monkeypatch):
    got, pa = _shoot(tmp_path, monkeypatch)
    assert got == pa


def test_no_shoot_no_tip(tmp_path, monkeypatch):
    got, _pa = _shoot(tmp_path, monkeypatch, gap_h=30)              # a day later: another shoot
    assert got is None


def test_undated_shoot_in_a_dumping_ground_isnt_one(tmp_path, monkeypatch):
    got, pa = _shoot(tmp_path, monkeypatch, taken=None, folder="/lib/Beach 2024")
    assert got == pa                                              # (undated, a real folder: still a shoot)
    (tmp_path / "b").mkdir()
    got, _ = _shoot(tmp_path / "b", monkeypatch, taken=None, folder="/lib/Downloads")
    assert got is None


def test_weak_matches_get_no_tip(tmp_path, monkeypatch):
    got, _ = _shoot(tmp_path, monkeypatch, sim=0.3)               # the face itself has to be close already
    assert got is None
