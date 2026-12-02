"""Moving files without ever leaving two copies (1.66.2).

shutil.move falls back to copy-then-delete whenever a rename fails - also when it fails only because
the file is open for a moment (Windows: "being used by another process", e.g. while a thumbnail is
read). The copy was made, the delete then failed too, and both files stayed: a duplicate in the
library. Here a locked file is waited for and tried again, and only a move to another drive copies -
and if the original can't be removed after that, the copy is taken back."""
import errno
import os
import shutil
import time

TRIES = 8
WAIT = 0.25           # seconds, growing with each try (about 9 s in all)


def _cross_device(e):
    return getattr(e, "errno", None) == errno.EXDEV or getattr(e, "winerror", None) == 17


def _locked(e):
    """Open in another program (or in FaceSort itself) for the moment: worth trying again."""
    if getattr(e, "winerror", None) in (5, 32, 33):        # access denied / sharing / lock violation
        return True
    return getattr(e, "errno", None) in (errno.EACCES, errno.EBUSY, errno.EPERM)


def move(src, dst, tries=None, wait=None):
    """Move a file to dst (which must not exist). Returns dst. On failure the original is where it
    was and nothing is left at dst."""
    tries = tries or TRIES
    wait = WAIT if wait is None else wait
    if os.path.exists(dst):
        raise FileExistsError(errno.EEXIST, "already there", dst)
    for i in range(tries):
        try:
            os.rename(src, dst)
            return dst
        except OSError as e:
            if _cross_device(e):
                break
            if not _locked(e) or i == tries - 1 or not os.path.exists(src) or os.path.exists(dst):
                raise
            time.sleep(wait * (i + 1))
    # another drive: copy beside the target, check it, remove the original, then give it its name
    part = dst + ".fs-part"
    shutil.copy2(src, part)
    try:
        if os.path.getsize(part) != os.path.getsize(src):
            raise OSError("the copy came out a different size - the original was kept")
        for i in range(tries):
            try:
                os.remove(src)
                break
            except OSError as e:
                if not _locked(e) or i == tries - 1:
                    raise
                time.sleep(wait * (i + 1))
    except BaseException:
        try:
            os.remove(part)                 # the original stays; no second copy is left behind
        except OSError:
            pass
        raise
    os.replace(part, dst)
    return dst


def move_dir(src, dst, tries=None, wait=None):
    """Move a folder. Same drive: renamed (waiting for files inside that are open for a moment).
    Another drive: copied, and the original removed only when the copy is complete."""
    tries = tries or TRIES
    wait = WAIT if wait is None else wait
    if os.path.exists(dst):
        raise FileExistsError(errno.EEXIST, "already there", dst)
    for i in range(tries):
        try:
            os.rename(src, dst)
            return dst
        except OSError as e:
            if _cross_device(e):
                break
            if not _locked(e) or i == tries - 1 or not os.path.exists(src):
                raise
            time.sleep(wait * (i + 1))
    part = dst + ".fs-part"
    shutil.copytree(src, part)
    try:
        shutil.rmtree(src)
    except OSError:
        if os.path.exists(src):            # couldn't remove all of it: take the copy back instead
            shutil.rmtree(part, ignore_errors=True)
            raise
    os.replace(part, dst)
    return dst


# ── the same picture, whatever its tags say ──
def _jpeg_picture(path, limit=64 * 1024 * 1024):
    """A JPEG's picture data without its tag blocks (EXIF, XMP, IPTC, comments): two copies that
    differ only in their names / keywords give the same bytes."""
    with open(path, "rb") as f:
        b = f.read(limit)
    if b[:2] != b"\xff\xd8":
        return None
    out = [b"\xff\xd8"]
    i = 2
    while i + 4 <= len(b):
        if b[i] != 0xFF:
            return None
        m = b[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m == 0xDA:                       # start of scan: the rest is the picture itself
            out.append(b[i:])
            return b"".join(out)
        size = int.from_bytes(b[i + 2:i + 4], "big")
        if not (0xE0 <= m <= 0xEF or m == 0xFE):    # keep everything but APPn and comments
            out.append(b[i:i + 2 + size])
        i += 2 + size
    return None


def same_picture(a, b):
    """True when a and b are the same JPEG apart from tags. (Other formats: False - the caller has
    compared the bytes already.)"""
    ea, eb = os.path.splitext(a)[1].lower(), os.path.splitext(b)[1].lower()
    jp = {".jpg", ".jpeg", ".jpe", ".jfif"}
    if ea not in jp or eb not in jp:
        return False
    try:
        pa, pb = _jpeg_picture(a), _jpeg_picture(b)
    except OSError:
        return False
    return pa is not None and pa == pb
