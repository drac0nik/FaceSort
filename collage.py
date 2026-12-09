"""Collages (1.69): photos made of several pictures - panels, a grid, a before / after - where the
same person can appear more than once. In an ordinary photo two faces are almost never the same
person, so faces on the same photo need a closer match to be grouped together. In a collage it's
the other way round: repeats of someone are expected, are grouped together more easily, and when
one face is named the others that look like them are tagged with them (the photo is tagged once).

A photo counts as a collage when:
  - its name says so (collage, montage, mosaic, grid, contact sheet, before and after, ...), or
  - it's split into panels - straight gaps of even color or straight seams running across the whole
    picture - with faces in at least two different panels, or
  - you said so (right-click > This is a collage / Not a collage), which always wins.
Only photos with two or more faces are looked at."""
import re
import time

import cv2
import numpy as np

NAME_RE = re.compile(r"collage|montage|mosaic|contact[\s_-]*sheet|compilation|split[\s_-]*screen|"
                     r"before[\s_-]*(and|&|n)?[\s_-]*after|(^|[^a-z])grid([^a-z]|$)|\d+[\s_-]*in[\s_-]*1([^0-9]|$)",
                     re.I)
WORK_SIDE = 600          # pictures are checked at this size
EDGE_MARGIN = 0.12       # a split this close to the edge is a frame or a border, not panels
GAP_STD = 7.0            # a gap between panels: a line of pixels this even (0-255 grey levels)...
GAP_CONTRAST = 18.0      # ...with busier pictures on both sides
SEAM_STEP = 8.0          # a seam without a gap: the picture jumps this much across the line...
SEAM_SHARE = 0.75        # ...along this share of its length (natural photos reached 0.6)
SEAM_SIDE = 2400         # seams are looked for at about full size, up to this
SAME_BELOW = 0.10        # a repeat is tagged with the named face when it matches them this much less
#                          closely than the usual match line (repeats are often blurry or turned)
SAME_MARGIN = 0.05       # ...and clearly better than anyone else named on the collage


