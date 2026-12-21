"""Optional channel priority preserves ownership, explicit intent and observations."""

from copy import deepcopy
import threading

import pytest

from quartermaster.radio import helper_client, managed_scan, selected_scan, shared_scan, wifi
from tests.test_scan_roles import INTERNAL, USB, OTHER
from tests.test_selected_scan import Proxy, SelectedHelper


class Profile:
    scores = ((5180, 9), (5955, 5))
    valid = True

    def preferred(self, permitted, now=None):
        found = tuple(f for f, _ in self.scores if f in permitted)
        return found if self.valid and found and set(found) != set(permitted) else ()

    def usable(self, permitted, now=None):
        return bool(self.preferred(permitted, now))


class History:
    def __init__(self, logs, **kwargs):
        self.profile = Profile()
        self.started = self.closed = False

    def start(self):
        self.started = True

    def snapshot(self):
        return self.profile

    def status(self):
        return {'state': 'ready' if self.profile else 'empty'}

    def close(self):
        self.closed = True


def controller(tmp_path, **kwargs):
    options = dict(history_factory=History, connect=lambda: (SelectedHelper(), '', ''))
    options.update(kwargs)
    return selected_scan.Popular({'wifi_channel_priority': 'popular'}, tmp_path, **options)


def settle(subject, adapters):
    subject.attach(adapters)
    if subject.worker is not None:
        subject.worker.join(2)
        assert not subject.worker.is_alive()
    return subject.attach(adapters)


def priority(adapter=USB, bands=None, profile=None):
    original = adapter if bands is None else dict(adapter, scan_selection=list(bands))
    return dict(original, scan_selection=list(original.get('scan_selection', adapter['bands'])),
                channel_priority='popular', priority_profile=profile or Profile(), priority_original=original)


def plan_for(adapter=None, **options):
    adapter = priority() if adapter is None else adapter
    defaults = dict(connect=lambda: (SelectedHelper(), '', ''), proxy=Proxy, held=lambda _: True)
    defaults.update(options)
    return selected_scan.PopularSelection(adapter, **defaults), adapter, threading.Event()


@pytest.mark.parametrize('config', [{}, {'wifi_channel_priority': 'auto'}])
def test_default_does_not_read_history_discover_or_change_adapters(tmp_path, config):
    def forbidden(*a, **kw):
        pytest.fail('ordinary Auto must not perform priority work')
    subject = selected_scan.Popular(config, tmp_path, history_factory=forbidden, connect=forbidden)
    radios = [INTERNAL, USB, OTHER]
    assert subject.attach(radios) is radios
    assert subject.status['state'] == 'off'
    subject.close()


@pytest.mark.parametrize('key,value', [('deep_scan', True), ('deep_scan', 'debug'),
                                      ('direct_scan', True), ('radio_tuning', True)])
def test_incompatible_owner_is_explicit_and_no_history_or_lease_starts(tmp_path, key, value):
    subject = selected_scan.Popular({'wifi_channel_priority': 'popular', key: value}, tmp_path,
        history_factory=lambda *a, **k: pytest.fail('incompatible owner'))
    radios = [INTERNAL, USB]
    assert subject.attach(radios) is radios and subject.status['state'] == 'incompatible'


def test_empty_history_keeps_original_auto_and_explicit_paths_without_helper(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail('no history cannot acquire a helper'))
    subject.history.profile = None
    radios = [INTERNAL, USB, dict(OTHER, scan_selection=['5'])]
    assert subject.attach(radios) is radios and subject.status['state'] == 'no-history'
    subject.close()
    assert subject.history.closed


def test_one_sticky_triangulated_usb_choice_keeps_other_radios_and_settings(tmp_path):
    subject = controller(tmp_path)
    radios = [OTHER, INTERNAL, USB]
    before = deepcopy(radios)
    result = settle(subject, radios)
    assert result[0] is OTHER and result[1] is INTERNAL
    assert result[2]['channel_priority'] == 'popular'
    assert result[2]['scan_selection'] == USB['bands']
    assert radios == before
    # Removing the selected radio never moves priority to the remaining USB.
    assert subject.attach([INTERNAL, OTHER]) == [INTERNAL, OTHER]
    assert subject.status['state'] == 'no-adapter'
    restored = subject.attach([USB, OTHER, INTERNAL])
    assert restored == [USB, OTHER, INTERNAL]
    subject.close()


