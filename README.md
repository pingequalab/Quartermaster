<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/quartermaster-logo-dark.png">
    <img src="assets/brand/quartermaster-logo.png" width="150" alt="Quartermaster logo: a brass spyglass">
  </picture>
</p>

<h1 align="center">Quartermaster</h1>

<p align="center">
  <b>The wardriver for the M5Stack CardputerZero and DIY Raspberry Pi handhelds.</b><br>
  Wi-Fi, Bluetooth, nodes, aircraft and LoRa mesh. Every radio at once.<br>
  Clean WiGLE logs. Automatic uploads. Drive Alerts. Recon.
</p>

<p align="center">
  <a href="https://github.com/valleytechsolutions/Quartermaster/releases/latest"><img src="https://img.shields.io/github/v/release/valleytechsolutions/Quartermaster?color=f5b301&label=CardputerZero" alt="The latest CardputerZero release"></a>
  <a href="https://github.com/valleytechsolutions/Quartermaster/actions/workflows/ci.yml"><img src="https://github.com/valleytechsolutions/Quartermaster/actions/workflows/ci.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-f5b301" alt="GPL-3.0 license"></a>
  <a href="#on-a-cardputerzero"><img src="https://img.shields.io/badge/AppStore-share%20code%20WARD-f5b301" alt="On the CardputerZero AppStore: share code WARD"></a>
  <a href="#on-a-diy-raspberry-pi"><img src="https://img.shields.io/badge/DIY-Raspberry%20Pi-f5b301" alt="The DIY version for a Raspberry Pi with a Waveshare LCD HAT"></a>
</p>

<p align="center">
  <img src="docs/screens/boot.gif" width="320" alt="Boot animation: a black and gold ship drops three sails">
  <img src="docs/screens/wardrive-mesh.png" width="320" alt="Live wardrive: 412 Wi-Fi networks, 187 Bluetooth devices, 23 aircraft and 9 mesh nodes">
</p>

<p align="center">
  <a href="#which-quartermaster-do-i-need">Which one do I need?</a> ·
  <a href="#install">Install</a> ·
  <a href="#on-an-r36max-with-rocknix">R36MAX port</a> ·
  <a href="docs/guide/README.md">User guide</a> ·
  <a href="docs/diy.md">DIY guide</a> ·
  <a href="https://github.com/valleytechsolutions/Quartermaster/wiki">Wiki</a> ·
  <a href="#what-it-does">What it does</a> ·
  <a href="#your-first-wardrive">First wardrive</a> ·
  <a href="#nodes">Nodes</a> ·
  <a href="#aircraft">Aircraft</a> ·
  <a href="#mesh-nodes">Mesh nodes</a> ·
  <a href="#settings">Settings</a>
</p>

Plug in your radios and a GPS, press one key, and drive. Quartermaster finds your hardware by itself and scans on every radio at the same time. It counts each device once and writes logs in exactly the format WiGLE expects. When the Cardputer or Pi is back online, the logs go to WiGLE, WDGWars and Wardrift on their own.

## Which Quartermaster do I need?

This page is for Quartermaster 1.5.12. All three Channel priority choices coordinate eligible radios by capability and selected bands. Auto scans full assigned shares; the popular choices change revisits within those shares. Supported hardware changes trigger bounded reassignment, with brief overlap allowed during handoffs to preserve coverage. Radio tuning uses the same USB scan owner. Internal Wi-Fi, GPS and Bluetooth retain their existing roles, and USB Monitor remains Off by default. This release also improves recovery of verified Scout sessions and saved upload batches after one Upload press. Native wireless coordination requires matching candidate hub and leaf firmware; older nodes remain independent. The separate Pingequa Companion migration remains experimental and does not reproduce the timing-qualified native transport in the standard package. Existing FLOW2 Scout installations are not migrated automatically. Interface language packs and native HackRF reception retain their acceptance limits.

Version 1.5.9 restores automatic Wi-Fi band scanning and removes per-adapter band selection.
USB monitor mode stays Off by default, and upgrades preserve saved settings.
See the [changelog](CHANGELOG.md) for the changes and validation limits.

