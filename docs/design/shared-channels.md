# Shared channel assignments

**Share channels** is an optional scanning policy. It assigns exact enabled Wi-Fi frequencies to eligible
USB adapters and verified local Quartermaster nodes. Ordinary **Auto** remains the default and keeps its
existing scan requests. This policy does not change the saved monitor setting, band filters, GPS source,
Bluetooth controller, credentials or recording format.

This is a scheduling feature, not a guarantee of more networks. Receiver sensitivity, antennas, movement,
channel dwell, driver behavior and scan failures still affect reception. A successful scan operation is
evidence that a request completed. It does not prove that every access point on every requested channel
was heard. Compare saved unique Wi-Fi totals and scan outcomes over repeatable routes before preferring
this policy to Auto.

## Select the mode

1. Stop Wardrive or Recon and wait for saving and radio cleanup to finish.
2. Keep **USB monitor mode**, **Direct scans** and **Radio tuning** Off.
3. Open **Settings > Scanning > Channel priority > Share channels**.
4. Connect any supported node normally. For Scout, use **Node > My nodes > Scout Cap** with its own USB
   socket empty while seated. Wait for GPS using the existing hardware screen.
5. Start the activity and check **Hardware** for the assignment phase. To return to the previous behavior,
   stop and save, then choose **Auto** under Channel priority.

| Display | Meaning |
| --- | --- |
| Preparing shared scans | Checking eligible receivers and their owned request paths. |
| Expanding coverage | Existing work is retained while replacement receivers accept additional work. |
| Applying channel shares | Final reductions have been proposed; their receipts are still being checked. |
| Channels shared | Eligible participants have confirmed the final plan, with no unassigned target channels. |
| Some radios scan independently | Eligible participants share their work, but other receivers remain independent and can overlap. |
| Independent radio status unknown | The current independent-radio inventory could not be confirmed. This is not a claim that every radio has a separate channel set. |
| Restoring radio ownership | Cleanup is pending; ordinary USB requests are not yet permitted on an uncertain lease. |
| Auto restored | The affected temporary USB ownership has been restored. The saved mode choice is unchanged. |

Two adapters can both display **5 + 6 GHz** while scanning different channels within those bands. Band
badges describe the bands in the current request, not its exact frequency list. They do not establish
that two adapters are repeating the same channel share. A radio with **No channels assigned** is idle.

## Participants and limits

| Participant | Role in shared scanning |
| --- | --- |
| Eligible USB Wi-Fi adapter on Auto | Owned managed-mode requests for its exact frequency share. Current driver and regulatory capabilities remain the upper limit. |
| Built-in 2.4 GHz Wi-Fi included in the scan inventory | Ordinary NetworkManager scanning and internet access continue. Only fresh matching ordinary scan completions justify assigning its 2.4 GHz work away from other participants. |
| Verified supported local Quartermaster node | Receives an exact channel plan within its country, capabilities and saved band preference. A fresh status report and matching command acknowledgements establish its current assignment. |
| Scout Cap scanner | Participates as a local native node through its existing verified GPIO connection on CardputerZero only. Its separate GPS connection is unchanged. |
| Hub | Relays nodes and is not itself a scanning participant. |
| Wireless, unsupported or unverified node | Keeps its existing independent behavior. Its presence is not evidence that USB work can be removed. |
| Adapter with an explicit per-adapter band choice | Keeps that choice and its existing ownership path. Shared mode does not silently replace it with Auto. |

Sharing applies to participating receivers. Independent receivers can still overlap their work. The UI must
not turn an incomplete assignment, pending cleanup or independent coverage into an unconditional claim
that every radio has a different channel set.

The mode requires Monitor, Direct scans and Radio tuning to be Off. It does not switch them off itself.
An adapter that is connected to a network or carrying the default route is not taken over. The existing
automatic-connection guard prevents eligible USB scanners from joining saved networks during an activity
and restores only the state it actually changed when ownership ends.

## Allocation

`quartermaster/radio/work_plan.py` calculates a bounded deterministic proposal. Each radio supplies enabled
frequencies, an estimated channel cost and an overhead. Frequencies with fewer capable receivers are
assigned first, so work such as 6 GHz is not accidentally left to a receiver that cannot perform it. The
remaining work goes to a capable receiver with the lowest projected load. Stable identities break ties;
interface names such as `wlan1` are not permanent hardware identities.