def test_discovery_skips_connected_or_routed_usb_and_selects_other(tmp_path):
    class Connected(SelectedHelper):
        def request(self, *args, **kwargs):
            result = super().request(*args, **kwargs)
            result['adapters'][0]['connected'] = True
            return result
    subject = controller(tmp_path, connect=lambda: (Connected(), '', ''))
    result = settle(subject, [INTERNAL, USB, OTHER])
    assert result[1] is USB and result[2]['channel_priority'] == 'popular'
    subject.close()


def test_close_during_discovery_cannot_select_or_acquire(tmp_path):
    entered, release = threading.Event(), threading.Event()
    def connect():
        entered.set()
        assert release.wait(2)
        return SelectedHelper(), '', ''
    subject = controller(tmp_path, connect=connect)
    subject.attach([INTERNAL, USB])
    assert entered.wait(1)
    subject.close()
    release.set()
    subject.worker.join(2)
    assert subject.chosen is None
    assert subject.attach([USB]) == [USB]


def test_popular_full_band_still_requires_owned_lease_then_full_priority_priority_full():
    now = [0.0]
    plan, adapter, halt = plan_for(clock=lambda: now[0])
    phases = []
    for expected in ('full', 'priority', 'priority', 'full'):
        result = plan.prepare(adapter, halt)
        phases.append(result['scan_policy'])
        assert result['scan_policy'] == 'popular-' + expected
        assert result['scan_bands'] == USB['bands']
        assert result['scan_freqs'] == (USB['freqs'] if expected == 'full' else [5180, 5955])
        plan.succeeded(result)
        now[0] += 1
    assert plan.proxy.calls == ['open']
    assert plan.status['full_sweeps'] == 2 and plan.status['priority_sweeps'] == 2
    plan.close()
    plan.cleanup.join(2)
    assert plan.proxy.state == 'restored'


def test_priority_fifteen_second_deadline_and_failed_full_does_not_advance():
    now = [0.0]
    plan, adapter, halt = plan_for(clock=lambda: now[0])
    full = plan.prepare(adapter, halt)
    assert plan.prepare(adapter, halt)['scan_freqs'] == full['scan_freqs']
    assert plan.status['full_age_seconds'] is None
    plan.succeeded(full)
    now[0] = 16
    assert plan.prepare(adapter, halt)['scan_policy'] == 'popular-full'
    assert plan.status['full_sweeps'] == 1
    plan.close()
    plan.cleanup.join(2)


def test_explicit_subset_is_hard_ceiling_in_full_and_priority_sweeps():
    plan, adapter, halt = plan_for(priority(bands=['5', '6']))
    full = plan.prepare(adapter, halt)
    assert full['scan_freqs'] == [5180, 5260, 5955, 6115]
    plan.succeeded(full)
    next_scan = plan.prepare(adapter, halt)
    assert next_scan['scan_freqs'] == [5180, 5955]
    assert next_scan['scan_bands'] == ['5', '6']
    plan.close()
    plan.cleanup.join(2)


def test_no_fresh_usable_history_does_not_lease_full_band_auto():
    profile = Profile()
    plan, adapter, halt = plan_for(priority(profile=profile), proxy=lambda *a, **k: pytest.fail('no history lease'))
    profile.valid = False
    assert plan.prepare(adapter, halt) is adapter['priority_original']
    assert plan.status['state'] == 'no-history'


def test_lost_history_restores_before_auto_and_never_widens_uncertain_ownership():
    now = [0.0]
    profile = Profile()
    plan, adapter, halt = plan_for(priority(profile=profile), clock=lambda: now[0])
    plan.prepare(adapter, halt)
    proxy = plan.proxy
    proxy.recovery_ok = False
    profile.valid = False
    with pytest.raises(managed_scan.Pending):
        plan.prepare(adapter, halt)
    assert plan.proxy is proxy
    proxy.recovery_ok = True
    now[0] = 5
    assert plan.prepare(adapter, halt) is adapter['priority_original']
    assert plan.proxy is None


