"""Explicit band choices use separate owned scan sessions; Auto is unchanged."""

import re
import threading
import time

from quartermaster.radio import autoconnect, helper_client, managed_scan, scan_roles
from quartermaster.radio.wifi import ScanUnavailable
from quartermaster.system.radio_choices import BANDS, frequency_band

IDENTITY = re.compile(r"wifi:([0-9a-f]{32})\Z")


def split(adapters):
    """Explicit managed adapters stay out of monitor/direct/tuning ownership."""
    return ([a for a in adapters if "scan_selection" not in a],
            [a for a in adapters if "scan_selection" in a])


class Selection(scan_roles.Roles):
    """One scanner owns acquisition/retry at sweep boundaries; cleanup is asynchronous."""

    def __init__(self, adapter, *, connect=helper_client.connect, proxy=managed_scan.Proxy,
                 clock=time.monotonic, held=lambda _: False):
        super().__init__([adapter], connect=connect, proxy=proxy, clock=clock, held=held)
        self.adapter = adapter
        self.requested = tuple(adapter.get("scan_selection") or ())
        self.attempts, self.next_attempt = 0, 0.0
        self.error = ""
        self.invalid = False

    def _proposal(self, adapter):
        client = None
        try:
            client, _, _ = self.connect()
            if client is None or managed_scan.SELECTED_FEATURE not in (getattr(client, "features", None) or ()):
                raise ScanUnavailable("Selected bands need the updated radio helper")
            reports = client.request("adapters", timeout=5).get("adapters", [])
            report = next((a for a in reports if a.get("interface") == adapter["interface"]), {})
            if (report.get("phy") != adapter.get("phy") or report.get("usb") is not True or
                    type(report.get("ifindex")) is not int or report["ifindex"] <= 0):
                raise ScanUnavailable("Selected-band adapter identity is not confirmed")
            if report.get("connected") is not False or report.get("default_route") is not False:
                raise ScanUnavailable("Adapter is connected or routed; selected bands are paused")
            enabled = {f for f in report.get("freqs") or () if type(f) is int}
            frequencies = sorted({f for f in adapter.get("freqs") or () if type(f) is int and
                                  f in enabled and frequency_band(f) in self.requested})
            if {frequency_band(f) for f in frequencies} != set(self.requested):
                raise ScanUnavailable("Selected bands have no enabled channels on this adapter")
            return dict(interface=adapter["interface"], radio_id=adapter["radio_id"], phy=adapter["phy"],
                        ifindex=report["ifindex"], freqs=frequencies)
        finally:
            if client is not None:
                client.close()

    def _invalid(self, message):
        self.error, self.invalid = message, True
        raise ScanUnavailable(message)

    def prepare(self, adapter, halt):
        if self.closed or halt.is_set():
            raise managed_scan.Pending("Wi-Fi scans are stopping")
        if (any(adapter.get(k) != self.adapter.get(k) for k in ("interface", "radio_id", "phy")) or
                tuple(adapter.get("scan_selection") or ()) != self.requested):
            self._invalid("Adapter changed; restart scanning to apply selected bands")
        if adapter.get("scan_error"):
            self._invalid(adapter["scan_error"])
        requested, capabilities = set(self.requested), set(adapter.get("bands") or ())
        if not requested or not requested.issubset(BANDS) or not requested.issubset(capabilities):
            self._invalid("Selected bands are unavailable on this adapter")
        if adapter.get("identity_ambiguous") or not IDENTITY.fullmatch(adapter.get("radio_id", "")):
            self._invalid("Selected-band adapter identity is not unique")
        if adapter.get("type") == "803":
            self._invalid("Selected bands require a managed-mode adapter")
        self.invalid = False
        if requested == capabilities:
            # No frequency restriction is needed. In particular do not take
            # built-in internet connectivity away from NetworkManager.
            self.reason, self.error = "selected-all", ""
            return dict(adapter, scan_policy="selected-all", scan_bands=list(self.requested))
        if adapter.get("external") is not True:
            self._invalid("Selected band subsets require a disconnected USB adapter")
        if self.proxy is not None and self.proxy.state != "ready":
            if not self._restore(self.proxy):
                raise managed_scan.Pending("USB scan ownership restoration pending")
            self.proxy = None
        if self.proxy is None:
            if self.attempts >= 3:
                raise ScanUnavailable(self.error or "Selected bands unavailable; stop and retry")
            if self.clock() < self.next_attempt:
                raise ScanUnavailable(self.error or "Waiting to retry selected bands")
            if not self.held(adapter["interface"]):
                raise ScanUnavailable("Waiting for USB automatic connection protection")
            self.attempts += 1
            self.next_attempt = self.clock() + 5.0
            try:
                proposal = self._proposal(adapter)
                with self.lock:
                    if self.closed or halt.is_set():
                        raise managed_scan.Pending("Wi-Fi scans are stopping")
                    self.assignment = proposal
                    self.proxy = self.proxy_class(adapter["interface"], expected_phy=proposal["phy"],
                                                  expected_ifindex=proposal["ifindex"],
                                                  journal_key=adapter["radio_id"].removeprefix("wifi:"))
                self.proxy.open(cancelled=lambda: self.closed or halt.is_set())
            except (OSError, ValueError, ScanUnavailable, helper_client.HelperError,
                    managed_scan.Pending, managed_scan.Declined) as exc:
                self.error = str(exc) if isinstance(exc, ScanUnavailable) else "Selected bands unavailable; stop and retry"
                if self.proxy is not None:
                    self._restore(self.proxy)
                raise ScanUnavailable(self.error) from None
        if self.closed or halt.is_set():
            raise managed_scan.Pending("Wi-Fi scans are stopping")
        self.reason, self.error = "selected", ""
        return dict(adapter, helper=self.proxy, scan_policy="selected-bands", scan_bands=list(self.requested),
                    scan_freqs=list(self.assignment["freqs"]))

    def succeeded(self, adapter):
        # A completed sweep resets consecutive-failure budget, not acquisition.
        # Scattered transient failures on long drives do not exhaust it forever.
        if adapter.get("scan_policy") == "selected-bands":
            self.attempts = 0
            self.error = ""

    def failed(self, adapter, exc):
        if adapter.get("scan_policy") == "selected-all":
            self.reason, self.error = "pending", "Selected-band scan failed"
        if self.proxy is not None and adapter.get("scan_policy") == "selected-bands":
            self.error = "Selected-band scan failed; waiting to retry"
            self.next_attempt = self.clock() + 5.0
            self._restore(self.proxy)

    @property
    def status(self):
        ready = self.reason == "selected" and self.proxy is not None and self.proxy.state == "ready"
        full = self.reason == "selected-all"
        return {"interface": self.adapter["interface"], "requested": list(self.requested),
                "bands": list(self.requested) if not self.closed and (ready or full) and not self.error else [],
                "state": ("stopped" if self.proxy is None or self.reason == "restored" else "pending") if self.closed
                         else "failed" if self.invalid or (self.error and self.attempts >= 3) else
                         "active" if ready or full else "pending"}

    def release(self, interface):
        self.close()


