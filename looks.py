"""Hair and retouching (1.67): two checks that keep heavily edited faces from being matched to the
wrong person.

AI face enhancers and beauty filters (Remini, GFPGAN, CodeFormer, "skin smoothing") don't only
smooth skin: they redraw eyes, brows and lips from a learned "ideal" face, so different people come
out sharing exactly the features the face model leans on. Two readings help:

- Retouching: skin with almost no fine texture next to razor-sharp eyes and lashes. Measured on
  the skin itself (from a face-parsing model) at a fixed face size. A face read as heavily
  retouched needs a closer, clearer match before it's suggested as anyone.
- Hair: the color of the hair around the face (from the same model). A suggestion whose hair is
  far from every confirmed photo of that person (blonde vs. dark brunette vs. red) needs a closer
  match too. It's only a hint - hair gets dyed - so it never rules anyone out on its own, and a
  person's own photos with different hair colors all count.

Only the face and the hair around it are looked at. The model (BiSeNet face parsing, about 53 MB)
is downloaded once and runs on this PC."""
import os
import time

import cv2
import numpy as np

MODEL_URL = "https://github.com/yakhyo/face-parsing/releases/download/weights/resnet18.onnx"
MODEL_SIZE = 53205364
MODEL_NAME = "face_parsing_resnet18.onnx"

MIN_PX = 80              # faces smaller than this (in the photo) aren't read
TEX_MIN_PX = 150         # retouching is only judged on faces at least this big
PER_PERSON = 60          # confirmed faces read per person (enough to know their hair colors)
BATCH = 8                # (1.69) face crops per call to the model

# classes of the face-parsing model (CelebAMask-HQ)
SKIN, BROWS, EYES, HAIR = 1, (2, 3), (4, 5), 17
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)

# retouched: skin texture (robust sigma of the fine detail on the skin, face 200 px wide) and the
# same against how sharp the eyes are. Tuned on AI-enhanced glamour faces (texture 0.5-0.7,
# ratio 0.2-0.3) against ordinary photos (texture 1.1-2.4, ratio 0.55-1.5).
TEX_SMOOTH, TEX_NATURAL = 0.75, 1.05
RATIO_SMOOTH, RATIO_NATURAL = 0.35, 0.55


def model_dir():
    import store
    return os.path.join(store.data_dir(), "models", "looks")


def model_path():
    return os.path.join(model_dir(), MODEL_NAME)


def available():
    return os.path.exists(model_path())


def download(progress=lambda d, t, m: None, cancelled=lambda: False):
    """The face-parsing model (about 53 MB, once). False if cancelled."""
    import urllib.request
    os.makedirs(model_dir(), exist_ok=True)
    dest = model_path()
    if os.path.exists(dest):
        return True
    tmp = dest + ".part"
    done = 0
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "FaceSort"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        while True:
            if cancelled():
                f.close()
                os.remove(tmp)
                return False
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            progress(done, MODEL_SIZE, f"Downloading the hair & retouching model… {done / 1e6:.0f} / "
                                       f"{MODEL_SIZE / 1e6:.0f} MB")
    if os.path.getsize(tmp) < MODEL_SIZE * 0.9:
        os.remove(tmp)
        raise RuntimeError("the download of the hair & retouching model was incomplete")
    os.replace(tmp, dest)
    return True


SCHEMA = """CREATE TABLE IF NOT EXISTS face_look(
    face_id INTEGER PRIMARY KEY REFERENCES faces(id) ON DELETE CASCADE,
    hair_l REAL, hair_a REAL, hair_b REAL,   -- hair color (CIELAB, OpenCV scale), NULL = not seen
    hair_frac REAL,                          -- share of the crop that is hair
    tex REAL, eye REAL,                      -- skin texture, eye sharpness (NULL = face too small)
    smooth REAL                              -- 0 (natural) .. 1 (heavily retouched), NULL = not judged
)"""


def ready(conn):
    conn.execute(SCHEMA)


class Parser:
    def __init__(self):
        import photo_tools
        self.sess = photo_tools._session(model_path())
        self.inp = self.sess.get_inputs()[0].name

    def parse(self, crop):
        return self.parse_many([crop])[0]

    def parse_many(self, crops):
        """(1.69) Several crops in one call: much quicker on a graphics card."""
        out = []
        for i in range(0, len(crops), BATCH):
            xs = []
            for crop in crops[i:i + BATCH]:
                x = cv2.resize(crop, (512, 512), interpolation=cv2.INTER_AREA)[:, :, ::-1].astype(np.float32) / 255
                xs.append(((x - MEAN) / STD).transpose(2, 0, 1))
            res = self.sess.run(None, {self.inp: np.stack(xs).astype(np.float32)})[0]
            out.extend(r.argmax(0).astype(np.uint8) for r in res)
        return out


def smooth_score(tex, eye):
    """0 natural .. 1 heavily retouched: both the skin's own texture and the texture against the
    eyes' sharpness have to say so (a soft, slightly out-of-focus photo has soft eyes too)."""
    if tex is None or eye is None or eye <= 0:
        return None
    a = np.clip((TEX_NATURAL - tex) / (TEX_NATURAL - TEX_SMOOTH), 0, 1)
    b = np.clip((RATIO_NATURAL - tex / eye) / (RATIO_NATURAL - RATIO_SMOOTH), 0, 1)
    return float(min(a, b))