def test_scan_failure_cannot_request_nm_or_advance_coverage():
    class Failed(Proxy):
        features = {'scan_freqs'}
        def request(self, *a, **kw):
            raise helper_client.HelperError('device busy (-16)')
    plan, adapter, _ = plan_for(proxy=Failed)
    scanner = wifi.AdapterScanner(dict(adapter, scan_plan=plan), runner=lambda *a, **k: pytest.fail('ordinary fallback'))
    with pytest.raises(wifi.ScanUnavailable, match='busy'):
        scanner.scan()
    assert plan.status['full_sweeps'] == 0 and plan.status['full_age_seconds'] is None
    assert scanner.sweeps == 0 and scanner.active_bands == []
    assert plan.proxy.calls == ['open', 'close']


SCAN_TEXT = '''BSS 02:00:00:00:00:01(on wlan1)
\tfreq: 5180
\tsignal: -40.00 dBm
\tSSID: priority
BSS 02:00:00:00:00:02(on wlan1)
\tfreq: 5260
\tsignal: -45.00 dBm
\tSSID: other-channel
BSS 02:00:00:00:00:03(on wlan1)
\tfreq: 2412
\tsignal: -46.00 dBm
\tSSID: other-band
'''


class ScanningProxy(Proxy):
    features = {'scan_freqs'}
    def request(self, command, **args):
        assert command == 'scan'
        return {'text': SCAN_TEXT}


def test_priority_scan_delivers_off_priority_observations_and_stop_does_not_credit_sweep():
    plan, adapter, _ = plan_for(proxy=ScanningProxy)
    scanner = wifi.AdapterScanner(dict(adapter, scan_plan=plan), runner=lambda *a, **k: pytest.fail('ordinary fallback'))
    assert len(scanner.scan()) == 3
    assert len(scanner.scan()) == 3
    assert scanner.active_policy == 'popular-priority'
    assert plan.status['priority_sweeps'] == 1
    original = plan.proxy.request
    def stopped(*args, **kwargs):
        answer = original(*args, **kwargs)
        scanner.halt.set()
        return answer
    plan.proxy.request = stopped
    scanner.scan()
    assert plan.status['priority_sweeps'] == 1
    scanner.close()
    plan.cleanup.join(2)


def test_existing_explicit_lease_is_restored_before_priority_transition():
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: (SelectedHelper(), '', ''), proxy=Proxy)
    ordinary = dict(USB, scan_selection=['5', '6'])
    first = plans.attach([ordinary])[0]
    first['scan_plan'].prepare(first, threading.Event())
    old = first['scan_plan']
    old.proxy.recovery_ok = False
    new = plans.attach([priority(bands=['5', '6'])])[0]
    assert new['scan_plan'] is old and new['scan_error']
    old.proxy.recovery_ok = True
    old.cleanup.join(2)
    switched = plans.attach([priority(bands=['5', '6'])])[0]
    assert isinstance(switched['scan_plan'], selected_scan.PopularSelection)
    assert switched['scan_plan'] is not old
    plans.close()

