# Coordinated scanning design

The optional **Full + popular (2 USB)** policy gives two USB Wi-Fi adapters different jobs without changing
the default Auto policy. One adapter continues ordinary full scans. The second revisits frequencies learned
from recent completed local recordings and still performs periodic full sweeps. This is a development
candidate for hardware evaluation. It does not claim a measured speed gain, better unique-network counts,
complete RF coverage or physical acceptance on every driver.

The user-facing controls and comparison steps are in the [channel priority guide](../guide/channel-priority.md).

## Boundaries

The setting is `wifi_channel_priority=coordinated`. Existing `auto` and `popular` values retain their meanings,
and Auto remains the default. Changing the choice requires Wardrive and Recon to be stopped, including GPS
wait and save/shutdown phases. Selecting the option changes no radio immediately. It applies when the next
scanning session starts.

Monitor mode, Direct scans and Radio tuning must be Off. This policy does not enable them. It does not
change saved per-adapter band selections, Wi-Fi output filters, signal thresholds, Bluetooth selection,
Scout's scanner or hub role, Scout bands, GPS, alerts, ADS-B, LoRa or upload qualification. It changes the
optional scan path for one eligible USB companion only. Returned observations use the existing processing,
deduplication, alert and recording paths.

The built-in Wi-Fi is never selected as either USB role. Its existing scan and internet behavior remains in
effect. A USB adapter connected to a network or carrying the default route is also excluded. This prevents
the coordinator from treating an internet connection as a freely assignable scanning device.

## Establishing the two roles

`quartermaster/radio/coordinated_scan.py` wraps the existing Popular controller. It observes ordinary scan
outcomes through the scan worker's existing completion path. It does not make another scan request, poll
NetworkManager independently or open a node/GPS serial port.

The candidate needs two distinct eligible physical USB radios. Identity includes the radio identity and
current interface, phy, interface index, capabilities and hardware metadata. Ambiguous, shared or changed
identities cannot inherit successful scans recorded for another radio. The candidate bounds its tracked
inventory, and completion callbacks from older topology generations cannot activate a new pair.

Before activation, both radios must return fresh confirmed successful ordinary scans. A scan request,
cached observation, aborted scan, wait deadline or error is not a completion receipt. Pair selection is
deterministic. The ordinary full-scan radio's permitted frequency set must contain the companion's set.
This prevents a companion's exclusive 6 GHz capability from becoming dependent on a full-scan radio that
cannot scan 6 GHz. The pair also needs a usable history profile that actually narrows the companion's
priority sweeps.

With no suitable pair or no useful history, the ordinary path remains active. This includes internal-only,
Scout-only, single-USB and incompatible two-USB arrangements. Explicit per-adapter band selections are
respected, not silently broadened or reassigned. Other adapters remain on their existing paths.

After activation, the full-scan radio is never leased to the selected-frequency helper. Only the companion
can enter the existing Popular ownership flow. Its first full sweep, bounded priority passes, periodic full
sweeps, readiness deadline and failure cleanup use that existing implementation. A healthy pair is kept
stable if an additional radio appears. New hardware does not trigger continuous reassignment.

## Freshness, failure and restoration

The full-scan role depends on continuing fresh ordinary-scan completions in the same monotonic-clock
domain. Losing the role's identity, capabilities, connection eligibility or freshness retires the optional
policy for that session. This candidate expires completion evidence after 45 seconds. Any ordinary scan
that does not report confirmed completion invalidates that evidence immediately. The
companion checks role validity between sweeps, as well as during inventory updates; it does not rely only
on a slow UI refresh to notice stale evidence.

Retirement uses the existing Popular ownership cleanup receipt. Ordinary scanning may resume for the
companion only after the lease and NetworkManager state have been restored. An uncertain release cannot
fall through into a competing ordinary scan. A pending cleanup remains visible as pending. The policy
does not repeatedly reacquire a failed or re-enumerated radio in the same recording. Other ordinary radios,
Scout and GPS continue through their existing owners.

Both engines fence policy and reservation creation against Stop. Cleanup takes ownership of any controller
whose creation was already admitted; later housekeeping cannot create another reservation for that stopped
session. A delayed coordinator observation cannot attach a new plan after the controller closes.