USB cost estimates come from completed owned requests. The initial node estimate is conservative and is
not a measured hardware benchmark. The allocator minimizes estimated workload with a greedy method; it
does not claim a mathematically optimal schedule. Its prior-assignment tolerance reduces unnecessary
movement of work between radios. An empty assignment means idle, never an unrestricted scan.

The required frequency set is explicit. Losing a radio cannot silently shrink that target and make an
incomplete plan appear complete. Frequencies with no remaining eligible receiver are reported as
unassigned. Disabled channels are never re-enabled by the planner.

## Handoff order

An immediate switch to non-overlapping requests can leave a gap if one receiver has not accepted its new
work. The runtime therefore uses a staged transition:

1. Acquire eligible USB ownership through the existing helper. Confirm preparatory owned full requests.
   The coordinator does not repeatedly take and release NetworkManager ownership for each frequency set.
2. Propose a new generation of exact assignments. During expansion, each existing receiver keeps its
   current share and adds its proposed new work. A newly attached receiver proves its request path first.
3. Wait for receipts matching that generation, hardware identity and exact requested frequencies. Node
   receipts must match the expanded plan, current activity and fresh running status.
4. Reduce old shares only after replacement coverage has been accepted. Wait for final matching receipts
   before displaying confirmed sharing.

Temporary overlap during preparation and handoff is intentional. It prevents the software from deliberately
removing old work before replacement work is established. Physical unplugging or receiver failure can
still interrupt reception; no scheduling algorithm can recover a transmission that no receiver heard.

The scanner pins its effective request and callback before a scan begins. Discovery cannot relabel an old
completion as evidence for a replacement adapter or a newer assignment. Stop, another recording, a changed
node identity, a different country or a changed capability set invalidates the relevant generation.

## Node receipts and ownership

`quartermaster/nodes/shared_channels.py` manages temporary owner-scoped node plan tickets. The ordinary
node planner is retained as the fallback. A ticket is tied to the activity, recording generation, verified
link identities, firmware, capabilities and settings context. It expires unless renewed.
The running-status receipt is valid for at most 10 seconds, and the temporary node override lease lasts
20 seconds without renewal. Neither value changes the independent Scout GPIO transport lease.

A usable node receipt includes the exact plan version, an accepted PLAN acknowledgement, an accepted
START acknowledgement, and a fresh validated `@S` running-status record for the same recording. General
serial traffic, a rising sweep counter or the word Live is not sufficient. A delayed status record that
crosses a recording boundary cannot qualify the next recording.

The node ticket's stage operation expands existing and proposed work. Its commit operation checks current
expanded receipts and requires replacement frequencies for work removed from the final node shares.
Conflicting final node shares are refused. These are internal ownership contracts; external data cannot
grant itself a trusted assignment by supplying an arbitrary status string.

Scout transport recovery uses a fresh verified session. A recovered link must establish new plan receipts
before its presence can reduce USB work again. Recovery does not reset GPS or move its UART. See
[Scout GPIO connection and recovery](../Scout-GPIO-Flow.md).

## Failure and cleanup

Aborted, timed-out, cancelled or unverified requests are not successful ownership receipts. A stale
receipt, changed participant or failed handoff returns the policy to its guarded fallback. USB ordinary
requests cannot resume while their helper lease still has uncertain ownership. Confirmed restoration is
shown only after the existing cleanup receipt allows it.

Fallback is bounded and visible. It does not change the saved Channel priority choice, and does not
repeatedly reacquire a failing adapter during the same activity. Stop and start a new activity to try
sharing again. Other radios and recording sources keep their own lifecycle.

Idle shared participants do not generate fake completed sweeps, empty recording batches or radio errors.
They wait briefly and cancelably so an empty share cannot become a busy loop. GPS and Bluetooth placement,
accepted-record preservation and Stop + save remain independent of the allocation callback.

## Evidence and privacy

The live Hardware screen can show current assignment bands. Exported diagnostics retain bounded phase,
generation and participant counts, not interface names, node identities, frequency lists, SSIDs, addresses,
coordinates or credentials. No scan callback reads historical recordings for this policy.

If the independent-radio inventory is unknown, exported diagnostics retain that uncertainty and omit its
count. They do not present an internal conservative limit as an observed number of radios.

Automated tests exercise allocation, staged handoffs, missing participants, stale and malformed receipts,
activity boundaries, exact request pinning, idle behavior, cleanup and display wording. They cannot prove
radio performance, electrical stability or long-duration Scout reliability on every hardware combination.
Physical acceptance requires repeated start/stop cycles, a long recording, hotplug recovery, GPS continuity
and comparison with Auto using the same receivers and route conditions.