@pytest.mark.parametrize('mode', ['wardrive', 'recon'])
@pytest.mark.parametrize('static', [False, True])
def test_mode_lifecycle_keeps_other_radios_and_forwards_every_observation(tmp_path, monkeypatch, mode, static):
    from quartermaster.modes import engine, recon_engine
    from tests.fakes import NoBle, QuietFleet, Silent
    from tests.test_engine import Alerts, FakeGPS, FIX, NOW
    radios, histories = [INTERNAL, USB, OTHER], []
    class Learned(History):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.profile.scores = ((5180, 9),)
    class Shared(shared_scan.Shared):
        def __init__(self, cfg, logs, **kwargs):
            kwargs['held'] = lambda _: True
            super().__init__(cfg, logs, history_factory=Learned, proxy=ScanningProxy,
                             connect=lambda: (SelectedHelper(), '', ''), **kwargs)
            histories.append(self)
    def unexpected(*args, **kwargs):
        pytest.fail('Popular visit mode must not create a second independent owner')
    monkeypatch.setattr(engine.shared_scan, 'Shared', Shared)
    monkeypatch.setattr(selected_scan, 'Popular', unexpected)
    monkeypatch.setattr(selected_scan, 'Selections', unexpected)
    monkeypatch.setattr(engine.hardware, 'wifi_adapters', lambda: deepcopy(radios))
    monkeypatch.setattr(engine.Wardrive, '_housekeeping', lambda self: None)
    monkeypatch.setattr(engine.Wardrive, '_sync_usb_connections', lambda *a: None)
    monkeypatch.setattr(recon_engine.Recon, '_housekeeping', lambda *a: None)
    cfg = {'wifi_channel_priority': 'popular', 'ble': False, 'adsb': False, 'power_guard': False,
           'log_rows': 'track', 'recon_sound': False}
    if mode == 'wardrive':
        subject = engine.Wardrive(cfg, FakeGPS(FIX), root=tmp_path, adapters=radios if static else None, fleet=QuietFleet,
                                  clock=lambda: NOW, alerts=Alerts)
    else:
        subject = recon_engine.Recon(cfg, FakeGPS(FIX), root=tmp_path, adapters=radios if static else None, fleet=QuietFleet,
                                     clock=lambda: NOW, ble=NoBle(), sound=Silent())
    scanner = None
    try:
        subject.start()
        choice = histories[0]
        for _ in range(30):
            subject._follow_adapters()
            for row in subject.fleet.adapters:
                if row.get('external') is False:
                    assert 'scan_plan' not in row
                    row['scan_observer'](row, 'completed', .1)
                    continue
                request = row['scan_plan'].prepare(row, threading.Event())
                if request.get('scan_policy') == 'selected-bands':
                    row['scan_observer'](request, 'completed', .1)
            choice._tick()
            if choice.status['state'] == 'active':
                break
        assert choice.status['state'] == 'active' and choice.history.started
        adapters = subject.fleet.adapters
        assert [{key: row[key] for key in original} for row, original in zip(adapters, radios)] == radios
        assert all(row['scan_plan'].shared_scan_owner for row in adapters if row.get('external'))
        members = tuple(choice.members.values())
        assert all(member.plan.proxy.calls == ['open'] for member in members)
        chosen = next(row for row in adapters if row.get('external') and
                      5180 in choice.members[row['radio_id']].current)
        member = choice.members[chosen['radio_id']]
        scanner = wifi.AdapterScanner(chosen, runner=lambda *a, **k: pytest.fail('ordinary fallback'))
        before = member.receipt
        observed = scanner.scan()
        assert member.schedule.priority_sweeps == 1 and member.receipt == before
        assert len(observed) == 3
        assert {item['band'] for item in observed} == {'2.4', '5'}
        assert scanner.active_policy == 'selected-bands' and scanner.active_bands == ['5']
        subject._wifi_sink(observed, chosen)
        if mode == 'wardrive':
            assert set(subject.watch.wifi) == {item['bssid'] for item in observed}
            assert subject.status()['wifi'] == 3
        else:
            assert subject.totals['wifi'] == 3
            assert subject.counters['observations'] == 3
        assert choice.status['priority_usb_participant_count'] == 1
        assert choice.status['usb_participant_count'] == 2 and choice.status['fixed_participant_count'] == 1
    finally:
        subject.stop()
        if scanner is not None:
            scanner.close()
        if histories:
            for member in histories[0].members.values():
                plan = member.plan
                if plan.cleanup is not None:
                    plan.cleanup.join(2)
                    assert not plan.cleanup.is_alive()
                assert plan.proxy is None or plan.proxy.state == 'restored'
        subject.wifi_names.close(timeout=2)
    assert histories[0].history.closed
    assert subject._channel_priority_status()['state'] == 'stopped'
    if mode == 'wardrive':
        assert subject.rows == 3
        report = subject.performance_status()['channel_priority']
        assert report['policy'] == 'shared' and report['visit_mode'] == 'popular' and report['state'] == 'stopped'


def test_discovery_retry_is_bounded_and_normal_scans_continue(tmp_path):
    now, calls = [0.0], []
    def unavailable():
        calls.append(now[0])
        return None, '', ''
    subject = controller(tmp_path, clock=lambda: now[0], connect=unavailable)
    radios = [INTERNAL, USB, OTHER]
    for tick in (0, 1, 5, 6, 10, 100):
        now[0] = tick
        assert settle(subject, radios) is radios
    assert calls == [0, 5, 10]
    assert subject.status['state'] == 'no-adapter'
    assert 'updated radio helper' in subject.status['reason']
    subject.close()


