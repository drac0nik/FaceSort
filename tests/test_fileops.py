"""1.66.2: moving never leaves two copies; tag-only differences don't make a "(2)" copy."""
import errno
import os

import pytest
from PIL import Image

import fileops
import jobs


def _locked_error():
    e = PermissionError(errno.EACCES, "The process cannot access the file because it is being used by another process")
    e.winerror = 32
    return e


def test_locked_for_a_moment_waits_and_moves(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.jpg", tmp_path / "b.jpg"
    src.write_bytes(b"x" * 100)
    real = os.rename
    calls = []

    def flaky(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise _locked_error()
        return real(a, b)
    monkeypatch.setattr(fileops.os, "rename", flaky)
    fileops.move(str(src), str(dst), wait=0.001)
    assert not src.exists() and dst.read_bytes() == b"x" * 100 and len(calls) == 3


def test_locked_for_good_leaves_no_copy(tmp_path, monkeypatch):
    """The 1.66.1 bug: shutil.move copied, the delete failed, and both stayed."""
    src, dst = tmp_path / "a.jpg", tmp_path / "sub" / "b.jpg"
    dst.parent.mkdir()
    src.write_bytes(b"x" * 100)

    def locked(a, b):
        raise _locked_error()
    monkeypatch.setattr(fileops.os, "rename", locked)
    with pytest.raises(OSError):
        fileops.move(str(src), str(dst), tries=3, wait=0.001)
    assert src.exists() and not dst.exists() and not os.listdir(dst.parent)


def test_other_drive_copy_taken_back_if_original_cant_go(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.jpg", tmp_path / "b.jpg"
    src.write_bytes(b"y" * 50)

    def cross(a, b):
        raise OSError(errno.EXDEV, "other drive")
    monkeypatch.setattr(fileops.os, "rename", cross)
    monkeypatch.setattr(fileops.os, "remove", lambda p: (_ for _ in ()).throw(_locked_error())
                        if str(p) == str(src) else os.unlink(p))
    with pytest.raises(OSError):
        fileops.move(str(src), str(dst), tries=2, wait=0.001)
    assert src.exists() and not dst.exists() and not (tmp_path / "b.jpg.fs-part").exists()


def test_other_drive_moves(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.jpg", tmp_path / "b.jpg"
    src.write_bytes(b"z" * 50)
    real = os.rename
    monkeypatch.setattr(fileops.os, "rename", lambda a, b: (_ for _ in ()).throw(OSError(errno.EXDEV, "x"))
                        if str(a) == str(src) else real(a, b))
    fileops.move(str(src), str(dst), wait=0.001)
    assert not src.exists() and dst.read_bytes() == b"z" * 50


def test_libmove_uses_it(tmp_path, monkeypatch):
    import libmove
    src, dst = tmp_path / "a.jpg", tmp_path / "out" / "a.jpg"
    src.write_bytes(b"q" * 10)
    monkeypatch.setattr(fileops.os, "rename", lambda a, b: (_ for _ in ()).throw(_locked_error()))
    monkeypatch.setattr(fileops, "TRIES", 2)
    with pytest.raises(OSError):
        libmove._move(str(src), str(dst))
    assert src.exists() and not dst.exists()


def test_same_picture_apart_from_tags(tmp_path):
    a, b, c = tmp_path / "a.jpg", tmp_path / "b.jpg", tmp_path / "c.jpg"
    Image.new("RGB", (40, 30), (200, 10, 10)).save(a, quality=90)
    data = a.read_bytes()
    # the same picture with an XMP block (as Write tags adds) and a comment
    xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><rdf:li>Alice</rdf:li></x:xmpmeta>"
    seg = b"\xff\xe1" + (len(xmp) + 2).to_bytes(2, "big") + xmp
    com = b"\xff\xfe" + (7).to_bytes(2, "big") + b"hello"
    b.write_bytes(data[:2] + seg + com + data[2:])
    Image.new("RGB", (40, 30), (10, 200, 10)).save(c, quality=90)
    assert fileops.same_picture(str(a), str(b))
    assert not fileops.same_picture(str(a), str(c))
    # sorting into a folder where the tag-different copy already is: no "(2)" copy
    folder = tmp_path / "Alice"
    folder.mkdir()
    (folder / "a.jpg").write_bytes(b.read_bytes())
    target, there = jobs._free_target(str(folder), str(a))
    assert there and os.path.basename(target) == "a.jpg"
