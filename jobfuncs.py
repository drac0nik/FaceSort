"""The background jobs (1.45: moved here from ui_common, with no Qt, so the helper processes in
helpers.py can run them as well as the window's background threads). Every job takes
(conn, *args, progress=..., cancelled=...) and returns something that can be pickled."""
import os
import time
import traceback

import bodies
import clip_search
import engine
import jobs
import known
import store

__all__ = ['collages_find_job', 'looks_job', 'looks_download_job', 'dup_sets_job', 'misplaced_job', 'clip_index_job', 'clip_download_job', 'copies_job', 'bodies_job', 'bodies_download_job', 'find_dark_job', 'clarity_job', 'stats_job', 'collage_job', 'dup_check_job', 'scan_and_group', 'regroup_job', 'remember_job', 'attrs_job', 'content_job', 'subjects_job', 'content_learn_job', 'sex_learn_job', 'destinations_job', 'clarity_shard_job', 'pose_job', 'rules_job', 'same_people_job', 'checkpoint_job', 'scan_job', 'ping_job', 'sleep_job', 'SUGGESTION_SIG', 'SHOOT_SIG']

def log(msg):
    try:
        with open(os.path.join(store.data_dir(), "facesort.log"), "a", encoding="utf-8") as f:
            import cryptbox
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + cryptbox.scrub(str(msg)) + "\n")
    except Exception:
        pass


def dup_sets_job(conn, progress, cancelled):
    sets = store.duplicate_sets(conn, check_new=False)
    return sets, store.DUP_UNCHECKED[0]


def misplaced_job(conn, dest, out, inc, ai, progress=None, cancelled=None):
    """(photos not where they belong, how many photos the next Sort into folders would move)"""
    return jobs.misplaced(conn, dest, inc, ai) if dest else [], jobs.pending_moves(conn, out, inc, ai)


def clip_index_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    return clip_search.index_photos(conn, progress, cancelled)


def clip_download_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    return clip_search.download(progress, cancelled)


def copies_job(conn, progress=None, cancelled=None):
    return store.names_from_copies(conn)


def bodies_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    """Find the people in photos not looked at yet, then work out the same-shoot suggestions."""
    n = bodies.analyze_photos(conn, progress, cancelled)
    if not cancelled():
        progress(0, 0, "Working out same-shoot suggestions…")
        bodies.suggest(conn, cancelled=cancelled)
    return n


def looks_download_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    import looks
    return looks.download(progress, cancelled)


def looks_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    """(1.67) Hair and retouching readings for the faces that need them (see looks.py)."""
    import looks
    return looks.run(conn, progress, cancelled)


def collages_find_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    """(1.69) Looks for collages among the photos with two or more faces (see collage.py)."""
    import collage
    return collage.run(conn, progress, cancelled)


def bodies_download_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    return bodies.download(progress, cancelled)


def find_dark_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    return jobs.find_dark_photos(conn, progress, cancelled)


def clarity_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    return store.read_missing_clarity(conn, lambda d, t: progress(d, t, f"Reading face clarity… {d:,} / {t:,}"),
                                      cancelled)


def stats_job(conn, progress=None, cancelled=lambda: False):
    return store.refresh_stats(conn)


def collage_job(conn, path, strength=0, t0=None, t1=None, progress=None, cancelled=lambda: False):
    return engine.video_collage(path, cancelled=cancelled, strength=strength, t0=t0, t1=t1)


def dup_check_job(conn, progress, cancelled):
    progress(0, 0, "Checking possible duplicates closely…")
    try:
        store.duplicate_sets(conn, progress=lambda d, t: progress(d, t, "Checking possible duplicates closely…"),
                             cancelled=cancelled)
    except Exception:
        log(traceback.format_exc())


def scan_and_group(conn, settings, progress, cancelled, videos_only=False, check_only=False, only=None, opts=None):
    o = opts or {}
    if o.get("mode", "both") != "new" and only is None and not check_only:
        # "look again" choices of the Scan window: those photos count as changed for this scan
        if o.get("nofaces_again"):
            conn.execute("UPDATE photos SET mtime=NULL WHERE error IS NULL AND nfaces=0 AND COALESCE(is_other, 0)=0")
            conn.commit()
        if o.get("dark_again"):
            jobs.find_dark_photos(conn, progress, cancelled)
    # (1.59) faces first: grouped as the scan goes (big scans) and straight after it; the duplicate
    # check and AI detector after that, so you can start naming people sooner
    o2 = dict(o, group_midway=store.threshold(settings), extras_later=True)
    stats = jobs.scan_library(conn, settings, progress, cancelled, videos_only=videos_only, check_only=check_only,
                              only=only, opts=o2)
    if not cancelled() and (stats.get("scanned") or stats.get("removed") or not check_only):
        progress(0, 0, "Grouping faces…")
        store.regroup(conn, store.threshold(settings), progress=lambda d, t: progress(d, t, "Grouping faces…"),
                      cancelled=cancelled)
        progress(0, 0, jobs.GROUPED_MSG + "all")
    if not cancelled() and not check_only and only is None and not o.get("roots"):   # (not for a drop)
        jobs.check_extras(conn, settings, progress, cancelled)
    stats["cancelled"] = cancelled()
    return stats


SUGGESTION_SIG = """SELECT COUNT(*), TOTAL(person_id), TOTAL(cluster), TOTAL(later_cluster)
                    FROM faces WHERE ignored IN (0, 5) AND confirmed=0"""