def test_fresh_report_with_no_ranked_channel_falls_back_before_lease():
    class NoHistory(SelectedHelper):
        def request(self, *args, **kwargs):
            result = super().request(*args, **kwargs)
            result['adapters'][0]['freqs'] = [2412, 5260, 6115]
            return result
    plan, adapter, halt = plan_for(connect=lambda: (NoHistory(), '', ''),
                                  proxy=lambda *a, **k: pytest.fail('no useful history lease'))
    assert plan.prepare(adapter, halt) is adapter['priority_original']
    assert plan.proxy is None


@pytest.mark.parametrize('mutation', ['duplicate', 'new-phy', 'capability'])
def test_changed_identity_or_capability_waits_for_restore_before_any_ordinary_scan(tmp_path, mutation):
    subject = controller(tmp_path)
    decorated = settle(subject, [INTERNAL, USB, OTHER])
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: (SelectedHelper(), '', ''), proxy=Proxy)
    attached = plans.attach(decorated)
    subject.observe(attached)
    plan = attached[1]['scan_plan']
    plan.prepare(attached[1], threading.Event())
    plan.proxy.recovery_ok = False
    if mutation == 'duplicate':
        changed = [INTERNAL, USB, dict(OTHER, radio_id=USB['radio_id'])]
    elif mutation == 'new-phy':
        changed = [INTERNAL, dict(USB, phy='phy9'), OTHER]
    else:
        changed = [INTERNAL, dict(USB, freqs=USB['freqs'][:-1]), OTHER]
    paused = subject.attach(changed)
    assert paused[1]['scan_error'] and paused[1]['scan_plan'] is plan
    assert paused[0] is INTERNAL
    plan.proxy.recovery_ok = True
    plan.cleanup.join(2)
    restored = subject.attach(changed)
    assert restored is changed
    assert not any(a.get('channel_priority') for a in restored)
    plans.close()
    subject.close()


def test_first_priority_failure_restores_original_auto_for_the_rest_of_the_drive():
    now = [0.0]
    plan, adapter, halt = plan_for(clock=lambda: now[0])
    prepared = plan.prepare(adapter, halt)
    proxy = plan.proxy
    plan.failed(prepared, helper_client.HelperError('device busy (-16)'))
    for tick in (1, 5, 60, 3600):
        now[0] = tick
        assert plan.prepare(adapter, halt) is adapter['priority_original']
        plan.succeeded(adapter['priority_original'])
    assert plan.proxy is None and plan.status['state'] == 'failed'
    assert 'ordinary scans restored' in plan.status['reason']
    assert plan.status['failure_phase'] == 'scan' and plan.status['failure_category'] == 'busy'
    assert proxy.calls.count('open') == 1 and plan.attempts == 1


@pytest.mark.parametrize('hotplug', ['removed', 'same-key', 'new-phy', 'replacement'])
def test_coordinator_latches_failure_across_hotplug_and_never_chooses_other_usb(tmp_path, hotplug):
    subject = controller(tmp_path)
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: (SelectedHelper(), '', ''), proxy=Proxy)
    attached = plans.attach(settle(subject, [INTERNAL, USB, OTHER]))
    subject.observe(attached)
    plan = attached[1]['scan_plan']
    prepared = plan.prepare(attached[1], threading.Event())
    proxy = plan.proxy
    plan.failed(prepared, helper_client.HelperError('device busy (-16)'))
    plan.close()  # The retiring scanner releases its plan during USB removal.
    if hotplug == 'removed':
        changed = [INTERNAL, OTHER]
    elif hotplug == 'new-phy':
        changed = [INTERNAL, dict(USB, phy='phy9'), OTHER]
    elif hotplug == 'replacement':
        changed = [INTERNAL, dict(USB, radio_id='wifi:' + 'd' * 32), OTHER]
    else:
        changed = [INTERNAL, dict(USB), OTHER]
    for inventory in (changed, [INTERNAL, USB, OTHER], [INTERNAL, OTHER]):
        decorated = subject.attach(inventory)
        refreshed = plans.attach(decorated)
        subject.observe(refreshed)
        assert refreshed == inventory
        assert all('channel_priority' not in item and 'scan_plan' not in item for item in refreshed)
    assert subject.retired and subject.plan is plan
    assert subject.status['state'] == 'failed' and subject.status['failure_category'] == 'busy'
    assert proxy.calls.count('open') == 1 and len(plans.plans) == 1
    plans.close()
    subject.close()