The screenshots use rendered sample data. Check the [changelog](CHANGELOG.md#1511) for the changes
and the hardware checks that remain open.

Quartermaster runs on the M5Stack CardputerZero and on a Raspberry Pi with a Waveshare LCD HAT, a small screen with a joystick and three buttons. Find your device in the table below, or see the [experimental R36MAX port](#on-an-r36max-with-rocknix) for ROCKNIX.

Each platform has its own package and release, so their version numbers can differ. [Quartermaster 1.5.12 for CardputerZero](https://github.com/valleytechsolutions/Quartermaster/releases/tag/v1.5.12) is the stable application release and keeps the **Latest** badge. The [1.5.12 Waveshare DIY release](https://github.com/valleytechsolutions/Quartermaster/releases/tag/pi-v1.5.12) is marked **Pre-release** while physical image acceptance continues. Scout Cap support is experimental and limited to CardputerZero. Its [hardware guide](docs/Scout-Cap.md) explains the available connection checks, USB node profile and GPIO setup limits.

The **About** screen shows which version you have, and the [changelog](CHANGELOG.md) says what each version brought. About is the last line of **Settings**. In versions before 1.4.0 it is a tile on the menu.

<table>
  <tr>
    <th>CardputerZero</th>
    <th>DIY with the Waveshare 1.44inch LCD HAT</th>
    <th>DIY with the Waveshare 1.3inch LCD HAT</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screens/home.png" width="270" alt="The CardputerZero menu: eight tiles, from Wardrive to Node, with the Biscuit Shop and JCMK logos"></td>
    <td align="center"><img src="docs/screens/diy/128/menu.png" width="200" alt="The DIY menu on the 1.44inch HAT: a list with Wardrive chosen, and 3 radios under it"></td>
    <td align="center"><img src="docs/screens/diy/240/menu.png" width="200" alt="The DIY menu on the 1.3inch HAT: a list with Wardrive chosen, and 3 radios under it"></td>
  </tr>
  <tr><th colspan="3">What you need</th></tr>
  <tr>
    <td>An M5Stack CardputerZero and a GPS</td>
    <td colspan="2">A Raspberry Pi Zero W, Zero 2 W, 3B, 3B+ or 4B with a 40-pin header, one of these two HATs, a microSD card of 8 GB or more, and a USB GPS</td>
  </tr>
  <tr><th colspan="3">Screen</th></tr>
  <tr>
    <td>320×170 pixels, built in</td>
    <td>1.44 inch, 128×128 pixels</td>
    <td>1.3 inch, 240×240 pixels, so more fits on each screen</td>
  </tr>
  <tr><th colspan="3">Controls</th></tr>
  <tr>
    <td>The Cardputer's keyboard</td>
    <td colspan="2">The joystick and the buttons <b>K1</b>, <b>K2</b> and <b>K3</b> on the HAT, or a USB keyboard</td>
  </tr>
  <tr><th colspan="3">How to install</th></tr>
  <tr>
    <td>From the CardputerZero AppStore (share code <b>WARD</b>), or with <a href="#with-one-command">one command</a></td>
    <td colspan="2">Flash the ready SD card image for your HAT with Raspberry Pi Imager, or install the Pi package on a card you already use. See <a href="#on-a-diy-raspberry-pi">On a DIY Raspberry Pi</a>.</td>
  </tr>
  <tr><th colspan="3">What to download</th></tr>
  <tr>
    <td>Nothing with the AppStore. The one command fetches <code>quartermaster.deb</code> by itself.</td>
    <td><code>quartermaster.rpi-imager-manifest</code>. Imager then downloads the image for this HAT, <code>quartermaster-pi-1.5.12-waveshare-1.44inch-lcd-hat.img.xz</code>.</td>
    <td><code>quartermaster.rpi-imager-manifest</code>. Imager then downloads the image for this HAT, <code>quartermaster-pi-1.5.12-waveshare-1.3inch-lcd-hat.img.xz</code>.</td>
  </tr>
  <tr><th colspan="3">Where it comes from</th></tr>
  <tr>
    <td>The AppStore, or <a href="https://github.com/valleytechsolutions/Quartermaster/releases/latest">the GitHub release with the <b>Latest</b> badge</a>. Its tag starts with <code>v</code>. The package is <code>quartermaster</code>.</td>
    <td colspan="2">The <a href="https://github.com/valleytechsolutions/Quartermaster/releases/tag/pi-v1.5.12">Raspberry Pi release pi-v1.5.12</a>. The names of Pi releases end in "for Raspberry Pi", and they never have the <b>Latest</b> badge. The package is <code>quartermaster-pi</code>.</td>
  </tr>
  <tr><th colspan="3">How to update</th></tr>
  <tr>
    <td>In the AppStore app with key <b>7</b>, or with the one command again</td>
    <td colspan="2">Install the new Pi package, or flash the newest image</td>
  </tr>
  <tr><th colspan="3">Radios</th></tr>
  <tr>
    <td>Wi-Fi, Bluetooth, nodes, aircraft with an RTL-SDR stick, and LoRa mesh with the Cap LoRa-1262</td>
    <td colspan="2">Wi-Fi, Bluetooth, nodes, and aircraft with an RTL-SDR stick. There is no LoRa, because the Cap LoRa-1262 only fits the CardputerZero.</td>
  </tr>
  <tr><th colspan="3">GPS</th></tr>
  <tr>
    <td>A USB GPS, gpsd, the Cap LoRa-1262 or a Grove GPS unit</td>
    <td colspan="2">A USB GPS or gpsd</td>
  </tr>
  <tr><th colspan="3">Battery</th></tr>
  <tr>
    <td>Built in. Its level is at the top of every screen.</td>
    <td colspan="2">None of its own. The level shows only when the Pi's power supply reports a battery.</td>
  </tr>
  <tr><th colspan="3">The About screen says</th></tr>
  <tr>
    <td>"for the CardputerZero"</td>
    <td colspan="2">"Raspberry Pi DIY"</td>
  </tr>
  <tr><th colspan="3">Guide to follow</th></tr>
  <tr>
    <td>The <a href="docs/guide/README.md">user guide</a></td>
    <td colspan="2">The <a href="docs/diy.md">DIY guide</a>, and the part <b>On a DIY Raspberry Pi</b> at the end of the user guide pages</td>
  </tr>
  <tr>
    <td colspan="3"><b>The same on all three:</b> the WiGLE logs, uploads to WiGLE, WDGWars and Wardrift, Drive Alerts, Recon, Deep scan and the aircraft viewer.</td>
  </tr>
</table>

Most of this page is the same for both versions. Where it says "the Cardputer", the same goes for a DIY Pi, unless it says otherwise. The keys it names are the CardputerZero's. For the buttons of a DIY Pi, see [DIY Raspberry Pi controls](#diy-raspberry-pi-controls). [How the DIY version differs from the CardputerZero](docs/diy.md#how-the-diy-version-differs-from-the-cardputerzero) in the DIY guide has every difference in one place.

## User guide

New to Quartermaster? The [user guide](docs/guide/README.md) explains everything step by step, in plain words:

- [Optional HackRF One and Pro host tools](docs/guide/hackrf-host-tools.md)

- [Install and update](docs/guide/install.md) · [First start and the GPS](docs/guide/first-start.md) · [The wardrive screen and keys](docs/guide/wardrive.md) · [Settings](docs/guide/settings.md)
- [Languages](docs/guide/languages.md): separate regional packs, English fallback and translation review.
- [Wi-Fi adapters](docs/guide/wifi-adapters.md) · [Power and USB hubs](docs/guide/power.md) · [Getting the most networks](docs/guide/more-networks.md) · [Deep scan](docs/guide/deep-scan.md)
- [Drive performance and diagnostics](docs/guide/performance.md): drive measurements, monitor controls and support export.
- [Channel priority and radio coordination](docs/guide/channel-priority.md): shared assignments, visit modes and coverage limits.
- [Recording durability and recovery](docs/guide/recording-recovery.md): recording protections, interrupted logs and responsive log details.
- [Top-port USB expansion board](docs/guide/top-port-usb.md) · [CardConverter V2 integration work](docs/guide/cardconverter-v2.md) · [BabelFin comparison and bench checks](docs/guide/babelfin.md)
- [PALPack USB scanner and GPIO GPS](docs/guide/palpack.md): opt-in CardputerZero development profile.
- [Drive Alerts and Recon](docs/guide/alerts.md) · [Nodes](docs/guide/nodes.md) · [Biscuit node](docs/guide/biscuit.md) · [JCMK node](docs/guide/jcmk.md) · [Aircraft and LoRa mesh](docs/guide/aircraft-and-lora.md) · [LoRa messaging and SDR checks in 1.5.3](docs/guide/radio-1.5.3.md) · [Uploads](docs/guide/uploads.md) · [Stats](docs/guide/stats.md)
- [Detection sources and confidence](docs/guide/detection-review.md): reviewed signatures, attribution and the limits of vendor evidence.
- [CardputerZero framebuffer startup on Kali](docs/guide/framebuffer-startup.md): the display buffer correction and startup diagnostics.
- [Local recordings without GPS](docs/guide/local-recordings.md): optional summaries and observation rows that stay separate from uploads.
- [Files and logs](docs/guide/files.md) · [Troubleshooting](docs/guide/troubleshooting.md) · [License and credits](docs/guide/license.md)
- [WiGLE stuck on Waiting with a clock error](docs/guide/uploads.md#wigle-clock-error) · [Built-in Bluetooth on Gh0st OS](docs/guide/troubleshooting.md#built-in-bluetooth-on-gh0st-os)

The user guide is written for the CardputerZero. Where the DIY version works differently, a page ends with a part called **On a DIY Raspberry Pi**. To build and install the DIY version, follow the [DIY guide](docs/diy.md).

## Install

Use the installation instructions for your device. See [Which Quartermaster do I need?](#which-quartermaster-do-i-need) for the available builds.

### On a CardputerZero

#### From the CardputerZero AppStore

<p align="center">
  <img src="packaging/icon.png" width="88" alt="The Quartermaster app icon: look for it in the AppStore">
</p>

Quartermaster is on the CardputerZero AppStore. Open the AppStore app on the Cardputer and search for **Quartermaster**, or enter the share code **WARD**.

Updates come through the AppStore app too. It lists the apps with a newer version, and key **7** updates them.

On **Gh0st OS**, [download the CardputerZero app (.deb)](https://github.com/valleytechsolutions/Quartermaster/releases/latest/download/quartermaster.deb) to install it directly on Stable. To use the native Store, press **R** to refresh, then **S** and search for **WARD**. Choose version **1.2.5-1** or later. [Gh0st OS installation instructions](https://github.com/valleytechsolutions/Quartermaster/wiki/CardputerZero-installation#install-on-gh0st-os)

For a fresh or replacement SD card, follow the [CardputerZero flashing and installation guide](https://github.com/valleytechsolutions/Quartermaster/wiki/CardputerZero-installation).

#### With one command

New stable versions reach GitHub first, and the AppStore after its review. To get the newest stable build now, open a terminal on the CardputerZero, or connect to it with SSH, and paste this:

```sh
wget -qO /tmp/quartermaster.deb https://github.com/valleytechsolutions/Quartermaster/releases/latest/download/quartermaster.deb && sudo apt install -y /tmp/quartermaster.deb
```

This command is only for the CardputerZero. It always fetches the CardputerZero package from the release with GitHub's **Latest** badge, so never run it on a Raspberry Pi.

The same command updates it. To remove it: `sudo apt remove quartermaster`. Your logs and settings stay where they are.

#### After you install

Restart the Cardputer once after the first install, then open **Quartermaster** from the launcher. The restart lets Quartermaster reach an RTL-SDR stick and the Cap LoRa-1262. After an update from 1.2.6 or older, restart it once more, so the USB reset permission that came with 1.2.7 applies.

**Settings > Check for updates** tells you when a newer version is out. It only asks the AppStore and GitHub, and never downloads anything.

The AppStore and the one command above use stable CardputerZero builds. If you have an older version than 1.5.12, check **About** and refresh the store if an update has not appeared yet. GitHub's [1.5.12 release](https://github.com/valleytechsolutions/Quartermaster/releases/tag/v1.5.12) also provides the package and its checksum. Older releases may lack features such as **Power guard**, **Stop, don't save** or the aircraft viewer.

### On a DIY Raspberry Pi

The DIY version is not in the AppStore, and the one command above is not for it. It comes from the Raspberry Pi releases on GitHub. Their tags start with `pi-v`, their names end in "for Raspberry Pi", and they never have the **Latest** badge. Quartermaster 1.5.12 for the Pi is in the release called [Quartermaster 1.5.12 DIY for Raspberry Pi](https://github.com/valleytechsolutions/Quartermaster/releases/tag/pi-v1.5.12). A new Pi release is marked **Pre-release** until it has been tested.

It runs on a Raspberry Pi with one of the two Waveshare LCD HATs that Raspyjack uses. The easiest way is a ready SD card image for your HAT. The Pi then starts straight into Quartermaster, and you do not need to type any commands.

1. Install the newest [Raspberry Pi Imager](https://www.raspberrypi.com/software/) on your computer.
2. Download [quartermaster.rpi-imager-manifest](https://github.com/valleytechsolutions/Quartermaster/releases/download/pi-v1.5.12/quartermaster.rpi-imager-manifest) and open it. Imager starts with the Quartermaster images in its list.
3. Choose your Pi model, then **Quartermaster 1.5.12**, then the image for your HAT: **Quartermaster 1.5.12 for the Waveshare 1.44inch LCD HAT (128×128)** or **Quartermaster 1.5.12 for the Waveshare 1.3inch LCD HAT (240×240)**.
4. Choose your microSD card, 8 GB or more. Go through Imager's set-up pages. Give it your Wi-Fi network, and choose your capital city on **Localisation**. A Zero W, Zero 2 W or 3B can only join a 2.4 GHz network. Then write the card.
5. With the Pi off, put the HAT on the 40-pin header and plug in the GPS. On a Zero, plug the GPS into the port marked **USB** and the power into **PWR IN**.
6. Put the card in the Pi and switch it on. The first start takes a few minutes, and the Pi may restart once. Then the Quartermaster menu shows on the HAT.

The [DIY guide](docs/diy.md#easiest-way-flash-a-ready-image) has every step in more detail, and what to do when the file does not open Imager.

**Log in.** The images log in as user `pi` with password `pi`, and SSH is on. From a computer on the same network, type `ssh pi@quartermaster.local`. Change the password right away: log in, type `passwd` and follow the prompts. A user set in Raspberry Pi Imager replaces this login.

**The image files.** The release also has both images as files, each named after its HAT. You need them only to write a card without the Imager list:

| Your HAT | Its image file |
| --- | --- |
| Waveshare 1.44inch LCD HAT (128×128) | `quartermaster-pi-1.5.12-waveshare-1.44inch-lcd-hat.img.xz` |
| Waveshare 1.3inch LCD HAT (240×240) | `quartermaster-pi-1.5.12-waveshare-1.3inch-lcd-hat.img.xz` |

A card written from one of these files has no Wi-Fi network and no Wi-Fi country, because Imager shows no set-up pages for a file you choose yourself. **Flashing an image file yourself** under [Good to know](docs/diy.md#good-to-know) in the DIY guide shows how to add them.

If you wrote the image for the other HAT, you do not need to write the card again. **Wrong HAT?** under [Good to know](docs/diy.md#good-to-know) in the DIY guide shows how to fix it.

**On a card you already use,** install the Pi package `quartermaster-pi` instead, as [Assemble and install manually](docs/diy.md#assemble-and-install-manually) shows.

**Updating.** Install the new Pi package, as **Updating** under [Good to know](docs/diy.md#good-to-know) in the DIY guide shows, or flash the newest image. **Settings > Check for updates** asks GitHub for a newer Pi release, and never downloads anything.

**Before you flash a card again,** copy four folders to your computer, because flashing erases the card. They are `~/quartermaster/logs` with your saved drives, `~/quartermaster/recon` with your Recon and Drive Alert logs, `~/quartermaster/aircraft` with your aircraft captures and `~/quartermaster/listen` with your Listen recordings. **Flashing the newest image** under [Good to know](docs/diy.md#good-to-know) in the DIY guide shows how to copy them, also from a card made with an image older than 1.2.9. Your settings and upload keys are erased too, so set them again after flashing.

To remove the DIY version: `sudo apt remove quartermaster-pi`. Your logs and settings stay where they are.

### On an R36MAX with ROCKNIX

The experimental port was tested on the **RK3326 aarch64 EE-clone build** `ROCKNIX-RK3326.aarch64-20261201-b.img.gz` from ROCKNIX release **20261202**, with **Linux 7.1.2** and **Python 3.14**. Start with a ROCKNIX microSD card that already boots on your R36MAX. Our test unit needed board-specific boot and display configuration. [ROCKNIX 20261202 release](https://releases.rocknix.org/?release_id=465731174) · [ROCKNIX R36MAX setup](https://rocknix.org/devices/unbranded/EE-clones/#installation)

1. Download `quartermaster-r36max.zip` under **Assets** on the [R36MAX 1.5.12 release](https://github.com/valleytechsolutions/Quartermaster/releases/tag/r36max-v1.5.12). The release includes `SHA256SUMS` for verifying the ZIP. This port remains an experimental prerelease.
2. Extract `quartermaster-r36max.zip`. Copy `Quartermaster.sh` and the `quartermaster-r36max` folder side by side into the ROCKNIX Ports directory, usually `/storage/roms/ports/`.
3. Open **Ports → Quartermaster**. If it is missing, refresh the game lists in EmulationStation.

For a development build, download the **quartermaster-r36max** artifact from a successful [Tests workflow run](https://github.com/valleytechsolutions/Quartermaster/actions/workflows/ci.yml). To build locally, supply Pillow, pyserial, and PySDL2 wheels that match your handheld's Python and architecture. Include PyUSB for direct USB GPS access and `dbus-python` for Bluetooth scanning if your ROCKNIX install lacks the binding. The launcher uses ROCKNIX's SDL2 library.

```sh
python3 tools/build_r36max.py --wheels /path/to/rocknix-wheels
```

The local build writes `quartermaster-r36max.zip` under `build/`.

## What it does

Both versions do all of this, except LoRa mesh and a GPS on the Cap LoRa-1262 or the Grove port, which need the CardputerZero.

**Radios**

- **Every supported Wi-Fi adapter at once.** Built-in and any [supported USB adapter](#wi-fi-adapters), single, dual or tri-band, across 2.4, 5 and 6 GHz. On any USB port, through a hub or not. Plug one in or pull one out in the middle of a wardrive and it joins or leaves.
- **Each sweep is read the moment it ends.** Linux tells Quartermaster when a radio has finished a sweep. Quartermaster then reads what it heard and asks for the next sweep, as soon as NetworkManager allows. Everything heard in between goes into the log. See [Getting the most networks](docs/guide/more-networks.md#how-fast-an-adapter-scans).
- **Bluetooth beside it.** The built-in radio logs Bluetooth LE and classic devices in every wardrive.
- **No adapter needed.** The built-in Wi-Fi radio, Bluetooth and a GPS make a full wardriver.
- **Nodes.** Small ESP32-C5, C3, C6 and S3 boards scan Wi-Fi beside your adapters. Quartermaster shares the channels out between them.
- **Wireless nodes.** One node stays plugged in as a hub. Up to 17 more run on a battery and send what they hear to it by radio, through each other when the hub is out of reach.
- **A 6 GHz node for a Biscuit or a Dual Band Wardriver.** With a 6 GHz USB adapter, Quartermaster can be the 6 GHz node of a Biscuit, Biscuit Pro or Biscuit Ultra, which it joins as a Pager node, as the Biscuit Pager node by GSHD and CodeHedge does. It can also be the 6 GHz node of JustCallMeKoko's ESP32 Dual Band Wardriver in Core mode, which it joins as an external 6 GHz node, as his Pager node does. Both are on the **Node** tile of the menu. See [Biscuit node](docs/guide/biscuit.md) and [JCMK node](docs/guide/jcmk.md).
- **Aircraft.** Plug in an RTL-SDR stick and the aircraft around you are logged. The aircraft viewer lists them live, shows the route each one flew and saves captures.
- **LoRa mesh.** On the CardputerZero, fit the Cap LoRa-1262 and the Meshtastic and MeshCore nodes around you are logged. A wardrive only listens. Outside one you can read the public chat and, once you turn sending on, send a public message.
- **GPS from anything.** A USB receiver or gpsd, and on the CardputerZero also the Cap LoRa-1262 or a Grove GPS unit, found by itself.

**Logs and uploads**

- **The closest and the furthest sighting.** Each device is logged once at its strongest and once at its weakest sighting, with exact positions. No pile of repeats.
- **Logs WiGLE accepts.** WigleWifi-1.6 CSV, written only with a fresh GPS fix and a real clock, split into files every upload site takes.
- **Uploads by themselves.** Wi-Fi and Bluetooth go to WiGLE, WDGWars and Wardrift. Aircraft and mesh nodes go to WDGWars and Wardrift. Every log shows what each site did with it.
- **Keys from your phone.** Scan a QR code, enter the PIN, paste your keys. Or type them on the keyboard, and test each one from the device.
- **Your stats.** The **Stats** tile shows your own numbers and ranks on WiGLE, WDGWars and Wardrift, with a full page for each site. See [Stats](#stats).

**And more**

- **Drive Alerts.** While you wardrive, a banner and a tone warn you about Flock cameras, Axon body cams, Meta glasses and any other kind you pick, from what the wardrive already hears. Each kind can have its own tone, out of 22, such as a siren for body cameras and a crow caw for Flock cameras. See [Drive Alerts](#drive-alerts).
- **Recon.** A separate mode that watches for ALPR and Flock cameras, body cameras, doorbell and security cameras, Meta glasses, trackers such as AirTag, Samsung SmartTag, Google Find Hub tags and Tile, Remote ID drones and more. It grades the evidence, warns you, tells you if a device seems to follow you, and has a fox hunt to walk it down: pick a device and every radio listens for it alone, with a heat scale from Very cold to Holy moly! and beeps that come faster as you close in.
- **One job at a time.** Recon and a wardrive never run together, so every radio does one job well. Drive Alerts use no radio of their own.
- **Four themes.** Dark, the classic black and gold, and Light, BWM and WDGWars. See [Themes](#themes).
- **System alerts.** A banner warns you if storage runs low, becomes read-only or fails to save data. It also tells you when a GPS fix is lost or restored. Choose which warnings play a sound in **Settings > System alerts**. See [Recording warnings](docs/guide/wardrive.md#recording-warnings).
- **The battery in view.** The level is at the top of every screen, with a notice at 20 % and at 10 %. At 5 % or less off the charger, the CardputerZero sounds a loud alarm, shows a warning and immediately saves and stops the wardrive. A DIY Pi with a battery gauge keeps recording and saves more often. At 3 %, Quartermaster closes to let the system switch off safely. See [Battery](docs/guide/first-start.md#battery).

<table>
  <tr>
    <td><img src="docs/screens/hardware-mesh.png" width="270" alt="The Hardware screen with the RTL-SDR stick, the Cap LoRa-1262, a GPS and Bluetooth"></td>
    <td><img src="docs/screens/nodes.png" width="270" alt="Nodes: a new node found and one scanning"></td>
    <td><img src="docs/screens/recon.png" width="270" alt="Recon with four flagged devices"></td>
  </tr>
  <tr>
    <td align="center">Every radio on one screen</td>
    <td align="center">Nodes</td>
    <td align="center">Recon</td>
  </tr>
</table>

## Plug in and go

Quartermaster looks for your hardware by itself, on both versions. A DIY Pi works the same way, except for the Cap LoRa-1262 and the Grove port, which only the CardputerZero has. There is nothing to set up for these:

- **Wi-Fi adapters.** The built-in radio and every [supported USB adapter](#wi-fi-adapters) scan. Plug one in or pull one out during a wardrive and it joins or leaves within seconds.
- **Bluetooth.** The Cardputer's own radio scans in every wardrive. If Bluetooth is not ready yet, Quartermaster tries again every few seconds.
- **GPS.** A USB GPS, the GPS on the Cap LoRa-1262, a Grove GPS unit or gpsd. Quartermaster tries each one and powers the cap and the Grove port only when it needs them. Plug a GPS in at any time, also during a wardrive.
- **Aircraft.** Plug in an RTL-SDR stick, before or during a wardrive, and Quartermaster listens for aircraft.
- **Mesh nodes.** Fit the Cap LoRa-1262 before you switch on, and every wardrive listens for Meshtastic and MeshCore nodes.

For aircraft and mesh nodes, restart the Cardputer once after the first install. A ready Pi image needs no restart for this.

These still need a press:

- **Starting a wardrive.** Press **W**, then **OK** to stop it. On a DIY Pi, choose **Wardrive** and press **OK**.
- **Nodes.** Flash the board in **Node > Flash a node**, and press **OK** when it is back as a node to add it. A board that already runs the node firmware is added with **OK** in **Node > My nodes**. Wireless nodes are added there too. See [Nodes](#nodes).
- **Upload keys.** Enter them once. See [Upload keys](#upload-keys).
- **Country.** Set it once if you use nodes or the Cap LoRa-1262. With the cap, the first wardrive asks.

## Your first wardrive

1. Plug in your GPS, and any Wi-Fi adapters you have.
2. Open Quartermaster and, when the menu shows, press **H**. Every adapter is listed with its bands, and the GPS line turns green when it has a fix.
3. Press **Esc** to go back to the menu, then **W**. Until the GPS has a fix, the screen says **Waiting for GPS fix**. Once it has one, the three counters show Wi-Fi networks, Bluetooth devices and rows logged.
4. Press **OK**, and **OK** again to confirm. The wardrive stops, the log is saved and, if you have added keys, sent. To end a test drive and keep nothing, choose **Stop, don't save** instead and confirm once more.

**On a DIY Pi,** use the joystick and the buttons. Choose **Hardware** and press **OK**. It shows one device at a time, so move the joystick up or down to the GPS to see if it has a fix. Press **K2** to go back, then choose **Wardrive** and press **OK**. To stop, press **OK**. The stop question shows one choice at a time, and **Stop + save** is chosen first, so **OK** again saves the drive. Move the joystick right for **Stop, don't save**. [The wardrive screen on a Pi](docs/guide/wardrive.md#on-a-diy-raspberry-pi) has more.

### Waiting for a GPS fix

You can start a wardrive at any time, even before the GPS has a fix. Until the first fix that meets **GPS accuracy needed**, the wardrive waits:

- The radios start, so they are ready, but nothing is counted or logged and no log file is made. The aircraft and mesh logs wait too.
- The screen says **Waiting for GPS fix**, with the GPS it is using and how many satellites it sees. With no GPS found, it tells you what to plug in. On the CardputerZero, the status bar shows **GPS WAIT** instead of the timer.
- Drive Alerts already work, as they are there to warn you. Alerts are not part of the wardrive's counts or its log.

At the first fix, the timer starts at 00:00:00, the counters start from zero and the log opens. Devices heard while waiting are logged as soon as they are heard again.

If the fix is lost later in the drive, logging pauses and the screen says so, but the timer keeps running and the counters keep what they have. Stopping before any fix saves nothing: the summary says **Nothing: GPS never had a fix**.

<p align="center">
  <img src="docs/screens/wardrive-waiting.png" width="320" alt="A wardrive waiting for its first GPS fix">
</p>

## Screens

### CardputerZero

<table>
  <tr>
    <td><img src="docs/screens/home.png" width="270" alt="Menu"></td>
    <td><img src="docs/screens/wardrive.png" width="270" alt="Wardrive"></td>
    <td><img src="docs/screens/summary.png" width="270" alt="Wardrive summary"></td>
  </tr>
  <tr>
    <td align="center">Menu</td>
    <td align="center">Wardrive</td>
    <td align="center">Summary</td>
  </tr>
  <tr>
    <td><img src="docs/screens/hardware.png" width="270" alt="Hardware"></td>
    <td><img src="docs/screens/logs.png" width="270" alt="Logs"></td>
    <td><img src="docs/screens/uploads.png" width="270" alt="The upload sites of Logs"></td>
  </tr>
  <tr>
    <td align="center">Hardware</td>
    <td align="center">Logs, with a dot per upload site</td>
    <td align="center">Logs &gt; Sites</td>
  </tr>
  <tr>
    <td><img src="docs/screens/phone-setup.png" width="270" alt="Phone setup"></td>
    <td><img src="docs/screens/keys.png" width="270" alt="Keys"></td>
    <td><img src="docs/screens/settings.png" width="270" alt="Settings"></td>
  </tr>
  <tr>
    <td align="center">Phone setup</td>
    <td align="center">Keys</td>
    <td align="center">Settings</td>
  </tr>
  <tr>
    <td><img src="docs/screens/recon.png" width="270" alt="Recon"></td>
    <td><img src="docs/screens/recon-detail.png" width="270" alt="Recon device details"></td>
    <td><img src="docs/screens/recon-finder.png" width="270" alt="Recon signal finder"></td>
  </tr>
  <tr>
    <td align="center">Recon</td>
    <td align="center">Device details</td>
    <td align="center">Signal finder</td>
  </tr>
  <tr>
    <td><img src="docs/screens/fox-hunt-0.png" width="270" alt="Fox hunt of a Flock camera at VERY COLD, with snow falling behind the words"></td>
    <td><img src="docs/screens/fox-hunt-3.png" width="270" alt="Fox hunt at WARMER, with a sun, the gauge at 47 percent and the heat scale lit up to WARMER"></td>
    <td><img src="docs/screens/fox-hunt-6.png" width="270" alt="Fox hunt at HOLY MOLY!, with flames, a flashing frame and the whole heat scale lit"></td>
  </tr>
  <tr>
    <td align="center">Fox hunt: very cold</td>
    <td align="center">Warmer</td>
    <td align="center">Holy moly!</td>
  </tr>
  <tr>
    <td><img src="docs/screens/node-menu.png" width="270" alt="The Node menu: My nodes, Flash a node, Biscuit node and JCMK node"></td>
    <td><img src="docs/screens/biscuit.png" width="270" alt="Biscuit Node before the node is started"></td>
    <td><img src="docs/screens/biscuit-node.png" width="270" alt="Biscuit Node while it scans 6 GHz for a Biscuit Pro"></td>
  </tr>
  <tr>
    <td align="center">The Node menu</td>
    <td align="center">Biscuit Node</td>
    <td align="center">Biscuit Node, scanning 6 GHz</td>
  </tr>
  <tr>
    <td><img src="docs/screens/jcmk-pairing.png" width="270" alt="JCMK Node listing two Dual Band Wardriver cores to pick from"></td>
    <td><img src="docs/screens/jcmk-node.png" width="270" alt="JCMK Node while it scans 6 GHz for a Dual Band Wardriver core"></td>
    <td><img src="docs/screens/settings-theme.png" width="270" alt="Settings on the Theme setting"></td>
  </tr>
  <tr>
    <td align="center">JCMK Node, picking a core</td>
    <td align="center">JCMK Node, scanning 6 GHz</td>
    <td align="center">The Theme setting</td>
  </tr>
  <tr>
    <td><img src="docs/screens/stats.png" width="270" alt="Stats, the first page: WiGLE, WDGWars and Wardrift, each with its main number and how much it grew this week"></td>
    <td><img src="docs/screens/stats-wigle.png" width="270" alt="Stats, the WiGLE page: 48,211 Wi-Fi networks, the world and month ranks, this month against last month and six more numbers"></td>
    <td><img src="docs/screens/stats-wardrift.png" width="270" alt="Stats, the Wardrift page: 41,077 networks, level 17, 640 exp to go to level 18 and six more numbers"></td>
  </tr>
  <tr>
    <td align="center">Stats, all three sites</td>
    <td align="center">Stats, the WiGLE page</td>
    <td align="center">Stats, the Wardrift page</td>
  </tr>
</table>

### DIY Raspberry Pi

The DIY version has its own layout for the small square screens. In each pair below, the top picture is the Waveshare 1.44inch LCD HAT (128×128) and the one under it the Waveshare 1.3inch LCD HAT (240×240). The 1.3inch HAT has more pixels, so more fits on it. [Screens](docs/diy.md#screens) in the DIY guide shows the main DIY screens and what each one does.

<table>
  <tr>
    <th>1.44inch<br>HAT</th>
    <td><img src="docs/screens/diy/128/menu.png" width="210" alt="The menu on the 1.44inch HAT: a list with Wardrive chosen, and 3 radios under it"></td>
    <td><img src="docs/screens/diy/128/wardrive.png" width="210" alt="A wardrive on the 1.44inch HAT: 26 minutes, GPS fix, 412 Wi-Fi networks, 187 Bluetooth devices and 1,677 rows"></td>
    <td><img src="docs/screens/diy/128/stop.png" width="210" alt="The stop question on the 1.44inch HAT on Stop + save: the log is saved and sent to your upload sites"></td>
  </tr>
  <tr>
    <th>1.3inch<br>HAT</th>
    <td><img src="docs/screens/diy/240/menu.png" width="210" alt="The menu on the 1.3inch HAT: a list with Wardrive chosen, and 3 radios under it"></td>
    <td><img src="docs/screens/diy/240/wardrive.png" width="210" alt="A wardrive on the 1.3inch HAT: the same counts, with the devices heard last under them"></td>
    <td><img src="docs/screens/diy/240/stop.png" width="210" alt="The stop question on the 1.3inch HAT on Stop + save: the log is saved and sent to your upload sites"></td>
  </tr>
  <tr>
    <td></td>
    <td align="center">The menu, with how many radios will scan</td>
    <td align="center">A wardrive with a GPS fix</td>
    <td align="center"><b>OK</b> asks first, with <b>Stop + save</b> chosen</td>
  </tr>
  <tr>
    <th>1.44inch<br>HAT</th>
    <td><img src="docs/screens/diy/128/actions.png" width="210" alt="The K3 list during a wardrive on the 1.44inch HAT: Filter: All, Alerts and Pan details"></td>
    <td><img src="docs/screens/diy/128/keyboard.png" width="210" alt="The keyboard on the screen of the 1.44inch HAT in the WiGLE API name box: the key shows as dots and the letter a is picked"></td>
    <td><img src="docs/screens/diy/128/alert.png" width="210" alt="A wardrive on the 1.44inch HAT with a Drive Alert for a Flock camera in a box at the bottom"></td>
  </tr>
  <tr>
    <th>1.3inch<br>HAT</th>
    <td><img src="docs/screens/diy/240/actions.png" width="210" alt="The K3 list during a wardrive on the 1.3inch HAT: Filter: All, Alerts and Pan details"></td>
    <td><img src="docs/screens/diy/240/keyboard.png" width="210" alt="The keyboard on the screen of the 1.3inch HAT in the WiGLE API name box: the key shows as dots and the letter a is picked"></td>
    <td><img src="docs/screens/diy/240/alert.png" width="210" alt="A wardrive on the 1.3inch HAT with a Drive Alert for a Flock camera in a box at the bottom"></td>
  </tr>
  <tr>
    <td></td>
    <td align="center">Tap <b>K3</b> for Home. Hold it for actions</td>
    <td align="center">Hold <b>K3</b> in a text box for the keyboard</td>
    <td align="center">A Drive Alert for a Flock camera</td>
  </tr>
  <tr>
    <th>1.44inch<br>HAT</th>
    <td><img src="docs/screens/diy/128/hardware.png" width="210" alt="The Hardware screen on the 1.44inch HAT on its GPS card, 4 of 5: a CP210x USB GPS with a fix and 14 satellites"></td>
    <td><img src="docs/screens/diy/128/aircraft.png" width="210" alt="The aircraft viewer on the 1.44inch HAT: QTM412 chosen, at 7,100 ft and 262 kt, 8.0 km east, heard 2 seconds ago"></td>
    <td><img src="docs/screens/diy/128/recon.png" width="210" alt="Recon on the 1.44inch HAT with four flagged devices, shown as the left part of the CardputerZero screen"></td>
  </tr>
  <tr>
    <th>1.3inch<br>HAT</th>
    <td><img src="docs/screens/diy/240/hardware.png" width="210" alt="The Hardware screen on the 1.3inch HAT on its GPS card, 4 of 5: a CP210x USB GPS with a fix and 14 satellites"></td>
    <td><img src="docs/screens/diy/240/aircraft.png" width="210" alt="The aircraft viewer on the 1.3inch HAT: QTM412 chosen, at 7,100 ft and 262 kt, 8.0 km east, heard 2 seconds ago"></td>
    <td><img src="docs/screens/diy/240/recon.png" width="210" alt="Recon on the 1.3inch HAT with four flagged devices, shown as the left part of the CardputerZero screen"></td>
  </tr>
  <tr>
    <td></td>
    <td align="center">Hardware, one device at a time</td>
    <td align="center">The aircraft viewer</td>
    <td align="center">Recon in the CardputerZero layout. <b>Pan details</b> shows the rest.</td>
  </tr>
  <tr>
    <th>1.44inch<br>HAT</th>
    <td><img src="docs/screens/diy/128/stats.png" width="210" alt="Stats on the 1.44inch HAT, the first page: WiGLE, WDGWars and Wardrift with their main numbers"></td>
    <td><img src="docs/screens/diy/128/stats-wigle.png" width="210" alt="Stats on the 1.44inch HAT, the WiGLE page: 48,211 Wi-Fi networks, then the ranks in a list to scroll"></td>
    <td><img src="docs/screens/diy/128/stats-wardrift.png" width="210" alt="Stats on the 1.44inch HAT, the Wardrift page: 41,077 networks, then the class, the faction and the next level"></td>
  </tr>
  <tr>
    <th>1.3inch<br>HAT</th>
    <td><img src="docs/screens/diy/240/stats.png" width="210" alt="Stats on the 1.3inch HAT, the first page: the three sites with their main numbers and how much each grew this week"></td>
    <td><img src="docs/screens/diy/240/stats-wigle.png" width="210" alt="Stats on the 1.3inch HAT, the WiGLE page: 48,211 Wi-Fi networks, the ranks, this month against last month and more numbers"></td>
    <td><img src="docs/screens/diy/240/stats-wardrift.png" width="210" alt="Stats on the 1.3inch HAT, the Wardrift page: 41,077 networks, the class, the faction, the next level and more numbers"></td>
  </tr>
  <tr>
    <td></td>
    <td align="center">Stats, all three sites</td>
    <td align="center">Stats, the WiGLE page</td>
    <td align="center">Stats, the Wardrift page</td>
  </tr>
</table>

## Upload keys

Each site gives you a key on its own website. Uploads never need your password. Only [Stats](#stats) asks for one, once, to sign in to your Wardrift account. The password is never saved.

| Site | Where to find the key |
| --- | --- |
| [WiGLE](https://wigle.net) | Account page, then **Show My Token**. You need both the API Name and the API Token. |
| [WDGWars](https://wdgwars.pl) | Profile, then **Generate API key**. |
| [Wardrift](https://wardrift.net) | Dashboard, then **API Keys**. |

**Where the keys are.** **Keys** is in **Settings**, the line above **About**. From the menu, press **S**, move up twice and press **OK**. On a DIY Pi, open **Settings**, move the joystick up twice and press **OK**. In versions before 1.4.17, Keys is a tile on the menu, with the key **K**.

**From your phone or PC (easiest).** Open **Settings > Keys** and press **OK** on the first row. On a DIY Pi, that row is **Phone / PC setup**. Scan the QR code, or open the address on the screen in a browser, and enter the PIN. On a DIY Pi, the screen shows the QR code and the PIN. To see the address, hold **K3** and choose **Address and PIN**. Paste your keys and press **Save keys**. The page also lets you download logs and paste a list of networks to leave out. It only exists while that screen is open, on your own network, and it never shows a saved key in full, only its last four characters.

**On the Cardputer.** Open **Settings > Keys**, pick a key, press **OK** and type it. Press **T** to test it. A symbol is typed with **Sym** and the key it is printed on, or picked from the list that **Tab** opens.

**On a DIY Pi.** Open **Settings > Keys**, move to a key and press **OK**. Hold **K3** for the keyboard on the screen, or type on a USB keyboard. In the list of keys, **K3** on a key also offers **Test** and **Remove**.

Use any one site, or all three. Keys are stored on the device in a file that only the account running Quartermaster can read.

## Stats

The **Stats** tile, **T** on the menu, shows your own numbers and ranks on WiGLE, WDGWars and Wardrift. It has four pages. The first has all three sites, each with its main number and how much it grew this week. **Z** and **C**, or the left and right arrows, go through one full page per site: its logo, who you are there, the main number, your ranks, the bar that matters most on that site and six more numbers.

<table>
  <tr>
    <td><img src="docs/screens/stats.png" width="270" alt="Stats, the first page: WiGLE with 48,211 Wi-Fi networks, WDGWars with 39,174 found and Wardrift with 41,077 networks"></td>
    <td><img src="docs/screens/stats-wdgwars.png" width="270" alt="Stats, the WDGWars page: 39,174 found, the gang, the badges, the new access points of today and six more numbers"></td>
    <td><img src="docs/screens/stats-sign-in.png" width="270" alt="Stats, the Wardrift page before you sign in, with the button Press OK to sign in"></td>
  </tr>
  <tr>
    <td align="center">All three sites</td>
    <td align="center">The WDGWars page</td>
    <td align="center">Wardrift asks you to sign in once</td>
  </tr>
</table>

- **WiGLE and WDGWars** answer with the keys you already use for uploads. There is nothing more to set up.
- **Wardrift** asks you to sign in once with your Wardrift account, because its upload key cannot read stats. Press **OK** on the Wardrift page. Your password goes to Wardrift only and is never saved. **D** on that page signs out and erases the sign-in.
- **R** asks the sites again. The sites are asked only while Stats is open: WiGLE every 3 hours, the other two every 30 minutes, and **R** at most once a minute for each site.
- **Without internet,** the last numbers stay on the screen, with how old they are.
- **The logos.** The Wardrift logo comes with Quartermaster. The WiGLE and WDGWars logos are read from the two sites, each the first time that site sends your stats, and are then kept on the device. Until then, a badge with the first two letters of the site stands in, as in these pictures. A site you have no key for is never asked, so it keeps its badge, and so does a site that is busy or does not accept your key.

On a DIY Pi, choose **Stats** in the menu. The joystick goes left and right through the pages, and up and down through the numbers of a site. **K3** offers **Refresh** and, on the Wardrift page, **Sign out**. [Stats](docs/guide/stats.md) in the user guide explains every number.

## Hardware

This list is for the CardputerZero. A DIY Pi uses USB Wi-Fi adapters, a USB GPS or gpsd, its own Bluetooth, nodes and an RTL-SDR stick in the same way, but it cannot use the Cap LoRa-1262 or a Grove GPS. [Parts](docs/diy.md#parts) in the DIY guide lists what a DIY Pi needs.

- **Wi-Fi adapters:** USB adapters with a driver in the CardputerZero's Linux kernel. See [Wi-Fi adapters](#wi-fi-adapters) for which ones.
- **GPS:** any USB receiver that sends NMEA (u-blox, Quectel LC29H and others), the Cap LoRa-1262, a Grove GPS unit, or gpsd.
- **Bluetooth:** the built-in radio.
- **Nodes:** ESP32-C5, C3, C6 or S3 boards running the Quartermaster Node firmware. See [Nodes](#nodes).
- **Aircraft:** an RTL-SDR stick (RTL2832U). See [Aircraft](#aircraft).
- **Mesh nodes:** the M5Stack Cap LoRa-1262 (SX1262). See [Mesh nodes](#mesh-nodes).

Recommended:

- **Wi-Fi:** the [AC1200 USB-C WiFi Card](https://hackergadgets.com/products/ac1200-usb-c-wifi-card) from HackerGadgets, a tri-band MT7921AU adapter for 2.4, 5 and 6 GHz with a USB-C connector.
- **Other Wi-Fi adapters that need nothing set up:** any MT7921AU adapter, the TP-Link Archer T2U or T3U, the TP-Link Archer TX10UB Nano, and RTL8811CU nano adapters.
- **GPS:** the Dual Band GNSS USB Dongle from [AWOK Dynamics](https://awokdynamics.com).

Tested on a CardputerZero with an ALFA AWUS036AXM and the HackerGadgets AC1200 scanning together, and an LC29H USB GPS.

### Wi-Fi adapters

The table below is for the CardputerZero. On a DIY Pi, the Linux of Raspberry Pi OS decides which chips work, as [Wi-Fi adapters on a Pi](docs/guide/wifi-adapters.md#on-a-diy-raspberry-pi) explains.

For ordinary Wi-Fi scans, Quartermaster uses the wireless interfaces Linux brings up. Check the adapter's USB ID, the driver in the installed kernel, and its firmware. Different revisions sold under the same name can use different chips.

| Chip | Example adapters | Works? |
|---|---|---|
| MediaTek MT7921AU | ALFA AWUS036AXM / AXML, Netgear A8000, Panda PAU0F, COMFAST CF-952AX | Yes, 2.4, 5 and 6 GHz |
| MediaTek MT7925U | Netgear A9000 | Yes |
| MediaTek MT7612U, MT7610U, MT7601U | ALFA AWUS036ACM, Netgear A6210, TP-Link Archer T2UH, ALFA AWUS036ACHM | Yes, with firmware-misc-nonfree |
| Realtek RTL8812AU, RTL8811AU / 8821AU | ALFA AWUS036ACH, TP-Link Archer T2U / T2U Nano / T4U, Netgear A6100 | Yes |
| Realtek RTL8814AU | ALFA AWUS1900, Netgear A7000, ASUS USB-AC68 | Yes, with enough power |
| Realtek RTL8812BU / 8822BU, RTL8822CU | TP-Link Archer T3U / T3U Plus, Netgear A6150 | Yes |
| Realtek RTL8811CU / 8821CU, RTL8723DU | Most "AC600" and "AC650" nano adapters | Yes |
| Realtek RTL8851BU, RTL8832BU / RTL8852BU | TP-Link Archer TX10UB Nano, TX20U, ALFA AWUS036AXER | Driver available for listed USB IDs. The stock 6.18.39 CardputerZero kernel recognizes the ALFA's `0bda:b832` |
| Realtek RTL8192EU, RTL8188EU, RTL8192CU and other N150 / N300 | TP-Link TL-WN722N v2/v3, TL-WN822N, Edimax EW-7811Un | Yes, 2.4 GHz |
| Atheros AR9271 | ALFA AWUS036NHA | Yes, 2.4 GHz |
| Ralink RT3070 / RT5370 / RT5572 | ALFA AWUS036NH, Panda PAU09 | Yes, with firmware-misc-nonfree |
| Realtek RTL8832AU / RTL8852AU | ASUS USB-AX56 (`0b05:1997`), D-Link DWA-X1850 A1 (`2001:3321`) | Driver absent from stock 6.18.39. Raspberry Pi OS 6.18.60 arm64 includes it for both IDs. Mainline Linux has it from 6.19 |
| Realtek RTL8832CU / RTL8852CU | TP-Link Archer TX50U (`37ad:0103`) | Driver absent from stock 6.18.39. Mainline Linux gained the chip driver in 6.19 and this product ID in 7.1 |
| Realtek RTL8912AU / RTL8922AU (Wi-Fi 7) | Selected ASUS and Edimax USB models | Driver absent from stock 6.18.39. Mainline Linux 7.2 includes support for specific USB IDs |

The [Wi-Fi adapter guide](docs/guide/wifi-adapters.md#checking-a-realtek-usb-adapter) lists the relevant IDs and how to check the running system. A distribution can include a driver earlier through a backport.

Small and nano adapters are the safest choice. Large adapters with several antennas, such as the ALFA AWUS036AXML, AWUS036ACH and AWUS1900, can draw more than the Cardputer's USB port gives. One ALFA AWUS036AXML did not start on the test device.

MT7601U, MT7610U, MT7612U and Ralink adapters need firmware that the CardputerZero image leaves out. Install it once with `sudo apt install firmware-misc-nonfree`. Quartermaster does not install it for you, so that its own install never depends on a package the Cardputer may not be able to fetch.

Many cheap Realtek adapters first show up as a small disc with a Windows driver on it. Quartermaster installs usb-modeswitch, and most of them switch to Wi-Fi by themselves after a few seconds. Some do not yet. If one stays in setup mode, the stock usb-modeswitch data does not know it yet. For the RTL8192FU disc (`0bda:a192`), run `sudo usb_modeswitch -v 0bda -p a192 -K`.

When an adapter is plugged in but does not scan, the Hardware screen says why:

- **Wi-Fi soft-blocked** or **Wi-Fi off in NetworkManager.** Enable Wi-Fi in the OS settings when you want it on. NetworkManager can save this policy across reboots. See [Wi-Fi availability](docs/guide/wifi-adapters.md#wi-fi-availability) for read-only checks and the explicit terminal action.
- **Wi-Fi hardware-blocked.** Check the radio switch or platform control.
- **Wi-Fi interface is down** or **NetworkManager rejected Wi-Fi scan.** The scan request failed; check the OS network settings. A rejected request is not counted as a successful empty scan. An unassociated interface showing `state DOWN` can still scan when its flags include `UP`.
- For the Realtek AU, CU and Wi-Fi 7 USB families above, **No USB driver listed** means the running kernel's module list has no matching driver family. **Driver lacks this USB ID** means a family driver is present but its supported IDs omit this model. **Driver index unavailable** means Quartermaster could not read the installed list. The screen refreshes after the system rebuilds that list.
- For other chipsets, **No driver for it here. It needs Linux X** gives the mainline version that introduced the driver when Quartermaster knows it.
- **This system has no driver for it.** The chip has no driver in this Linux.
- **This model is too new for the driver here.** The chip is supported, but this model came out after Linux 6.18.
- **Firmware missing.** Install the package it names, for example `sudo apt install firmware-misc-nonfree`. When it says the system needs newer firmware, the package is there but too old for this adapter.
- **USB initialization error.** Save the recording before testing an unplug/replug, and check the current boot's kernel logs. A USB or firmware timeout alone does not identify its cause.
- **Needs more power.** An undervoltage or overcurrent alarm was reported. Use a powered USB hub or a smaller adapter.
- **Wi-Fi adapter in setup mode.** The adapter still shows as a driver disc. Replug it.
- **On USB but not starting.** Replug it or use a powered hub.

### USB power and Power guard

This works the same way on a DIY Pi. [Power and USB hubs on a Pi](docs/guide/power.md#on-a-diy-raspberry-pi) explains how to power a Pi and its radios.

The Cardputer runs on its battery, and its one USB port can only give so much power. Every USB Wi-Fi adapter tells Linux it needs 100 mA, so Linux never warns you. A tri-band adapter such as the ALFA AWUS036AXM really takes about 600 mA, and up to 900 mA when it starts. When the adapters, an RTL-SDR stick and a node on an unpowered hub ask for more than the port gives, devices drop off the bus, the hub can drop off with everything on it, and the GPS can go with it.

The Hardware screen adds up what is plugged in, from a table of typical draw for each chip. The numbers are estimates:

| Device | Typical | Peak |
|---|---|---|
| MT7921AU (ALFA AWUS036AXM and other tri-band adapters) | 600 mA | 900 mA |
| RTL8812AU, RTL8812BU (AC1200 adapters) | 500 mA | 700 mA |
| MT7612U | 450 mA | 650 mA |
| RTL-SDR stick | 300 mA | 300 mA |
| ESP32 node | 150 mA | 350 mA |
| USB GPS (CP210x) | 50 mA | 50 mA |

On CardputerZero, **Settings > USB load warning** under **Scanning** sets the warning for the estimated total. It defaults to **1,000 mA**. With **1,500 mA** selected, Hardware still shows an estimate such as 1,250 mA without the startup pop-up. This changes only the advisory. The physical power available, the separate 900 mA estimate for each unpowered hub and responses to power faults stay the same. See [Power and USB hubs](docs/guide/power.md#usb-load-warning).

Devices on a powered hub are excluded from the estimate. If the hub reports itself as unpowered, select **Hub has power** in **Settings > USB hub power** only while its own supply is connected.

Power guard is on by default, under Settings > Scanning. During a wardrive it:

- Starts the USB adapters, the RTL-SDR stick and the nodes about 1.5 seconds apart, so their start-up spikes do not add up. An adapter plugged in during the drive waits 1.5 seconds too. With only one of them plugged in, nothing waits.
- Watches for signs that power runs short. A sign is a USB device that starts again on the same port, an adapter that goes away and comes back, or a hub that drops off with several devices at once. The Pi's under-voltage alarm, power errors in the kernel log when the app may read it, and sharp dips in battery voltage are signs too. It needs two signs from separate checks within 60 seconds, or one strong sign. A strong sign is the under-voltage alarm, or a kernel line about under-voltage or over-current. Unplugging or replugging a device or a hub by hand is not enough. The errors a driver prints while its adapter is unplugged do not count.
- Only while it sees those signs, eases the extra adapters, one step at a time: first it undoes Radio tuning on them, then it spaces out their sweeps, then it pauses the adapter whose bands the others cover best. An adapter plugged in later gets the gentle steps first too. The adapter that keeps 6 GHz is never paused while another can be. The GPS, the built-in radio and the nodes are never touched.
- After a few minutes of steady power, it tries a paused adapter once more. If trouble comes back, that adapter stays paused while it is plugged in. Unplug it, or move it to a powered hub, and it scans again.
- Also treats two kinds of kernel log lines as power trouble, when the app may read the log. They are the USB port running out of channels, and USB errors on an adapter. The Hardware screen then shows "USB port at its limit". Some harmless lines, and lines from an adapter that was just unplugged, do not count.
- When an adapter that worked earlier in the drive stays on USB but stops working, as after a power dip, the radio helper resets its USB port. It tries at most 3 times, and waits longer each time: 10, 30 and then 90 seconds. If the adapter still does not work after that, the Hardware screen says it needs power. The radio helper serves coordinated and selected-band managed scans as well as Deep scan, Direct scans and Radio tuning. Only the radio helper can reset a port, and only for the Wi-Fi adapters that the install knows.
- Tells you once on the Wardrive screen. The Hardware screen shows what it eased and why. When it could not ease anything, for example with only one USB adapter, it tells you to use a powered USB hub.

During a wardrive the Hardware screen sums it up in one line, such as "Adapters: 4 active, est. 2.1 A, hub: unpowered" (or "hub: none" with no hub). In that line a listening adapter counts at about 60% of its typical draw, as it never transmits. The USB power estimate and Power guard count every adapter at its full draw.

When power is fine, Power guard changes nothing: every adapter scans and is tuned as before and the logs are the same. It never changes the country, never fakes power limits and never adds a node. A paused adapter still draws a little power while plugged in, so for many adapters the real fix is a powered USB hub.

## Nodes

Nodes work on both versions. On a DIY Pi, every node screen has its own layout, as [Nodes on a Pi](docs/guide/nodes.md#on-a-diy-raspberry-pi) explains.

Everything about nodes is on the **Node** tile of the menu, the last one, with the Biscuit Shop and JCMK logos. Press **N** on the menu to open it. It has four parts:

- **My nodes**: your own Quartermaster Nodes, on USB or wireless. Add, name, update or remove them here.
- **Flash a node**: put the node firmware on a board. See [Flashing a node](#flashing-a-node).
- **Biscuit node**: Quartermaster becomes the 6 GHz node of a Biscuit. See [Biscuit node](docs/guide/biscuit.md).
- **JCMK node**: Quartermaster becomes the 6 GHz node of a Dual Band Wardriver. See [JCMK node](docs/guide/jcmk.md).

The line under the tile says what runs: the state of a node mode while one runs, new nodes to add, or how many nodes you have. In versions before 1.4.10, **Nodes**, **Flash a node** and **Biscuit node** are in **Settings**. From 1.4.0 to 1.4.8 the last tile is **Biscuit Node**.

A Quartermaster Node is a small ESP32 board on USB that scans Wi-Fi, and Bluetooth when you ask, beside your adapters. Quartermaster shares the channels out between the nodes, so with more nodes each channel is heard more often. An ESP32-C5 scans 2.4 and 5 GHz. An ESP32-C3, C6 or S3 scans 2.4 GHz only, so Quartermaster gives those the 2.4 GHz channels and the C5s are free for the many 5 GHz channels. Up to 20 nodes can be used at once, in any mix of chips: up to 8 plugged in and up to 17 wireless.

These boards are supported:

- **Seeed XIAO ESP32-C5**
- **Espressif ESP32-C5-DevKitC-1**, with a chip of revision v1.0 or later. Early boards carry a v0.1 sample chip, which cannot run the node firmware.
- **M5Stack Stamp-C5**
- **Seeed XIAO ESP32-C3**
- **Espressif ESP32-C3-DevKitM-1**
- **ESP32-C3 Super Mini**
- **Seeed XIAO ESP32-C6**
- **Espressif ESP32-C6-DevKitC-1**
- **Seeed XIAO ESP32-S3**
- **Espressif ESP32-S3-DevKitC-1**

Other boards with one of these chips and 4 MB of flash or more may work too. An ESP32-C3 needs a chip of revision v0.3 or later.

1. Plug the board in. If it already runs the node firmware, Quartermaster says **New node found**. If not, flash it in **Node > Flash a node** (see below). When flashing is done and the board is back as a node, press **OK** to add it, and **My nodes** opens with it.
2. A board that already ran the node firmware is added in **Node > My nodes**: press **OK** on the new node. It scans in every wardrive and in Recon from then on.
3. Press **OK** on a node to rename it, turn its Bluetooth on (that halves its time for Wi-Fi), tell it which light the board has, blink that light, update its firmware or remove it. A node uses no light until you choose one.

Set **Settings > Country** to where you are: the nodes only use the Wi-Fi channels allowed there, and the Cap LoRa-1262 the LoRa band. Quartermaster asks the first time you open **Node > My nodes**, or start a wardrive with the cap fitted. Until then it uses United States. The Hardware screen has a card for each node with the channels it scans.

If gpsd is installed, plug a node in by its own USB port, not a UART port. gpsd may take a UART port for a GPS.

### A Stamp-C5 on the top port

A Stamp-C5 can also be wired to the top port of the CardputerZero instead of USB, the way Evil-M5 wires its C5 slave: Stamp-C5 **G6** to the Cardputer's **TX** (G14), **G7** to its **RX** (G15), **5V** to **5V** and **GND** to **GND**. It needs node firmware 1.3.0 or newer. Flash it first over its USB-C port, then wire it.

1. Set **Settings > Top port TX/RX** to **Stamp C5 node**. Quartermaster switches on the 5 V of the top port and talks to the Stamp-C5 at 115200 baud.
2. It shows up as **New node found**, like a node on USB. Press **OK** to add it. Its screen says **on the top port**.
3. To use it as the bridge to a cluster of wireless ESP32 nodes over ESP-NOW, open it in **Node > My nodes** and turn on **Hub for wireless nodes**, then add the wireless nodes as below.

The top port shares its UART with the Cap and the Grove port, so while it is set to **Stamp C5 node** a GPS on the cap or the Grove port is not used. A USB GPS works as before. Its firmware is updated over its USB-C port, not over the top port. The top port is slower than USB, so a busy cluster can report sightings later. Buffers are finite: sustained traffic can drop observations, which the node counts in its status reports.

### Wireless nodes

Nodes do not have to be plugged in. One node stays plugged into the CardputerZero or the Pi as the **hub**, and up to 17 more run on a battery or a USB charger and send what they hear to the hub by radio. Each wireless node scans its own share of the channels where it is, within radio range of the hub or of another wireless node.

1. Open the node that stays plugged in and turn on **Hub for wireless nodes**. The hub does not scan. There is one hub: turning it on for one node turns it off for the others. It needs node firmware 1.1.0 or later.
2. In **Node > My nodes**, choose **Add a wireless node**. Pairing stays open for 60 seconds. Press **OK** to open it again.
3. Power the new node from a battery or a USB charger, not from the Cardputer, and hold its **BOOT** button for 2 seconds (on a Stamp-C5, hold G28 to GND). It shows up as **New wireless node**. Press **OK** to add it.

Wireless nodes start and stop with every wardrive and Recon. A wireless node's screen and the Hardware screen say when it was last heard and how well the hub hears it. A node that has not been heard for 30 seconds hands its channels to the others and gets them back when it is heard again. When the hub is unplugged, the wireless nodes wait for it and the nodes on USB scan every channel. Removing a wireless node makes the hub forget it; hold BOOT on it to add it again. A wireless node plugged in by USB scans as a USB node until it is unplugged. Moving the hub to another node means adding every wireless node again: Quartermaster asks first, and each one says so until it is added.

A wireless node is somewhere within radio range of the hub, not at the Cardputer. So its rows get the Cardputer's position from when the node heard the device, with an accuracy 50 m wider. They are never used as a device's furthest row.

A wireless node that cannot reach the hub reaches it through other wireless nodes, up to 3 hops. It picks the path with the fewest hops and the strongest weakest link, and goes back to the hub as soon as the hub answers it again. Its screen says which node it is heard through, and it gets a slightly smaller share of the channels, as it has further to send. Relaying, and 17 wireless nodes on one hub, need node firmware 1.2.0 or newer. A node with 1.1.x keeps working, and a hub with 1.1.x takes 8 wireless nodes. Update them from **Node > Flash a node**.

The hub also takes nodes of JustCallMeKoko's [ESP32 Dual Band Wardriver](https://github.com/justcallmekoko/ESP32DualBandWardriver), in node mode with encryption off, and Hamspiced's [Piglet](https://github.com/Hamspiced/piglet) mesh nodes. They show up while pairing is open, named **C5 Wardriver** or **Piglet**, and are added like any wireless node. Quartermaster gives each one a range of channels to scan. They keep their own lights and settings, they do not relay, and they count towards the 17 wireless nodes. The hub needs node firmware 1.2.0 or newer for them. Like every wireless node, they talk to the hub on 2.4 GHz channel 6.

Quartermaster 1.5.12 additionally coordinates eligible USB Wi-Fi adapters with supported native
wireless leaves when both the hub and leaves advertise `coord1`. It requires fresh correlated plan
receipts, respects saved leaf bands and Bluetooth choices, and does not count a hub as a scanner.
Older and third-party nodes keep their existing independent paths and may overlap shared USB work.
This requires matching candidate firmware and is not enabled on an older board by installing the host
package alone. See [Channel priority](docs/guide/channel-priority.md) and the
[native wireless receipt contract](firmware/PROTOCOL.md#native-wireless-coordination-coord1) for limits.

### Flashing a node

The CardputerZero-only experimental [Scout Cap profiles](docs/Scout-Cap.md) include separate USB and GPIO
node images. **Node > Flash a node > Scout Cap GPIO (experimental)** installs the GPIO image over a USB data
cable with the cap detached; the CardputerZero itself can perform the flash, without a PC. The existing
**Scout Cap USB** image remains the detached USB profile. Select the correct Scout family explicitly for
first installation. Generic C5/C3/C6/S3 Auto-detect cannot distinguish a blank Scout from another C5 board.

The [GPIO setup guide](docs/Scout-GPIO-Flow.md#first-installation-on-cardputerzero) explains the explicit,
reversible host setup and manual reboot. After setup, **Node > My nodes > Scout Cap > Connect C5** uses the
top connector for C5 data alongside the separate GPS, with Scout USB unplugged. Factory PINGEQUA firmware
still has its own identification-only check. GPIO flashing is not supported.

A five-minute GPIO check and a short wardrive with one USB adapter replug passed on the tested exp.3 setup.
Persistent normal-boot installation, wireless hub traffic, Recon and wider loads remain unverified.
The [FLOW guide](docs/Scout-GPIO-Flow.md) describes those limits and GPS placement; the
[Nodes guide](docs/guide/nodes.md) covers roles and per-node bands. Hub is a dedicated relay role and does not
also scan locally.
Credit to [PINGEQUA Lab](https://www.pingequa.com/products/cardputer-adv-scout-cap) for the Scout Cap hardware
and its factory firmware adaptations. The Scout guide includes the original firmware authors and license.

**From the Cardputer or the Pi.** Plug the board in and open **Node > Flash a node**. Pick the board. Quartermaster finds out which chip it has and writes that chip's firmware. A board without the node firmware gets **Install**, which erases it. A node you already have can choose **Update**, which keeps its settings, or **First install**. A progress bar shows how far it is. When it is done, the board starts again as a node. A board you have not added yet is offered right there: press **OK** to add it, and **My nodes** opens with it chosen. If it has not come back after 30 seconds, unplug it and plug it in again, and it shows up in **My nodes**. A node whose firmware is older than the one that came with Quartermaster also shows **Update firmware** on its screen in **Node > My nodes**.

**From a computer or a phone.** The [flasher web page](https://valleytechsolutions.github.io/Quartermaster/flasher/) works in Chrome or Edge on a computer, or Chrome on Android. Plug the board in, press **First install** for a new board, or **Update, keep settings** for a board that already runs Quartermaster Node, and pick the board in the list. Its files are in [docs/flasher](docs/flasher/). Safari and the browsers on iPhone and iPad cannot flash a board.

Flashing from the Cardputer waits until no wardrive or Recon runs. If a board does not answer, put it in download mode and try again:

- **Seeed XIAO boards and the ESP32-C3 Super Mini:** hold BOOT while you plug it in.
- **M5Stack Stamp-C5:** hold G28 to GND while you plug it in.
- **Espressif DevKit boards:** hold BOOT and press RESET.

<table>
  <tr>
    <td><img src="docs/screens/nodes.png" width="270" alt="My nodes"></td>
    <td><img src="docs/screens/node-detail.png" width="270" alt="A node"></td>
    <td><img src="docs/screens/flashing.png" width="270" alt="Flashing a node"></td>
  </tr>
  <tr>
    <td align="center">My nodes</td>
    <td align="center">A node</td>
    <td align="center">Flashing a node</td>
  </tr>
  <tr>
    <td><img src="docs/screens/flashed.png" width="270" alt="Flashing done: OK adds the node"></td>
    <td><img src="docs/screens/pairing.png" width="270" alt="Adding a wireless node"></td>
  </tr>
  <tr>
    <td align="center">Done: OK adds it</td>
    <td align="center">Adding a wireless node</td>
  </tr>
</table>

The firmware, the boards it runs on and the serial protocol are described in [firmware/README.md](firmware/README.md).

### Quartermaster as a 6 GHz node

With a 6 GHz USB adapter, such as the ALFA AWUS036AXM, Quartermaster can itself be the 6 GHz node of another wardriver. That wardriver runs the wardrive and logs everything with its own GPS, and Quartermaster adds the 6 GHz band, which its own radios cannot hear. Both modes are on the **Node** tile, and the Hak5 Pager version of Quartermaster has Biscuit node mode too.

| | Biscuit node | JCMK node |
| --- | --- | --- |
| For | A Biscuit, Biscuit Pro or Biscuit Ultra from [BiscuitShop](https://biscuitshop.us), firmware v1.7.0 or newer | justcallmekoko's [ESP32 Dual Band Wardriver](https://github.com/justcallmekoko/ESP32DualBandWardriver), firmware v2.4.1 or newer |
| Set it to | **Extended** node mode | **Core** mode, with ESP-NOW encryption off |
| It joins as | A Hak5 Pager node, as the Pager node by GSHD and [CodeHedge](https://github.com/CodeHedge) does | An external 6 GHz node, shown as **6G EXT**, as justcallmekoko's Pager node does |
| Pairing | On the Biscuit: add it from a node search | On Quartermaster: pick your core from the list once |
| Guide | [Biscuit node](docs/guide/biscuit.md) | [JCMK node](docs/guide/jcmk.md) |

1. Plug in the 6 GHz adapter and set the other wardriver as the table says.
2. Press **N** on the menu and choose **Biscuit node** or **JCMK node**. Press **OK** to open it and **OK** again to start.
3. Pair it: add Quartermaster from a node search in the Biscuit manager app, or pick your Dual Band Wardriver core from the list.
4. Start the wardrive on the other wardriver. The screen says **Scanning** and counts the 6 GHz networks heard and sent.

It scans 6 GHz only, and goes back to 2.4 GHz channel 6 for a moment every second or two to talk to the other wardriver. One node mode runs at a time, and a wardrive and Recon wait while it runs. Both modes work the same on a DIY Pi. Thanks to justcallmekoko and CodeHedge, whose Pager nodes showed how.

## Aircraft

With an RTL-SDR stick (RTL2832U) on USB, Quartermaster also logs the aircraft around you, on both versions, for WDGWars and Wardrift. WiGLE does not take aircraft, so they are never sent there.

Quartermaster offers **Settings > Aircraft source > HackRF (experimental)** for compatible HackRF
and PortaPack HRF-mode receivers. It requires optional `hackrf_transfer` and FlightAware `dump1090-fa` tools and
adds CPU/USB load. Existing RTL/system reception remains the default. See the
[HackRF setup and limits](docs/guide/aircraft-and-lora.md#hackrf-and-portapack-hrf-mode-experimental), including
the [optional HackRF One and Pro host tools](docs/guide/hackrf-host-tools.md).

1. Nothing to install: the radio tools, rtl-sdr, come with Quartermaster. They add no service, so nothing runs until a wardrive listens, you open the aircraft viewer, you listen in **Radio > Listen** or you check the stick in **Radio > Stick**.
2. Restart the Cardputer once after the first install. This keeps the TV driver off the stick and gives you access to it. A ready Pi image needs no restart for this.
3. Plug in the stick. **Settings > Aircraft (ADS-B)** is on **Auto**, so Quartermaster listens whenever the stick is plugged in, also when you plug it in during a wardrive. **On** always listens and says when the stick is missing. **Off** never listens.
4. Start a wardrive. The Wardrive screen counts the aircraft beside the radios, and the Hardware screen shows the stick.

During a wardrive Quartermaster starts `rtl_adsb` at a low priority on one CPU, with no network ports, and stops it with the wardrive. It reads what the stick hears and works out each aircraft itself. Wi-Fi and Bluetooth come first: when the air is very busy, some aircraft messages are skipped rather than slow the wardrive.

If readsb or dump1090 already runs on the Cardputer, Quartermaster reads what it writes to `/run/readsb`, `/run/adsb`, `/run/dump1090-fa` or `/run/dump1090-mutability` and does not start anything. Without the stick the wardrive goes on as ever, and the Hardware screen says why. If it says there is no permission, or asks you to restart, restart the Cardputer once.

Each aircraft is kept once, with its closest and its furthest position. When the wardrive stops, `quartermaster_<date>-<time>.aircraft.json.gz` (readsb's own aircraft.json format, at the closest position) is written beside the WiGLE log and goes to WDGWars and Wardrift. Wardrift only gives points for aircraft heard in the last 3 days, so keep uploads on.

### Aircraft viewer

Press **A** on the menu for **Radio** and open **Aircraft**. The viewer also opens from the Hardware screen: press **A** while the RTL-SDR card says it is ready or running. On a DIY Pi, hold **K3** on that card and choose **Aircraft**. The viewer lists every aircraft the stick hears, with or without a wardrive.

- Each row: callsign (or the ICAO code), height, speed, distance and direction from you, and when it was last heard. The nearest is first. **Tab** puts the latest first.
- **OK** shows all an aircraft sent. What it did not send says "Unknown". **OK** again shows its received track: north up, a measured scale bar, first/latest-position markers and position age. Your location appears only when inside the fitted view.
- **U** on the aircraft list or **Local Captures** opens saved wardrive aircraft logs for upload. Logs also filters Aircraft and Mesh with **Tab**; **Radio > LoRa > Saved mesh logs** opens mesh uploads directly. Local track/frame captures remain separate from uploadable wardrive records.
- **S** starts a capture and **S** again ends it. Leaving the viewer ends it too. **L** lists the captures.
- Origin and destination are not sent by aircraft, so the route is the track heard, not the flight plan.
- During a wardrive the viewer reads the frames the wardrive already hears. It starts nothing and takes nothing from the wardrive.
- On a DIY Pi, **K3** in the viewer offers **Save capture**, **Sort** and **Captures**.

A capture is two files in `quartermaster/aircraft`: `.track.csv` with one line per position (time in UTC, ICAO, callsign, latitude, longitude, height in feet, speed in knots, heading, vertical rate in feet per minute, squawk), and `.frames.avr` with every raw Mode S frame as an AVR line: `@`, a 12 digit timestamp, the frame and `;`. The timestamp counts in steps of 1/12,000,000 second from the second in the file name. dump1090 and readsb read this on their raw input port (30001). Times come from the GPS. A capture begun before the GPS told the time is moved to that time once it does.

<table>
  <tr>
    <td><img src="docs/screens/wardrive-aircraft.png" width="270" alt="Wardrive with aircraft"></td>
    <td><img src="docs/screens/hardware-aircraft.png" width="270" alt="The RTL-SDR stick on the Hardware screen"></td>
    <td><img src="docs/screens/summary-aircraft.png" width="270" alt="Wardrive summary with aircraft"></td>
  </tr>
  <tr>
    <td align="center">Wardrive with aircraft</td>
    <td align="center">The stick on the Hardware screen</td>
    <td align="center">Summary</td>
  </tr>
  <tr>
    <td><img src="docs/screens/aircraft.png" width="270" alt="The aircraft viewer: six aircraft with height, speed, distance and age"></td>
    <td><img src="docs/screens/aircraft-detail.png" width="270" alt="One aircraft: ICAO code, callsign, squawk, category, height, speed, heading, vertical rate and position"></td>
    <td><img src="docs/screens/aircraft-route.png" width="270" alt="The received aircraft track with north arrow, scale bar, first/latest positions and position age"></td>
  </tr>
  <tr>
    <td align="center">Aircraft viewer</td>
    <td align="center">One aircraft</td>
    <td align="center">Its route</td>
  </tr>
</table>

## Mesh nodes

Mesh nodes need the Cap LoRa-1262, which only fits the CardputerZero. A DIY Pi has no **LoRa mesh** setting and makes no mesh files.

With the M5Stack Cap LoRa-1262 fitted, Quartermaster also logs the Meshtastic and MeshCore nodes around you, for WDGWars and Wardrift. WiGLE does not take mesh nodes, so they are never sent there. A wardrive only listens. It never sends anything on LoRa.

1. Nothing to install: what the cap needs comes with Quartermaster.
2. Restart the Cardputer once after the first install. This gives Quartermaster access to the cap.
3. Fit the cap before you switch on. Quartermaster checks once, when it opens, that the radio on the cap answers. Without the cap nothing changes and nothing is slower.
4. **Settings > LoRa mesh** is on **Auto**, so every wardrive listens when the cap was found. **On** always listens and says when the cap is missing. **Off** never listens.
5. Set **Settings > Country** to where you are. Quartermaster asks the first time you start a wardrive with the cap. It picks the LoRa band:

| Country | Meshtastic (LongFast, default channel) | MeshCore (public) |
| --- | --- | --- |
| United States, Canada, Mexico | 906.875 MHz | 910.525 MHz |
| Europe and the United Kingdom | 869.525 MHz | 869.618 MHz |
| Australia | 919.875 MHz | 915.800 MHz |
| New Zealand | 919.875 MHz | 917.375 MHz |
| South Korea | 922.875 MHz | |
| Brazil | 903.875 MHz | 923.125 MHz |

Brazil's MeshCore channel is receive-only. It is above the cap's [published 923 MHz range](https://docs.m5stack.com/en/cap/Cap_LoRa-1262); reception was verified on one cap and may vary by unit.

The cap does not reach the bands of other countries, so there it does not listen and the Hardware screen says so. Meshtastic and MeshCore use different settings, so one radio cannot hear both at the same time. Where there are two, Quartermaster listens to each in turn, 30 seconds at a time.

The radio has a thread of its own and is never read by the screen, so Wi-Fi and Bluetooth are not slowed. The cap's GPS still works while it listens.

What is kept:

- **Meshtastic.** Every node heard on the default channel, by its node number. Its name, role and the position it gives out are read only from the public default channels. Packets that came over the internet (MQTT) are skipped.
- **MeshCore.** Nodes that send an advert. An advert only counts when its signature is right.
- Each node is kept once, with its closest and its furthest sighting at the Cardputer's position, the signal (RSSI and SNR) and how many hops away it was. A node closer in hops always counts as closer. The position the node gives out about itself is kept beside it.

Every 30 seconds the nodes are saved to a hidden file next to the log. When the wardrive stops, `quartermaster_<date>-<time>.mesh.json.gz` is written beside the WiGLE log, and goes to WDGWars and Wardrift:

- **WDGWars** gets each node at the position it gives out about itself, as the WDGWars mesh uploaders do. Nodes that give no position are not sent. A file with no such node says so in Logs.
- **Wardrift** gets every node, with its position when it gives one.

Logs shows mesh files with a **MESH** tag, and what each site took.

<table>
  <tr>
    <td><img src="docs/screens/wardrive-mesh.png" width="270" alt="Wardrive with mesh nodes"></td>
    <td><img src="docs/screens/hardware-mesh.png" width="270" alt="The Cap LoRa-1262 on the Hardware screen"></td>
    <td><img src="docs/screens/summary-mesh.png" width="270" alt="Wardrive summary with mesh nodes"></td>
  </tr>
  <tr>
    <td align="center">Wardrive with mesh nodes</td>
    <td align="center">The cap on the Hardware screen</td>
    <td align="center">Summary</td>
  </tr>
  <tr>
    <td><img src="docs/screens/logs-mesh.png" width="270" alt="A mesh file in Logs"></td>
    <td><img src="docs/screens/log-detail-mesh.png" width="270" alt="A mesh file and where it went"></td>
    <td></td>
  </tr>
  <tr>
    <td align="center">A mesh file in Logs</td>
    <td align="center">Where it went</td>
    <td></td>
  </tr>
</table>

### LoRaWAN networks

This needs the Cap LoRa-1262 too, so only the CardputerZero has it.

Turn on **LoRaWAN networks** in **Settings > Alert me about** and, while you wardrive with the cap, Quartermaster also listens for LoRaWAN uplinks, as SquachWatch does: a third turn of 30 seconds after Meshtastic and MeshCore, on one uplink channel at SF7 (903.9 MHz in the US, 868.1 MHz in Europe, 916.8 MHz in Australia, New Zealand and Brazil, 922.1 MHz in South Korea). It is off by default, and with it off the cap listens exactly as before.

Each LoRaWAN frame carries its device address in the clear, and the start of that address names the network operator, such as The Things Network, Helium or a utility. Quartermaster looks it up in the LoRa Alliance NetID list that SquachWatch carries and alerts once per operator, not once per device, under an address made up from the NetID (02:4C:57:...), and its alert screen shows the NetID. The payload stays encrypted and is never read. LoRaWAN devices are not mesh nodes, so they are not written to the mesh file and are not uploaded.

What is not there yet: Quartermaster listens on one uplink channel and one data rate only, so a network that uses other channels or slower rates may not be heard. It does not listen to downlinks (RX2) or Class B beacons, which need inverted IQ, and it does not read join requests.

## Controls

### CardputerZero keys

| Key | What it does |
| --- | --- |
| **F X Z C** or the arrows | Up, down, left, right |
| **OK** (Enter) | Open or confirm |
| **Esc** | Back |
| **Space** | Start or stop a wardrive from the menu |
| **W R L A H S T N** | From the menu: jump to Wardrive, Recon, Logs, Radio, Hardware, Settings, Stats, Node |
| **Tab** | On the wardrive screen: show Wi-Fi, Bluetooth or both. In a text box: list every symbol |
| **A** | On the wardrive screen: the alerts of this wardrive |
| **N** | On an alert's details (OK on an alert in that list, then N): no more alerts for that device |
| **Del** | While an alert banner shows: hide it |
| **Q** | On the wardrive screen, the alert list or an alert banner: no alert tones or banners for 10 minutes. Again to end it |
| **Sym**, then a key | In a text box: the symbol printed on that key |

Every screen shows its own keys along the bottom.

### DIY Raspberry Pi controls

| On the HAT | What it does |
| --- | --- |
| The joystick | Up, down, left, right |
| Press the joystick, or **K1** | **OK**: open or confirm |
| **K2** | Back, like **Esc** |
| **K3** | Tap for Home. Hold for actions or for the on-screen keyboard in a text box. |

- **A letter key on the CardputerZero** is an action in the **K3** list on a DIY Pi, under the name of what it does. **Space** and **Tab** are there too. For example, **A** on the wardrive screen is **Alerts**, and **Space** in Recon is **Start**. Move to an action and press **OK**. **K2** closes the list.
- **The menu** shows all eight items in two columns on a DIY Pi. Move to an item and press **OK**. **K3** on the menu offers **Start wardrive**, or **Stop wardrive** while one runs.
- **While an alert shows,** the **K3** list also has **Dismiss alert**, which is **Del** on the CardputerZero. For a Drive Alert it also has **Quiet 10 min**, which is **Q**.
- **Pan details.** Some screens, such as Recon, the upload sites and the alert list, show a part of the CardputerZero screen at its real size. Hold **K3** and choose **Pan details**, then move the joystick to look across the whole screen. **K2** ends it. On the other screens, **Pan details** shows what only the CardputerZero layout has, such as the band counts of a wardrive.
- **Typing.** In a text box, hold **K3** for the keyboard on the screen. Move to a character and press **OK** to type it. **⌫** erases a character and **✓** saves. **K2** closes the keyboard.
- **A USB keyboard** works too, with the same keys as on the CardputerZero. **Tab** and the keys for up and down work differently, to match the HAT. Its **Tab** does the same as holding **K3**. Up and down, on the arrow keys or on **F** and **X**, do what the joystick does. So in a question, such as "Stop the wardrive?", they show more of the text, and only left and right change the choice. Plug the keyboard in before you switch the Pi on, because Quartermaster looks for a keyboard only when it starts.

The line at the bottom of each DIY screen shows its controls too. [Where the CardputerZero keys are](docs/diy.md#where-the-cardputerzero-keys-are) in the DIY guide shows where to find each CardputerZero key on the HAT, and [the keys on a Pi](docs/guide/wardrive.md#on-a-diy-raspberry-pi) in the user guide has more.

## Settings

A DIY Pi has the same settings, except **LoRa mesh**, **Cap and Grove power**, **Top port TX/RX** and **Top port USB**, which are for the Cap LoRa-1262 and the Grove port of the CardputerZero. On a Pi, **GPS source** has no **Cap / Grove** choice, **Alert me about** has no **LoRaWAN networks**, and **Check for updates** asks GitHub for a newer Pi release. [Settings on a Pi](docs/guide/settings.md#on-a-diy-raspberry-pi) shows how the settings screen of a Pi works.

Quartermaster provides **USB monitor mode > Off/On/Debug all USB**, with Off as the default, saved drive measurements and
**Settings > Diagnostics**. See
[Drive performance and diagnostics](docs/guide/performance.md) for controls, privacy and measurement limits.

Your nodes, flashing a node and the two node modes are not in Settings. They are on the **Node** tile of the menu. See [Nodes](#nodes).

| Section | Setting | Choices | Default |
| --- | --- | --- | --- |
| Scanning | Wi-Fi adapters | All, USB only, Built-in only | All |
| | Radio assignments | Choose Wi-Fi bands per adapter or select a Bluetooth controller | Auto for every radio |
| | Wi-Fi bands kept | All, 2.4 GHz, 5 GHz, 6 GHz, 5 + 6 GHz | All |
| | Pause between sweeps | None, 1 s, 3 s, 10 s | None |
| | Channel priority | Auto, Popular + full sweeps, Full + popular (2 USB) | Auto |
| | Power guard | On, Off | On |
| | USB hub power | Auto, Hub has power | Auto |
| | Weakest signal kept | Everything, -90, -85, -80, -70 dBm | Everything |
| | Bluetooth scan | On, Off | On |
| | Bluetooth radio | Auto, USB only, Built-in only | Auto |
| | Random BLE addresses | Log, Skip | Log |
| | Bluetooth check | 0.5 s, 1 s, 2 s, 5 s | 1 s |
| | Aircraft (ADS-B) | Auto, On, Off | Auto |
| | Aircraft source | Default (RTL / system), HackRF (experimental) | Default (RTL / system) |
| | HackRF receiver | Only connected HackRF, or a selected USB serial | Only connected HackRF |
| | LoRa mesh | Auto, On, Off. CardputerZero only | Auto |
| | Country | 44 countries, or Anywhere else | United States |
| | USB load warning | 1,000 mA or 1,500 mA for the estimated total. CardputerZero only | 1,000 mA |
| Deep scan | USB monitor mode | Off, On, Debug all USB | Off |
| | Listen pattern | Balanced, Flock first | Balanced |
| | All adapters listen | Auto, Off, All USB | Auto |
| | Monitor adapter | Auto, or one USB adapter | Auto |
| | Direct scans | Off, On | Off |
| | Radio tuning | Off, During a wardrive | Off |
| Logging | Record without GPS | Off, Summary only, Summary + local rows | Off |
| | Rows per device | Closest + furthest, Full track | Closest + furthest |
| | Log when signal changes (Full track) | 2, 4, 6, 10 dB | 4 dB |
| | Log again after moving (Full track) | 10, 25, 50, 100 m | 25 m |
| | Shortest time between rows (Full track) | 5, 10, 30, 60 s | 30 s |
| | Hidden networks | Log, Skip | Log |
| | Ignored networks | Names or addresses that are never logged | |
| GPS | GPS source | Auto, gpsd, USB, Cap / Grove (CardputerZero only), Off | Auto |
| | Top board | Standard, BabelFin, CardConverter V2, PALPack. Experimental support; applies next launch. [Adapters](docs/guide/babelfin.md#settings-in-154), [PALPack](docs/guide/palpack.md). CardputerZero only | Standard |
| | Top board status | Active/pending board, GPIO routing and manual 5 V power. Verify module wiring before power. CardputerZero only | Power off at adapter launch |
| | Adapter module | None, C5 Node. Quartermaster Node protocol at 921600 baud; separate from Stamp C5 and Marauder. CardputerZero adapter profiles only | None |
| | GPS accuracy needed | Any fix, Fair, Good, Best | Any fix |
| | Cap and Grove power | When needed, Leave off. CardputerZero only | When needed |
| | Top port TX/RX | GPS, Stamp C5 node. CardputerZero only | GPS |
| | Top port USB | Off, On: D+ and D- of the top port are a USB port ([USB board on the top port](docs/guide/power.md#a-usb-port-on-the-top-port)). CardputerZero only | Off |
| Uploads | Home Wi-Fi | Join a network with the built-in Wi-Fi so logs can upload | |
| | System clock | Check GPS and network time, or request synchronization. CardputerZero only | |
| | Send logs | Automatic, Only when asked | Automatic |
| Drive alerts | Alerts while wardriving | On, Off | On |
| | Alert me about | Each kind of device: alert on or off, tone on or off, and its tone | Flock cameras, Axon body cams, Meta glasses, My alerts, KARR car alarms |
| | My alert sounds | Your own MP3 or WAV sounds, from the tones folder or the phone setup page, to pick as tones | None |
| | Alert tones | On, Off | On |
| | Tone volume | Loud, Kinda loud, Medium, Quiet, Silent. Applies to previews, Drive Alerts and Recon. System volume and mute still apply | Medium |
| | Alert position | Bottom, Top. Also Recon alerts | Bottom |
| | Alert from | Weak hints, Medium evidence, Strong only | Medium evidence |
| | Alert again (moving devices) | After 15 min, After 1 h, Once per drive. Fixed cameras alert once per drive | After 15 min |
| | Only when signal is above | Any, -85 dBm, -75 dBm | Any |
| | My alerts | Up to 8 names, patterns or addresses that always alert | |
| | No alerts for | Up to 32 devices silenced from an alert with **N**. Still logged | |
| System alerts | Storage sounds | Sound when storage runs low, becomes read-only or a log write fails | On |
| | GPS fix sounds | Sound after a sustained loss of a usable GPS fix and again when it returns | Off |
| Recon | Show devices from | Weak hints, Medium evidence, Strong only | Weak hints |
| | Alert from | Weak hints, Medium evidence, Strong only | Medium evidence |
| | Alert sound | On, Off | On |
| | Watch list | The kinds of device Recon looks for. Deauth floods, evil twin APs, LoRaWAN networks and My alerts are Wardrive only | All but proximity beacons, smart speakers and adult devices |
| | Fox hunt sound | Medium, Loud, Quiet, Off. **V** changes it during a fox hunt | Medium |
| Screen | Language | Separate interface packs. [Languages and review status](docs/guide/languages.md) | English |
| Screen | Theme | Dark, Light, BWM, WDGWars. See [Themes](#themes) | Dark |
| | Live list shows | Wi-Fi + BLE, Wi-Fi, Bluetooth | Wi-Fi + BLE |
| | Start wardrive on launch | No, Yes | No |
| | Boot animation | On, Off | On |
| Waveshare DIY (development builds) | Display rotation | 0, 90, 180 or 270 degrees clockwise; HAT joystick follows the view | 0 degrees |
| | Expansion board | None or HG HAT (Zero 2 W); applies next launch. [Setup](docs/hg-hat.md) | None |
| | HG board status | Battery, USB mode and RTC status; no USB switching or MCU power-cut timer | |
| Keys and About | Diagnostics | Local performance measurements and a support export without keys, network names or locations | |
| | Check for updates | Asks the AppStore and GitHub. A DIY Pi asks GitHub only | |
| | Keys | Your WiGLE, WDGWars and Wardrift keys, and the setup page for a phone or PC. See [Upload keys](#upload-keys) | |
| | About | The version, who made Quartermaster, its license, the thanks and the tips | |

### Themes

**Settings > Theme** changes the colors of every screen, on the CardputerZero and on the square screens of a DIY Pi. The change shows at once, also during a wardrive, and is kept for the next start.

<table>
  <tr>
    <td><img src="docs/screens/theme-dark.png" width="320" alt="A wardrive in the Dark theme: black with brass gold"></td>
    <td><img src="docs/screens/theme-light.png" width="320" alt="The same wardrive in the Light theme: a light ground with dark text"></td>
  </tr>
  <tr>
    <td align="center"><b>Dark</b>: black and brass gold, the look a new install starts with</td>
    <td align="center"><b>Light</b>: a light ground with dark text, for bright daylight</td>
  </tr>
  <tr>
    <td><img src="docs/screens/theme-bwm.png" width="320" alt="The same wardrive in the BWM theme: black and red"></td>
    <td><img src="docs/screens/theme-wdgwars.png" width="320" alt="The same wardrive in the WDGWars theme: black with cyan, purple and pink"></td>
  </tr>
  <tr>
    <td align="center"><b>BWM</b>: black and red</td>
    <td align="center"><b>WDGWars</b>: black with the cyan, purple and pink of the WDGWars site</td>
  </tr>
</table>

A theme changes colors only. Every screen keeps its layout and takes the same time to draw in every theme. The boot animation is the same black and gold ship in each of them. See [Themes](docs/guide/settings.md#themes) in the user guide.

## Logs

Everything is kept in the `quartermaster` folder in your home directory. On a DIY Pi made from a ready image, Quartermaster runs as its own user, `_quartermaster`, so the folder is `/var/lib/quartermaster/quartermaster`. Your login reaches it as `~/quartermaster`. A DIY Pi makes no mesh files.

On a very long drive, Quartermaster keeps at most 25,000 devices in memory, or 35,000 with **Full track**. Then a device that has not been heard for 2 minutes is let go. It stays in the log and the summary. If it is heard again later, it counts as a new device, so the counters and the summary can list it twice.

| File | What it is |
| --- | --- |
| `logs/quartermaster_<date>-<time>.wigle.csv` | The wardrive in WigleWifi-1.6 format, ready for WiGLE, WDGWars and Wardrift. |
| `logs/quartermaster_<date>-<time>.summary.csv` | One line per device (see [Logs](#logs) for very long drives): name, security, channel, first and last seen, and the strongest and weakest sighting with position and time. |
| `logs/quartermaster_<date>-<time>.aircraft.json.gz` | The aircraft of the wardrive, each at its closest position, for WDGWars and Wardrift. |
| `logs/quartermaster_<date>-<time>.aircraft.csv` | One line per aircraft: callsign, squawk, first and last seen, signal, and the closest and furthest position with height, speed and time. |
| `logs/quartermaster_<date>-<time>.mesh.json.gz` | The Meshtastic and MeshCore nodes of the wardrive, each with its closest and furthest sighting, for WDGWars and Wardrift. |
| `logs/quartermaster_<date>-<time>.mesh.csv` | One line per mesh node: name, role, first and last seen, signal, hops, the closest and furthest sighting with position and time, and the position the node gives out. |
| `aircraft/quartermaster_<date>-<time>.track.csv` | A capture from the aircraft viewer: one line per position heard. Never uploaded. |
| `aircraft/quartermaster_<date>-<time>.frames.avr` | The raw Mode S frames of that capture, as AVR lines with timestamps. Never uploaded. |
| `listen/quartermaster_<date>-<time>_<frequency>MHz_<mode>.wav` | A recording from **Radio > Listen**: what was heard, as 16-bit sound on one channel. Never uploaded. |
| `recon/recon_<date>-<time>.jsonl` | What Recon flagged. |
| `recon/drive_<date>-<time>.jsonl` | What Drive Alerts found during a wardrive, alerted or not. Never uploaded. |

Every log starts with a header that names the app:

```
WigleWifi-1.6,appRelease=Quartermaster 1.5.12,model=CardputerZero,release=...,device=Quartermaster,display=320x170,board=M5Stack CardputerZero,brand=Valleytech Solutions,star=Sol,body=3,subBody=0
```

On a DIY Pi, `model` and `board` name the Pi, such as Raspberry Pi Zero 2 W Rev 1.0, and `display` is `128x128` or `240x240`.

By default each device has at most two rows in a log: its strongest sighting, the closest pass, and its weakest, the far edge of its range, each with its own position and time. A weak sighting below -92 dBm, or with a position less sure than 25 m, is not used as the far edge. One row is written when there is nothing better. Until the wardrive stops, the rows wait in a hidden file next to the log, so the log appears in Logs and goes to the upload sites once the wardrive stops. After a crash or a power cut, Quartermaster finishes that log the next time it opens.

With **Rows per device** set to **Full track**, a device also gets a new row when its signal is stronger or weaker than anything logged so far, or when you have moved and enough time has passed. Its exact strongest and weakest sightings are always in the file by the time the wardrive ends.

A log is split at 8 MB so that every site accepts it.

To copy logs off the Cardputer, open the phone setup page and tap a log, or use SFTP. On a DIY Pi, use the phone setup page, or copy them over SSH as [Log in](docs/diy.md#log-in) in the DIY guide shows.

## Recon

Recon works on both versions. On a DIY Pi it shows the CardputerZero layout, and its keys are in the **K3** list.

Recon listens on every radio for devices that look like surveillance or tracking equipment. Each match is graded as a weak hint, medium evidence or a strong signature, and the details screen shows exactly what was matched. Press **H** on a device, or **OK** and **OK** again, to fox hunt it: Recon stops and every radio that can hear the device listens for it alone. See [Fox hunt](docs/guide/alerts.md#fox-hunt). On a DIY Pi, **OK** twice opens the signal finder, as before.

On other screens, a Recon alert shows as a card at the bottom, where Drive Alerts show theirs, or at the top with **Alert position**. **Del** hides it. On a DIY Pi, hold **K3** and choose **Dismiss alert**. A device that stays nearby alerts once, and again only after it has been gone for 15 minutes, or when it starts to follow you.

A match is broadcast evidence. It is not proof that a device is recording, who owns it, or what it is for. Many products share radio parts, so weak hints are common.

Recon also knows dashcams and fleet cameras, smart speakers with microphones, AirTags with or without their owner and AirTags not set up yet, and the Dragon Detector fox test beacon.

The first 20 kinds of device are SquachWatch's detection types, with its names and in its order, in Recon and in Drive Alerts alike. **Adult devices** and **KARR car alarms** are Quartermaster's own:

| SquachWatch type | Shown as | What it covers |
| --- | --- | --- |
| FLOCK | Flock cameras | Flock cameras, batteries and accessories |
| AXON | Axon body cams | Evidence associated with Axon, WatchGuard and Digital Ally equipment. See the evidence in the alert details |
| META | Meta glasses | Ray-Ban Meta, Oakley Meta, Snap Spectacles and other camera glasses |
| SKIMMER | Card skimmers | Serial Bluetooth modules found in card skimmers |
| RAVEN | Raven sensors | Raven gunshot sensors |
| AIRTAG | AirTags | AirTags and other Find My accessories |
| DRONE | Drones | Remote ID broadcasts and drone makers |
| ALPR | ALPR cameras | Plate readers other than Flock |
| CAMERA | Cameras | Security cameras, dashcams and hidden camera hotspots |
| SAMSUNG_TAG | Samsung tags | Samsung SmartTag |
| GOOGLE_TAG | Google tags | Find Hub trackers such as Chipolo, Pebblebee and Moto Tag, and unknown-tracker (DULT) adverts |
| TILE | Tile trackers | Tile |
| RING | Ring cameras | Ring doorbells and cameras |
| DEAUTH | Deauth floods | Bursts of Wi-Fi disconnects, from a Dragon Detector |
| EVILTWIN | Evil twin APs | One network name open on one access point and protected on another |
| IBEACON | Proximity beacons | iBeacons. Off in Recon until you turn it on |
| HACKER | Hacker hardware | Flipper Zero, Pwnagotchi, WiFi Pineapple, deauthers and the like, and bursts of fake Bluetooth adverts. The Dragon Detector fox test beacon is listed here as a weak hint and never alerts unless **Alert from** is set to weak hints |
| LORAWAN | LoRaWAN networks | The operator of a LoRaWAN network in range, with the Cap LoRa-1262. See [LoRaWAN networks](#lorawan-networks) |
| MINE | My alerts | Your own names and addresses |
| LISTENER | Smart speakers | Sonos, HomePod, and Echo or Google speakers in setup. Off in Recon until you turn it on |
| Quartermaster's own | Adult devices | Connected adult toys and the remotes of LoveSpouse toys, such as Lovense, We-Vibe, Kiiroo, The Handy and Satisfyer. Off until you turn it on. Its alert says ADULT DEVICE. See [Adult devices](docs/guide/alerts.md#adult-devices) |
| Quartermaster's own | KARR car alarms | The remote module of a KARR Security car alarm, which car dealers fit to the cars they sell, by its Bluetooth name. On from the start. See [KARR car alarms](docs/guide/alerts.md#karr-car-alarms) |

Recon hears Wi-Fi and Bluetooth only, so its watch list leaves out deauth floods, evil twins, LoRaWAN networks and My alerts.

## Drive Alerts

Drive Alerts work on both versions. On a DIY Pi, an alert shows as a box at the bottom of the screen, or at the top with **Alert position**. While it shows, **K3** offers **Dismiss alert** and **Quiet 10 min**. The HATs have no speaker, so a Pi plays the tones on its own sound output, if it has one. **LoRaWAN networks** needs the Cap LoRa-1262, so only the CardputerZero offers it.

While you wardrive, Quartermaster can warn you about the devices you pick, from what the wardrive already hears. It never scans more, never slows a sweep, and never changes a WiGLE log: the logs are the same with alerts on or off. Each sighting gets a quick look-up, and only the few that may matter go to a low-priority thread that grades them with Recon's classifier.

<p align="center">
  <img src="docs/screens/wardrive-alert.png" width="320" alt="A Flock alert banner over the wardrive screen">
  <img src="docs/screens/alert-types.png" width="320" alt="Alert me about: each kind with its tone and switch">
</p>

- **What alerts.** Out of the box: Flock cameras, Axon body cams, Meta glasses, My alerts and KARR car alarms. **Settings > Alert me about** turns every other kind on or off, from ALPR and Ring cameras to AirTags, Samsung, Google and Tile trackers, evil twin APs, hacker hardware, LoRaWAN networks and adult devices.
- **Tones.** Fresh settings use Crow caw for Flock cameras, Siren for Axon body cams, Ping for Meta glasses, Oo la la for adult devices and Blip for the other kinds. There are 22 tones and Silent. The choices include Power up, Arcade alarm, Pixel sprint, Bit boost, Beacon fanfare, Wrist call and a spoken “Yes! Oh my God!” alert. [Choosing kinds and tones](docs/guide/alerts.md#choosing-kinds-and-tones) says what each one sounds like. An upgrade keeps your saved choices. The one exception: if adult devices still have Wolf whistle, their old tone, 1.4.19 gives them Oo la la. To change just one, open **Alert me about**, highlight the kind and use **Z** or **C** to pick and preview its tone. **P** plays it again, **T** mutes that kind and **D** restores all defaults. **Alert tones** turns off Drive Alerts audio. Your own MP3 or WAV files work as tones too: copy them into `~/quartermaster/tones`, or add one from the phone setup page. [Your own sounds](docs/guide/alerts.md#your-own-sounds).
- **Recon audio.** The separate Recon screen uses these same Flock, body-camera and adult device sound choices and mutes. Other Recon categories use its usual beep. **Settings > Alert sound** controls audio in Recon.
- **The banner.** A card at the bottom, just above the key hints, for 6 seconds, 10 for a body camera. **Alert position** can put it at the top instead; on the wardrive screen it then sits just under the counters. It never covers the counters, and **OK** still stops the wardrive. **Del** hides it at once; the alert stays in the list and the next new alert still shows. The icon pulses once a second for the first 3 seconds, then stays still. More of the same kind add to the card (×3) instead of replacing it. A more urgent kind takes its place at once; others wait their turn, and several waiting together show as one card, such as "3 new alerts". The wardrive screen counts the alerts, and **A** lists them.
- **Not too many.** A device alerts once while it is around. Flock and other fixed cameras alert once per drive, however often you pass them; body cameras and other moving devices alert again after they have been gone for 15 minutes (**Alert again (moving devices)**). The log still notes every pass. One camera heard on Wi-Fi and Bluetooth, a Bluetooth device that changes its address, and a Dragon Detector line about a camera the scan just heard are each one alert. Weak hints are saved but do not alert. Most kinds need two sightings first; cameras, Meta glasses, drones, hacker hardware, LoRaWAN networks and My alerts alert at once. A LoRaWAN network alerts once per drive.
- **Quiet for 10 minutes.** **Q** on the wardrive screen, on the alert list or while a banner shows: no tones and no banners for 10 minutes. Alerts are still listed and logged, and the wardrive screen shows how long is left, such as Q 9m, in place of the alert count. **Q** again ends it.
- **Alert tones.** A new detection requests its tone immediately, with playback separate from detection and logging. One complete tone plays at a time. Ordinary categories take turns during bursts, with up to 3 waiting tones per kind and a 30-second deadline for a waiting batch. Further requests are counted when the queue is full; their detections remain logged. **Settings > Diagnostics** shows the backlog and expired or refused tone requests. The selected sounds are prepared ahead to reduce startup delay. **Tone volume** sets the level in Drive Alerts and Recon, together with the system speaker volume and mute. Repeat-device rules and flood suppression remain as described in [Drive Alerts](docs/guide/alerts.md#not-too-many-alerts).
- **No alerts for this.** Open an alert from the list and press **N**: that device does not alert again, but it is still logged and uploaded, unlike an ignored network. Its address is kept, or its name when its Bluetooth address keeps changing; then anything with that name stops alerting. A device whose Bluetooth address keeps changing and that has no name, such as most Meta glasses, is silenced for this drive only. **Settings > No alerts for** lists the kept ones.
- **My alerts.** Up to 8 Wi-Fi or Bluetooth names, patterns or addresses that always alert, whatever kind of device: `veh` catches every name that starts with veh, `*` and `?` match any text, and capitals do not matter.
- **Dragon Detector.** Plug a [Dragon Detector](https://github.com/valleytechsolutions/dragon-detector) into USB and its alerts join in, graded the same way. Its radar hears what scanning cannot, such as Flock cameras that only send probe requests.

**Flock cameras with Deep scan off.** A normal wardrive finds a Flock camera from the Bluetooth signal of its battery or accessory, from the Wi-Fi network of the camera itself, and from Flock Safety's own address prefix. The check for the maker ID of the battery is the one that ESP32 Marauder's Flock Sniff makes. A name alone that other products use too, such as a network that is just called Flock, stays a weak hint and does not alert. With [Deep scan](#deep-scan) on, or a Dragon Detector on USB, the probe requests of a camera are heard as well. [How Flock cameras are found](docs/guide/alerts.md#how-flock-cameras-are-found) lists every sign and its grade. Detection is best effort: a device may be quiet as you pass it.

## Deep scan

Deep scan is off until you turn on **USB monitor mode** in the **Settings > Deep scan** section. Eligible USB Wi-Fi adapters then listen in monitor mode while a wardrive or Recon runs. **All USB** can use one adapter or several; **Auto** and **Off** under All adapters listen keep the spare-adapter rules below. It only listens: it never sends a frame. Deep scan works on both versions, because the Pi package and the ready Pi images have the radio helper too.

**Debug all USB** is an optional diagnostic choice on the same selector. Each eligible USB radio tests all its
enabled bands independently, while saved assignments and internal Wi-Fi remain protected. It can use more CPU
and power; see [USB monitor debug](docs/guide/deep-scan.md#usb-monitor-debug) for the controls and measured results.

- **Networks it hears use the same logging rules as ordinary scans.** Beacons and probe responses become WiGLE rows with the same columns, configured filters and GPS requirements. A network also found by a normal scan is still one device. Switching an adapter to listening can change which networks it hears.
- **Flock cameras from their probes.** Flock cameras send probe requests as they hop between channels, even with no network of their own. Deep scan uses the rules of flock-you: a probe from a Flock address prefix with the Flock fingerprint is medium evidence and alerts. Without the fingerprint it is a weak hint, unless the same sender probes on two channels that are far apart (such as 1 and 6) within 3 seconds, as Flock cameras do when they hop; then it alerts too. Probes heard on neighboring channels do not count, because one radio can be heard a channel or two away. Frames from or to a Flock prefix are weak hints. Espressif prefixes are left out on purpose, as SquachWatch does, because your own nodes and many smart plugs use them.
- **Disconnect floods.** Within 3 seconds, 12 disconnect frames from one sender, or 6 to everyone from one sender, or 24 to everyone from any senders, alert as a deauth flood (SquachWatch's rule).
- **Drones over Wi-Fi.** Drones that send Remote ID in Wi-Fi beacons or Wi-Fi NAN frames are heard, with their ID and position, in Recon and Drive Alerts.
- **Evil twins.** Raw beacons feed the evil twin check. Two access points from the same maker are never called twins. One access point heard on two channels at once, or both open and protected, is added to an evil twin alert as evidence.
- **Listen pattern.** Balanced listens on channels 11, 6 and 1 for 250 ms each, as flock-you does, then the other 2.4 GHz channels by how busy they are, then the busy 5 GHz channels. Flock first stays on 11, 6 and 1, with a pass over the other 2.4 GHz channels every fourth round.
- **Which adapter listens.** Never the built-in radio, never an adapter that is connected to a network, and never the only adapter that can scan 6 GHz. Every band of the listening adapter must still be covered: 6 GHz by another adapter that scans normally, 2.4 and 5 GHz by another adapter or by nodes. With an ALFA AWUS036AXM and a second USB adapter, the second one listens and the ALFA keeps 2.4, 5 and 6 GHz. With only the ALFA, this reserve-coverage choice keeps ordinary scanning. **All adapters listen > All USB**, with **Monitor adapter > Auto**, can instead use that single adapter for full enabled-channel monitoring across all three bands. **Monitor adapter** can pick one adapter instead of Auto. The Hardware screen shows which adapter listens and why the others do not.
- **All adapters listen.** On **Auto**, this works when two or more USB adapters can listen and **Monitor adapter** is on **Auto** too. Then as few adapters as possible keep scanning normally, while together they still cover every band that any adapter has. 6 GHz always stays on a 6 GHz adapter that scans normally. Every other USB adapter listens. Each listening adapter gets its own share of the channels. One keeps channels 11, 6 and 1 for Flock cameras. The other channels go to the adapter with the least to do, the busiest channels first, so the busy 5 GHz channels are spread out. A 6 GHz adapter also listens on the main 6 GHz channels while another 6 GHz adapter still scans normally. How many adapters may listen depends on how much CPU it costs to read their frames. This is measured during the drive, so the rest of the wardrive never waits. At the start of a drive 3 may listen, and later up to 6. The others keep scanning normally. When a listening adapter drops out, the others take over its channels at once. It listens again 1.5 seconds after it is back. **Off** keeps one listening adapter.
- **Direct scans.** Adapters on USB start their own sweeps through the radio helper instead of NetworkManager, for fresher results.
- **Radio tuning.** During a wardrive, power saving goes off on eligible USB adapters and their transmit power can be set to the limit your country allows, as the kernel reports it. Cleanup restores the recorded power-save state and returns transmit-power policy to automatic. Shared scans apply tuning through their existing owner. The country setting is never changed. The install keeps the 7 adapters that can listen, u-blox GPS receivers and nodes on the ESP32's own USB port from going to sleep while they are plugged in.
- **Bluetooth** works exactly as before.

Deep scan needs the radio helper, a small service that the install adds. It starts only when Quartermaster asks for it. It runs as its own user, with only the two network rights it needs. It takes only a fixed list of commands, and only from the users that the install lets in. It cannot change the country. The only frames it sends are the messages of [Biscuit node](docs/guide/biscuit.md) and [JCMK node](docs/guide/jcmk.md) mode to the Biscuit or the Dual Band Wardriver, on 2.4 GHz channel 6, while one of those modes runs. It never touches the built-in radio. It puts every adapter back when the wardrive stops, when the app closes or crashes, and when the helper itself is stopped. It can also reach the known Wi-Fi adapters on USB, but only to reset one that stopped working. After the first install, restart the Cardputer once, so that Quartermaster may use the helper. A ready Pi image needs no restart for this.

When a busy street costs too much CPU with several adapters listening, they go back to normal scans one at a time. With one listening adapter, Deep scan first drops data frames. Then it reads beacons less often, and then it stays on channels 11, 6 and 1. At last it hands the adapter back to normal scans, and the Hardware screen says so.

## Good to know

- Quartermaster only scans. It never joins a network by itself and never pairs with a Bluetooth device. **Settings > Home Wi-Fi** joins only the network you choose, with the built-in Wi-Fi, and never during a wardrive.
- Record only what is legal where you are, and respect the terms of the sites you upload to.
- The phone setup page uses plain HTTP on your local network, protected by a PIN that changes every time. Open it on a network you trust.
- Network and device names are whatever their owners made them. Quartermaster treats everything it hears as untrusted, and a broken broadcast cannot stop a wardrive.
- If something does go wrong, the reason is written to `~/quartermaster/errors.log`. Attach that file when you report a problem. On a ready Pi image, read it with `sudo cat ~/quartermaster/errors.log`.

## Build it yourself

```sh
sudo apt install git python3-pil python3-numpy python3-serial python3-pytest
git clone https://github.com/valleytechsolutions/Quartermaster
cd Quartermaster
python3 -m pytest tests
python3 tools/build_deb.py
```

The package lands in `build/`. Run these steps on Debian, Ubuntu, Raspberry Pi OS or the Cardputer itself. The first step installs what the tests and the build need from the system's own packages, and the last step needs `dpkg-deb`. `python3 tools/build_deb.py --target pi` builds the DIY package, `quartermaster-pi`, instead. `python3 tools/render_screens.py` draws every screen with sample data, which is how the pictures on this page are made. `python3 tools/render_screens.py --out docs/screens --diy` draws the DIY pictures.

On the Cardputer, `/usr/share/APPLaunch/bin/quartermaster --probe` lists the adapters and GPS ports it can see, and whether the Cap LoRa-1262 answers. On a DIY Pi, `quartermaster --probe` lists the display setting, the adapters and the GPS ports.

For developers, [docs/architecture.md](docs/architecture.md) explains how the code is put together: the processes, the threads, the way a sighting becomes a log row, and what each package does. [CONTRIBUTING.md](CONTRIBUTING.md) explains how to run the tests on both library sets, redraw the screens and build the packages.

## Credits

Quartermaster builds on this work and research:

- SquachWatch, created by Talking Sasquach, through [SquachWatch-CYD](https://github.com/skizzophrenic/SquachWatch-CYD) by skizzophrenic, GPL-3.0, at commit `b90ea77a3f057604a2d4b11c9384bb28a00c57df`: the detection types with their names and order, how trackers split into Samsung, Google and Tile, the camera, body camera, ALPR, doorbell, drone, glasses, fleet camera, dashcam, fleet router and smart speaker address prefixes with their registry grades, camera maker IDs, the grades of each signature, the Wi-Fi client look-up of Deep scan, hotspot names, AirTag owner and HomePod adverts, evil twin, flood and burst checks, My alerts, and the LoRaWAN frame layout, NetID registry and one-alert-per-operator rule.
- [Dragon Detector](https://github.com/valleytechsolutions/dragon-detector) by Valleytech Custom Solutions, MIT: the classifier Recon is ported from, its alert rules, its tone queue, the alerts it sends over USB, and the We-Vibe and Satisfyer services and the `LOVE-` names of its Adult Mode.
- Flock Noir (Your Pal Kal, MIT): Flock facts.
- [flock-you](https://github.com/colonelpanichacks/flock-you) by colonelpanichacks, MIT, with research by NitekryDPaul, DeFlockJoplin and wgreenberg. Deep scan's Flock probe tiers and IE signature come from flock-you, with community research by @NitekryDPaul and DeFlockJoplin. The name of a camera's own access point, `Flock-` and the end of its address, is documented by flock-you and Unified Blue.
- Deep scan's deauth, 5 GHz slice and evil-twin logic are ported from SquachWatch-CYD (GPL-3.0).
- OUI Spy, Unified Blue, Sky Spy and AXEOFF by colonelpanichacks, MIT: body camera research, and the Remote ID element that Parrot drones send.
- [nyanBOX](https://github.com/jbohack/nyanBOX) by jbohack, MIT: AirTag and Find My adverts.
- Fox hunt follows two fox hunts for small radios: [ChimeraBLE](https://github.com/MatthewKuKanich/ChimeraBLE) by Matthew Kukanich, GPL-3.0, whose Geiger-counter beeps come faster and higher as the signal grows, and the Fox Hunt of [POOM](https://github.com/The-POOM/the_poom) by THE POOM, MIT, whose heat levels each have their own beep, and whose readings are smoothed with a median and a moving average and only drop a level 3 dB below the step they climbed. Quartermaster's code is its own; the behavior and the sound follow theirs.
- [ESP32 Marauder](https://github.com/justcallmekoko/ESP32Marauder) by justcallmekoko, MIT: Pwnagotchi and DULT details, the maker ID check of its Flock Sniff for the batteries of Flock cameras, and the Remote ID element that Parrot drones send.
- The device list of [buttplug.io](https://github.com/buttplugio/buttplug), Copyright (c) 2016-2023 Nonpolynomial Labs, LLC, BSD-3-Clause, at commit `179b0d9306f519912c10bdddd111686622b7f63a`: the Bluetooth names, services and maker data of adult devices.
- The Adult Toys app of [Mayhem](https://github.com/portapack-mayhem/mayhem-firmware) for the HackRF PortaPack, GPL-2.0-or-later, and the BLE Spam app of [Momentum](https://github.com/Next-Flip/Momentum-Apps) for the Flipper Zero that it came from: the command advert of LoveSpouse toys.
- "BLE Theft Auto: Evaluating the Security of Aftermarket BLE-based Automotive Remote Control Systems" by researchers at UC San Diego ([paper](https://cseweb.ucsd.edu/~schulman/docs/sec26-bletheftauto.pdf)): the Bluetooth name pattern of KARR Security modules.
- The [Pineapple Pager node for Biscuit](https://github.com/hak5/wifipineapplepager-payloads/pull/396) for the Hak5 Pager by GSHD and [CodeHedge](https://github.com/CodeHedge): what a Pager node says to a Biscuit, which Biscuit node mode follows. The Biscuit Shop logo on the Node tile belongs to [BiscuitShop](https://biscuitshop.us).
- The [ESP32 Dual Band Wardriver](https://github.com/justcallmekoko/ESP32DualBandWardriver) by [justcallmekoko](https://github.com/justcallmekoko), MIT, and the Pager node in his [Hak5 Pager payloads](https://github.com/justcallmekoko/wifipineapplepager-payloads): what an external 6 GHz node says to a Dual Band Wardriver core, which JCMK node mode follows, and how a core shares channels out between its nodes, which Quartermaster's own nodes do too. The JCMK logo on the Node tile belongs to justcallmekoko.
- The Wardrift logo on the Stats pages belongs to [Wardrift](https://wardrift.net). The WiGLE and WDGWars logos, which the Stats pages read from the two sites, belong to [WiGLE](https://wigle.net) and [WDGWars](https://wdgwars.pl).
- The IEEE registration authority (address prefixes), the Bluetooth SIG assigned numbers, the Google Find Hub specification and OpenDroneID (ASTM F3411).
- [PINGEQUA Lab](https://www.pingequa.com/products/cardputer-adv-scout-cap) created the Scout Cap hardware and its [factory firmware adaptations](https://github.com/pingequalab/scout-cap-firmware). That firmware builds on 7h30th3r0n3's Evil-M5Project ESP32-C5 companion firmware, with both authors credited under its [MIT license](https://github.com/pingequalab/scout-cap-firmware/blob/main/LICENSE). Quartermaster maintains the experimental CardputerZero adaptation described in the [Scout Cap guide](docs/Scout-Cap.md).

### Thanks

- [justcallmekoko](https://github.com/justcallmekoko)
- [Code_Hedge](https://github.com/CodeHedge)
- Ekoms_Savior
- Jesse Hale
- ChrisDaCrunk
- Vileer from [Hacker Gadgets](https://hackergadgets.com)
- LocoSp
- Awok ([AWOK Dynamics](https://awokdynamics.com))
- [dag nazty](https://github.com/dagnazty)
- Talking Sasquach, creator of SquachWatch
- [PINGEQUA Lab](https://www.pingequa.com)

## Made by Valleytech Solutions

<p align="center">
  <img src="assets/brand/vts-logo-tile.png" width="140" alt="Valleytech Solutions logo">
  &nbsp;&nbsp;&nbsp;
  <img src="assets/brand/bwm-logo-tile.png" width="140" alt="BWM logo">
</p>

<p align="center">
  Quartermaster is made by <a href="https://github.com/valleytechsolutions">Valleytech Solutions</a>.<br>
  The same two logos sail on the ship at start-up and sit on the About screen of the CardputerZero.
</p>

<p align="center">
  <img src="docs/screens/about.png" width="320" alt="The About screen, with the Valleytech Solutions and BWM logos">
</p>

## License

Quartermaster is licensed under the GNU General Public License version 3 (GPL-3.0) from version 1.2.2. See [LICENSE](LICENSE). Releases before 1.2.2 remain under the MIT License.

Copyright (c) 2026 Valleytech Custom Solutions (Your Pal Kal).

The Inter and JetBrains Mono fonts are included under the SIL Open Font License. Their license files are next to the fonts.

The Quartermaster Node firmware images include ESP-IDF and other open source parts. Their licenses are in [quartermaster/assets/node-firmware-notices.txt](quartermaster/assets/node-firmware-notices.txt).