def prepare(bgr, box_px):
    """The crop read_face looks at: (crop, outside mask's padding, face width) or None."""
    x, y, w, h = box_px
    if w < 8 or h < 8:
        return None
    H, W = bgr.shape[:2]
    side = max(w, h) * 2.2
    cx, cy = x + w / 2, y + h / 2 - 0.1 * side          # a little above the face: hair is mostly up there
    x0, y0 = int(round(cx - side / 2)), int(round(cy - side / 2))
    x1, y1 = x0 + int(round(side)), y0 + int(round(side))
    pads = (max(0, -x0), max(0, -y0), max(0, x1 - W), max(0, y1 - H))
    padl, padt, padr, padb = pads
    src = cv2.copyMakeBorder(bgr, padt, padb, padl, padr, cv2.BORDER_CONSTANT, value=(0, 0, 0)) \
        if any(pads) else bgr
    crop = src[y0 + padt:y1 + padt, x0 + padl:x1 + padl]
    if crop.size == 0:
        return None
    return np.ascontiguousarray(crop), pads, w


def finish(labels, prep):
    """The readings from a parsed crop."""
    crop, (padl, padt, padr, padb), w = prep
    outside = np.zeros((512, 512), bool)                  # the part of the crop that's off the photo
    if padl or padt or padr or padb:
        k = 512 / crop.shape[0]
        if padt:
            outside[:int(padt * k), :] = True
        if padb:
            outside[512 - int(padb * k):, :] = True
        if padl:
            outside[:, :int(padl * k)] = True
        if padr:
            outside[:, 512 - int(padr * k):] = True
    small = cv2.resize(crop, (512, 512), interpolation=cv2.INTER_AREA)
    hair_m = (labels == HAIR) & ~outside
    out = {"hair_frac": float(hair_m.mean()), "hair": None, "tex": None, "eye": None, "smooth": None}
    if hair_m.sum() >= 400:
        lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).reshape(-1, 3)[hair_m.ravel()].astype(np.float32)
        out["hair"] = tuple(float(v) for v in np.median(lab, axis=0))
    if w >= TEX_MIN_PX:
        s = 200.0 / w                                     # the face 200 px wide
        face = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        fh, fw = face.shape[:2]
        lab_s = cv2.resize(labels, (fw, fh), interpolation=cv2.INTER_NEAREST)
        skin = cv2.erode((lab_s == SKIN).astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool)
        eyes = cv2.dilate(np.isin(lab_s, BROWS + EYES).astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        if skin.sum() > 500 and eyes.sum() > 50:
            g = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY).astype(np.float32)
            hp = g - cv2.GaussianBlur(g, (0, 0), 1.0)
            gx, gy = cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)
            mag = np.sqrt(gx * gx + gy * gy)
            out["tex"] = float(np.median(np.abs(hp[skin])) * 1.4826)
            out["eye"] = float(np.percentile(mag[eyes], 90))
            out["smooth"] = smooth_score(out["tex"], out["eye"])
    return out


def read_face(parser, bgr, box_px):
    """box_px: (x, y, w, h) in pixels of bgr. Returns a dict of the readings (or None)."""
    prep = prepare(bgr, box_px)
    return None if prep is None else finish(parser.parse(prep[0]), prep)


def hair_dist(a, b):
    """How different two hair colors are (lightness counts half: lighting changes it most)."""
    return float(np.sqrt((0.5 * (a[0] - b[0])) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2))