Completion evidence means the host backend reported that a scan finished. It is not a channel-by-channel
RF receipt. Firmware and drivers can vary their dwell times, omit unsupported channels or return no
observations on a channel that was visited. Periodic full sweeps reduce the risk from learned-channel
revisits, but cannot guarantee that a moving receiver hears every network or every alert target.

## Scout evidence in this policy

Full + popular deliberately keeps Scout additive. It does not request a shared node-plan ticket or remove
USB frequencies because a Scout is connected. Scout's configuration, plan identifier, reported state and
sweep count remain useful for displaying its role and activity, but this policy does not use them as
replacement coverage. Selecting Full + popular leaves Scout firmware, protocol, transport timing, GPS and
plan scheduling unchanged.

The separate **Share channels** implementation does track a dedicated host receipt timestamp for a valid
node scan-status frame. It combines that fresh status with matching PLAN and START acknowledgements and
the exact current plan and activity. Those receipts establish operational assignment, not successful RF
reception on every channel. General link traffic, a sweep counter or the word Live alone is insufficient.
An idle hub is not a scanner. See [node receipts and ownership](shared-channels.md#node-receipts-and-ownership)
for the implemented checks and their limits.

## Relationship to Share channels

`quartermaster/radio/work_plan.py` is the bounded, deterministic allocation helper used by the separate
optional Share channels policy. It accepts a legal target set, eligible radio capabilities and optional
measured cost estimates. It reports any required frequencies that no participant can cover. Its cost
estimate is a scheduling model, not measured throughput or a guarantee of optimal RF performance.
Full + popular does not apply those exclusive shares to the live radios.

The [shared-channel runtime](shared-channels.md#handoff-order) implements a staged transition before reducing
old assignments. Its ownership rules include:

1. Establish the legal target frequencies independently of the currently surviving adapters. Losing an
   adapter must not silently shrink the required coverage set.
2. Propose shares only within each radio's live capabilities, user limits, ownership and connection role.
3. Add replacement coverage first. Require the new owner's matching request-completion or node
   acknowledgement/status receipts before removing that work from the previous owner.
4. Tie receipts to physical identity, plan generation, channel set and host monotonic time. Reject stale,
   out-of-order, duplicate or incomplete receipts. Nodes need protocol evidence for this; generic link
   liveness is not a replacement.
5. Keep old coverage until additions are confirmed. On timeout, hot-unplug, changed capabilities or failed
   restoration, retain or restore ordinary coverage instead of leaving an unassigned channel.
6. Bound ownership attempts and reassignment frequency. Measure driver overhead, completed work and newly
   observed networks without treating a higher request count as a performance gain.

Wireless ESP-NOW nodes remain independent in the current Share channels policy. A hub's relay role cannot
be counted as continuous scan coverage. Extending exact assignments to those single-radio wireless
schedules would require separate scheduling, firmware and physical acceptance work.

## Status and privacy

The controller's live status extends Popular status with `policy=coordinated`, `anchor_interface` and
`anchor_age_seconds`. The Hardware page names the full and popular interfaces only for an active policy;
waiting and failure states do not claim a running assignment. The scan-phase label belongs to the popular
companion. Its full-sweep age is separate from the ordinary full-scan adapter's completion age.

Saved performance and diagnostic exports retain the policy name and bounded ages/counters, not interface
identities, learned frequencies, network names, addresses or coordinates. No new history database or
history upload is introduced. Existing bounded local history processing remains unchanged. All translated
labels remain subject to the project's existing translation-preview review status.

## Validation and remaining hardware work

Software validation must cover default isolation, zero/one/two adapter paths, mixed capability sets,
ambiguous identities, route-bearing radios, recent completion checks, stale callbacks, inventory changes,
helper failures, retirement and uncertain cleanup. Tests must confirm that existing Auto and Popular
behavior and Scout/GPS ownership remain unchanged. UI checks must distinguish requested, waiting, active,
failed and restored states and preserve the existing activity locks.

Before considering this policy a performance improvement, compare repeated matched drives on the same
hardware and route, with the same filters, GPS criteria, antennas and power arrangement. Check per-radio
successful completions, errors, unique observations, Scout/GPS continuity, USB hotplug and saved output.
No completed-scan count alone establishes better reception. Driver acceptance and long mixed-adapter
recordings remain separate from unit tests and synthetic screen previews.