@pytest.mark.parametrize('failure_known', [True, False])
def test_late_closed_plan_cannot_be_replaced_between_coordinator_callbacks(tmp_path, failure_known):
    subject = controller(tmp_path)
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: (SelectedHelper(), '', ''), proxy=Proxy)
    attached = plans.attach(settle(subject, [INTERNAL, USB, OTHER]))
    subject.observe(attached)
    prior = attached[1]['scan_plan']
    prepared = prior.prepare(attached[1], threading.Event())
    # A hotplug can occur after coordinator decoration but before selection
    # attachment. The previous worker may also report its failure after close.
    decorated = subject.attach([INTERNAL, USB, OTHER])
    if failure_known:
        prior.failed(prepared, TimeoutError())
    prior.close()
    if prior.cleanup is not None:
        prior.cleanup.join(2)
    refreshed = plans.attach(decorated)
    replacement = refreshed[1]['scan_plan']
    assert replacement is not prior and replacement.proxy is None
    subject.observe(refreshed)
    assert subject.retired and subject.plan is prior and replacement.closed
    with pytest.raises(managed_scan.Pending, match='stopping'):
        replacement.prepare(refreshed[1], threading.Event())
    assert subject.attach([INTERNAL, USB, OTHER]) == [INTERNAL, USB, OTHER]
    assert replacement.proxy is None and prior.proxy.calls.count('open') == 1
    plans.close()
    subject.close()


def test_failure_retirement_keeps_same_key_shielded_until_cleanup_is_confirmed(tmp_path):
    subject = controller(tmp_path)
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: (SelectedHelper(), '', ''), proxy=Proxy)
    attached = plans.attach(settle(subject, [INTERNAL, USB, OTHER]))
    subject.observe(attached)
    prior = attached[1]['scan_plan']
    prepared = prior.prepare(attached[1], threading.Event())
    prior.proxy.recovery_ok = False
    prior.failed(prepared, TimeoutError())
    refreshed = plans.attach(subject.attach([INTERNAL, USB, OTHER]))
    subject.observe(refreshed)
    assert refreshed[1]['priority_retiring'] and refreshed[1]['scan_plan'] is prior
    assert refreshed[0] is INTERNAL and refreshed[2] is OTHER
    assert subject.status['state'] == 'pending'
    assert 'restored' not in subject.status['reason']
    prior.proxy.recovery_ok = True
    prior.cleanup.join(2)
    assert prior.proxy.state == 'restored'
    assert subject.attach([INTERNAL, USB, OTHER]) == [INTERNAL, USB, OTHER]
    assert subject.status['state'] == 'failed'
    assert subject.status['reason'] == 'Popular channels unavailable; ordinary scans restored'
    assert prior.proxy.calls.count('open') == 1
    plans.close()
    subject.close()


def test_priority_failure_after_successes_still_retires_owned_policy():
    plan, adapter, halt = plan_for()
    full = plan.prepare(adapter, halt)
    plan.succeeded(full)
    priority_scan = plan.prepare(adapter, halt)
    proxy = plan.proxy
    assert plan.attempts == 0
    plan.failed(priority_scan, TimeoutError('timed out'))
    assert plan.prepare(adapter, halt) is adapter['priority_original']
    assert plan.status['full_sweeps'] == 1 and plan.status['priority_sweeps'] == 0
    assert plan.status['failure_category'] == 'timeout'
    assert proxy.calls.count('open') == 1


