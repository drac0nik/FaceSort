"""Check again (1.66): look over a person's faces - or every named face in a folder - for ones that may
not be them, and list those for review, most doubtful first.

Each face is compared with the person's other confirmed faces (not with itself) and with everyone else:
  - "Looks more like <name>": it's closer to someone else's faces than to this person's
  - "Two of them in one photo": the same person twice in a photo - one of them is wrong
  - "Weak match": not much like their other faces (below the face-matching setting)
  - "Unusual for them": far less alike than this person's faces usually are
Faces you've said look right (Looks right) aren't listed again for that person."""
import numpy as np

import store

REASONS = [("other", "Looks more like someone else"), ("twice", "Two of them in one photo"),
           ("weak", "Weak match"), ("hair", "Hair unlike their other photos"), ("odd", "Unusual for them")]
MARGIN = 0.03          # closer to someone else by at least this much
TOP_K = 5              # a face is compared with its closest few, not the whole set (people change)


def ready(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS recheck_ok(face_id INTEGER, person_id INTEGER, "
                 "PRIMARY KEY(face_id, person_id))")


def mark_ok(conn, face_ids):
    """Looks right: these faces aren't listed again (for the person they're named as now)."""
    ready(conn)
    q = ",".join("?" * len(face_ids))
    rows = conn.execute(f"SELECT id, person_id FROM faces WHERE id IN ({q}) AND person_id IS NOT NULL",
                        list(face_ids)).fetchall()
    conn.executemany("INSERT OR IGNORE INTO recheck_ok(face_id, person_id) VALUES(?, ?)", rows)
    conn.commit()
    return len(rows)


def _unit(v):
    v = np.asarray(v, dtype=np.float32)
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(n, 1e-9)


def _topk_mean(sims, k=TOP_K):
    if sims.size == 0:
        return None
    k = min(k, sims.size)
    return float(np.partition(sims, sims.size - k)[-k:].mean())


def check(conn, threshold, person_ids=None, photo_ids=None):
    """Doubtful faces: [(face id, person id, reason key, label, badness, the other person or None)],
    worst first.
    person_ids: check these people's faces; photo_ids: only faces on these photos (a folder)."""
    ready(conn)
    model = store.get_model(conn)
    names = dict(conn.execute("SELECT id, name FROM persons"))
    rows = conn.execute("""SELECT f.id, f.person_id, f.photo_id, f.confirmed, f.emb FROM faces f
                           WHERE f.person_id IS NOT NULL AND f.ignored=0 AND f.model=? AND COALESCE(f.manual, 0)<2""",
                        (model,)).fetchall()
    by_person = {}
    for fid, pid, photo, conf, blob in rows:
        by_person.setdefault(pid, []).append((fid, photo, conf, blob))
    ok = {(f, p) for f, p in conn.execute("SELECT face_id, person_id FROM recheck_ok")}
    targets = set(person_ids) if person_ids is not None else set(by_person)
    photo_ids = set(photo_ids) if photo_ids is not None else None

    # everyone's confirmed faces (what "looks more like someone else" is measured against)
    ref = {}
    for pid, faces in by_person.items():
        conf = [f for f in faces if f[2]]
        use = conf if len(conf) >= 2 else faces
        if use:
            ref[pid] = ([f[0] for f in use], _unit(np.stack([store.emb_from_blob(f[3]) for f in use])))
    others = [p for p in ref]
    cents = _unit(np.stack([ref[p][1].mean(axis=0) for p in others])) if others else None

    # (1.67) hair: a face whose hair is far from every other confirmed photo of the person
    try:
        import looks
        look = looks.load(conn) if store.load_settings().get("look_check", True) else {}
        p_hair = looks.person_hair(conn) if look else {}
    except Exception:
        look, p_hair = {}, {}
    out = []
    for pid in targets:
        faces = by_person.get(pid, [])
        if photo_ids is not None:
            faces = [f for f in faces if f[1] in photo_ids]
        if not faces or pid not in ref:
            continue
        ref_ids, ref_embs = ref[pid]
        ref_pos = {f: i for i, f in enumerate(ref_ids)}
        embs = _unit(np.stack([store.emb_from_blob(f[3]) for f in faces]))
        sims = embs @ ref_embs.T
        own = []
        for i, f in enumerate(faces):
            s = sims[i]
            if f[0] in ref_pos:                       # not compared with itself
                s = np.delete(s, ref_pos[f[0]])
            own.append(_topk_mean(s))
        typical = np.array([x for x in own if x is not None], dtype=np.float32)
        med = float(np.median(typical)) if typical.size else 0.0
        mad = float(np.median(np.abs(typical - med))) if typical.size else 0.0
        # the closest other person (by their middle face, then measured properly)
        best_other = [None] * len(faces)
        if cents is not None and len(others) > 1:
            csims = embs @ cents.T
            me = others.index(pid)
            csims[:, me] = -9
            cand = np.argsort(-csims, axis=1)[:, :3]
            for i in range(len(faces)):
                best = None
                for j in cand[i]:
                    op = others[j]
                    v = _topk_mean(ref[op][1] @ embs[i])
                    if v is not None and (best is None or v > best[1]):
                        best = (op, v)
                best_other[i] = best
        # the same person twice in one photo: all but the one most like them are doubtful
        by_photo = {}
        for i, f in enumerate(faces):
            by_photo.setdefault(f[1], []).append(i)
        twice = set()
        for idx in by_photo.values():
            if len(idx) > 1:
                idx = sorted(idx, key=lambda i: -(own[i] if own[i] is not None else -1))
                twice.update(idx[1:])
        for i, f in enumerate(faces):
            fid, _photo, conf, _b = f
            if (fid, pid) in ok:
                continue
            o = own[i]
            bo = best_other[i]
            if bo and o is not None and bo[1] > o + MARGIN and bo[1] >= threshold - 0.05:
                out.append((fid, pid, "other", f"looks like {names.get(bo[0], '?')}", 2 + bo[1] - o, bo[0]))
            elif i in twice:
                out.append((fid, pid, "twice", "twice in one photo", 1.5, None))
            elif o is not None and o < threshold:
                out.append((fid, pid, "weak", f"{max(0, round(o * 100))}% alike", 1 + threshold - o, None))
            elif look.get(fid) and look[fid][0] is not None and pid in p_hair and \
                    len(_others(p_hair[pid], look[fid][0])) >= 3 and \
                    looks.hair_penalty(look[fid][0], _others(p_hair[pid], look[fid][0])) >= looks.HAIR_PENALTY * 0.66:
                out.append((fid, pid, "hair", "hair unlike their other photos", 0.8, None))
            elif o is not None and typical.size >= 8 and mad > 0 and o < med - 3.5 * mad:
                out.append((fid, pid, "odd", "unusual for them", 0.5 + (med - o), None))
    out.sort(key=lambda r: -r[4])
    return out


def _others(refs, hair):
    """The person's hair colors without this face's own (it's among them if it's confirmed)."""
    d = np.abs(refs - np.asarray(hair, np.float32)).sum(axis=1)
    keep = d > 1e-3
    return refs[keep] if keep.sum() >= 1 else refs[:0]


def still_doubtful(conn, results):
    """Drop results that have been dealt with: the face now belongs to someone else (or no one), was
    ignored, or was marked Looks right."""
    if not results:
        return []
    ready(conn)
    ids = [r[0] for r in results]
    now = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        for fid, pid, ign in conn.execute(f"SELECT id, person_id, ignored FROM faces WHERE id IN ({q})", chunk):
            now[fid] = (pid, ign)
    ok = {(f, p) for f, p in conn.execute("SELECT face_id, person_id FROM recheck_ok")}
    return [r for r in results if now.get(r[0], (None, 1))[0] == r[1] and not now[r[0]][1] and (r[0], r[1]) not in ok]
