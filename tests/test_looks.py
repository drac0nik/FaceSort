"""1.67: hair and retouching - readings, and what they do to suggestions."""
import numpy as np

import looks
import store


def test_smooth_score():
    assert looks.smooth_score(0.55, 240) == 1.0          # AI-enhanced glamour face
    assert looks.smooth_score(2.4, 165) == 0.0           # ordinary photo
    assert looks.smooth_score(1.7, 290) == 0.0           # sharp ordinary photo
    assert 0 < looks.smooth_score(0.9, 250) < 1           # in between
    assert looks.smooth_score(None, 200) is None


def test_hair_penalty():
    brunette, red, blonde = (70, 132, 135), (72, 156, 154), (167, 137, 147)
    refs = np.array([brunette, (75, 133, 137), (66, 131, 134)], np.float32)
    assert looks.hair_penalty((72, 133, 136), refs) == 0.0          # her own hair
    assert abs(looks.hair_penalty(blonde, refs) - looks.HAIR_PENALTY) < 1e-6    # far
    assert 0.03 < looks.hair_penalty(red, refs) <= looks.HAIR_PENALTY
    # a person with photos in two hair colors: either counts as hers
    both = np.vstack([refs, np.array([blonde], np.float32)])
    assert looks.hair_penalty(blonde, both) == 0.0
    assert looks.hair_penalty(None, refs) == 0.0 and looks.hair_penalty(blonde, None) == 0.0


def _lib(tmp_path, n_ref=6):
    """Alice: brunette, natural. A candidate face about as close to her (0.49) as the three
    enhanced faces were to each other."""
    conn = store.connect(str(tmp_path / "l.db"))
    looks.ready(conn)
    rng = np.random.default_rng(3)
    a = rng.normal(size=128)
    a /= np.linalg.norm(a)
    model = store.get_model(conn)
    alice = conn.execute("INSERT INTO persons(name) VALUES('Alice')").lastrowid
    for i in range(n_ref):
        conn.execute("INSERT INTO photos(id, path) VALUES(?, ?)", (i + 1, f"/a/{i}.jpg"))
        v = a + rng.normal(scale=0.03, size=128)
        v = (v / np.linalg.norm(v)).astype(np.float32)
        fid = conn.execute("INSERT INTO faces(photo_id, x, y, w, h, emb, person_id, confirmed, model, px, score) "
                           "VALUES(?,0,0,.1,.1,?,?,1,?,200,0.9)", (i + 1, v.tobytes(), alice, model)).lastrowid
        conn.execute("INSERT INTO face_look(face_id, hair_l, hair_a, hair_b, smooth) VALUES(?, 70, 132, 135, 0)", (fid,))
    # the candidate: similarity ~0.52 to her faces
    o = rng.normal(size=128)
    o -= o.dot(a) * a
    o /= np.linalg.norm(o)
    c = (0.515 * a + np.sqrt(1 - 0.515 ** 2) * o).astype(np.float32)
    conn.execute("INSERT INTO photos(id, path) VALUES(100, '/b/x.jpg')")
    cand = conn.execute("INSERT INTO faces(photo_id, x, y, w, h, emb, confirmed, model, px, score, clarity) "
                        "VALUES(100,0,0,.1,.1,?,0,?,200,0.9,1.0)", (c.tobytes(), model)).lastrowid
    conn.commit()
    return conn, alice, cand


def _suggested(conn, cand):
    store.regroup(conn, threshold=0.42, sync=False)
    return conn.execute("SELECT person_id FROM faces WHERE id=?", (cand,)).fetchone()[0]


def test_regroup_without_readings_suggests(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "name_hints", lambda conn, ids, cols: (np.array([], np.int64), np.array([], np.int64)))
    conn, alice, cand = _lib(tmp_path)
    assert _suggested(conn, cand) == alice                # (the old behaviour: a 0.5 match is a suggestion)


def test_retouched_or_other_hair_isnt_suggested(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "name_hints", lambda conn, ids, cols: (np.array([], np.int64), np.array([], np.int64)))
    conn, alice, cand = _lib(tmp_path)
    conn.execute("INSERT INTO face_look(face_id, hair_l, hair_a, hair_b, smooth) VALUES(?, 70, 132, 135, 1.0)", (cand,))
    conn.commit()
    assert _suggested(conn, cand) is None                 # heavily retouched: needs a closer match
    conn.execute("UPDATE face_look SET smooth=0, hair_l=167, hair_a=137, hair_b=147 WHERE face_id=?", (cand,))
    conn.commit()
    assert _suggested(conn, cand) is None                 # platinum blonde vs. her brunette photos
    conn.execute("UPDATE face_look SET hair_l=72, hair_a=133, hair_b=136 WHERE face_id=?", (cand,))
    conn.commit()
    assert _suggested(conn, cand) == alice                # natural, same hair: suggested as before
    # turned off in Settings: readings not used
    s = store.load_settings()
    monkeypatch.setattr(store, "load_settings", lambda: dict(s, look_check=False))
    conn.execute("UPDATE face_look SET smooth=1.0 WHERE face_id=?", (cand,))
    conn.commit()
    assert _suggested(conn, cand) == alice


def test_read_face_with_the_model(tmp_path, monkeypatch):
    """With the real model (skipped where it isn't downloaded): a synthetic head with dark hair."""
    import os
    import cv2
    import pytest
    src = os.environ.get("FACESORT_LOOKS_MODEL", "/home/claude/calib/models/fp.onnx")
    if not os.path.exists(src):
        pytest.skip("the face-parsing model isn't here")
    monkeypatch.setattr(looks, "model_path", lambda: src)
    img = np.full((600, 600, 3), (200, 210, 220), np.uint8)
    cv2.ellipse(img, (300, 250), (150, 190), 0, 0, 360, (30, 30, 40), -1)        # hair
    cv2.ellipse(img, (300, 300), (110, 140), 0, 0, 360, (150, 175, 215), -1)     # face
    for x in (255, 345):
        cv2.ellipse(img, (x, 270), (18, 9), 0, 0, 360, (40, 40, 40), -1)
    r = looks.read_face(looks.Parser(), img, (190, 160, 220, 280))
    assert r is not None and set(r) >= {"hair", "hair_frac", "tex", "eye", "smooth"}


def test_recheck_flags_other_hair(tmp_path, monkeypatch):
    import recheck
    monkeypatch.setattr(store, "name_hints", lambda conn, ids, cols: (np.array([], np.int64), np.array([], np.int64)))
    conn, alice, cand = _lib(tmp_path)
    # one of Alice's confirmed faces has platinum hair unlike all her others
    fid = conn.execute("SELECT id FROM faces WHERE person_id=? LIMIT 1", (alice,)).fetchone()[0]
    conn.execute("UPDATE face_look SET hair_l=167, hair_a=137, hair_b=147 WHERE face_id=?", (fid,))
    conn.commit()
    res = recheck.check(conn, 0.42, person_ids=[alice])
    assert [(r[0], r[2]) for r in res] == [(fid, "hair")]