def test_failed_priority_never_falls_back_while_cleanup_is_pending():
    now = [0.0]
    plan, adapter, halt = plan_for(clock=lambda: now[0])
    prepared = plan.prepare(adapter, halt)
    proxy = plan.proxy
    proxy.recovery_ok = False
    plan.failed(prepared, helper_client.HelperError('no buffer space available (-105)'))
    for tick in (0, 1, 2, 5):
        now[0] = tick
        with pytest.raises(managed_scan.Pending):
            plan.prepare(adapter, halt)
        assert plan.status['state'] == 'pending'
    assert proxy.calls.count('open') == 1
    proxy.recovery_ok = True
    now[0] = 10
    assert plan.prepare(adapter, halt) is adapter['priority_original']
    assert plan.status['failure_category'] == 'buffers'


def test_popular_guard_wait_keeps_auto_scanning_then_starts_one_full_sweep():
    now, held = [0.0], [False]
    plan, adapter, halt = plan_for(clock=lambda: now[0], held=lambda _: held[0])
    for tick in (0, 1, 5):
        now[0] = tick
        assert plan.prepare(adapter, halt) is adapter['priority_original']
        assert plan.proxy is None and plan.attempts == 0
        assert plan.status['state'] == 'pending'
        assert plan.status['reason'] == 'Preparing popular channels; ordinary scans continue'
    held[0], now[0] = True, 6.0
    prepared = plan.prepare(adapter, halt)
    assert prepared['scan_policy'] == 'popular-full'
    assert plan.proxy.calls == ['open']


def test_popular_guard_wait_expires_without_ownership_even_if_guard_arrives_late():
    now, held = [0.0], [False]
    plan, adapter, halt = plan_for(clock=lambda: now[0], held=lambda _: held[0],
                                  proxy=lambda *a, **k: pytest.fail('expired guard must not acquire'))
    assert plan.prepare(adapter, halt) is adapter['priority_original']
    held[0], now[0] = True, plan.GUARD_WAIT
    for tick in (plan.GUARD_WAIT, 3600):
        now[0] = tick
        assert plan.prepare(adapter, halt) is adapter['priority_original']
    assert plan.status['failure_category'] == 'guard' and plan.status['state'] == 'failed'
    assert plan.proxy is None and plan.attempts == 0


def test_popular_guard_wait_does_not_widen_explicit_subset():
    plan, adapter, halt = plan_for(priority(bands=['5', '6']), held=lambda _: False)
    with pytest.raises(wifi.ScanUnavailable, match='automatic connection protection'):
        plan.prepare(adapter, halt)
    assert plan.proxy is None and plan.priority_enabled


@pytest.mark.parametrize('restored', [True, False])
def test_failed_popular_acquisition_falls_back_only_after_confirmed_cleanup(restored):
    class Failed(Proxy):
        def open(self, **kwargs):
            self.calls.append('open')
            self.state = 'fallback' if restored else 'pending'
            self.recovery_ok = restored
            self.last_failure = {'phase': 'reserve', 'category': 'busy'}
            raise managed_scan.Declined('owned helper failed')
    plan, adapter, halt = plan_for(proxy=Failed)
    if restored:
        assert plan.prepare(adapter, halt) is adapter['priority_original']
        assert plan.status['state'] == 'failed'
    else:
        with pytest.raises(managed_scan.Pending):
            plan.prepare(adapter, halt)
        assert plan.status['state'] == 'pending'
    assert plan.status['failure_phase'] == 'reserve' and plan.status['failure_category'] == 'busy'


def test_stop_during_popular_failure_cleanup_cannot_start_ordinary_scan():
    plan, adapter, halt = plan_for()
    prepared = plan.prepare(adapter, halt)
    proxy = plan.proxy
    plan.failed(prepared, TimeoutError())
    close = proxy.close
    def stopped(**kwargs):
        halt.set()
        return close(**kwargs)
    proxy.close = stopped
    with pytest.raises(managed_scan.Pending, match='stopping'):
        plan.prepare(adapter, halt)


def test_explicit_subset_does_not_widen_after_three_priority_failures():
    now = [0.0]
    plan, adapter, halt = plan_for(priority(bands=['5', '6']), clock=lambda: now[0])
    for tick in (0, 5, 10):
        now[0] = tick
        prepared = plan.prepare(adapter, halt)
        plan.failed(prepared, RuntimeError('device busy'))
    with pytest.raises(wifi.ScanUnavailable):
        plan.prepare(adapter, halt)
    assert plan.status['state'] == 'failed'