def ready(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS photo_collage(
                        photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
                        auto INTEGER, manual INTEGER)""")


def by_name(path):
    import os
    return bool(NAME_RE.search(os.path.splitext(os.path.basename(path or ""))[0]))


# ------------------------------------------------------------------ panels
def _gaps(g, axis):
    """Positions (0-1) of straight, even gaps (a white or black border between pictures) running
    across the whole picture along axis (0 = horizontal lines, 1 = vertical)."""
    a = g if axis == 0 else g.T
    n = a.shape[0]
    std = a.std(axis=1)
    lo, hi = int(n * EDGE_MARGIN), int(n * (1 - EDGE_MARGIN))
    out = []
    i = lo
    while i < hi:
        if std[i] < GAP_STD:
            j = i
            while j + 1 < n and std[j + 1] < GAP_STD and j - i < n * 0.08:
                j += 1
            before, after = a[max(0, i - 6):i], a[j + 1:j + 7]
            if len(before) and len(after) and before.std(axis=1).mean() > GAP_CONTRAST and \
                    after.std(axis=1).mean() > GAP_CONTRAST:
                out.append((i + j) / 2 / n)
                j += max(2, int(n * 0.05))
            i = j + 1
        else:
            i += 1
    return out


def _seams(g, axis):
    """Positions (0-1) of seams: pictures put edge to edge with no gap. Along most of the line the
    picture jumps from one pixel to the next, much more than just beside the line - a photo's own
    edges are softer and seldom straight across the whole picture."""
    a = g if axis == 0 else g.T
    n = a.shape[0]
    step = np.abs(np.diff(a, axis=0))                          # change from line i to line i+1
    near = np.maximum(np.roll(step, 2, axis=0), np.roll(step, -2, axis=0))
    share = ((step > SEAM_STEP) & (step > 2.0 * near + 2)).mean(axis=1)
    lo, hi = int(n * EDGE_MARGIN), int(n * (1 - EDGE_MARGIN))
    out = []
    for i in np.nonzero(share[lo:hi] >= SEAM_SHARE)[0] + lo:
        pos = (i + 1) / n
        if not out or pos - out[-1] > 0.05:
            out.append(pos)
    return out


def panels(bgr):
    """The splits found: (horizontal positions, vertical positions), each 0-1 across the picture."""
    h, w = bgr.shape[:2]
    k = WORK_SIDE / max(h, w)
    small = cv2.resize(bgr, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA) \
        if k < 1 else bgr
    g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    rows, cols = _gaps(g, 0), _gaps(g, 1)
    # seams are 1 pixel sharp: looked for at full size (halved, thirded... for very big pictures, so a
    # seam on an even pixel stays sharp)
    f = int(np.ceil(max(h, w) / SEAM_SIDE))
    big = cv2.resize(bgr, (w // f, h // f), interpolation=cv2.INTER_AREA) if f > 1 else bgr
    gb = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY).astype(np.float32)
    for pos in _seams(gb, 0):
        if all(abs(pos - r) > 0.05 for r in rows):
            rows.append(pos)
    for pos in _seams(gb, 1):
        if all(abs(pos - c) > 0.05 for c in cols):
            cols.append(pos)
    return sorted(rows), sorted(cols)


def _cell(cx, cy, rows, cols):
    return (sum(cy > r for r in rows), sum(cx > c for c in cols))


def detect(bgr, boxes):
    """boxes: faces as (x, y, w, h) fractions of the picture. True when the picture is split into
    panels and the faces sit in at least two of them (each face wholly inside one)."""
    if len(boxes) < 2:
        return False
    rows, cols = panels(bgr)
    if not rows and not cols:
        return False
    cells = set()
    for x, y, w, h in boxes:
        a, b = _cell(x + w * 0.15, y + h * 0.15, rows, cols), _cell(x + w * 0.85, y + h * 0.85, rows, cols)
        if a != b:
            return False                       # a face across a "split": it's part of the picture, not a gap
        cells.add(a)
    return len(cells) >= 2


# ------------------------------------------------------------------ the library
def is_collage(conn, photo_ids):
    """{photo id: True/False} (what you set, else what was found)."""
    ready(conn)
    ids = list({int(p) for p in photo_ids})
    out = {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        q = ",".join("?" * len(chunk))
        for pid, v in conn.execute(f"SELECT photo_id, COALESCE(manual, auto) FROM photo_collage "
                                   f"WHERE photo_id IN ({q})", chunk):
            out[pid] = bool(v)
    return {p: out.get(p, False) for p in ids}


def collage_ids(conn):
    ready(conn)
    return {r[0] for r in conn.execute("SELECT photo_id FROM photo_collage WHERE COALESCE(manual, auto)=1")}


def set_manual(conn, photo_ids, value):
    """value True / False: you said so; None: back to what FaceSort found."""
    ready(conn)
    v = None if value is None else int(bool(value))
    for pid in photo_ids:
        conn.execute("INSERT INTO photo_collage(photo_id, manual) VALUES(?, ?) "
                     "ON CONFLICT(photo_id) DO UPDATE SET manual=excluded.manual", (int(pid), v))
    conn.commit()


def todo(conn, limit=None):
    """Photos with two or more faces that haven't been checked."""
    ready(conn)
    sql = """SELECT p.id, p.path FROM photos p
             WHERE p.error IS NULL AND COALESCE(p.is_video, 0)=0
               AND (SELECT COUNT(*) FROM faces f WHERE f.photo_id=p.id AND f.ignored IN (0, 4)) >= 2
               AND NOT EXISTS (SELECT 1 FROM photo_collage c WHERE c.photo_id=p.id AND c.auto IS NOT NULL)"""
    if limit:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql).fetchall()


