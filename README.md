# Elegoo Centauri Carbon 2 with Canvas LAN

An OrcaSlicer plugin for the Elegoo Centauri Carbon 2 with Canvas, using the
printer's local network interface rather than Elegoo Cloud.

**Status: partly tested on real hardware.** Confirmed with OrcaSlicer 2.5.4 on
Windows and a real Centauri Carbon 2 (firmware 02.02.00.03): installation, the
tab and its title, the plugin's name and version in File > Plugins, the
permission prompts, live status of an idle printer (it matches the
touchscreen), printer information, the internal file list, print history, the
external-spool read (only of an unset holder), the camera, the notice bar, the
light buttons and jogging (both sent without a dialog), homing all axes, the Z
floor, the nozzle and bed temperature targets, and the fan speed controls with
the Fans table. Not yet confirmed on real hardware: the wording of the refusal
while earlier moves are still under way, of the notice for a printer that
reports no Z, and of the notices for a printer that is not idle or an axis
that is not homed; anything below Z 5mm; homing a single axis; the gap between
nozzle and plate (it has not been measured); every other control (speed,
pause, resume and stop, calibrations, rename); Canvas operations; USB
storage; uploads, printing and time-lapses; and printing from OrcaSlicer's own
Print button (the upload, and whether the plugin sees it finish). Those have
been tested only against a simulated printer and a stub of OrcaSlicer's
embedded plugin API, so treat them as unverified. Try it first with the
printer idle, the plate clear and the printer's own Stop within reach, and see
the
[physical verification checklist](docs/lan-capabilities.md#physical-verification)
for what has been confirmed.

Use the **Elegoo Centauri Carbon 2 with Canvas LAN** tab to upload sliced
files, browse the files in printer storage, map each sliced tool to a Canvas
tray, and explicitly start a print. The tab includes live printer status,
pause/resume/stop, heater/fan/light/speed controls, homing/jogging and
calibration, external spool and Canvas controls, print history, and camera and
time-lapse access on supported firmware.

The plugin can match a Canvas tray's material to an existing OrcaSlicer
filament preset and assign it to a project slot with confirmation. It does
not rewrite project colors, create presets, or replace OrcaSlicer's native
**Print** button. See the [LAN capability matrix](docs/lan-capabilities.md)
for supported operations, source evidence, and firmware boundaries.

The folder [`tools/cc2-dashboard/`](tools/cc2-dashboard/README.md) holds a
separate dashboard: one HTML file that talks MQTT over WebSocket to the
printer from a local file, with no server and nothing to install. It shows the
printer's state and the camera and, behind an **Unlock** button and a
confirmation for every command, can switch the chamber light, set fan speeds,
heater targets and the print speed, and pause, resume or stop a print. The
light, the fans and the heater targets have been used on a real printer while
it was idle; print speed, pause, resume and stop have not been used on one
yet.

This README describes current behavior and usage. See [HISTORY.md](HISTORY.md)
for project milestones and [LICENSE](LICENSE) for the Unlicense.

## Install in OrcaSlicer

1. Build the wheel with `.\.venv\Scripts\python.exe scripts\build_wheel.py`
   (see the development section below); it is written to
   `dist/elegoocentauricarbon2withcanvaslan-0.6.0-py3-none-any.whl`. If an
   earlier version of this plugin is installed, **delete it first** (in
   **File > Plugins**, right-click it and choose **Delete**). OrcaSlicer
   derives a plugin's identity from the wheel's file name, so two versions are
   two plugins that cannot both be active, and installing a plugin again
   resets the permissions you granted it.
2. In OrcaSlicer 2.5.4 open **File > Plugins**, click the arrow next to
   **Browse plugins**, choose **Install local plugin**, and select the wheel.
   OrcaSlicer lists it as `ElegooCentauriCarbon2withCanvasLAN`; keep it
   activated with its **Elegoo Centauri Carbon 2 with Canvas LAN** capability
   enabled, then open the **Elegoo Centauri Carbon 2 with Canvas LAN** tab.
3. Activation installs the plugin's one dependency, `paho-mqtt==2.1.0`, into
   OrcaSlicer's shared plugin package folder using the bundled `uv` and a
   package index, not when the wheel is installed. The first activation
   therefore needs access to that index (or a mirror configured for
   OrcaSlicer, or a copy of the `paho` package placed in that folder); later
   activations work offline. Printer communication never uses a cloud service.
4. On the printer's touchscreen, enable **Settings > LAN Only**. LAN and Elegoo
   Cloud modes are mutually exclusive; the plugin never falls back to WAN.
   In OrcaSlicer, open the **Elegoo Centauri Carbon 2 with Canvas LAN** tab,
   enter the printer's private IPv4 address and LAN access code, and select
   **Connect**.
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

The printer's LAN protocol uses unencrypted HTTP (port 80) and MQTT (port 1883).
The MJPEG camera uses unauthenticated HTTP (port 8080). The access code is
sent in clear, and for the system-information and download requests also in
the URL query, as Elegoo's own software does. Use a trusted LAN. The plugin
does not save the access code, send it to the camera, display the serial
number, use a proxy, follow redirects, or send discovery broadcasts.

## Use the tab

- **Safety.** Every command that changes the printer first asks for
  OrcaSlicer's own confirmation dialog and proceeds only on **Yes**. That
  includes uploading a file, and the dialog lists what will be sent. The
  exceptions are the light buttons and **Jog**, which send their command at
  once. A command that is not acknowledged is reported, never retried.
- **Responsiveness.** Status refreshes every 5 seconds, and one missed reply
  is not an error (three in a row end the session; the heading shows "not
  updating" meanwhile). Pause, resume and stop stay available while another
  operation or a file transfer is waiting for the printer.
- **Status.** Besides the job, temperatures, fans and Canvas, the tab shows
  the printer's raw state and sub-state codes, the filament sensor, and any
  fault codes the printer reports (for example filament runout). Fan speeds
  are shown as whole percent of the 0 to 255 scale the printer reports: the
  Part, Auxiliary and Chamber fans each showed 50% when set to 50%, and the
  Controller fan idles at 100%. Positions are shown to at most two decimals.
- **Notices.** The result of a command, and the reason a command was refused,
  appear in a bar at the top of the tab that stays in view while you scroll,
  also in a window smaller than the screen. An accepted command shows
  "Printer acknowledged the command."
- **Light and jogging.** The light buttons and **Jog** send their command at
  once, with no dialog. A jog needs an idle printer with the axis homed, and
  its step is -5mm, -1mm, 1mm or 5mm on X, Y or Z. A negative Z step moves the
  bed up, toward the nozzle, and a positive one moves it down; a +5mm step on
  X moves the head right and one on Y toward the back, seen from the front. A
  negative Z step is refused when it would take Z below 5mm, whatever its
  size, and when the printer reports no Z; at Z 5.33mm a -1mm step is refused
  with "Z is 5.33mm, so a -1mm step would take it below the 5mm floor. No
  command was sent." The check uses the Z the printer reports together with
  the Z steps the plugin has just sent, because the reported Z lags the
  motion. Positive Z steps and X and Y steps are not checked. Right after
  **Home** with all axes the printer reported Z 5.33mm, so every negative Z
  step is refused until a positive step has raised Z. On the tested printer
  the nozzle looked at least 5mm above the plate at Z 5.33mm (judged by eye,
  not measured); that Z 0 is the nozzle contact is not confirmed. Still make
  sure the nozzle and plate are clear before jogging.
- **Home.** **Home** with all axes, or with one axis, asks for OrcaSlicer's
  confirmation, which warns that the printer may heat the nozzle and run its
  fans while homing and asks you to make sure the printer is clear. Homing all
  axes took about 50s on the tested printer, from Z 20.33mm to X 52.5mm, Y
  264mm and Z 5.33mm, and the printer acknowledges only when it has finished,
  so the plugin waits up to 120s for the acknowledgement. The printer heated
  the nozzle by itself while homing (103°C shortly afterwards, 60°C on the
  touchscreen a few minutes later), so do not touch the nozzle after homing.
- **Narrow window.** On a narrow OrcaSlicer window the tab bar can blank the
  last tab's label; widening the window brings it back.
- **Material metadata.** The editor offers Elegoo's own filament list and
  derives the type, code and temperature range from your choice, as Elegoo's
  web panel does.
- **Times.** History times are the printer's own clock, shown as UTC. Deleting
  a history entry does not delete its recorded time-lapse video.

## Send and start a print

1. Export a sliced `.gcode` or `.gcode.3mf` from OrcaSlicer. In the
   **Elegoo Centauri Carbon 2 with Canvas LAN** tab, choose it under **Upload,
   files, and printing** and select **Upload without starting**. OrcaSlicer
   asks you to confirm the upload (file name and size). The printer receives a
   unique file name so this does not intentionally overwrite an existing job.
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
limited to 512MiB and in-tab downloads to 128MiB, and a transfer that
stalls or runs too slowly is stopped. A canceled or unacknowledged transfer
can leave a partial file on the printer. The printer does not send the file
it is printing, and a download of a file that no longer exists waits until
the printer gives up. A saved download keeps an expected extension (`.gcode`,
`.gcode.3mf`, `.mp4`, `.jpg`, `.png`); any other name gets `.bin` appended.

For comparison or diagnostics, OrcaSlicer's own **Device** tab can also use
**Elegoo Link** with the private IP and LAN access code. It is named **Device
(Web)** only when *Use printer agents instead of print hosts* is turned on in
Preferences. That tab is not required for the plugin's workflows.

## Print from OrcaSlicer's own Print button

OrcaSlicer's own **Print** button can upload the sliced file to the printer
over the LAN; it never starts the print. With this plugin's tab connected, the
plugin then looks for the new file in the printer's file list and offers it in
the tab, where you choose the filament and confirm the start exactly as for a
file you uploaded from the tab.

Set it up once:

1. In OrcaSlicer open **File > Preferences** (Ctrl+P), then **Developer** and
   **Experimental Features**, and turn off **Use printer agents instead of
   print hosts**. With it on, **Print plate** goes to OrcaSlicer's built-in
   placeholder agent, which reports success and does nothing.
2. In the printer row of the sidebar open the **Connection** icon. Set **Host
   Type** to **Elegoo Link**, **Hostname or IP** to the printer's private
   address and **API Key / Password** to its LAN access code, then select
   **Test** and **OK**. OrcaSlicer keeps the access code in the printer
   preset, in plain text, on this PC.
3. Use the system printer preset **Elegoo Centauri Carbon 2 0.4 nozzle**. A
   copy made by OrcaSlicer's printer wizard, named **Elegoo Elegoo Centauri
   Carbon 2 0.4 nozzle**, has a printer model that fails OrcaSlicer's check
   for this printer.

To print, connect the tab, slice, and select **Print**. When the upload ends,
the plugin compares the printer's internal file list with the one it read when
the upload began. If exactly one `.gcode` or `.gcode.3mf` file is new or
changed, the plugin inspects it, shows it under **Upload, files, and
printing** with its filament choices, says so in the notice bar, and
OrcaSlicer shows a notification that names the file. If the plugin cannot tell
which file was uploaded (none or several are new, the printer did not answer,
or the tab was not connected and idle when the upload began), the notice bar
says so and you choose the file in the list. If OrcaSlicer reports an upload
error, the notice bar shows its message. If the tab is not connected, the
plugin does nothing for an upload. Nothing starts a print by itself: **Confirm
and start print** still asks for OrcaSlicer's confirmation.

For each upload event it receives, the plugin writes one line to OrcaSlicer's
Python log that names the event and its code and nothing else, for example
`Elegoo Centauri Carbon 2 with Canvas LAN: OrcaSlicer upload event
UploadFinished, code Ok`.

Not yet confirmed on a real printer: the whole path, including whether
OrcaSlicer's upload-finished event reaches the plugin for this printer.

## Troubleshooting

- **"Nothing answered on port 80 of the printer"** (or port 1883), or any
  connection that times out: the printer is not accepting connections from
  this computer. Check that **LAN Only** is on, that the printer is awake, and
  that both are on the same network. Some routers drop traffic between a
  **Wi-Fi 7 MLO** or 6 GHz connection and devices on other bands, and guest or
  IoT networks with client isolation do the same. If neither ping nor a TCP
  connection reaches the printer, try a non-MLO or wired connection before
  suspecting the printer or the plugin.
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
  environment variable `CENTAURI_CANVAS_DISABLE_CSP=1` before starting OrcaSlicer and
  report what happens.
- **Activation fails to install `paho-mqtt`**: see install step 3.

## Develop in PyCharm 2026.3.1

Open the repository folder in PyCharm and select
`.venv\Scripts\python.exe` as the project interpreter. The shared run
configuration in `.run` uses the selected interpreter.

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
.\.venv\Scripts\python.exe scripts\build_wheel.py
```

The build script writes the wheel to `dist\` with LF line endings in its
metadata and checks the result.

The tests use loopback HTTP and MQTT, a loopback fake printer, and a strict
stub of OrcaSlicer's embedded API that rejects what the real host rejects.
Run them under Python 3.12 as well (OrcaSlicer's version) with
`paho-mqtt==2.1.0` installed. Only part of the plugin has been exercised with
a real Centauri Carbon 2 and OrcaSlicer (see the status above); the
[physical verification checklist](docs/lan-capabilities.md#physical-verification)
lists what has been confirmed and what to check first. Features found in
stock LAN source can still differ by firmware or fitted hardware; a rejected
or unacknowledged command is reported, not retried through WAN.

See [SECURITY.md](SECURITY.md) for the trust model and how to report a
security problem.
