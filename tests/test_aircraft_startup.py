"""A receiver without a reader must unwind, retain ownership, and be retryable."""

import os
import threading
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import adsb, hackrf, skyview
from tests.fakes import FIX, FakeRtlAdsb, Gps, frames_for, plane
from tests.test_core import NOW


SERIAL = "0123456789abcdef0123456789abcdef"


class Native:
    """A reserved receiver with a real frame pipe, without opening USB."""

    def __init__(self, tools, serial, **kwargs):
        self.returncode, self.error = None, ""
        self.stubborn = self.closed = self.released = False
        read, write = os.pipe()
        self.stdout = os.fdopen(read, "rb", buffering=0)
        self.writer = os.fdopen(write, "wb", buffering=0)

    def poll(self):
        return self.returncode

    def stop(self):
        if not self.stubborn:
            self.writer.close()
            self.returncode = 0
            self.released = True

    def close(self):
        assert self.poll() is not None, "A live receiver must keep its reservation"
        self.stdout.close()
        self.closed = True

    def stderr_tail(self):
        return {}


@pytest.fixture(params=[("receiver", "rtl"), ("receiver", "hackrf"),
                        ("viewer", "rtl"), ("viewer", "hackrf")])
def session(request, tmp_path, monkeypatch):
    kind, source = request.param
    rtl = FakeRtlAdsb()
    native = []

    class TrackedNative(Native):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            native.append(self)

    monkeypatch.setattr(hackrf, "Transport", TrackedNative)
    monkeypatch.setattr(adsb, "hackrf_tools", lambda which: hackrf.Tools("hackrf_transfer", "dump1090-fa"))
    common = dict(source=source, serial=SERIAL, clock=lambda: NOW, tools=lambda name: None,
                  which=lambda name: "/fake/rtl_adsb" if name == "rtl_adsb" else None,
                  hackrfs=lambda: [{"serial": SERIAL}], dongles=lambda: ["RTL"], feeds=(),
                  launcher=rtl, kill=rtl.kill, out=tmp_path / "run", cpus=lambda: 1)
    if kind == "receiver":
        instance = adsb.Receiver(tmp_path, Gps(FIX), **common)
        instance.prepare(NOW)
        tick = instance._tick
    else:
        instance = skyview.Viewer(tmp_path, Gps(FIX), threads=False, **common)
        tick = instance.step
    processes = native if source == "hackrf" else rtl.processes
    yield SimpleNamespace(instance=instance, tick=tick, processes=processes, kind=kind, source=source, rtl=rtl)
    for proc in processes:
        if source == "hackrf":
            proc.stubborn = False
        else:
            proc.returncode = 0
            proc._close()
    instance.stop()
    rtl.close()
    for proc in native:
        proc.stop()
        proc.close()


@pytest.mark.parametrize("failure", ["construct", "start"])
def test_reader_startup_failure_unwinds_and_can_retry(session, monkeypatch, failure):
    instance = session.instance
    real_thread = threading.Thread
    refusing = [True]
    created = []
    previous = plane("a1b2c3", 25.1, -77.34)
    if session.kind == "receiver":
        instance.sky.update({"aircraft": [previous]}, NOW)
    else:
        instance.take(frames_for(previous), instance.mono())
        instance._drain()

    def make_thread(*args, **kwargs):
        if refusing[0] and failure == "construct":
            raise RuntimeError("cannot construct reader")
        thread = real_thread(*args, **kwargs)
        created.append(thread)
        if refusing[0]:
            def fail_start():
                raise RuntimeError("cannot start reader")
            thread.start = fail_start
        return thread

    monkeypatch.setattr(threading, "Thread", make_thread)
    session.tick()
    proc, = session.processes
    assert instance.state == adsb.FAILED
    assert "Listening" not in instance.status()["detail"]
    assert instance._failed_at is not None
    assert instance.proc is instance._listener is None
    assert not instance._ending
    assert "a1b2c3" in (instance.sky.planes if session.kind == "receiver" else instance.seen)
    assert proc.poll() is not None and proc.stdout.closed and proc not in adsb._children
    if session.kind == "receiver":
        assert instance.decoder is None
    if session.source == "hackrf":
        assert proc.closed and proc.released
    if created:
        assert created[0].ident is None
    session.tick()
    assert len(session.processes) == 1, "Failed startup must respect retry backoff"
    instance.stop()
    instance._stop.clear()
    refusing[0], instance._failed_at = False, 0
    session.tick()
    assert instance.state == adsb.RUNNING and instance.proc is not proc
    assert instance._listener.ident is not None
    instance.stop()
    assert instance.proc is instance._listener is None
    assert "a1b2c3" in (instance.sky.planes if session.kind == "receiver" else instance.seen)


def test_failed_start_keeps_a_live_process_reserved_until_cleanup_succeeds(session, monkeypatch):
    instance = session.instance
    construct = threading.Thread

    def refuse_reader(*args, **kwargs):
        proc = session.processes[-1]
        if session.source == "hackrf":
            proc.stubborn = True
        else:
            monkeypatch.setattr(proc, "receive", lambda sig: None)
        thread = construct(*args, **kwargs)

        def fail():
            raise RuntimeError("reader unavailable")
        thread.start = fail
        return thread

    monkeypatch.setattr(threading, "Thread", refuse_reader)
    session.tick()
    proc, = session.processes
    assert instance.state == adsb.FAILED and instance._ending
    assert instance.proc is proc and proc in adsb._children
    assert proc.poll() is None and not proc.stdout.closed
    if session.source == "hackrf":
        assert not proc.released and not proc.closed
    session.tick()
    assert len(session.processes) == 1 and instance.proc is proc
    assert proc in adsb._children and not proc.stdout.closed
    if session.source == "hackrf":
        proc.stubborn = False
    else:
        proc.returncode = 0
        proc._close()
    instance._end()
    assert instance.proc is instance._listener is None and not instance._ending
    assert proc.stdout.closed and proc not in adsb._children


def test_stop_drains_the_last_accepted_frames(session, monkeypatch):
    instance = session.instance
    session.tick()
    proc = instance.proc
    frames = frames_for(plane("a1b2c3", 25.1, -77.34))
    if session.source == "hackrf":
        stop = proc.stop

        def last_batch():
            if not proc.writer.closed:
                proc.writer.write(b"".join(frames))
            stop()
        monkeypatch.setattr(proc, "stop", last_batch)
    else:
        kill = instance.kill

        def last_batch(pid, sig):
            if not proc._writer.closed:
                proc.send(frames)
            kill(pid, sig)
        instance.kill = last_batch
    instance.stop()
    assert instance.proc is instance._listener is None
    assert proc.stdout.closed and proc not in adsb._children
    if session.kind == "receiver":
        assert instance.count == 1
        assert adsb.load(instance.finish())["aircraft"][0]["hex"] == "a1b2c3"
    else:
        assert "a1b2c3" in instance.seen


def test_end_does_not_close_a_pipe_while_its_reader_is_still_running(session):
    instance = session.instance
    session.tick()
    proc, listener = instance.proc, instance._listener
    release = threading.Event()
    blocked = threading.Thread(target=release.wait)
    blocked.start()
    instance._listener = blocked
    try:
        instance._end()
        assert instance._ending and instance.proc is proc
        assert instance.state == adsb.FAILED and not proc.stdout.closed
        release.set()
        blocked.join(2)
        instance._end()
        assert instance.proc is instance._listener is None and proc.stdout.closed
    finally:
        release.set()
        blocked.join(2)
        listener.join(2)