def run(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    """Check the photos that need it (background). Returns the ids of the new collages found."""
    import engine
    rows = todo(conn)
    conn.commit()
    found, batch, t_last = [], [], time.time()
    for n, (pid, path) in enumerate(rows):
        if cancelled():
            break
        yes = by_name(path)
        if not yes:
            boxes = conn.execute("SELECT x, y, w, h FROM faces WHERE photo_id=? AND ignored IN (0, 4)", (pid,)).fetchall()
            conn.commit()
            try:
                yes = detect(engine.load_image(path).bgr, boxes)
            except Exception:
                yes = False
        if yes:
            found.append(pid)
        batch.append((pid, int(yes)))
        if len(batch) >= 200 or time.time() - t_last > 3:
            _write(conn, batch)
            batch = []
            t_last = time.time()
            progress(n + 1, len(rows), f"Looking for collages… {n + 1:,} / {len(rows):,}")
    _write(conn, batch)
    return found


def _write(conn, batch):
    if not batch:
        return
    conn.executemany("INSERT INTO photo_collage(photo_id, auto) SELECT ?, ? WHERE EXISTS "
                     "(SELECT 1 FROM photos WHERE id=?) ON CONFLICT(photo_id) DO UPDATE SET auto=excluded.auto",
                     [(p, v, p) for p, v in batch])
    conn.commit()


# ------------------------------------------------------------------ repeats of a named person
def repeats(conn, photo_ids, threshold=None):
    """On the collages among photo_ids: the unconfirmed faces that are repeats of someone confirmed on
    the same collage -> [(face id, person id)]. A repeat matches that person's face(s) there at least
    SAME_BELOW less closely than the usual match line, and clearly better than anyone else confirmed
    on the collage; a face you said isn't them is never one."""
    import store
    cols = [p for p, yes in is_collage(conn, photo_ids).items() if yes]
    if not cols:
        return []
    model = store.get_model(conn)
    if threshold is None:
        threshold = store.threshold(store.load_settings(), model)
    bar = threshold - SAME_BELOW
    out = []
    for pid in cols:
        rows = conn.execute("SELECT id, person_id, confirmed, emb FROM faces WHERE photo_id=? AND model=? "
                            "AND (ignored=0 OR (ignored=4 AND confirmed=0))", (pid, model)).fetchall()
        named = {}
        for fid, person, conf, b in rows:
            if conf and person:
                named.setdefault(person, []).append(store.emb_from_blob(b))
        if not named:
            continue
        rejected = {}
        open_ = [(fid, store.emb_from_blob(b)) for fid, person, conf, b in rows if not conf]
        if not open_:
            continue
        q = ",".join("?" * len(open_))
        for f, p in conn.execute(f"SELECT face_id, person_id FROM rejects WHERE face_id IN ({q})",
                                 [f for f, _ in open_]):
            rejected.setdefault(f, set()).add(p)
        for fid, e in open_:
            who = pick(e, named, bar, rejected.get(fid, ()))
            if who:
                out.append((fid, who))
    conn.commit()
    return out


def pick(e, named, bar, rejected=()):
    """Which of the people named on a collage the face e repeats: {person: [their face fingerprints
    there]} -> person or None. At least bar alike, and SAME_MARGIN ahead of anyone else there."""
    scores = sorted(((max(float(e @ r) for r in embs), p) for p, embs in named.items() if p not in rejected),
                    reverse=True)
    if not scores:
        return None
    best, who = scores[0]
    second = scores[1][0] if len(scores) > 1 else -1.0
    return who if best >= bar and best - second >= SAME_MARGIN else None


def mates(conn, face_ids):
    """The other faces on the collages these faces are on (what tagging repeats can change)."""
    ids = list({int(f) for f in face_ids})
    if not ids:
        return []
    ready(conn)
    out = set()
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        q = ",".join("?" * len(chunk))
        out |= {r[0] for r in conn.execute(
            f"""SELECT f2.id FROM faces f JOIN photo_collage c ON c.photo_id=f.photo_id AND COALESCE(c.manual, c.auto)=1
                JOIN faces f2 ON f2.photo_id=f.photo_id WHERE f.id IN ({q})""", chunk)}
    return sorted(out - set(ids))


def tag_repeats(conn, photo_ids, threshold=None):
    """Tags the repeats on the collages among photo_ids with the person they repeat (confirmed: the
    photo is tagged with them once already). Returns how many faces were tagged."""
    found = repeats(conn, photo_ids, threshold)
    for fid, who in found:
        conn.execute("UPDATE faces SET person_id=?, confirmed=1, ignored=0, cluster=NULL WHERE id=? AND confirmed=0",
                     (who, fid))
    if found:
        conn.commit()
    return len(found)
