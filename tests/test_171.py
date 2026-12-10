"""1.71: quicker tattoo search - the photo indexed once, only the area around people read."""
import cv2
import numpy as np

import tattoo


def _art(seed=3):
    r = np.random.default_rng(seed)
    a = np.full((260, 260), 230, np.uint8)
    for _ in range(25):
        cv2.circle(a, tuple(int(v) for v in r.integers(20, 240, 2)), int(r.integers(5, 50)), (int(r.integers(0, 90)),),
                   int(r.integers(2, 6)))
        cv2.line(a, tuple(int(v) for v in r.integers(0, 260, 2)), tuple(int(v) for v in r.integers(0, 260, 2)),
                 (int(r.integers(0, 90)),), int(r.integers(2, 7)))
    return a


def _photo(path, at=(900, 500), seed=0):
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur((rng.random((1200, 1600, 3)) * 255).astype(np.uint8), (0, 0), 6)
    a = cv2.cvtColor(_art(), cv2.COLOR_GRAY2BGR)
    x, y = at
    img[y:y + 260, x:x + 260] = (img[y:y + 260, x:x + 260] * (0.3 + 0.7 * a / 255)).astype(np.uint8)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return (x / 1600, y / 1200, 260 / 1600, 260 / 1200)


def test_people_area():
    assert tattoo.people_area(None) is None and tattoo.people_area([]) is None
    a = tattoo.people_area([(0.4, 0.2, 0.2, 0.5)])
    assert np.allclose(a, (0.37, 0.125, 0.63, 0.775))
    assert tattoo.people_area([(0.0, 0.0, 0.9, 0.9)]) is None          # fills the photo: read it all
    two = tattoo.people_area([(0.1, 0.3, 0.1, 0.3), (0.5, 0.3, 0.1, 0.3)])
    assert two[0] < 0.1 and two[2] > 0.6                                 # around both


def test_match_with_index_and_people_area(tmp_path):
    mark = tmp_path / "mark.jpg"
    box = _photo(mark, seed=1)
    smp = tattoo.make_sample(str(mark), box, 1, 1, 1)
    assert smp is not None
    other = tmp_path / "other.jpg"
    _photo(other, at=(300, 700), seed=2)
    f = tattoo.photo_features(str(other))
    idx = tattoo.PhotoIndex(f[1])
    runs = {tattoo.match(smp, f, index=idx) for _ in range(4)}
    assert len(runs) == 1                                                # same answer every time
    inl, (x, y, w, h) = runs.pop()
    assert inl >= tattoo.DEFAULT_MIN_INLIERS and abs(x - 300 / 1600) < 0.02 and abs(y - 700 / 1200) < 0.02
    # only around the person standing there: found, in the same place on the whole photo
    person = [(0.12, 0.45, 0.3, 0.5)]
    f2 = tattoo.photo_features(str(other), person)
    assert f2[2:] == f[2:]
    inl2, (x2, y2, w2, h2) = tattoo.match(smp, f2, index=tattoo.PhotoIndex(f2[1]))
    assert abs(x2 - x) < 0.01 and abs(y2 - y) < 0.01 and abs(w2 - w) < 0.01
    # a person somewhere else: the tattoo isn't on them
    f3 = tattoo.photo_features(str(other), [(0.7, 0.05, 0.2, 0.4)])
    assert f3 is None or tattoo.match(smp, f3, index=tattoo.PhotoIndex(f3[1])) is None


def test_search_job(tmp_path):
    import jobs
    import store
    conn = store.connect(str(tmp_path / "t.db"))
    mark, hit, miss = tmp_path / "a" / "mark.jpg", tmp_path / "b" / "hit.jpg", tmp_path / "b" / "miss.jpg"
    for p in (mark, hit, miss):
        p.parent.mkdir(exist_ok=True)
    box = _photo(mark, seed=1)
    _photo(hit, at=(300, 700), seed=2)
    cv2.imwrite(str(miss), cv2.GaussianBlur((np.random.default_rng(5).random((1200, 1600, 3)) * 255).astype(np.uint8),
                                            (0, 0), 6))
    pid = conn.execute("INSERT INTO persons(name) VALUES('Ann')").lastrowid
    ids = [conn.execute("INSERT INTO photos(path) VALUES(?)", (str(p),)).lastrowid for p in (mark, hit, miss)]
    store.add_tattoo(conn, pid, ids[0], box)
    conn.execute("INSERT INTO bodies(photo_id, x, y, w, h, score) VALUES(?, 0.12, 0.45, 0.3, 0.5, 0.9)", (ids[1],))
    conn.commit()
    seen = []
    stats = jobs.tattoo_search(conn, {"threads": 1}, progress=lambda d, t, m: seen.append(d))
    assert stats["found"] == 1 and stats["photos"] == 2
    assert conn.execute("SELECT photo_id, person_id FROM tattoo_suggestions").fetchall() == [(ids[1], pid)]
    assert jobs.tattoo_search(conn, {"threads": 1})["photos"] == 0           # (checked photos aren't searched again)