def todo(conn, limit=None):
    """Faces to read: unnamed / suggested faces first, then up to PER_PERSON confirmed faces of
    each person (their clearest)."""
    ready(conn)
    q = f"""SELECT f.id, f.photo_id FROM faces f WHERE f.ignored=0 AND f.frame_t IS NULL AND COALESCE(f.px, 0) >= {MIN_PX}
            AND f.confirmed=0 AND f.id NOT IN (SELECT face_id FROM face_look)"""
    rows = conn.execute(q + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
    if limit and len(rows) >= limit:                 # (1.73) "is there any?" doesn't read them all
        return rows[:limit]
    rows += conn.execute(f"""SELECT id, photo_id FROM (
            SELECT f.id, f.photo_id, ROW_NUMBER() OVER (PARTITION BY f.person_id
                   ORDER BY COALESCE(f.clarity, 0.5) DESC, f.px DESC) AS n
            FROM faces f WHERE f.confirmed=1 AND f.person_id IS NOT NULL AND f.ignored=0 AND f.frame_t IS NULL
            AND COALESCE(f.px, 0) >= {MIN_PX}) WHERE n <= {PER_PERSON}
            AND id NOT IN (SELECT face_id FROM face_look)""").fetchall()
    return rows[:limit] if limit else rows


def run(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    """Read hair and retouching for the faces that need it (in the background, a photo at a time;
    carries on where it left off). Returns how many faces were read."""
    import engine
    rows = todo(conn)
    if not rows:
        return 0
    conn.commit()
    by_photo = {}
    for fid, pid in rows:
        by_photo.setdefault(pid, []).append(fid)
    parser = Parser()
    done, batch, total = 0, [], len(rows)
    t_last = time.time()
    pending = []                                  # (1.69) [(face id, crop)] parsed BATCH at a time

    def flush():
        nonlocal done, batch, t_last
        preps = [(fid, pr) for fid, pr in pending if pr is not None]
        try:
            labels = parser.parse_many([pr[0] for _fid, pr in preps]) if preps else []
        except Exception:
            labels = [None] * len(preps)
        got = {}
        for (fid, pr), lb in zip(preps, labels):
            try:
                got[fid] = finish(lb, pr) if lb is not None else None
            except Exception:
                got[fid] = None
        for fid, _pr in pending:
            r = got.get(fid) or {}
            hair = r.get("hair") or (None, None, None)
            batch.append((fid, hair[0], hair[1], hair[2], r.get("hair_frac"), r.get("tex"), r.get("eye"),
                          r.get("smooth"), fid))
        done += len(pending)
        pending.clear()
        if len(batch) >= 100 or time.time() - t_last > 3:
            _write(conn, batch)
            batch = []
            t_last = time.time()
            progress(done, total, f"Reading hair & retouching… {done:,} / {total:,} faces")

    for pid, fids in by_photo.items():
        if cancelled():
            break
        row = conn.execute("SELECT path FROM photos WHERE id=? AND error IS NULL", (pid,)).fetchone()
        conn.commit()
        preps = {}
        if row:
            try:
                bgr = engine.load_image(row[0]).bgr
                h, w = bgr.shape[:2]
                q = ",".join("?" * len(fids))
                boxes = conn.execute(f"SELECT id, x, y, w, h FROM faces WHERE id IN ({q})", fids).fetchall()
                conn.commit()
                for fid, fx, fy, fw, fh in boxes:
                    try:
                        preps[fid] = prepare(bgr, (fx * w, fy * h, fw * w, fh * h))
                    except Exception:
                        preps[fid] = None
            except Exception:
                pass
        pending.extend((fid, preps.get(fid)) for fid in fids)
        if len(pending) >= BATCH:
            flush()
    flush()
    _write(conn, batch)
    return done


def _write(conn, batch):
    if not batch:
        return
    conn.executemany("""INSERT OR REPLACE INTO face_look(face_id, hair_l, hair_a, hair_b, hair_frac, tex, eye, smooth)
                        SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM faces WHERE id=?)""", batch)
    conn.commit()


# ------------------------------------------------------------------ used when matching
HAIR_FAR = 20.0          # hair this different from all of a person's photos counts against them…
HAIR_SPAN = 15.0         # … more the further (full penalty at HAIR_FAR + HAIR_SPAN)
HAIR_PENALTY = 0.06      # at most this much off the match (a suggestion needs 0.45+ and a 0.04 lead)
SMOOTH_EXTRA = 0.06      # a heavily retouched face needs this much closer a match (and half of it in lead)


def load(conn, face_ids=None):
    """{face id: (hair (L, a, b) or None, smooth or None)} for the faces read so far."""
    try:
        ready(conn)
        if face_ids is None:
            rows = conn.execute("SELECT face_id, hair_l, hair_a, hair_b, smooth FROM face_look").fetchall()
        else:
            rows = []
            ids = list(face_ids)
            for i in range(0, len(ids), 900):
                part = ids[i:i + 900]
                rows += conn.execute(f"SELECT face_id, hair_l, hair_a, hair_b, smooth FROM face_look "
                                     f"WHERE face_id IN ({','.join('?' * len(part))})", part).fetchall()
    except Exception:
        return {}
    return {f: ((l, a, b) if l is not None else None, s) for f, l, a, b, s in rows}


def person_hair(conn):
    """{person id: array of their confirmed faces' hair colors (N x 3)}."""
    try:
        ready(conn)
        rows = conn.execute("""SELECT f.person_id, l.hair_l, l.hair_a, l.hair_b FROM face_look l
                               JOIN faces f ON f.id=l.face_id WHERE f.confirmed=1 AND f.person_id IS NOT NULL
                               AND l.hair_l IS NOT NULL""").fetchall()
    except Exception:
        return {}
    out = {}
    for pid, l, a, b in rows:
        out.setdefault(pid, []).append((l, a, b))
    return {p: np.array(v, np.float32) for p, v in out.items() if len(v) >= 2}


def hair_penalty(hair, refs):
    """How much to take off a match for hair this different from every one of the person's photos
    (0 when close to any of them, or not known)."""
    if hair is None or refs is None or not len(refs):
        return 0.0
    d = refs - np.asarray(hair, np.float32)
    dist = np.sqrt((0.5 * d[:, 0]) ** 2 + d[:, 1] ** 2 + d[:, 2] ** 2).min()
    return float(HAIR_PENALTY * np.clip((dist - HAIR_FAR) / HAIR_SPAN, 0, 1))
