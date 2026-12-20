"""Manual upload wakeups use real Events without making network requests."""

import threading

from quartermaster.online import accounts, uploads


WAIT = 5
FIRST = "quartermaster_20261118-110640.wigle.csv"
SECOND = "quartermaster_20261118-120640.wigle.csv"


def test_manual_click_at_event_clear_is_not_delayed_until_the_idle_timeout(tmp_path):
    up = uploads.Uploader(tmp_path, {"auto_upload": False})
    clear_entered, allow_clear = threading.Event(), threading.Event()
    kick_at_boundary, manual_pass = threading.Event(), threading.Event()
    passes, delays = [], []

    class BoundaryWake:
        def __init__(self):
            self.event = threading.Event()
            self.clears = 0

        def set(self):
            self.event.set()

        def wait(self, timeout):
            delays.append(timeout)
            return self.event.wait(timeout)

        def clear(self):
            self.clears += 1
            if self.clears == 1:
                clear_entered.set()
                assert allow_clear.wait(WAIT)
            self.event.clear()

    class ObservedLock:
        def __init__(self):
            self.lock = threading.Lock()

        def __enter__(self):
            if threading.current_thread() is click:
                kick_at_boundary.set()
            self.lock.acquire()

        def __exit__(self, *args):
            self.lock.release()

    def kick():
        up.kick(manual=True)
        # Without synchronization the kick completes before clear is released;
        # with synchronization the lock attempt above marks the same boundary.
        kick_at_boundary.set()

    def run_pass(pending_only=False):
        assert pending_only is True  # Scoped durable intent, never a blanket Auto-off pass.
        passes.append(up._job_polls.get((FIRST, 7)))
        if (FIRST, 7) not in up._job_polls:
            manual_pass.set()
            up._stop.set()
        return False

    click = threading.Thread(target=kick)
    up._wake, up._wake_lock = BoundaryWake(), ObservedLock()
    up.run_pass, up._pending_jobs = run_pass, lambda: set()
    up._authorize_manual = lambda name: {(FIRST, "wdgwars")}
    up._manual_work = lambda: set()
    up._job_polls = {(FIRST, 7): uploads.JOB_POLL_LIMIT}
    up.kick()  # An ordinary wake with Auto off cannot authorize a new upload.
    up.start()
    try:
        assert clear_entered.wait(WAIT)
        click.start()
        assert kick_at_boundary.wait(WAIT)
        allow_clear.set()
        assert manual_pass.wait(WAIT), (passes, delays, up._manual)
        assert passes == [uploads.JOB_POLL_LIMIT, None]
        assert delays == [8, uploads.IDLE_CHECK]
    finally:
        allow_clear.set()
        if click.ident is not None:
            click.join(WAIT)
        up.stop()
    assert not click.is_alive() and not up._thread.is_alive()


def test_kicks_during_upload_resume_the_accepted_job_without_resending(tmp_path):
    key_path = tmp_path / "accounts.json"
    accounts.save({"wdgwars_key": "f" * 64}, key_path)
    sending, finish_send = threading.Event(), threading.Event()
    second_pass, third_pass = threading.Event(), threading.Event()
    calls, passes = [], []

    def sender(service, path, saved, endpoints, **kwargs):
        calls.append((path.name, kwargs.get("job")))
        if len(calls) == 1:
            sending.set()
            assert finish_send.wait(WAIT)
            return uploads.Outcome(uploads.RETRY, "Processing", job=7, pending=True)
        return uploads.Outcome(uploads.DONE, "Confirmed", ref="receipt-7")

    up = uploads.Uploader(tmp_path, {"auto_upload": False}, accounts_path=key_path, sender=sender)
    up._has_rows = lambda path: True
    (up.logs_dir / FIRST).write_text("synthetic saved recording\n")
    original = up.run_pass

    def run_pass(pending_only=False):
        passes.append(pending_only)
        retry = original(pending_only=pending_only)
        if len(passes) == 2:
            second_pass.set()
        elif len(passes) == 3:
            up._stop.set()
            third_pass.set()
        return retry

    up.run_pass = run_pass
    up.kick(manual=True)
    up.start()
    worker = up._thread
    try:
        assert sending.wait(WAIT)
        up.start()
        assert up._thread is worker  # Repeated start must never create a second sender.
        up.kick(manual=True)
        up.kick(manual=True)
        up.kick()  # An ordinary wake must not overwrite the pending manual flag.
        finish_send.set()
        assert second_pass.wait(WAIT)
        (up.logs_dir / SECOND).write_text("another synthetic saved recording\n")
        up.kick()
        assert third_pass.wait(WAIT)
    finally:
        finish_send.set()
        up.stop()
    assert not worker.is_alive()
    assert passes == [True, True, True]
    assert calls == [(FIRST, None), (FIRST, 7)]
    ledger = uploads.Ledger(up.ledger.path)
    assert ledger.state(FIRST, "wdgwars") == uploads.DONE
    assert ledger.entry(FIRST, "wdgwars")["ref"] == "receipt-7"
    assert ledger.entry(SECOND, "wdgwars") == {}


def test_stop_does_not_process_a_pending_manual_request(tmp_path):
    up = uploads.Uploader(tmp_path, {"auto_upload": False})
    calls = []
    up.run_pass = lambda **kwargs: calls.append(kwargs)
    up.kick(manual=True)
    up.stop()
    up.start()
    up.stop()
    assert not calls and not up._thread.is_alive()