class Selections:
    def __init__(self, *, held=None, guard_factory=autoconnect.Guard, **options):
        self.guard = guard_factory() if held is None else None
        self.held = held if held is not None else lambda iface: self.guard.status.get(iface) in ("held", "already-blocked")
        self.options, self.plans = options, {}
        self.closed = False
        self.lock = threading.Lock()

    def reserve(self, adapters):
        if self.guard is not None:
            self.guard.sync([a for a in adapters if "scan_selection" in a and a.get("external") is True])

    def attach(self, adapters):
        with self.lock:
            if self.closed:
                return [dict(a, scan_error="Wi-Fi scans are stopping") for a in adapters]
            out = []
            for adapter in adapters:
                if "scan_selection" not in adapter:
                    out.append(adapter)
                    continue
                if (sum(a.get("radio_id") == adapter.get("radio_id") for a in adapters) != 1 or
                        (adapter.get("phy") and sum(a.get("phy") == adapter["phy"] for a in adapters) != 1)):
                    adapter = dict(adapter, scan_error="Selected-band adapter identity is not unique")
                key = (adapter.get("radio_id"), adapter.get("interface"), adapter.get("phy"))
                if key not in self.plans or self.plans[key].closed:
                    self.plans = {k: p for k, p in self.plans.items() if not p.closed}
                    if len(self.plans) >= 32:
                        out.append(dict(adapter, scan_error="Too many selected-band adapters"))
                        continue
                    self.plans[key] = Selection(adapter, held=self.held, **self.options)
                out.append(dict(adapter, scan_plan=self.plans[key]))
            return out

    @property
    def status(self):
        with self.lock:
            return [plan.status for plan in list(self.plans.values())[:32]]

    def close(self):
        with self.lock:
            self.closed = True
            for plan in self.plans.values():
                plan.close()
            if self.guard is not None:
                self.guard.close()


class RecoveryGroup:
    """Recover legacy and separate explicit leases before allowing any scans."""

    def __init__(self, *, selected=(), directory=None, factory=None):
        factory = factory or managed_scan.Recovery
        self.unknown = False
        self.items = [factory(selected=selected)]
        base = directory or managed_scan.journal_directory()
        try:
            paths = list(base.parent.glob(base.name + "-" + "[0-9a-f]" * 32))
            pending = 0
            for path in paths:
                try:
                    rows = managed_scan.recovery_rows(path)
                except (OSError, ValueError, managed_scan.Pending):
                    self.unknown = True
                    continue
                if not rows:
                    continue
                pending += 1
                if pending > 32:
                    self.unknown = True
                    return
                key = path.name[-32:]
                self.items.append(factory(selected=selected,
                                          read_rows=lambda path=path: managed_scan.recovery_rows(path),
                                          proxy_factory=lambda iface, key=key: managed_scan.Proxy(iface, journal_key=key)))
        except OSError:
            self.unknown = True

    @property
    def status(self):
        if self.unknown or any(item.status == "recovery-unavailable" for item in self.items):
            return "recovery-unavailable"
        return "pending" if any(item.status == "pending" for item in self.items) else "clear"

    def blocked(self, adapter):
        return ((self.unknown and adapter.get("external") is True) or
                any(item.blocked(adapter) for item in self.items))

    def close(self):
        for item in self.items:
            item.close()