SHOOT_SIG = "SELECT COUNT(*), TOTAL(body_id), TOTAL(person_id) FROM body_suggestions"


def regroup_job(conn, threshold, progress, cancelled, same_shoot=True):
    """Returns True when the suggestions / groups came out different."""
    before = conn.execute(SUGGESTION_SIG).fetchone()
    conn.commit()
    store.regroup(conn, threshold, progress=lambda d, t: progress(d, t, "Updating suggestions…"), cancelled=cancelled,
                  sync=False)
    shoot_before = conn.execute(SHOOT_SIG).fetchone()
    if same_shoot and not cancelled() and conn.execute("SELECT 1 FROM bodies LIMIT 1").fetchone():
        bodies.suggest(conn, cancelled=cancelled)          # who's confirmed decides the same-shoot suggestions
    return (conn.execute(SUGGESTION_SIG).fetchone() != before or
            conn.execute(SHOOT_SIG).fetchone() != shoot_before)


def remember_job(conn, progress, cancelled):
    """Save who's who to the known-people file (and the Photos library's reference file)."""
    known.sync_from_library(conn)


# ---- 1.45: the jobs that used to be written inline in the window (lambdas can't go to a helper)
def attrs_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    import face_attrs
    return face_attrs.read_missing(conn, lambda d, t: progress(d, t, f"Reading face details… {d:,} / {t:,}"),
                                   cancelled)


def content_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    import content
    return content.read_missing(conn, lambda d, t: progress(d, t, f"Reading what's in photos… {d:,} / {t:,}"),
                                cancelled)


def subjects_job(conn, progress=None, cancelled=lambda: False):
    import content
    return content.update_subjects(conn)


def content_learn_job(conn, progress=None, cancelled=lambda: False):
    import content
    return content.learn_levels(conn, cancelled)


def sex_learn_job(conn, model, threshold, progress=None, cancelled=lambda: False):
    import face_attrs
    return face_attrs.learn(conn, model, threshold, lambda d, t: None, cancelled)


def destinations_job(conn, progress=None, cancelled=lambda: False):
    return store.photo_destinations(conn, "both")


def clarity_shard_job(conn, shard, progress=lambda d, t, m: None, cancelled=lambda: False):
    """One helper's share of the face clarity reading (faces with id % n == i)."""
    return store.read_missing_clarity(conn, lambda d, t: progress(d, t, f"Reading face clarity… {d:,} / {t:,}"),
                                      cancelled, shard=shard)


def ping_job(conn, write=0, hold=0.0, progress=lambda d, t, m: None, cancelled=lambda: False):
    """Checks a helper: (its process id, its role, photos in the library). write: also write that
    many times (holding the write lock hold seconds each) - the tests use it."""
    import helpers
    for i in range(int(write)):
        if cancelled():
            break
        with conn.write():
            conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('ping', ?)", (str(i),))
            if hold:
                time.sleep(hold)
        progress(i + 1, int(write), "")
    return os.getpid(), helpers.role(), conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]


def sleep_job(conn, seconds, progress=lambda d, t, m: None, cancelled=lambda: False):
    """Waits (stopping early when asked) - the tests use it."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not cancelled():
        time.sleep(0.02)
    return not cancelled()


ENGINE_MSG = "\x01engine:"            # (a progress message that carries the face engine's status)


def scan_job(conn, settings, progress=lambda d, t, m: None, cancelled=lambda: False, sync_known=False, **kw):
    """The scan, run by the graphics card helper (1.45.2): it keeps the face models loaded from one
    scan to the next. Who's who is saved first if the window asked; the face engine's status
    (graphics card or not) is passed back for the window's label."""
    if sync_known:
        try:
            known.sync_from_library(conn)
        except Exception as ex:
            log(f"saving known people: {ex}")
    last = [None]

    def prog(d, t, m=""):
        st = engine.gpu_status()
        if st != last[0]:
            last[0] = st
            progress(0, 0, ENGINE_MSG + ("1" if st[0] else "0") + st[1])
        progress(d, t, m)
    stats = scan_and_group(conn, settings, prog, cancelled, **kw)
    stats["engine_status"] = engine.gpu_status()
    return stats


def checkpoint_job(conn, progress=None, cancelled=lambda: False):
    """(1.45.3) Fold the write-ahead log back into the library when it has grown big (helpers write
    a lot; a long log makes every read a little slower). Never blocks anyone (PASSIVE)."""
    try:
        db = conn.execute("PRAGMA database_list").fetchone()[2]
        size = os.path.getsize(db + "-wal") if os.path.exists(db + "-wal") else 0
    except Exception:
        return None
    if size < 32 << 20:
        return {"wal_mb": round(size / 1e6)}
    busy, frames, done = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    return {"wal_mb": round(size / 1e6), "frames": frames, "checkpointed": done, "busy": busy}


def rules_job(conn, settings, progress=lambda d, t, m: None, cancelled=lambda: False):
    """(1.46) The rules for incoming photos (rules.py)."""
    import rules
    return rules.run(conn, settings, progress, cancelled)


def same_people_job(conn, settings, generics=(), hidden=(), progress=lambda d, t, m: None, cancelled=lambda: False):
    """(1.49) Possibly the same person (samepeople.py)."""
    import samepeople
    return samepeople.compute(conn, settings, progress, cancelled, generics, hidden)


def pose_job(conn, progress=lambda d, t, m: None, cancelled=lambda: False):
    """(1.46) Poses (pose.py), in the graphics card helper."""
    import pose
    return pose.read_missing(conn, progress, cancelled)
