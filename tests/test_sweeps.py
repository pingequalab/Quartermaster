"""How a Wi-Fi sweep is ended: the kernel says when it is over, and where it cannot be heard the results are polled.
What was heard between two reads is kept either way."""

import queue
import threading
import time

import pytest

from quartermaster.radio import wifi

IFACE = "wlan1"


class Result:
    def __init__(self, code=0, out=b"", err=b""):
        self.returncode, self.stdout, self.stderr = code, out, err


class Radio:
    """A pretend radio on the test's own clock. A request starts a sweep a moment later, unless one is under way or
    waiting: then it is thrown away, as NetworkManager and wpa_supplicant do. With `parks`, a request that comes
    within a second and a half of the start of the last sweep is kept, as NetworkManager keeps it with no connection
    until it sweeps by itself, and only the next request starts a sweep. Each sweep hears its networks at set
    moments. The radio also stands in for the kernel's scan events."""

    def __init__(self, sweep=5.0, hears=((0.5, "01"), (4.8, "03")), delay=0.2):
        self.now = [100.0]
        self.sweep, self.hears, self.delay = sweep, hears, delay
        self.sweeps, self.asked, self.dumps, self.lost = [], [], [], 0
        self.parks, self.parked = False, 0
        self.deaf = self.silent = self.stamps = False
        self.listening = True
        self.linked = self.forgot = None

    def clock(self):
        return self.now[0]

    def sleep(self, seconds):
        self.now[0] = round(self.now[0] + seconds, 6)

    def begin(self, at, lasts=None, aborted=False):
        self.sweeps.append((at, at + (self.sweep if lasts is None else lasts), aborted))

    def under_way(self):
        return any(start <= self.now[0] < end for start, end, _ in self.sweeps)

    def ask(self):
        self.asked.append(self.now[0])
        if self.deaf:
            return
        if self.under_way() or any(start > self.now[0] for start, _, _ in self.sweeps):
            self.lost += 1
        elif self.parks and self.began() is not None and self.now[0] - self.began() < 1.5:
            self.parked += 1
        else:
            self.begin(self.now[0] + self.delay)

    def began(self):
        return max((start for start, _, _ in self.sweeps if start <= self.now[0]), default=None)

    def heard(self):
        """Each network heard so far, with the moment it was heard last."""
        found = {}
        for start, end, _ in self.sweeps:
            for after, name in self.hears:
                if after < end - start and start + after <= self.now[0]:
                    found[name] = max(found.get(name, 0), start + after)
        return found

    def dump(self):
        self.dumps.append(self.now[0])
        blocks = ["BSS aa:bb:cc:dd:ee:%s(on %s)\n%s\tlast seen: %d ms ago\n\tfreq: 2437\n\tsignal: -61.00 dBm\n"
                  "\tSSID: net%s\n" % (name, IFACE, "\tlast seen: %.3fs [boottime]\n" % at if self.stamps else "",
                                       round((self.now[0] - at) * 1000), name)
                  for name, at in sorted(self.heard().items())]
        if self.linked:
            blocks.append("BSS aa:bb:cc:dd:ee:%s(on %s) -- associated\n\tlast seen: 12 ms ago\n\tfreq: 2412\n"
                          "\tsignal: -40.00 dBm\n\tSSID: home\n" % (self.linked, IFACE))
        return "".join(blocks).encode()

    def runner(self, args, **_):
        if args[0] == "nmcli":
            self.ask()
            return Result()
        if args[-1] == "dump":
            return Result(0, self.dump())
        return Result(255, "", "command failed: Operation not permitted (-1)")

    def start(self):
        return self.listening

    def alive(self):
        return self.listening

    def look(self, interface):
        if self.silent or interface != IFACE:
            return 0, 0, False
        starts = sum(1 for start, _, _ in self.sweeps if start <= self.now[0])
        ends = sum(1 for _, end, _ in self.sweeps if end <= self.now[0])
        return starts, ends, starts > ends and starts != self.forgot

    def forget(self, interface):
        self.forgot = self.look(interface)[0]

    def observe(self, interface):
        state = self.look(interface)
        endings = [0, 0]
        if not self.silent and interface == IFACE:
            for _, end, aborted in self.sweeps:
                if end <= self.now[0]:
                    endings[int(aborted)] += 1
        return state, (0, *endings)

    def ready_in(self, interface):
        if self.silent or interface != IFACE or self.began() is None:
            return 0.0
        return max(0.0, self.began() + wifi.HOLD_OFF - self.now[0])


