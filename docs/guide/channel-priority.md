# Channel priority experiment

[Back to the guide](README.md)

**Channel priority** is an optional development feature under **Settings > Scanning**. Its default is
**Auto**, which keeps the existing scan path. **Popular + full sweeps** lets one eligible USB adapter revisit
channels learned from recent local recordings between full sweeps. It is an experiment, not a promise of
faster scans, more unique networks or a particular result against another wardriver.

**Full + popular (2 USB)** is a separate optional policy. It keeps one eligible USB adapter on ordinary full
scans and uses a second for learned-channel revisits with periodic full sweeps. Auto and the original
Popular policy keep their existing behavior. The two-USB policy does not change Scout's bands or assign
exclusive channels to it. See [how the two-USB policy works](#full--popular-with-two-usb-adapters) below.

**Share channels** is a different optional policy. It assigns exact frequency shares to eligible USB radios
and verified local native nodes, including a configured Scout Cap scanner on CardputerZero. It waits for
replacement work to be accepted before reducing an old share. Preparation and handoff can temporarily
overlap; unsupported or wireless receivers keep their existing independent behavior. Saved USB band
choices remain hard limits within the shared plan. It supports zero, one or several USB adapters and does
not require two matching tri-band adapters. See [Share channels](#share-channels) below and
[shared channel assignments](../design/shared-channels.md) for eligibility, status meanings and limits.

## Enable it or return to Auto

1. Stop Wardrive or Recon and wait for saving to finish. The setting is locked during recording, the initial
   GPS wait and scan shutdown.
2. Leave **USB monitor mode**, **Direct scans** and **Radio tuning** Off. Popular priority is unavailable
   while any of those modes is enabled. The two-USB policy has the same requirement. Changing Channel
   priority does not change those settings for you. Share channels has the same requirement.
3. Open **Settings > Scanning > Channel priority** and choose **Popular + full sweeps** or
   **Full + popular (2 USB)**, or **Share channels**.
4. Start Wardrive or Recon. Open **Hardware** to see the selected interface and its actual policy status.
5. To restore the usual behavior, stop and save, then change **Channel priority** back to **Auto**.

For **Popular + full sweeps**, an eligible adapter must be on USB, disconnected from a network, selected for
scanning, and supported by the radio helper. Its selection is stable for that session and prefers a tri-band
adapter when one is available. The built-in Wi-Fi is not selected for this role. Other USB adapters keep their
ordinary path or their explicit band selections. This single-adapter policy leaves Bluetooth, Scout Cap,
its GPS connection, other nodes, ADS-B and LoRa on their existing scan and recording paths.

For **Popular + full sweeps**, with only one eligible USB adapter, that adapter can run the experiment.
With two, only one uses priority
sweeps. This feature does not automatically restrict either adapter to 5 and 6 GHz. If you deliberately
choose an [explicit band subset](wifi-adapters.md#automatic-wi-fi-and-radio-choices), that selection remains
a hard limit for both its priority and full sweeps. The current driver capabilities and regulatory channel
permissions are also respected.

## Share channels

Choose this policy to divide permitted Wi-Fi channels among the receivers that can scan them. It does not
force each receiver to scan a whole band. For example, two USB adapters can both show **5 + 6 GHz** while
their exact channel shares are different. Scout can take part in the same allocation through its existing
CardputerZero top-connector connection, with its own USB socket empty while seated.

Each assignment respects the receiver's actual supported frequencies and its saved band selection. A
dual-band USB adapter can share 2.4 and 5 GHz work with a tri-band adapter, but cannot be assigned 6 GHz.
A USB adapter selected for **5 GHz only** stays within 5 GHz during preparation, sharing and recovery.
Disabled adapters are excluded. The built-in Wi-Fi remains under ordinary NetworkManager control for
scanning and internet access. Fresh matching completions are required before its ordinary coverage can
remove duplicate work from the other receivers.

The policy also works with stock hardware and Scout without USB Wi-Fi. When the built-in 2.4 GHz scan has
fresh completion evidence, Scout can concentrate on the permitted 5 GHz work. Without that evidence,
Scout remains eligible for 2.4 GHz if its saved Wi-Fi bands include it. Stock hardware alone retains its
ordinary scan behavior; selecting Share channels cannot create another radio or add a supported band.

When recent local history supplies usable popular-channel evidence, those frequencies go to an eligible
capable USB adapter instead of Scout or another node. If no USB adapter can scan a particular frequency,
a capable node can cover it. This rule does not omit the remaining channels, and there is no fixed list
claiming that particular 5 GHz channels are universally popular. Without usable history, the normal
capability-based allocation continues. This is different from **Popular + full sweeps**, which revisits a
smaller channel list between full sweeps.

Only verified supported local nodes participate in exact assignments. Wireless, unsupported or unverified
nodes keep their independent behavior and can overlap shared work. The Hardware status distinguishes
shared participants from independent receivers; it must not imply a complete partition across every radio
when that evidence is unavailable.

Removing or reconnecting an adapter changes the plan automatically. Surviving receivers first expand
within their permitted bands, then reduce their shares only after replacement work has fresh matching
receipts. Returning hardware must qualify again; a remembered identity alone is insufficient. Temporary
overlap is expected during this handoff. If no remaining receiver supports a missing frequency, Hardware
shows **Some channels unavailable** and its unassigned count while reachable work continues. A failed
receiver has bounded recovery attempts, so repeated errors cannot create an unlimited reacquisition loop.
Ownership cleanup must finish before retrying or restoring another scan owner.

After a temporary handoff failure, sharing can retry within the same drive once the old ownership is
restored and the connected radios have stabilized. Hardware shows the waiting or retry state, and
Diagnostics retains the reason and attempt count. Up to three whole-plan retries use increasing delays;
they do not reset a faulty radio's own retry limit. Rejected plans, uncertain cleanup or exhausted retries
remain visible instead of repeatedly taking control of the adapters. **Auto restored** means ordinary
scan ownership is restored and that scan path can resume; it is not confirmation that channels are shared. Look for **Channels shared** to confirm
the settled plan, and check any independent-radio or unassigned-channel warning.

Wi-Fi assignment does not partition Bluetooth channels. Scout's saved Bluetooth option, the host Bluetooth
controller, GPS, ADS-B and LoRa retain their existing roles. A Scout C5 link failure does not imply that
the separate GPS connection has failed.

See the [hardware-combination examples](../design/shared-channels.md#hardware-combinations),
[handoff order](../design/shared-channels.md#handoff-order) and
[failure and cleanup behavior](../design/shared-channels.md#failure-and-cleanup) before testing adapter
removal or reconnection. A confirmed assignment means the requested plan was accepted or completed. It
does not mean a receiver continuously listens to every channel, or that all nearby networks were heard.

## Full + popular with two USB adapters

This policy gives the adapters different jobs while retaining overlapping coverage. It does not split all
channels into exclusive shares. One adapter stays on the ordinary full-scan backend. The second uses the
existing Popular scheduler, including its own full sweeps. Additional USB adapters continue their ordinary
scans or explicit band selections.

The pair must meet all of these conditions:

- Both are distinct, eligible USB Wi-Fi adapters with unambiguous identities, usable capabilities and no
  reported block or error. Neither is connected to a network or carrying the default route.
- Both are on Auto. Explicit per-adapter band selections are honored and excluded from automatic pairing.
- The full-scan adapter's permitted frequency set includes the popular adapter's permitted frequency set.
  A dual-band adapter cannot serve as the full-scan partner for a tri-band adapter's 6 GHz work.
- Recent local history can provide a smaller useful frequency set for the popular adapter.
- Both adapters have returned a fresh, confirmed successful ordinary scan in this session. A request being
  accepted, cached results alone or a timeout does not satisfy this condition.

With no eligible pair, including zero or one USB adapter, ordinary scanning continues. **Needs two eligible
USB adapters** means no suitable pair is available; plugging in two arbitrary adapters does not necessarily
meet the conditions above. **Waiting for completed full USB scans** means a pair exists, but its successful
ordinary scans have not yet been confirmed. **No usable history** also keeps ordinary scanning.

Once active, the Hardware card names both roles, for example **Full: wlan1; popular: wlan2**. The role names
identify the current session's interfaces. They are not fixed port assignments or a claim that an interface
number will identify the same adapter after reconnecting. The selected pair stays stable for the session.
An additional adapter does not move a working pair between radios.

The full-scan adapter remains on ordinary scans throughout. Its latest confirmed completion must stay
fresh. If it fails, disappears, changes identity or capabilities, or stops completing scans, the optional
policy retires for that session. The popular adapter returns to ordinary scans only after its ownership
cleanup is confirmed. A pending cleanup is not shown as successful restoration. Reconnecting an adapter
does not repeatedly reacquire it during the same session; stop and start a new session to try the policy
again. This fallback protects the full-scan path, but cannot promise uninterrupted RF reception during a
device or driver failure.

The built-in Wi-Fi retains its existing scan and internet role. Bluetooth retains the selected controller.
Scout Cap retains its configured bands, role, GPIO connection and GPS connection. In particular, seeing
Scout connected or its sweep counter increasing is not sufficient evidence to stop USB scans of 5 GHz.
The policy neither reads the Scout serial port itself nor changes Scout firmware or plans.

Diagnostics and saved Performance show **Mode: Full + popular (2 USB)** and **Full USB scan age**. That
age measures time since the full-scan adapter's last confirmed ordinary scan completion. It is not the age
of a network, proof that every channel received airtime, or proof that all networks were heard. Interface
names remain excluded from exported performance metadata.

The [coordinated scanning design](../design/coordinated-scanning.md) describes these boundaries and what a
complete channel-sharing implementation must check before reducing overlapping scan work. The separate
[Share channels design](../design/shared-channels.md) documents the optional exact-assignment path.

## What full and priority sweeps mean

The first requested sweep is a full sweep of the selected adapter's permitted channels. After a successful
full sweep, the scheduler allows at most two successful priority sweeps before requesting another full sweep.
A full sweep is also due when at least 15 seconds have passed since the last successful full sweep. A failed
full sweep does not reset that timer or count as completed coverage.

The 15-second value is a scheduling threshold, not a guarantee that a full sweep finishes every 15 seconds.
Quartermaster cannot interrupt a scan already running in the driver. A long sweep, a busy device, recovery or
a configured pause can delay the next request. A completed sweep also cannot prove that every network on
those channels was heard.

A priority sweep requests a smaller permitted frequency set, with up to three learned frequencies per band.
For a permitted band with no learned channels, it includes one permitted frequency as a fallback. Full sweeps
continue covering the remaining permitted channels. Neither the priority list nor an adapter's band choice
changes **Wi-Fi bands kept**, signal filters, hidden-network preferences or GPS qualification for upload logs.

If history is missing, stale, unusable for the permitted bands, or would select the whole frequency set anyway,
Quartermaster keeps the existing ordinary scan path. It does not take ownership of an adapter just to repeat
an equivalent sweep. A helper or ownership failure is shown as unavailable; a failed attempt is not displayed
as a successful priority sweep.

Before acquiring an adapter originally on Auto, Quartermaster lets ordinary scans continue while USB
automatic connection protection prepares. Preparation has a 15-second window from the first check; it does
not block an ordinary sweep already running. Once that window expires, popular mode is disabled for the
rest of that Wardrive or Recon session, even if protection becomes ready later. This is a setup
limit, separate from the full-sweep scheduling threshold and the unchanged driver scan timeout.

The first ownership-acquisition or owned-scan failure on an adapter originally on Auto disables popular
mode for the rest of that session. Ordinary scans resume only after the owned state has been restored
successfully. Quartermaster does not repeatedly take the radio away from NetworkManager to retry the
experiment. The status remains unavailable and records why the experiment stopped; saved settings do not
change. A new session can try the requested popular mode again, or select Auto before starting to leave
the experiment off.

An explicit band subset is never widened as recovery. Its existing bounded acquisition/recovery policy
continues to apply, and an unavailable subset reports the failure. If the priority adapter is removed or
its identity or capabilities change, priority is retired for the session. Replugging it, including rapid
re-enumeration, does not restart popular mode or move it to another USB radio. Uncertain cleanup holds
only the affected scanner until restoration is confirmed.

## Where the channel history comes from

The reader uses recent completed local WiGLE CSV recordings, within a seven-day age window. It reads a
bounded sample outside scan callbacks. Repeated rows for the same access-point address and frequency do
not count as new networks for the channel score. Each sampled pair contributes once, using the newest
containing recording's filename date and a three-day half-life. This is recording-level age, not a packet's
timestamp. A larger score means more distinct sampled pairs weighted toward recent recordings; it does not
establish which channels will be busiest on the next route.

History processing is limited to eight files, 4,096 directory entries, 8 MiB per file, 16 MiB in total,
80,000 input rows and a sample of 16,000 distinct address/frequency pairs. The result is an in-memory
frequency-score profile that expires after 24 hours, or when its source becomes too old. It is not written
as another network database and does not upload history. Raw names, addresses and positions are not included
in the profile or the diagnostic export. Existing recordings retain their usual privacy and file-management
behavior. A truncated sample is recorded as such in the performance metadata.

## Read the actual status

**Hardware** adds a Channel priority card only while the experiment is selected. Its title includes the
selected interface when available. **Full sweep** and **Priority sweep** describe an active prepared scanner;
**Waiting**, **No usable history**, **No eligible USB adapter** and **Unavailable** do not claim an active
priority scan. The ordinary adapter card retains all assigned band badges during a priority sweep. Those
badges describe the allowed coverage, not simultaneous reception across every channel.

**No usable history** means the history read finished without a usable recent profile for the permitted
channels. Ordinary scanning continues; the message does not imply that a background reader is still running.

The policy card shows the learned-channel count and age of the last successful full sweep. Before one
succeeds, the age is **Waiting**. **Settings > Diagnostics** and a saved log's **Performance** page also show
the policy state, learned count, full-sweep age, completed full/priority sweep totals and priority passes since
the most recent full sweep. A saved report describes the final sampled state, not a complete channel trace.
Exported reports omit the selected interface and the learned frequency list.

When a failure is available, the card shows its stage and category instead of the learned-channel count.
**Auto restored** means ownership cleanup has been confirmed and ordinary scanning resumed. **Failure**
with **Waiting** does not claim restoration: the affected scanner is still waiting for cleanup. A startup
message saying **Preparing; ordinary scans continue** means no popular-mode ownership has been acquired.

Saved performance metadata and diagnostic exports retain only controlled stage/category codes, such as
`reserve / busy`, `scan / buffers` or `preflight / guard`. Stages distinguish preflight checks,
NetworkManager ownership transfer, helper reservation, scanning, restoration and worker communication.
Categories distinguish reported timeouts, busy or buffer errors, identity or connection changes, protection
or helper failures, NetworkManager errors, permission or I/O errors, invalid messages and unknown failures.
These fields contain no raw driver output, network names, addresses or positions. They describe where the
software reported a failure; they do not establish why a USB device physically disconnected or re-enumerated.

## Coverage and alerts

All returned Wi-Fi observations still enter the existing recording and alert checks. Popular priority does
not disable alert categories or change their thresholds. It can nevertheless delay or miss a rare-channel
network while moving, because a radio cannot hear channels it is not visiting at that moment. Regular full
sweeps reduce that tradeoff but do not remove it.

With Monitor mode Off, ordinary managed scans do not supply the monitor-only management or probe-frame
evidence required by some Wi-Fi detections. Popular priority is not a substitute for Monitor mode, and full
sweep scheduling cannot guarantee every Wi-Fi alert. Bluetooth detections and the separate ADS-B and LoRa
paths are unchanged.

## Compare it on hardware

Start with a saved Auto baseline. Use the same adapters, antennas, power arrangement, GPS criteria and
recording filters for the comparison. Match the route, direction, duration and time of day as closely as
possible. Alternate Auto and Popular runs instead of comparing a single pair on different routes. Record
unique Wi-Fi counts separately from Bluetooth counts and repeated CSV rows.

During each test, check Scout connection, GPS fix, adapter errors and whether the priority card reaches both
full and priority phases. After Stop + save, compare completed sweeps, sweep time, errors, new entries and
GPS gaps in Performance. A higher sweep count alone does not prove better channel coverage or more unique
networks. Return to Auto if reception, stability or relevant alerts get worse. Software tests cover scheduling
and isolation, but physical driver behavior and long mixed-adapter drives still require acceptance.
