"""Exact frequency sharing with expansion before reductions. Receipts establish
operational scheduling, not RF reception. Ordinary Auto and GPS are unchanged.
"""
from dataclasses import dataclass
import math
import re
import threading
import time

from quartermaster.radio import autoconnect, helper_client, managed_scan, selected_scan, work_plan
from quartermaster.system.radio_choices import BANDS, frequency_band

MAX_PARTICIPANTS = 32
FRESH_SECONDS = 45.0
TRANSITION_SECONDS = 120.0
_NODE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,96}\Z")


def _frequencies(value):
    if not isinstance(value, (list, tuple, set, frozenset)) or len(value) > work_plan.MAX_FREQUENCIES:
        return None
    if any(type(f) is not int or not frequency_band(f) for f in value):
        return None
    return tuple(sorted(set(value)))


def _finite(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _fingerprint(adapter):
    if any(type(adapter.get(k)) not in (str, int, type(None)) for k in
           ("radio_id", "interface", "phy", "ifindex", "usb_id", "driver", "mac")):
        return None
    bands = adapter.get("bands")
    if not isinstance(bands, (list, tuple, set, frozenset)) or len(bands) > len(BANDS) or \
            any(type(b) is not str or b not in BANDS for b in bands):
        return None
    freqs = _frequencies(adapter.get("freqs"))
    if freqs is None:
        return None
    freqs = tuple(f for f in freqs if frequency_band(f) in bands)
    return (adapter.get("radio_id"), adapter.get("interface"), adapter.get("phy"), adapter.get("ifindex"),
            tuple(sorted(bands)), freqs, adapter.get("usb_id"), adapter.get("driver"), adapter.get("mac"))


def _ordinary(adapter):
    out = dict(adapter)
    for key in ("scan_plan", "scan_observer", "shared_scan", "shared_generation", "shared_revision"):
        out.pop(key, None)
    return out


class _Transition(managed_scan.Pending):
    """A known handoff boundary, not a failed physical scan."""
    shared_scan_pending = True


@dataclass
class _Member:
    identity: str
    fingerprint: tuple
    original: dict
    plan: object = None
    current: tuple | None = None
    desired: tuple = ()
    revision: int = 0
    ready: bool = False
    cost_ms: float = 100.0
    receipt: tuple | None = None


class _Share(selected_scan.Selection):
    def __init__(self, controller, member):
        self.controller, self.member = controller, member
        adapter = dict(member.original, scan_selection=list(member.fingerprint[4]))
        super().__init__(adapter, connect=controller.connect, proxy=controller.proxy_class,
                         clock=controller.clock, held=controller.held)

    def _ordinary_full(self, requested, capabilities):
        return False

    def prepare(self, adapter, halt):
        controller = self.controller
        controller._tick()
        with controller.lock:
            if controller.closed or halt.is_set():
                raise _Transition("Wi-Fi scans are stopping")
            if controller.retired:
                if self.proxy is not None and self.proxy.state not in ("fallback", "restored"):
                    raise _Transition("Shared scan ownership restoration pending")
                return _ordinary(adapter)
            if _fingerprint(adapter) != self.member.fingerprint or self.closed:
                controller._retire_locked("A shared adapter changed; restoring ordinary scans")
                raise _Transition("Shared scan ownership restoration pending")
            generation, revision, frequencies = controller.generation, self.member.revision, self.member.current
        if frequencies is None:
            return _ordinary(adapter)
        if not frequencies:
            return dict(adapter, scan_policy="shared-idle", scan_freqs=(), scan_bands=[])
        if self.proxy is None and not self.held(adapter["interface"]):
            return _ordinary(adapter)
        prepared = super().prepare(dict(adapter, scan_selection=list(self.requested)), halt)
        controller._tick()
        with controller.lock:
            if controller.closed or controller.retired or halt.is_set() or generation != controller.generation or \
                    revision != self.member.revision or frequencies != self.member.current:
                raise _Transition("Shared channel assignment is changing")
            if not set(frequencies).issubset(self.assignment["freqs"]):
                controller._retire_locked("Shared channels are no longer enabled; restoring ordinary scans")
                raise _Transition("Shared scan ownership restoration pending")
        return dict(prepared, scan_freqs=list(frequencies),
                    scan_bands=[b for b in BANDS if any(frequency_band(f) == b for f in frequencies)],
                    shared_scan=True, shared_generation=generation, shared_revision=revision)

    def failed(self, adapter, exc):
        if isinstance(exc, _Transition):
            return
        with self.controller.lock:
            self.controller._retire_locked("A shared scan failed; restoring ordinary scans")
        self.close()

    def release(self, interface):
        with self.controller.lock:
            if not self.controller.closed:
                self.controller._retire_locked("A shared adapter stopped; restoring ordinary scans")
        self.close()


class Shared:
    """Own preparatory sweeps, expand replacement work, then commit exact shares."""

    def __init__(self, cfg, logs=None, *, active=None, held=None, nodes=None, owner=None,
                 connect=helper_client.connect, proxy=managed_scan.Proxy, clock=time.monotonic,
                 guard_factory=autoconnect.Guard):
        self.clock, self.connect, self.proxy_class = clock, connect, proxy
        self.nodes, self.owner, self.ticket = nodes, owner, None
        self.guard_factory, self.guard, self.own_guard = guard_factory, None, held is None
        self.held = held if held is not None else self._held
        self.lock, self.operations = threading.RLock(), threading.RLock()
        self.enabled = cfg.get("wifi_channel_priority", "auto") == "shared"
        self.incompatible = any(cfg.get(k) for k in ("deep_scan", "direct_scan", "radio_tuning"))
        self.closed = self.retired = False
        self.generation = 0
        self.members, self.node_rows, self.node_expected, self.node_targets = {}, {}, {}, {}
        self.node_signatures = {}
        self.node_transition = {}
        self.node_prior = {}
        self.usb_transition = {}
        self.internal, self.internal_receipts, self.fixed = {}, {}, ()
        self.internal_tokens, self.next_internal_token = {}, 0
        self.required, self.uncovered = (), ()
        self.state = "incompatible" if self.enabled and self.incompatible else "pending" if self.enabled else "off"
        self.phase, self.reason = "", "Turn off monitor mode, direct scans and radio tuning" if self.incompatible else ""
        self.deadline, self.node_staged = None, False
        self.ordinary_restored = False
        self.independent_participant_count = 0
        self.independent_node_count = 0
        self.independent_count_known = True
        self.internal_inventory = ()

    def _held(self, interface):
        return self.guard is not None and self.guard.status.get(interface) in ("held", "already-blocked")

    def reserve(self, adapters):
        if not self.enabled or self.incompatible or self.closed or not self.own_guard:
            return
        selected = [a for a in adapters if a.get("shared_scan") and a.get("external") is True]
        with self.operations:
            if self.closed:
                return
            if self.guard is None and selected:
                self.guard = self.guard_factory()
            if self.guard is not None:
                self.guard.sync(selected)

    @staticmethod
    def _eligible(adapters, *, internal=False):
        found = []
        if len(adapters) > MAX_PARTICIPANTS:
            return found
        for adapter in adapters:
            fp = _fingerprint(adapter)
            identity, interface, phy = adapter.get("radio_id"), adapter.get("interface"), adapter.get("phy")
            if not fp or not fp[5] or not interface or not phy or adapter.get("external") is not (not internal) or \
                    adapter.get("scan_error") or adapter.get("identity_ambiguous") or str(adapter.get("type")) == "803" or \
                    any(k in adapter for k in ("scan_selection", "scan_plan", "scan_freqs")) or \
                    adapter.get("scan_policy") not in (None, "", "auto"):
                continue
            if sum(a.get("interface") == interface for a in adapters) != 1 or \
                    sum(a.get("phy") == phy for a in adapters) != 1:
                continue
            if internal:
                if set(fp[4]) != {"2.4"}:
                    continue
            elif not isinstance(identity, str) or not selected_scan.IDENTITY.fullmatch(identity) or \
                    sum(a.get("radio_id") == identity for a in adapters) != 1 or \
                    adapter.get("connected") is True or adapter.get("default_route") is True:
                continue
            found.append((fp, adapter))
        return found

    def _nodes(self):
        if self.nodes is None or self.owner is None:
            return {}
        try:
            rows = self.nodes.channel_participants(self.owner)
        except Exception:
            return {}
        if not isinstance(rows, tuple) or len(rows) > MAX_PARTICIPANTS:
            return {}
        result, duplicates = {}, set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            name, generation = row.get("participant_id"), row.get("recording_generation")
            legal, frequencies = _frequencies(row.get("legal_frequencies")), _frequencies(row.get("frequencies"))
            if not isinstance(name, str) or not _NODE_ID.fullmatch(name) or type(generation) is not int or \
                    generation < 0 or not legal or frequencies is None or not set(frequencies).issubset(legal):
                continue
            if name in result:
                duplicates.add(name)
            result[name] = dict(row, legal_frequencies=legal, frequencies=frequencies)
        return {k: v for k, v in result.items() if k not in duplicates}

    def _node_call(self, method, *args, **kwargs):
        try:
            return getattr(self.nodes, method)(*args, **kwargs)
        except Exception:
            return None

    def _node_fresh(self, row, *, phase=None, frequencies=None):
        stamp, ttl = row.get("status_at"), row.get("max_age_seconds")
        return row.get("acknowledged") is True and row.get("operational_claim") is True and \
            _finite(stamp) and _finite(ttl) and 0 < ttl <= 10 and 0 <= self.clock() - stamp < ttl and \
            (phase is None or row.get("share_generation") == self.generation and row.get("share_phase") == phase) and \
            (frequencies is None or row["frequencies"] == frequencies)

    def _retire_locked(self, reason):
        if not self.retired:
            self.generation += 1
        self.retired, self.state, self.phase, self.reason = True, "failed", "restoring", reason
        self.deadline = None

    def _cleanup(self):
        # No coordinator state lock across lease cleanup or node callbacks.
        for member in tuple(self.members.values()):
            member.plan.close()
        if self.ticket is not None:
            try:
                self.nodes.release_channel_shares(self.ticket)
                self.ticket = None
            except Exception:
                # Retry on the next tick; do not report restoration early.
                pass
        with self.lock:
            restored = self.ticket is None and all(m.plan.proxy is None or m.plan.proxy.state in ("fallback", "restored")
                                                  for m in self.members.values())
            self.ordinary_restored = restored
            self.phase = "ordinary" if restored and not self.closed else "restoring"

    def _set_current(self, member, frequencies):
        if member.current != frequencies:
            member.current = frequencies
            member.revision += 1
            member.receipt = None

    def _fresh(self, member):
        if member.current == ():
            return True
        receipt = member.receipt
        return receipt is not None and receipt[:3] == (self.generation, member.revision, member.current) and \
            0 <= self.clock() - receipt[3] < FRESH_SECONDS

    def _restart_locked(self):
        # A previously shared node still owns work while the new plan is being
        # acknowledged. Retain its last confirmed operation only for its TTL.
        prior = {}
        for key in self.node_targets:
            row = self.node_rows.get(key, {})
            if self._node_fresh(row) and row["frequencies"]:
                prior[key] = dict(row)
            elif key in self.node_prior:
                prior[key] = self.node_prior[key]
        self.node_prior = prior
        self.generation += 1
        self.state, self.phase, self.reason = "pending", "preparing", "Preparing exact channel assignments"
        self.deadline = self.clock() + TRANSITION_SECONDS
        self.node_staged = False
        self.node_transition = {}
        self.usb_transition = {}
        for member in self.members.values():
            member.receipt = None
        self._stage_usb_locked()

    def _stage_usb_locked(self):
        for identity in sorted(self.members):
            member = self.members[identity]
            if not member.ready:
                self._set_current(member, member.fingerprint[5])
                return

    def _layout_locked(self):
        workers = [dict(radio_id=k, freqs=m.fingerprint[5], channel_ms=m.cost_ms, overhead_ms=20.)
                   for k, m in sorted(self.members.items())]
        workers += [dict(radio_id="node:" + k, freqs=r["legal_frequencies"], channel_ms=100., overhead_ms=20.)
                    for k, r in sorted(self.node_rows.items())]
        target = set(self.required)
        for worker in workers:
            target.update(worker["freqs"])
        for fp in self.fixed:
            target.update(fp[5])
        if len(target) > work_plan.MAX_FREQUENCIES:
            self._retire_locked("Too many enabled channels; restoring ordinary scans")
            return
        self.required = tuple(sorted(target))
        fixed = [dict(freqs=fp[5], trusted=True, checked_at=self.internal_receipts[fp], ttl=FRESH_SECONDS)
                 for fp in self.fixed]
        previous = {k: m.current or () for k, m in self.members.items()}
        previous.update({"node:" + k: r["frequencies"] for k, r in self.node_rows.items()})
        try:
            plan = work_plan.allocate(workers, required=self.required, fixed=fixed, previous=previous, now=self.clock())
        except ValueError:
            self._retire_locked("Channel assignments could not be validated; restoring ordinary scans")
            return
        self.uncovered = plan.uncovered
        if not plan.complete:
            self._retire_locked("Some channels have no eligible participant; restoring ordinary scans")
            return
        for identity, member in self.members.items():
            member.desired = plan.assignments[identity]
            self._set_current(member, tuple(sorted(set(member.current or ()) | set(member.desired))))
        self.node_expected = {k: tuple(sorted(set(r["frequencies"]) | set(plan.assignments["node:" + k])))
                              for k, r in self.node_rows.items()}
        self.node_targets = {k: plan.assignments["node:" + k] for k in self.node_rows}
        self.state, self.phase, self.reason = "pending", "expanding", "Expanding replacement channel coverage"
        self.deadline = self.clock() + TRANSITION_SECONDS
        self.node_staged = not self.node_rows

    def _tick(self):
        with self.operations:
            if not self.enabled or self.incompatible or self.closed:
                return
            rows = self._nodes()
            count = self._node_call("channel_independent_count", self.owner) if self.nodes is not None else 0
            self.independent_count_known = type(count) is int and 0 <= count <= MAX_PARTICIPANTS
            self.independent_node_count = count if self.independent_count_known else MAX_PARTICIPANTS
            action = None
            if self.ticket is not None and not self.retired and not self._node_call("renew_channel_shares", self.ticket):
                with self.lock:
                    self._retire_locked("Node channel ownership expired; restoring ordinary scans")
            with self.lock:
                if self.retired:
                    action = "cleanup"
                elif self.members:
                    signatures = {k: (r["recording_generation"], r["legal_frequencies"]) for k, r in rows.items()}
                    if any(k not in signatures or signatures[k] != value for k, value in self.node_signatures.items()):
                        self._retire_locked("A shared node changed; restoring ordinary scans")
                        action = "cleanup"
                    else:
                        changed = signatures != self.node_signatures
                        self.node_rows, self.node_signatures = rows, signatures
                        if len(self.members) + len(rows) > MAX_PARTICIPANTS:
                            self._retire_locked("Too many scan participants; restoring ordinary scans")
                        candidates = sorted((fp for fp in self.internal if fp in self.internal_receipts and
                            0 <= self.clock() - self.internal_receipts[fp] < FRESH_SECONDS), key=lambda f: f[1:3])
                        fixed, fixed_channels = [], set()
                        for fp in candidates:
                            if not fixed_channels.intersection(fp[5]):
                                fixed.append(fp)
                                fixed_channels.update(fp[5])
                        fixed = tuple(fixed)
                        changed = changed or fixed != self.fixed
                        if changed and not self.retired:
                            self.fixed = fixed
                            self._restart_locked()
                        if self.deadline is not None and self.clock() >= self.deadline:
                            self._retire_locked("Channel sharing did not complete; restoring ordinary scans")
                        elif self.phase == "preparing" and all(m.ready for m in self.members.values()):
                            self._layout_locked()
                        if self.phase in ("preparing", "expanding"):
                            for key, prior in self.node_prior.items():
                                row = rows.get(key, {})
                                if self._node_fresh(row) and set(prior["frequencies"]).issubset(row["frequencies"]):
                                    self.node_prior[key] = dict(row)
                                elif row.get("plan_refused") is True or row.get("status_valid") is True and \
                                        row.get("reported_state") != "run" or not self._node_fresh(prior):
                                    self._retire_locked("Node channel ownership expired during handoff; restoring ordinary scans")
                                    break
                        if self.retired:
                            action = "cleanup"
                        elif self.phase == "expanding":
                            if not self.node_staged:
                                action = "stage"
                            elif all(self._fresh(m) for m in self.members.values()) and all(
                                    self._node_fresh(rows[k], phase="expanded", frequencies=f)
                                    for k, f in self.node_expected.items()):
                                action = "commit"
                        elif self.phase == "settling":
                            node_ready = all(
                                    self._node_fresh(rows[k], phase="committed", frequencies=f)
                                    for k, f in self.node_targets.items())
                            transition_alive = all(self._node_fresh(row, phase="expanded",
                                frequencies=self.node_expected[k]) for k, row in self.node_transition.items())
                            refused = any(r.get("plan_refused") is True or r.get("status_valid") is True and
                                          r.get("reported_state") not in (None, "run")
                                          for r in rows.values())
                            malformed = any(r.get("status_valid") is False and _finite(r.get("status_at")) and
                                r["status_at"] > self.node_transition.get(k, {}).get("status_at", self.clock())
                                for k, r in rows.items())
                            usb_alive = all(self._fresh(m) or k in self.usb_transition and
                                0 <= self.clock() - self.usb_transition[k] < FRESH_SECONDS
                                for k, m in self.members.items())
                            if not usb_alive or not node_ready and (not transition_alive or refused or malformed):
                                self._retire_locked("Node channel handoff expired; restoring ordinary scans")
                                action = "cleanup"
                            elif all(self._fresh(m) for m in self.members.values()) and node_ready:
                                self.state, self.phase, self.reason, self.deadline = "active", "shared", "", None
                        elif self.phase == "shared":
                            if any(not self._fresh(m) for m in self.members.values()) or any(
                                    not self._node_fresh(rows[k], phase="committed", frequencies=f)
                                    for k, f in self.node_targets.items()):
                                self._retire_locked("Shared scan evidence expired; restoring ordinary scans")
                                action = "cleanup"
                generation = self.generation
            if action == "cleanup":
                self._cleanup()
            elif action == "stage":
                if self.ticket is None:
                    self.ticket = self._node_call("begin_channel_shares", self.owner)
                ok = self.ticket is not None and self._node_call("stage_channel_shares",
                    self.ticket, dict(self.node_targets), generation)
                with self.lock:
                    if not ok:
                        self._retire_locked("Node channel handoff was refused; restoring ordinary scans")
                    elif generation == self.generation and not self.closed:
                        self.node_staged = True
            elif action == "commit":
                with self.lock:
                    replacement = set(f for m in self.members.values() if self._fresh(m) for f in m.current or ())
                    replacement.update(f for fp in self.fixed for f in fp[5])
                ok = not self.node_rows or self._node_call("commit_channel_shares",
                    self.ticket, generation, replacement_frequencies=tuple(sorted(replacement)))
                with self.lock:
                    if ok and generation == self.generation and not self.retired and not self.closed:
                        self.node_transition = {k: dict(v) for k, v in self.node_rows.items()}
                        self.usb_transition = {k: m.receipt[3] for k, m in self.members.items() if m.receipt is not None}
                        for member in self.members.values():
                            self._set_current(member, member.desired)
                        self.state, self.phase, self.reason = "pending", "settling", "Applying exact channel shares"
                        self.deadline = self.clock() + TRANSITION_SECONDS

    def _observer(self, member):
        def completed(adapter, outcome, duration):
            with self.lock:
                generation = adapter.get("shared_generation")
                if self.closed or self.retired or generation != self.generation or \
                        self.members.get(member.identity) is not member or _fingerprint(adapter) != member.fingerprint:
                    return
                actual = _frequencies(adapter.get("scan_freqs"))
                if adapter.get("shared_generation") != generation or adapter.get("shared_revision") != member.revision or \
                        adapter.get("scan_policy") != "selected-bands" or actual != member.current or \
                        member.plan.proxy is None or member.plan.proxy.state != "ready":
                    return
                if outcome != "completed" or not _finite(duration) or duration < 0:
                    member.receipt = None
                    self._retire_locked("A shared scan was not completed; restoring ordinary scans")
                    return
                member.receipt = (generation, member.revision, actual, self.clock())
                if actual:
                    member.cost_ms = max(.1, min(60000., duration * 1000 / len(actual)))
                if not member.ready and actual == member.fingerprint[5]:
                    member.ready = True
                    self.deadline = self.clock() + TRANSITION_SECONDS
                    self._stage_usb_locked()
        return completed

    def _internal_observer(self, fingerprint, token):
        def completed(adapter, outcome, duration):
            with self.lock:
                if self.closed or self.retired or self.internal_tokens.get(fingerprint) != token or \
                        fingerprint not in self.internal or _fingerprint(adapter) != fingerprint:
                    return
                if outcome == "completed" and _finite(duration) and duration >= 0 and \
                        "scan_freqs" not in adapter and "scan_selection" not in adapter and \
                        adapter.get("scan_policy") in (None, "", "auto"):
                    self.internal_receipts[fingerprint] = self.clock()
                else:
                    self.internal_receipts.pop(fingerprint, None)
        return completed

    def attach(self, adapters):
        if not self.enabled or self.incompatible or self.closed:
            return adapters
        if not isinstance(adapters, (list, tuple)) or len(adapters) > MAX_PARTICIPANTS or \
                any(not isinstance(a, dict) for a in adapters):
            with self.lock:
                self._retire_locked("Adapter inventory is unavailable; restoring ordinary scans")
            self._tick()
            return adapters
        with self.operations:
            if self.closed:
                return adapters
            eligible = dict((fp[0], (fp, a)) for fp, a in self._eligible(adapters))
            internal = dict(self._eligible(adapters, internal=True))
            with self.lock:
                self.internal = internal
                self.internal_inventory = tuple(_fingerprint(a) for a in adapters
                                                if a.get("external") is False and not a.get("disabled"))
                self.internal_receipts = {fp: stamp for fp, stamp in self.internal_receipts.items() if fp in internal}
                self.internal_tokens = {fp: token for fp, token in self.internal_tokens.items() if fp in internal}
                for fp in internal:
                    if fp not in self.internal_tokens:
                        self.next_internal_token += 1
                        self.internal_tokens[fp] = self.next_internal_token
                self.independent_participant_count = sum(a.get("external") is True and a.get("radio_id") not in eligible
                                                         for a in adapters)
                if not self.retired:
                    if any(k not in eligible or eligible[k][0] != m.fingerprint for k, m in self.members.items()):
                        self.uncovered = tuple(sorted(set(self.required) - {f for fp, _ in eligible.values() for f in fp[5]}))
                        self._retire_locked("A shared adapter changed; restoring ordinary scans")
                    else:
                        additions = [(k, fp, a) for k, (fp, a) in eligible.items() if k not in self.members]
                        if additions:
                            if len(eligible) + len(self.node_rows) > MAX_PARTICIPANTS:
                                self._retire_locked("Too many scan participants; restoring ordinary scans")
                            else:
                                for identity, fp, adapter in additions:
                                    member = _Member(identity, fp, _ordinary(adapter))
                                    member.plan = _Share(self, member)
                                    self.members[identity] = member
                                self._restart_locked()
            self._tick()
            with self.lock:
                out = []
                for adapter in adapters:
                    fp = _fingerprint(adapter)
                    member = self.members.get(adapter.get("radio_id"))
                    if member is None and self.retired:
                        member = next((m for m in self.members.values() if any(adapter.get(k) and
                            adapter.get(k) == m.original.get(k) for k in ("interface", "phy"))), None)
                    if member is not None:
                        out.append(dict(adapter, scan_plan=member.plan, shared_scan=True,
                                        scan_observer=self._observer(member)))
                    elif fp in self.internal:
                        out.append(dict(adapter, scan_observer=self._internal_observer(fp, self.internal_tokens[fp])))
                    else:
                        out.append(adapter)
                return out

    def observe(self, adapters):
        return None

    @property
    def status(self):
        with self.lock:
            return {"policy": "shared", "state": "stopped" if self.closed else self.state,
                    "phase": self.phase, "reason": self.reason, "generation": self.generation,
                    "ordinary_restored": self.ordinary_restored,
                    "independent_participant_count": min(64, self.independent_participant_count + self.independent_node_count +
                        sum(fp not in self.fixed for fp in self.internal_inventory)),
                    "independent_count_known": self.independent_count_known,
                    "participant_count": len(self.members) + len(self.node_rows),
                    "usb_participant_count": len(self.members), "node_participant_count": len(self.node_rows),
                    "fixed_participant_count": len(self.fixed), "uncovered_channels": len(self.uncovered),
                    "assignments": [{"interface": m.original["interface"], "channels": len(m.current or ()),
                        "bands": tuple(b for b in BANDS if any(frequency_band(f) == b for f in m.current or ()))}
                        for m in list(self.members.values())[:MAX_PARTICIPANTS]]}

    def close(self):
        with self.operations:
            with self.lock:
                self.closed = True
                self.generation += 1
                self.deadline = None
            self._cleanup()
            if self.guard is not None:
                self.guard.close()