@pytest.fixture
def radio(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    return Radio()


def scanner(radio, events=True):
    made = wifi.AdapterScanner({"interface": IFACE}, runner=radio.runner, clock=radio.clock)
    made.sleep = radio.sleep
    made.direct = False
    made.events = radio if events else None
    return made


def names(found):
    return [net["bssid"][-2:] for net in found]


def test_a_sweep_is_read_the_moment_the_kernel_says_it_is_over_and_the_next_one_is_asked_for_at_once(radio):
    held = scanner(radio)
    assert names(held.scan()) == ["01", "03"]
    assert radio.now[0] == pytest.approx(105.2, abs=0.11), "the request, the sweep, and one look for its end"
    assert len(radio.dumps) == 1 and radio.asked == [100.0] and held.method == "nm+iw"
    asked = radio.now[0]
    assert names(held.scan()) == ["01", "03"]
    assert radio.asked[1] == asked and radio.lost == 0, "no request is made while a sweep runs, so none is lost"
    assert radio.now[0] - asked == pytest.approx(5.2, abs=0.11) and len(radio.dumps) == 2
    assert held.sweeps == 2 and held.blind == 0


def test_polling_ends_a_sweep_in_its_quiet_middle_and_loses_the_next_request(radio):
    """What the kernel's events are for: the same radio, read the way it was before."""
    held = scanner(radio, events=False)
    assert names(held.scan()) == ["01"] and radio.now[0] == 102.0, "the list stood still, the sweep went on"
    held.scan()
    assert radio.lost == 1, "the next request met the sweep that was still running"
    assert len(radio.dumps) > 2


def test_a_sweep_that_is_under_way_is_waited_for_and_not_asked_for_again(radio):
    radio.begin(97.0)
    held = scanner(radio)
    assert names(held.scan()) == ["03"], "the first read keeps what was heard since it began, as before"
    assert radio.asked == [] and radio.now[0] == pytest.approx(102.0, abs=0.11)
    held.scan()
    assert len(radio.asked) == 1 and radio.lost == 0


def test_a_request_that_starts_nothing_is_made_again_and_the_wait_ends_at_the_limit(radio):
    radio.deaf = True
    held = scanner(radio)
    assert held.scan() == [] and radio.now[0] == pytest.approx(112.0, abs=0.11)
    assert [round(at) for at in radio.asked] == [100, 104, 108] and len(radio.dumps) == 1
    assert held.blind == 0, "nothing was heard, so the events did not miss a sweep"


def test_a_request_that_was_lost_costs_four_seconds_and_not_the_whole_limit(radio):
    held = scanner(radio)
    radio.deaf = True
    lost = threading.Event()
    real = radio.ask

    def ask():
        real()
        if not lost.is_set():
            lost.set()
            radio.deaf = False
    radio.ask = ask
    assert names(held.scan()) == ["01", "03"]
    assert [round(at) for at in radio.asked] == [100, 104] and radio.now[0] == pytest.approx(109.2, abs=0.11)


def test_an_aborted_sweep_is_over_too(radio):
    radio.begin(100.2, lasts=1.0, aborted=True)
    held = scanner(radio)
    radio.deaf = True
    assert names(held.scan()) == ["01"] and radio.now[0] == pytest.approx(101.2, abs=0.11)


def test_a_sweep_longer_than_the_limit_is_read_at_the_limit_and_again_when_it_ends(radio):
    radio.sweep, radio.hears = 18.0, ((0.5, "01"), (17.5, "03"))
    held = scanner(radio)
    assert names(held.scan()) == ["01"] and radio.now[0] == pytest.approx(112.0, abs=0.11)
    assert names(held.scan()) == ["03"], "the rest of the same sweep, and the first network is not handed on twice"
    assert radio.now[0] == pytest.approx(118.2, abs=0.11) and len(radio.asked) == 1 and radio.lost == 0
    held.scan()
    assert len(radio.asked) == 2 and radio.lost == 0


def test_a_sweep_whose_end_never_comes_is_waited_for_once_and_then_asked_for_again(radio):
    radio.begin(97.0, lasts=1000.0)
    held = scanner(radio)
    assert names(held.scan()) == ["03"] and radio.asked == [], "its end was waited for, up to the limit"
    assert radio.now[0] == pytest.approx(112.0, abs=0.11) and radio.forgot == 1
    held.scan()
    assert radio.asked[0] == pytest.approx(112.0, abs=0.11) and len(radio.asked) == 3, "asked again, every 4 seconds"
    assert radio.now[0] == pytest.approx(124.0, abs=0.21) and held.blind == 0


def test_events_that_tell_of_no_sweep_send_the_adapter_back_to_polling_after_two_sweeps(radio):
    radio.silent = True
    held = scanner(radio)
    found = names(held.scan())
    assert radio.now[0] == pytest.approx(112.0, abs=0.11) and held.blind == 1 and "01" in found and "03" in found
    held.scan()
    assert held.blind == 2 and radio.now[0] == pytest.approx(124.0, abs=0.21)
    before, dumps = radio.now[0], len(radio.dumps)
    held.scan()
    assert radio.now[0] - before < 12 and len(radio.dumps) - dumps >= 2, "polled, as it was before"
    held.scan()
    assert held.blind == 2


def test_one_missed_sweep_is_forgiven_when_the_next_one_is_told_of(radio):
    radio.silent = True
    held = scanner(radio)
    held.scan()
    assert held.blind == 1
    radio.silent = False
    held.scan()
    assert held.blind == 0


def test_the_network_an_adapter_is_connected_to_does_not_count_as_a_sweep_nobody_told_of(radio):
    radio.deaf, radio.linked = True, "09"
    held = scanner(radio)
    assert names(held.scan()) == ["09"] and held.blind == 0
    assert names(held.scan()) == ["09"] and held.blind == 0


def test_events_that_cannot_be_read_leave_the_polling_as_it_was(radio):
    radio.listening = False
    held = scanner(radio)
    assert names(held.scan()) == ["01"] and radio.now[0] == 102.0 and len(radio.dumps) == 2


def test_events_that_stop_coming_in_the_middle_of_a_sweep_send_it_back_to_polling(radio):
    held = scanner(radio)
    real = radio.look

    def look(interface):
        if radio.now[0] >= 101.0:
            radio.listening = False
        return real(interface)
    radio.look = look
    found = names(held.scan())
    assert "01" in found and len(radio.dumps) >= 2 and len(radio.asked) == 1
    assert radio.lost == 0, "losing the event reader must not replay an already-started request"
    assert radio.now[0] < 112.0


def test_lost_request_reply_and_event_reader_do_not_trigger_immediate_fallback_scan(radio):
    held = scanner(radio)
    radio.deaf = True

    class Uncertain:
        def request(self):
            radio.ask()
            radio.listening = False
            return True  # The request may have been accepted before its reply was lost.
    held.requester = Uncertain()
    assert held.scan() == []
    assert radio.asked == [100.0, 104.0, 108.0]
    assert radio.now[0] == pytest.approx(112.0), "the original sweep deadline still bounds the fallback"


def test_stopping_ends_the_wait_for_a_sweep_at_once(radio):
    held = scanner(radio)
    real = radio.sleep

    def sleep(seconds):
        real(seconds)
        if radio.now[0] >= 101.0:
            held.halt.set()
    held.sleep = sleep
    assert held.scan() == [] and radio.now[0] == pytest.approx(101.0, abs=0.11) and radio.dumps == []


def test_after_a_short_sweep_the_next_request_waits_until_network_manager_takes_it(radio):
    """The built-in radio sweeps 2.4 GHz in 0.7 s. Asked again at once, NetworkManager with no connection would keep
    the request until the next one, four seconds later."""
    radio.sweep, radio.hears, radio.parks = 0.68, ((0.3, "01"), (0.6, "03")), True
    held = scanner(radio)
    assert names(held.scan()) == ["01", "03"] and radio.now[0] == pytest.approx(100.9, abs=0.11)
    assert names(held.scan()) == ["01", "03"] and wifi.HOLD_OFF == 1.6
    assert radio.asked[1] == pytest.approx(101.8, abs=0.11) and radio.parked == 0 and radio.lost == 0
    assert radio.now[0] == pytest.approx(102.7, abs=0.11) and len(radio.dumps) == 2


def test_a_long_sweep_is_followed_by_the_next_request_at_once(radio):
    held = scanner(radio)
    held.scan()
    read = radio.now[0]
    held.scan()
    assert radio.asked[1] == read and radio.parked == 0


def test_a_sweep_that_starts_by_itself_while_the_request_waits_is_read_and_not_asked_for(radio):
    radio.sweep, radio.hears, radio.parks = 0.68, ((0.3, "01"), (0.6, "03")), True
    held = scanner(radio)
    held.scan()
    radio.begin(101.5)
    assert names(held.scan()) == ["01", "03"] and radio.asked == [100.0]
    assert radio.now[0] == pytest.approx(102.2, abs=0.11) and radio.lost == 0


def test_a_sweep_that_starts_and_ends_by_itself_while_the_request_waits_is_read_at_its_end(radio):
    radio.sweep, radio.hears, radio.parks = 0.68, ((0.3, "01"), (0.6, "03")), True
    held = scanner(radio)
    held.scan()
    radio.begin(101.0, lasts=0.5)
    assert "01" in names(held.scan()) and radio.asked == [100.0]
    assert radio.now[0] == pytest.approx(101.6, abs=0.11), "read at its end, not after a sweep of our own"
    held.scan()
    assert radio.asked[1] == pytest.approx(102.6, abs=0.11) and radio.parked == 0 and radio.lost == 0


def test_events_that_stop_during_the_wait_before_a_request_send_the_sweep_back_to_polling(radio):
    radio.sweep, radio.hears = 0.68, ((0.3, "01"), (0.6, "03"))
    held = scanner(radio)
    held.scan()

    def sleep(seconds):
        radio.listening = False
        radio.sleep(seconds)
    held.sleep = sleep
    held.scan()
    assert len(radio.asked) == 2 and radio.asked[1] == pytest.approx(101.0, abs=0.11)
    assert held.method == "nm+iw" and held.blind == 0


def test_the_wait_before_a_request_ends_at_the_limit_of_a_sweep(radio):
    radio.sweep, radio.hears = 0.68, ((0.3, "01"), (0.6, "03"))
    held = scanner(radio)
    held.scan()
    held.sweep_timeout = 0.5
    held.scan()
    assert radio.asked[1] == pytest.approx(100.9, abs=0.11), "no wait that would outlast the limit"


def test_stopping_ends_the_wait_before_a_request_at_once(radio):
    radio.sweep, radio.hears = 0.68, ((0.3, "01"), (0.6, "03"))
    held = scanner(radio)
    held.scan()
    held.halt.set()
    assert held.scan() == [] and radio.asked == [100.0] and len(radio.dumps) == 1


def handing(radio, held):
    handed = []
    held.handover = lambda found: handed.append((round(radio.now[0], 1), names(found)))
    return handed


@pytest.mark.parametrize("stamps, expected", [
    (True, [(102.0, ["01"]), (104.0, ["02"])]),
    (False, [(102.0, ["01"]), (104.0, ["01", "02"]), (106.0, ["02"])])])
def test_a_long_sweep_hands_on_what_it_heard_every_two_seconds_and_is_still_one_sweep(radio, stamps, expected):
    """Without the stamps, which an older iw may not print, what was heard in the second and a half before a read
    comes again in the next one, as it always did."""
    radio.sweep, radio.hears, radio.stamps = 10.0, ((0.5, "01"), (3.0, "02"), (9.9, "03")), stamps
    held = scanner(radio)
    handed = handing(radio, held)
    assert names(held.scan()) == ["03"] and wifi.HANDOVER == 2.0
    assert handed == expected
    assert [round(at, 1) for at in radio.dumps] == [102.0, 104.0, 106.0, 108.0, 110.0, 110.2]
    assert held.sweeps == 1 and held.last_sweep_seconds == pytest.approx(10.2, abs=0.11)
    assert radio.asked == [100.0] and radio.lost == 0


def test_a_sweep_shorter_than_two_seconds_is_read_once_at_its_end(radio):
    radio.sweep, radio.hears = 1.5, ((0.5, "01"), (1.2, "03"))
    held = scanner(radio)
    handed = handing(radio, held)
    assert names(held.scan()) == ["01", "03"] and handed == [] and len(radio.dumps) == 1


def test_nothing_is_read_while_a_request_has_started_no_sweep(radio):
    radio.deaf = True
    held = scanner(radio)
    handed = handing(radio, held)
    held.scan()
    assert handed == [] and len(radio.dumps) == 1


def test_a_sweep_that_was_under_way_is_read_every_two_seconds_too(radio):
    radio.stamps = True
    radio.begin(97.0, lasts=8.0)
    held = scanner(radio)
    handed = handing(radio, held)
    assert held.scan() == [] and handed == [(102.0, ["03"])] and radio.asked == []


def test_what_is_read_in_the_middle_of_a_sweep_is_not_handed_on_once_the_scanner_is_stopped(radio):
    radio.sweep, radio.hears = 10.0, ((0.5, "01"), (3.0, "02"))
    held = scanner(radio)
    handed = handing(radio, held)
    real = held._dump

    def dump():
        held.halt.set()
        return real()
    held._dump = dump
    assert held.scan() == [] and handed == []


def test_a_dump_that_fails_says_so_as_before(radio):
    held = scanner(radio)
    held.runner = lambda args, **more: (Result(1, b"", b"command failed: Network is down (-100)")
                                        if args[-1] == "dump" else radio.runner(args, **more))
    with pytest.raises(wifi.ScanUnavailable, match="Network is down"):
        held.scan()
    assert held.last_error == "command failed: Network is down (-100)"


class Direct:
    """An adapter whose sweeps the app starts itself: each scan gives the text the test set."""

    def __init__(self):
        self.now, self.text, self.step = [50.0], "", 3.0

    def runner(self, args, **_):
        self.now[0] += self.step
        return Result(0, self.text)


def block(name, ago):
    return ("BSS aa:bb:cc:dd:ee:%s(on wlan1)\n\tlast seen: %d ms ago\n\tfreq: 5180\n\tsignal: -70.00 dBm\n\tSSID: n\n"
            % (name, ago))


def test_what_was_heard_between_two_sweeps_is_kept_and_what_was_handed_on_before_is_not(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    radio = Direct()
    held = wifi.AdapterScanner({"interface": IFACE}, runner=radio.runner, clock=lambda: radio.now[0])
    radio.text = block("01", 100) + block("02", 4400) + block("03", 4600)
    assert names(held.scan()) == ["01", "02"], "the first sweep keeps its own time and a second and a half before"
    radio.now[0] += 10.0
    radio.text = block("01", 14600) + block("04", 9000) + block("05", 14400) + block("06", 200)
    found = held.scan()
    assert names(found) == ["04", "05", "06"], "13 s since the last read: the pause is kept, the old sweep is not"
    assert [net["lag"] for net in found] == [9.0, 14.4, 0.2]
    radio.text = block("07", 4400) + block("08", 4600)
    assert names(held.scan()) == ["07"], "with no pause it is the sweep and a second and a half, as it was"


def stamped(name, ago, stamp, freq=5180, ssid="n"):
    """A network as iw 6.9 prints it: the kernel's stamp of the last frame heard, and its age."""
    return ("BSS aa:bb:cc:dd:ee:%s(on wlan1)\n\tlast seen: %s [boottime]\n\tTSF: 0 usec (0d, 00:00:00)\n\tfreq: %d\n"
            "\tsignal: -70.00 dBm\n\tlast seen: %d ms ago\n\tSSID: %s\n" % (name, stamp, freq, ago, ssid))


def direct(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    radio = Direct()
    return radio, wifi.AdapterScanner({"interface": IFACE}, runner=radio.runner, clock=lambda: radio.now[0])


def test_a_hearing_is_handed_on_once_and_the_next_hearing_of_the_same_network_again(monkeypatch):
    radio, held = direct(monkeypatch)
    radio.text = stamped("01", 100, "812.400s") + stamped("02", 1200, "811.300s")
    found = held.scan()
    assert names(found) == ["01", "02"] and all("stamp" not in net for net in found)
    radio.text = stamped("01", 3100, "812.400s") + stamped("02", 200, "814.300s") + stamped("03", 4400, "810.100s")
    assert names(held.scan()) == ["02", "03"], "01 was not heard again; 03 was heard after the read before"
    radio.text = stamped("02", 3200, "814.300s") + stamped("03", 100, "817.400s")
    assert names(held.scan()) == ["03"]


def test_a_network_heard_again_with_the_same_stamp_on_another_band_or_by_another_name_is_new(monkeypatch):
    radio, held = direct(monkeypatch)
    radio.text = stamped("01", 100, "812.400s")
    held.scan()
    radio.text = (stamped("01", 3100, "812.400s") + stamped("01", 3100, "812.400s", freq=2437)
                  + stamped("01", 3100, "812.400s", ssid="guest"))
    assert [(net["frequency"], net["ssid"]) for net in held.scan()] == [(2437, "n"), (5180, "guest")]


def test_a_hearing_left_out_once_is_left_out_while_it_is_still_new_enough_to_be_read(monkeypatch):
    radio, held = direct(monkeypatch)
    radio.step = 0.5
    radio.text = stamped("01", 100, "812.400s")
    assert names(held.scan()) == ["01"]
    radio.text = stamped("01", 600, "812.400s")
    assert names(held.scan()) == []
    radio.text = stamped("01", 1100, "812.400s")
    assert names(held.scan()) == [], "three reads within a second and a half all see the same hearing"


def test_without_the_stamps_of_an_older_iw_what_is_new_enough_is_handed_on_as_before(monkeypatch):
    radio, held = direct(monkeypatch)
    radio.text = block("01", 100)
    held.scan()
    radio.text = block("01", 3100)
    assert names(held.scan()) == ["01"]


def test_a_failed_read_keeps_what_was_handed_on(monkeypatch):
    radio, held = direct(monkeypatch)
    radio.text = stamped("01", 100, "812.400s")
    held.scan()
    good = radio.runner
    held.runner = lambda args, **more: Result(1, b"", b"command failed: Network is down (-100)")
    held.direct = False
    monkeypatch.setattr(held, "sleep", lambda seconds: radio.now.__setitem__(0, radio.now[0] + seconds))
    with pytest.raises(wifi.ScanUnavailable):
        held.scan()
    held.runner, held.direct = good, True
    radio.now[0] -= 2.0
    radio.text = stamped("01", 1600, "812.400s")
    assert names(held.scan()) == []


def test_after_a_long_gap_only_the_last_25_seconds_are_kept(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    radio = Direct()
    held = wifi.AdapterScanner({"interface": IFACE}, runner=radio.runner, clock=lambda: radio.now[0])
    held.scan()
    radio.now[0] += 120.0
    radio.text = block("01", 26400) + block("02", 26600) + block("03", 29000)
    assert names(held.scan()) == ["01"] and wifi.KEPT == 25.0


def test_a_scan_that_failed_does_not_shorten_what_the_next_one_keeps(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    radio = Direct()
    held = wifi.AdapterScanner({"interface": IFACE}, runner=radio.runner, clock=lambda: radio.now[0])
    held.scan()
    good = radio.runner
    held.runner = lambda args, **more: Result(1, b"", b"command failed: Network is down (-100)")
    held.direct = False
    monkeypatch.setattr(held, "sleep", lambda seconds: radio.now.__setitem__(0, radio.now[0] + seconds))
    with pytest.raises(wifi.ScanUnavailable):
        held.scan()
    held.runner, held.direct = good, True
    radio.text = block("01", 3900)
    assert names(held.scan()) == ["01"], "heard while the scan before failed"


class Lines:
    """What a child process prints, line by line as the test hands it over."""

    def __init__(self):
        self.waiting = queue.Queue()

    def __iter__(self):
        return self

    def __next__(self):
        line = self.waiting.get(timeout=5)
        if line is None:
            raise StopIteration
        return line


class Child:
    def __init__(self):
        self.stdout, self.ended, self.signals = Lines(), None, []

    def say(self, *lines):
        for line in lines:
            self.stdout.waiting.put(line + "\n")

    def end(self):
        self.ended = 1
        self.stdout.waiting.put(None)

    def poll(self):
        return self.ended

    def terminate(self):
        self.signals.append("terminate")
        self.end()

    def wait(self, timeout=None):
        return self.ended

    def kill(self):
        self.signals.append("kill")


def listening(clock=time.monotonic):
    children, started = [], []

    def popen(args, **more):
        started.append((args, more))
        children.append(Child())
        return children[-1]
    return wifi.ScanEvents(popen=popen, clock=clock), children, started


def until(done):
    deadline = time.monotonic() + 5
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def readers():
    return [thread for thread in threading.enumerate() if thread.name == "wifi-events"]


def test_the_kernels_events_are_read_per_interface(monkeypatch):
    events, children, started = listening()
    assert events.look("wlan1") == (0, 0, False) and not events.alive()
    assert events.start() and events.alive() and events.start() and len(children) == 1
    assert started[0][0] == ["iw", "event"] and started[0][1]["text"] is True
    child = children[0]
    child.say("wlan1 (phy #1): scan started", "wlan0 (phy #0): scan started", "phy #1: regulatory domain change",
              "wdev 0x2 (phy #1): scan started", 'wlan1 (phy #1): scan finished: 2412 2437 5180, ""',
              "1796270505.000000: wlan1 (phy #1): scan started", "wlan1 (phy #1): scan aborted: 2412 2437, ",
              "wlan1: new station 02:00:00:00:00:01", "wlan1 (phy #1): scan started")
    until(lambda: events.look("wlan1")[0] == 3)
    assert events.look("wlan1") == (3, 2, True) and events.look("wlan0") == (1, 0, True)
    assert events.look("wlan2") == (0, 0, False) and events.look("0x2") == (0, 0, False)
    events.stop()
    assert child.signals == ["terminate"] and not events.alive()
    assert not events.start() and len(children) == 1, "a fleet that was stopped listens no more"
    until(lambda: not readers())


def test_a_sweep_whose_end_was_missed_is_over_after_half_a_minute():
    now = [10.0]
    events, _, _ = listening(lambda: now[0])
    events.note("wlan1", "started")
    now[0] = 39.9
    assert events.look("wlan1") == (1, 0, True)
    now[0] = 40.0
    assert events.look("wlan1") == (1, 0, False) and wifi.LONGEST_SWEEP == 30.0
    events.note("wlan1", "finished")
    events.note("wlan1", "started")
    assert events.look("wlan1") == (2, 1, True)


def test_a_request_waits_a_second_and_a_half_from_the_start_of_the_last_sweep_however_it_ended():
    now = [10.0]
    events, _, _ = listening(lambda: now[0])
    assert events.ready_in("wlan1") == 0.0
    events.note("wlan1", "started")
    now[0] = 10.5
    assert events.ready_in("wlan1") == pytest.approx(1.1) and events.ready_in("wlan2") == 0.0
    events.note("wlan1", "finished")
    events.forget("wlan1")
    assert events.ready_in("wlan1") == pytest.approx(1.1), "from the start, not from the end"
    now[0] = 11.6
    assert events.ready_in("wlan1") == 0.0
    now[0] = 11.9
    assert events.ready_in("wlan1") == 0.0, "never less than nothing"
    events.note("wlan1", "started")
    events.note("wlan1", "aborted")
    now[0] = 12.3
    assert events.ready_in("wlan1") == pytest.approx(1.2) and events.look("wlan1") == (2, 2, False)


def test_a_sweep_that_a_scanner_gave_up_on_is_over_until_the_next_one_starts():
    events, _, _ = listening(lambda: 10.0)
    events.forget("wlan1")
    events.note("wlan1", "started")
    events.note("wlan2", "started")
    events.forget("wlan1")
    assert events.look("wlan1") == (1, 0, False) and events.look("wlan2") == (1, 0, True)
    events.note("wlan1", "started")
    assert events.look("wlan1") == (2, 0, True)


def test_events_that_cannot_be_started_are_tried_again_after_half_a_minute():
    now, tries = [10.0], []

    def popen(args, **more):
        tries.append(now[0])
        raise FileNotFoundError("iw")
    events = wifi.ScanEvents(popen=popen, clock=lambda: now[0])
    assert not events.start() and not events.start() and tries == [10.0]
    now[0] = 39.0
    assert not events.start() and tries == [10.0]
    now[0] = 40.0
    assert not events.start() and tries == [10.0, 40.0] and wifi.EVENTS_RETRY == 30.0


def test_events_that_end_by_themselves_forget_what_they_told_and_start_again():
    now = [10.0]
    events, children, _ = listening(lambda: now[0])
    assert events.start()
    children[0].say("wlan1 (phy #1): scan started")
    until(lambda: events.look("wlan1")[0] == 1)
    children[0].end()
    until(lambda: events.look("wlan1") == (0, 0, False))
    assert events.ready_in("wlan1") == 0.0
    assert not events.alive() and not events.start(), "not twice in half a minute"
    now[0] = 41.0
    assert events.start() and len(children) == 2 and events.alive()
    events.stop()
    until(lambda: not readers())


def test_retired_reader_cannot_finish_current_sweep_after_listener_replacement():
    now = [10.0]
    events, children, _ = listening(lambda: now[0])
    before = set(readers())
    assert events.start()
    retired = children[0]
    retired_thread = next(iter(set(readers()) - before))
    try:
        # poll() can report exit before the reader drains buffered stdout.
        retired.ended = 1
        now[0] = 41.0
        assert events.start() and len(children) == 2
        current = children[1]
        current.say("wlan1 (phy #1): scan started")
        until(lambda: events.look("wlan1") == (1, 0, True))
        events.wake()  # A normal notification does not retire this listener.

        retired.say("wlan1 (phy #1): scan finished")
        retired.end()
        retired_thread.join(2)
        assert not retired_thread.is_alive()
        assert events.look("wlan1") == (1, 0, True)
        assert events.child is current and events.alive()

        current.say("wlan1 (phy #1): scan finished")
        until(lambda: events.look("wlan1") == (1, 1, False))
        assert events.alive()
    finally:
        retired.end()
        events.stop()
        until(lambda: not readers())


def test_a_child_that_will_not_end_is_killed():
    events, children, _ = listening()
    assert events.start()
    child = children[0]

    def wait(timeout=None):
        raise wifi.subprocess.TimeoutExpired("iw", timeout)
    child.wait = wait
    events.stop()
    assert child.signals == ["terminate", "kill"]
    until(lambda: not readers())


def test_no_test_listens_to_the_kernel_of_the_machine_it_runs_on():
    events = wifi.ScanEvents()
    assert not events.start() and not events.alive() and not readers()


def test_a_fleet_takes_what_a_long_sweep_hands_on_until_the_adapter_is_gone(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    noted, sunk, ready = [], [], threading.Event()
    monkeypatch.setattr(wifi.faults, "note", noted.append)

    class Scanner(wifi.AdapterScanner):
        def __init__(self, adapter):
            super().__init__(adapter, runner=lambda args, **more: Result(0, b""))

        def scan(self):
            self.handover([{"bssid": "02:00:00:00:00:01"}])
            self.handover([{"bssid": "02:00:00:00:00:02"}])
            ready.set()
            self.halt.wait(5)
            self.handover([{"bssid": "02:00:00:00:00:03"}])
            return []

    def sink(found, adapter):
        sunk.append((found[0]["bssid"][-2:], adapter["interface"]))
        if len(sunk) == 1:
            raise ValueError("a sink that fails once")
    fleet = wifi.WifiFleet([{"interface": "wlan1"}], sink, scanner=Scanner)
    fleet.start()
    assert ready.wait(5)
    fleet.stop()
    assert sunk == [("01", "wlan1"), ("02", "wlan1")] and noted == ["Wi-Fi scan on wlan1"]


def test_an_adapter_plugged_in_again_is_not_held_by_a_sweep_its_old_self_never_ended(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)

    class Scanner(wifi.AdapterScanner):
        def scan(self):
            self.halt.wait(5)
            return []
    fleet = wifi.WifiFleet([{"interface": "wlan1"}], lambda found, adapter: None, scanner=Scanner)
    fleet.start()
    fleet.events.note("wlan1", "started")
    fleet.refresh([{"interface": "wlan1"}])
    assert fleet.events.look("wlan1") == (1, 0, True), "an adapter that stays keeps its sweep"
    fleet.refresh([])
    assert not wifi._EVENT("wdev 0x2 (phy #3): scan aborted\n"), "how iw may end it once the interface is gone"
    fleet.refresh([{"interface": "wlan1"}])
    assert fleet.events.look("wlan1") == (1, 0, False)
    fleet.stop()


def test_a_fleet_hands_its_events_to_each_scanner_and_stops_them_with_itself(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    made = []

    class Scanner(wifi.AdapterScanner):
        def __init__(self, adapter):
            super().__init__(adapter, runner=lambda args, **more: Result(0, b""))
            made.append(self)

        def scan(self):
            self.halt.wait(5)
            return []

    class Plain:
        def __init__(self, adapter):
            self.adapter, self.interface, self.last_error = adapter, adapter["interface"], ""

        def scan(self):
            time.sleep(0.01)
            return []
    fleet = wifi.WifiFleet([{"interface": "wlan1"}, {"interface": "wlan2"}], lambda found, adapter: None,
                           scanner=Scanner)
    fleet.start()
    assert len(made) == 2 and all(scanner.events is fleet.events for scanner in made)
    fleet.stop()
    assert fleet.events.closed and not fleet.events.start()
    plain = wifi.WifiFleet([{"interface": "wlan1"}], lambda found, adapter: None, scanner=Plain)
    plain.start()
    assert not hasattr(plain.scanners[0], "events")
    plain.stop()


class Told(wifi.ScanEvents):
    """The real bookkeeping of the kernel's events, told by the pretend radio as its sweeps start and end."""

    def __init__(self, radio):
        super().__init__(popen=lambda *args, **more: None, clock=radio.clock)
        self.radio, self.told = radio, 0

    def start(self):
        return self.radio.listening

    def alive(self):
        return self.radio.listening

    def look(self, interface):
        moments = sorted([(start, 0, "started") for start, _, _ in self.radio.sweeps] +
                         [(end, 1, "aborted" if aborted else "finished") for _, end, aborted in self.radio.sweeps])
        for _, _, kind in [moment for moment in moments if moment[0] <= self.radio.now[0]][self.told:]:
            self.note(IFACE, kind)
            self.told += 1
        return super().look(interface)

    def observe(self, interface):
        self.look(interface)  # Advance the deterministic fake clock's queued events.
        return super().observe(interface)


def test_with_the_kernels_own_bookkeeping_each_sweep_follows_the_last_and_none_waits_for_the_limit(radio):
    held = scanner(radio)
    held.events = Told(radio)
    for _ in range(10):
        assert names(held.scan()) == ["01", "03"]
    assert len(radio.sweeps) == 10 and radio.lost == 0 and held.blind == 0
    assert radio.now[0] == pytest.approx(100 + 10 * 5.2, abs=1.1), "about 5.2 s a sweep, never the 12 s limit"
    assert held.events.look(IFACE) == (10, 10, False)


def test_with_the_kernels_own_bookkeeping_a_short_sweep_is_asked_for_when_network_manager_takes_it(radio):
    radio.sweep, radio.hears, radio.parks = 0.68, ((0.3, "01"), (0.6, "03")), True
    held = scanner(radio)
    held.events = Told(radio)
    for _ in range(5):
        held.scan()
    assert radio.parked == 0 and radio.lost == 0 and len(radio.sweeps) == 5
    assert all(later - earlier == pytest.approx(1.8, abs=0.21) for earlier, later in zip(radio.asked, radio.asked[1:]))


def test_a_listener_that_was_stopped_never_starts_again():
    now = [10.0]
    events, children, _ = listening(lambda: now[0])
    assert events.start()
    events.stop()
    now[0] = 10.0 + wifi.EVENTS_RETRY + 60
    assert not events.start() and len(children) == 1
    until(lambda: not readers())


def test_notification_between_state_read_and_wait_is_not_lost():
    events, _, _ = listening()
    events.start()
    try:
        token = events.token(IFACE)
        assert events.look(IFACE) == (0, 0, False)
        events.note(IFACE, "finished")
        # A long timeout makes a missed notification observable without a
        # timing-sensitive benchmark: the waiter must return before join.
        done = threading.Event()
        thread = threading.Thread(target=lambda: (events.wait(IFACE, token, 10, threading.Event()), done.set()))
        thread.start()
        assert done.wait(1)
        thread.join(1)
    finally:
        events.stop()
    until(lambda: not readers())


@pytest.mark.parametrize("ending", ["finished", "aborted", "reader-end", "reader-failure", "stop", "unplug"])
def test_event_wait_wakes_for_completion_reader_failure_stop_and_unplug(ending):
    events, children, _ = listening()
    events.start()
    events.note(IFACE, "started")
    token, halt = events.token(IFACE), threading.Event()
    entered, done = threading.Event(), threading.Event()

    def wait():
        entered.set()
        events.wait(IFACE, token, 10, halt)
        done.set()
    thread = threading.Thread(target=wait)
    thread.start()
    try:
        assert entered.wait(1)
        if ending in ("finished", "aborted"):
            events.note(IFACE, ending)
        elif ending == "reader-end":
            children[0].end()
        elif ending == "reader-failure":
            # Closing stdout can end its iterator before poll reports exit.
            children[0].stdout.waiting.put(None)
        elif ending == "stop":
            events.stop()
        else:
            halt.set()
            events.wake()
        assert done.wait(1)
        thread.join(1)
        if ending.startswith("reader"):
            until(lambda: not events.alive())
    finally:
        events.stop()
        thread.join(1)
    until(lambda: not readers())


def test_other_radio_events_do_not_change_this_radios_notification_token():
    events, _, _ = listening()
    events.start()
    try:
        token = events.token(IFACE)
        events.note("wlan2", "started")
        events.note("wlan2", "finished")
        assert events.token(IFACE) == token
        assert events.look(IFACE) == (0, 0, False)
    finally:
        events.stop()
    until(lambda: not readers())


def test_notified_sweep_completes_without_waiting_for_the_poll_interval(monkeypatch):
    events, _, _ = listening()
    events.start()
    waiting, scanned, commands = threading.Event(), threading.Event(), []

    class Request:
        def request(self):
            events.note(IFACE, "started")
            return True

        def close(self):
            pass

    class Notified(wifi.AdapterScanner):
        def _event_wait(self, source, token, seconds):
            waiting.set()
            super()._event_wait(source, token, seconds)

    def runner(args, **kwargs):
        commands.append(args)
        return Result(0, b"BSS aa:bb:cc:dd:ee:01(on wlan1)\n\tlast seen: 0 ms ago\n\tfreq: 5180\n\tsignal: -40 dBm\n\tSSID: test\n")
    held = Notified({"interface": IFACE}, runner=runner, requester=Request())
    held.events, held.direct, held.event_poll = events, False, 5.0
    results = []
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    thread = threading.Thread(target=lambda: (results.extend(held.scan()), scanned.set()))
    thread.start()
    try:
        assert waiting.wait(1)
        events.note(IFACE, "finished")
        assert scanned.wait(1), "a five-second polling interval must not delay a kernel completion"
        assert names(results) == ["01"] and len(commands) == 1
    finally:
        held.halt.set()
        events.stop()
        thread.join(2)
        held.close()
    until(lambda: not readers())


def test_fleet_stop_wakes_waiting_scanners_and_closes_each_requester(monkeypatch):
    made, closed, waiting = [], [], threading.Event()

    class Scanner(wifi.AdapterScanner):
        def __init__(self, adapter):
            super().__init__(adapter)
            made.append(self)

        def scan(self):
            token = self.events.token(self.interface)
            waiting.set()
            self.events.wait(self.interface, token, 20, self.halt)
            return []

        def close(self):
            closed.append(self)
            super().close()
    fleet = wifi.WifiFleet([{"interface": IFACE}], lambda *args: None, scanner=Scanner)
    events, _, _ = listening()
    fleet.events = events
    events.start()
    fleet.start()
    assert waiting.wait(1)
    fleet.stop()
    assert closed == made and len(made) == 1 and not fleet._workers
    until(lambda: not readers())


def test_setting_scanner_stop_itself_wakes_a_notification_wait():
    events, _, _ = listening()
    events.start()
    held = wifi.AdapterScanner({"interface": IFACE})
    held.events = events
    token, entered, done = events.token(IFACE), threading.Event(), threading.Event()

    def wait():
        entered.set()
        held._event_wait(events, token, 20)
        done.set()
    thread = threading.Thread(target=wait)
    thread.start()
    try:
        assert entered.wait(1)
        held.halt.set()
        assert done.wait(1)
    finally:
        events.stop()
        thread.join(1)
        held.close()
    until(lambda: not readers())


def test_a_sweep_we_asked_for_that_outlasts_the_limit_is_not_taken_for_one_the_events_missed(radio):
    radio.sweep, radio.hears = 18.0, ((0.5, "01"), (9.0, "02"), (17.5, "03"))
    held = scanner(radio)
    assert names(held.scan()) == ["01", "02"] and held.blind == 0


def test_a_network_heard_just_after_the_request_by_a_sweep_that_began_before_it_is_no_sign_of_a_missed_sweep(radio):
    radio.hears = ((1.4, "05"),)
    radio.begin(99.0, lasts=1.5)
    radio.silent = radio.deaf = True
    held = scanner(radio)
    assert names(held.scan()) == ["05"] and held.blind == 0


def test_only_the_blocks_heard_within_the_window_are_read_and_the_networks_are_the_same():
    dump = (block("01", 100) + block("02", 26000) + "BSS garbage\n\tlast seen: 5 ms ago\n" + block("03", 2900)
            + block("04", 3100).replace("\tSSID: n", "\tSSID: 5 ms ago") + block("05", 40000)
            + block("06", 9000).replace("\tlast seen: 9000 ms ago", "\tlast seen: 9000 ms ago\n\tlast seen: 20 ms ago")
            + block("07", 8000).replace("\tlast seen: 8000 ms ago", "  last seen: 8000 ms ago")
            + block("08", 7000).replace("\tlast seen: 7000 ms ago",
                                        "\tlast seen: 7000 ms ago\n\tlast seen: 1.5s [boottime]")
            + block("09", 0).replace("\tlast seen: 0 ms ago\n", ""))
    text = wifi.AdapterScanner._text(dump.encode())
    for limit in (0, 2900, 3000, 7000, 30000):
        whole = [n for n in wifi.parse_iw_scan(text) if n["last_seen_ms"] is None or n["last_seen_ms"] <= limit]
        part = [n for n in wifi.parse_iw_scan(wifi.recent(text, limit))
                if n["last_seen_ms"] is None or n["last_seen_ms"] <= limit]
        assert part == whole, limit
    kept = wifi.recent(text, 3000)
    assert "ee:02(" not in kept and "ee:05(" not in kept and "ee:08(" not in kept and "ee:01(" in kept
    assert all("ee:%s(" % name in kept for name in ("04", "06", "07", "09")), "a block the parser might read otherwise"
    assert wifi.recent(text, 10 ** 9) == text
    assert wifi.recent(block("02", 26000) + block("01", 100), 3000) == "\n" + block("01", 100), "the first one too"
