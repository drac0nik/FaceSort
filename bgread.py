"""(1.73) One helper thread with its own library connection, for the small questions the window used
to ask itself ("is there anything left to describe?", the name picker's counts, unnamed faces per
folder...). Opening a connection for each of them cost more than the question (and held Python's lock
while the library was set up), so the thread keeps one open and answers them one after another.

    bgread.ask(fn, on_done)     fn(conn) runs on the helper thread; on_done(result) on the window's
                                thread (exceptions are logged; on_done isn't called then)
"""
import queue
import threading

_q = queue.Queue()
_thread = None
_relay = None


def _log(msg):
    try:
        from ui_common import log
        log(msg)
    except Exception:
        pass


def _ensure():
    global _thread, _relay
    if _relay is None:
        from PySide6.QtCore import QObject, Qt, Signal

        class Relay(QObject):
            done = Signal(object, object)
        _relay = Relay()
        _relay.done.connect(lambda cb, res: cb(res), Qt.QueuedConnection)
    if _thread is None or not _thread.is_alive():
        _thread = threading.Thread(target=_run, name="library reader", daemon=True)
        _thread.start()


def _run():
    import store
    conn, where = None, None
    while True:
        job = _q.get()
        if job is None:
            break
        fn, cb = job
        try:
            here = store.data_dir()
            if conn is None or where != here:             # (another library now: a new connection)
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                conn, where = store.connect(), here
            res = fn(conn)
            try:
                conn.commit()                              # (ends the read: the window can write)
            except Exception:
                pass
        except Exception as e:
            _log(f"background read: {e}")
            try:
                if conn is not None:
                    conn.rollback()
            except Exception:
                pass
            continue
        if cb is not None:
            try:
                _relay.done.emit(cb, res)
            except RuntimeError:
                pass


def ask(fn, on_done=None):
    _ensure()
    _q.put((fn, on_done))


def stop():
    if _thread is not None and _thread.is_alive():
        _q.put(None)
