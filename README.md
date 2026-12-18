# CC2LANOrcaPlugin

An OrcaSlicer plugin for the Elegoo Centauri Carbon 2 with Canvas, using the
printer's local network interface rather than Elegoo Cloud.

**Status: partly tested on real hardware.** Version 0.4.0 was installed in
OrcaSlicer 2.5.4 on Windows and used with a real Centauri Carbon 2 (firmware
02.02.00.03); 0.4.1 only fixed what that first run found, and on the same
machine it opened the tab without the unexpected permission prompt.
Installation, the tab, the permission prompts, live status (matched the
touchscreen), the light control with its confirmation, printer information,
the internal file list, print history, the external-spool read and the camera
worked, and the printer's raw replies for these were then read directly and
parsed correctly. Storage capacity did not work in 0.4.0 or 0.4.1, because the
printer nests its numbers under `internal`, which they did not read; 0.4.2
fixes that and has not yet been re-checked on the printer. Everything else,
including every other control, Canvas operations,
USB storage, uploads, printing and time-lapses, has been tested only against a
simulated (synthetic) CC2 and a stub of OrcaSlicer's embedded plugin API, so
treat it as unverified. Try it first with the printer idle, the plate clear and
the printer's own Stop within reach, and see the
[physical verification checklist](docs/lan-capabilities.md#physical-verification)
for what has been confirmed.

Use **CC2 LAN** to upload sliced files, inspect printer storage, map each
sliced tool to a Canvas tray, and explicitly start a print. The tab includes
live printer status, pause/resume/stop, heater/fan/light/speed controls,
homing/jogging and calibration, external spool and Canvas controls, print
history, and camera and time-lapse access on supported firmware.

The plugin can match a Canvas tray's material to an existing OrcaSlicer
filament preset and assign it to a project slot with confirmation. It does
not rewrite project colors, create presets, or replace OrcaSlicer's native
**Print** button. See the [LAN capability matrix](docs/lan-capabilities.md)
for supported operations, source evidence, and firmware boundaries.

This README describes current behavior and usage. See [HISTORY.md](HISTORY.md)
for project milestones and [LICENSE](LICENSE) for the Unlicense.

## Install in OrcaSlicer

1. Build the wheel with the command in the development section below; it is
   written to `dist/cc2_lan_orca_plugin-0.4.2-py3-none-any.whl`. If an earlier
   CC2 LAN plugin is installed, **uninstall it first**. OrcaSlicer derives a
   plugin's identity from the wheel's file name, so two versions are two
   plugins that cannot both be active, and installing a plugin again resets
   the permissions you granted it.
2. In OrcaSlicer 2.5.4 open **File > Plugins**, click the arrow next to
   **Browse plugins**, choose **Install local plugin**, and select the wheel.
   OrcaSlicer lists it as `cc2-lan-orca-plugin`; keep it activated with its
   **CC2 LAN** capability enabled, then open the **CC2 LAN** tab.
3. Activation installs the plugin's one dependency, `paho-mqtt==2.1.0`, into
   OrcaSlicer's shared plugin package folder using the bundled `uv` and a
   package index, not when the wheel is installed. The first activation
   therefore needs access to that index (or a mirror configured for
   OrcaSlicer, or a copy of the `paho` package placed in that folder); later
   activations work offline. Printer communication never uses a cloud service.
4. On the CC2 touchscreen, enable **Settings > LAN Only**. LAN and Elegoo
   Cloud modes are mutually exclusive; the plugin never falls back to WAN.
   In OrcaSlicer, open **CC2 LAN**, enter the printer's private IPv4 address
   and LAN access code, and select **Connect**.
5. OrcaSlicer asks before a plugin runs background threads or uses the
   network. Allow the prompts that name this plugin: background threads, your
   **printer's IP address**, and the local loopback address `127.0.0.1` that
   the MQTT library uses internally. Refuse any other address. The first
   **Connect** can stop with "OrcaSlicer blocked network access to the
   printer"; after you allow the prompt, select **Connect** again. The camera
   needs the same approval for the same address.
6. Use **Disconnect** to end the session. If the printer becomes unreachable
   the plugin clears its readings and does not reconnect or retry commands.
   Disabling the plugin or closing its tab also ends the session and the
   camera.
7. For the camera, enter the same private IP and select **Start camera**.
   The preview does not require the MQTT connection; when connected the
   plugin asks the printer for its stream address and accepts only the
   printer's own port 8080. Select **Capture still** to keep a frame in the
   tab, then **Save photo** if you want to keep it. Time-lapse recording and
   generation happen on the printer, not in the plugin.

The CC2's LAN protocol uses unencrypted HTTP (port 80) and MQTT (port 1883).
The MJPEG camera uses unauthenticated HTTP (port 8080). The access code is
sent in clear, and for the system-information and download requests also in
the URL query, as Elegoo's own software does. Use a trusted LAN. The plugin
does not save the access code, send it to the camera, display the serial
number, use a proxy, follow redirects, or send discovery broadcasts.

## Use the tab

- **Safety.** Every command that changes the printer first asks for
  OrcaSlicer's own confirmation dialog and proceeds only on **Yes**. That
  includes uploading a file, and the dialog lists what will be sent. A
  command that is not acknowledged is reported, never retried.
- **Responsiveness.** Status refreshes every 5 seconds, and one missed reply
  is not an error (three in a row end the session; the heading shows "not
  updating" meanwhile). Pause, resume and stop stay available while another
  operation or a file transfer is waiting for the printer.
- **Status.** Besides the job, temperatures, fans and Canvas, the tab shows
  the printer's raw state and sub-state codes, the filament sensor, and any
  fault codes the printer reports (for example filament runout).
- **Z jogging.** The Z direction has not been confirmed on a printer, so Z
  jogs are limited to 1 mm and labelled as unverified. Jog with the nozzle
  clear of the plate and compare the Z position shown before and after.
- **Material metadata.** The editor offers Elegoo's own filament list and
  derives the type, code and temperature range from your choice, as Elegoo's
  web panel does.
- **Times.** History times are the printer's own clock, shown as UTC. Deleting
  a history entry does not delete its recorded time-lapse video.

## Send and start a print

1. Export a sliced `.gcode` or `.gcode.3mf` from OrcaSlicer. In **CC2 LAN**,
   choose it under **Upload, files, and printing** and select **Upload without
   starting**. OrcaSlicer asks you to confirm the upload (file name and size).
   The printer receives a unique file name so this does not intentionally
   overwrite an existing job.
2. Select **Inspect uploaded file**, or inspect an existing file in printer
   or USB storage; USB folders open from the list, 20 entries per page. The
   printer must report the file's tool IDs.
3. Check the build plate and options. When using Canvas, explicitly select
   an occupied tray for every tool; the confirmation warns about a tray that
   reports no material, name or color. External-spool printing is restricted
   to jobs that report exactly one tool and to a printer whose filament
   sensor does not report an empty spool. Select **Confirm and start print**.
4. If the printer has no saved bed-leveling data it refuses to start (error
   1026). The tab says so and offers **Start with forced bed leveling**, which
   heats the bed and probes it first and needs its own confirmation. It is
   never sent automatically.

A new print starts only from an idle printer. Right after a print ends the
printer reports "finished" for a moment; uploads, deletions and time-lapse
requests are allowed then, but a new start waits until it is idle.

Printer files are staged in OrcaSlicer's plugin storage while transferring.
Temporary files are closed and removed when no longer needed. Uploads are
limited to 512 MiB and in-tab downloads to 128 MiB, and a transfer that
stalls or runs too slowly is stopped. A canceled or unacknowledged transfer
can leave a partial file on the printer. The printer does not send the file
it is printing, and a download of a file that no longer exists waits until
the printer gives up. A saved download keeps an expected extension (`.gcode`,
`.gcode.3mf`, `.mp4`, `.jpg`, `.png`); any other name gets `.bin` appended.

For comparison or diagnostics, OrcaSlicer's own **Device** tab can also use
**Elegoo Link** with the private IP and LAN access code. It is named **Device
(Web)** only when *Use printer agents instead of print hosts* is turned on in
Preferences, which is off by default. That tab is not required for the
plugin's workflows.

## Troubleshooting

- **"Nothing answered on port 80 of the printer"** (or port 1883), or any
  connection that times out: the printer is not accepting connections from
  this computer. Check that **LAN Only** is on, that the printer is awake, and
  that both are on the same network. In the one installation tested so far, a
  PC on a **Wi-Fi 7 MLO** connection could not reach the printer at all (no
  ping, no TCP connection) and everything worked as soon as the PC joined a
  non-MLO network of the same router. That is an observation about that one
  router and PC, not a general rule, but a router can drop traffic between an
  MLO or 6 GHz connection and a device on another band, and client isolation
  on a guest or IoT network does the same, so try a plain (non-MLO) network or
  a wired connection before suspecting the printer or the plugin.
- **"OrcaSlicer blocked network access to the printer"**: allow the
  permission prompt for your printer's address and select **Connect** again
  (install step 5). If you refused a prompt earlier, reinstalling the plugin
  resets its permissions.
- **"The printer did not acknowledge LAN registration"**: the plugin repeats
  the registration for about 12 seconds. Check that **LAN Only** is on and
  that no more than about four clients are connected to the printer.
- **The tab stays blank**: the page carries a Content-Security-Policy that
  allows only its own script and blocks every network request. It renders in
  OrcaSlicer 2.5.4 on Windows (WebView2), so the host's injected scripts are
  exempt there. If the tab stays blank on another platform, set the
  environment variable `CC2_LAN_DISABLE_CSP=1` before starting OrcaSlicer and
  report what happens.
- **Activation fails to install `paho-mqtt`**: see install step 3.

## Develop in PyCharm 2026.3.1

Open the repository folder in PyCharm and select
`.venv\Scripts\python.exe` as the project interpreter. The shared
**CC2 LAN tests** run configuration uses the selected interpreter.

Python 3.14 is the local development default; PyCharm also supports 3.15.
[OrcaSlicer 2.5.4 embeds Python 3.12.13](https://github.com/OrcaSlicer/OrcaSlicer/blob/v2.5.4/CMakeLists.txt),
so keep the plugin and its runtime dependencies compatible with Python 3.12.
PyCharm's interpreter does not change OrcaSlicer's embedded interpreter.

To recreate the environment, run tests, and build the installable wheel
from the repository root:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip wheel --no-deps --wheel-dir dist .
```

The tests use loopback HTTP and MQTT, a loopback fake printer, and a strict
stub of OrcaSlicer's embedded API that rejects what the real host rejects.
Run them under Python 3.12 as well (OrcaSlicer's version) with
`paho-mqtt==2.1.0` installed. Only part of the plugin has been exercised with
a real CC2 and OrcaSlicer (see the status above); the
[physical verification checklist](docs/lan-capabilities.md#physical-verification)
lists what has been confirmed and what to check first. Features found in
stock LAN source can still differ by firmware or fitted hardware; a rejected
or unacknowledged command is reported, not retried through WAN.

See [SECURITY.md](SECURITY.md) for the trust model and how to report a
security problem.
