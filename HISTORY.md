# History

## 2026-12-17

- Created CC2LANOrcaPlugin and initialized the public GitHub repository on
  `master` with the Unlicense.
- Added the initial Python plugin tab and its read-only CC2 LAN connection
  check, based on the official Elegoo Link SDK and OrcaSlicer plugin API.
- Packaged the plugin as an OrcaSlicer-installable wheel and added a shared
  PyCharm test configuration. Added LAN telemetry, Canvas tray display, and
  confirmed pause, stop, and auto-refill controls.
- Added live LAN camera preview and still capture, plus setup instructions for
  OrcaSlicer's built-in Elegoo Link Device panel.
- Added plugin-side G-code upload and explicit Canvas-mapped print start,
  LAN printer and filament controls, storage/history, time-lapse access, and
  assignment to existing OrcaSlicer filament slots. Compared the request
  shapes with ElegooSlicer's LAN source and the SDK; the audit below found
  mismatches that this comparison had missed.

## 2026-12-17: audit and 0.4.0

- Audited 0.3.0 in three read-only passes (security, Elegoo protocol
  cross-check, OrcaSlicer integration) against pinned Elegoo SDK,
  ElegooSlicer and OrcaSlicer 2.5.4 sources. They produced 49 findings and
  confirmed the LAN-only design: no cloud code, no WAN fallback.
- Released 0.4.0 with a new version so its wheel can be told apart from the
  audited 0.3.0 install. Printer I/O, prompts and confirmations moved off
  OrcaSlicer's UI thread, with absolute deadlines on every HTTP operation,
  cancellable waits, vendor acknowledgement limits, paced requests, and a
  separate lane that keeps pause, resume and stop available during long
  operations and transfers.
- Fixed the protocol mismatches the audit found: external-spool reads, error
  1026 with an explicit forced-leveling start, file paging and USB request
  shapes, registration retry, state and sub-state names, printer faults and
  the filament sensor, error-code names, Elegoo's filament table for the
  material editor, and the camera stream address.
- Hardened the plugin: no proxy for MQTT, a packet-size cap, one sanitizer
  for printer text, richer sanitized confirmation dialogs including one for
  uploads, a download-name allow-list, a camera frame-rate cap, a conservative
  charset for free text, and a Content-Security-Policy on the tab.
- Rebuilt the tests around a strict stand-in for OrcaSlicer's API, a loopback
  fake printer with vendor-shaped replies and misbehaviours, and hostile-peer
  cases; the panel was also checked in a real browser engine.
- An independent review of these changes found and fixed further problems
  before release: a stop now replaces a pause that is still being confirmed,
  a printer that stops acknowledging MQTT messages ends the session instead
  of letting requests queue, transfers and the camera's stream lookup cancel
  promptly, file work no longer holds the tab's lock, and the file list's
  page counter can no longer drift. The fixes are covered by tests, and the
  page counter by a real-browser check.
- Added SECURITY.md and corrected the README and capability notes.

## 2026-12-18: first publication

- Committed and published the project as it stands (version 0.4.0). Everything
  was tested only against a simulated (synthetic) CC2 printer on loopback and
  a strict stub of OrcaSlicer's embedded API, on Python 3.12 and 3.14. No real
  OrcaSlicer or printer has been used yet; the first test with OrcaSlicer
  2.5.4 and a real CC2 with Canvas is the next step.

## 2026-12-18: first run on real hardware, 0.4.1

- Installed 0.4.0 in OrcaSlicer 2.5.4 on Windows and used it with a real
  Centauri Carbon 2 (firmware 02.02.00.03) for the first time. Installation,
  the tab, the permission prompts, live status, the light control with its
  confirmation, printer information, the internal file list, storage
  capacity, print history, the external-spool read and the camera worked;
  everything else is still tested only against simulators.
- The printer was unreachable at first from a PC on a Wi-Fi 7 MLO connection
  (no ping and no TCP connection on ports 80, 1883 and 8080, and the PC's
  neighbor-table entry for the printer never became Reachable, alternating
  between Stale and Probe) and worked as soon as the PC joined a non-MLO
  network of the same router. Recorded as an observation about that setup,
  not as a rule.
- Fixed in 0.4.1 what the first run found: OrcaSlicer asked for a broad,
  targetless file-write permission when the tab first opened, because loading
  the page imported standard-library modules whose bytecode OrcaSlicer's
  Python then wrote, and the page is now read by path. A failed connection
  now says which port nothing answered on, or that the connection was refused
  or has no route, instead of one generic timeout message. A test fails if
  building the page imports a module for the first time, and the test stub
  flags a file descriptor opened by plugin code.
- Checked on the same machine with the cached bytecode deleted: 0.4.1 built
  its tab without a dialog, a new bytecode file or an event-level permission
  grant.

## 2026-12-18, later: the printer's own replies, read directly, 0.4.2

- With the plugin disconnected, the printer's replies were read with a
  separate client and then with the plugin's own client (read-only requests,
  2.5s apart, plus one camera connection). Everything the plugin reads
  parsed as expected: attributes, live status (five fans, a chamber
  temperature, the filament sensor as an integer, an empty fault list),
  Canvas (trays that keep their metadata but hold no filament are `Empty`),
  the external spool, history, file-list paging and file details.
- **Correction:** storage capacity did not work in 0.4.0 or 0.4.1. The entry
  above counted it as working on a user's report without detail; the printer
  nests the numbers under `internal`, which the plugin did not read, so the
  capacity button reported an error. Fixed in 0.4.2 (a flat reply is still
  accepted); not yet re-checked on the printer.
- The access code has to be in the URL query: a system-information request
  with the code only in the `X-Token` header is refused with HTTP 401. The
  stream address from `1042` is `http://<printer>:8080/?action=stream`, which
  the plugin accepts; the stream runs at about 20 frames per second and a
  status request is still answered in about 25ms while it runs. The details
  of one file were identical across reads a minute apart, so the check that a
  file has not changed is safe on this firmware.
- The plugin's MQTT close could be a reset on Windows, losing the DISCONNECT,
  when a reply arrived at the wrong moment (found through a flaky test, not on
  the printer). It now winds the connection down before closing; the printer
  closes its side within about 15ms.
- Sanitized copies of the printer's replies (names, ids, times, serial number
  and address replaced) are now test fixtures, and tests run them through the
  whole stack, including the camera's own framing.

## 2026-12-19: light and jog without a dialog, 0.4.3

- On the user's decision, the light buttons and **Jog** (X, Y or Z by -5mm,
  -1mm, 1mm or 5mm) now send their command at once, without OrcaSlicer's
  confirmation dialog. Every other command that changes the printer still
  asks first.
  What still applies to these two: the fixed set of actions the tab can
  select, validated parameters, the fresh status read and readiness check
  before sending, the homed-axis check for jogs, one operation at a time, the
  pending state and the result notice. The no-dialog build has been tested
  only against simulators.
- The Z direction was observed on the printer. In a live plugin session on
  0.4.2 (firmware 02.02.00.03, printer already homed) the user used the
  plugin's own Jog with 1mm steps and saw Z -1 move the tray up toward the
  nozzle and Z +1 move it down, as the vendor panel's convention has it. No Z
  readings were taken and only 1mm steps were tried. On that basis the 1mm
  limit on Z jogs and the "direction unverified" label and warning are gone,
  and the tab says which way Z moves. 5mm Z steps, the X and Y directions,
  homing from the plugin and the no-dialog light and jog have not been
  exercised on the printer.
- Removed the storage capacity button and request, including the 0.4.2 reading
  of the nested reply. A read-only probe of the printer found that `1048`
  reports 511,647,744 bytes in total, and the same figures for every
  `storage_media` value (`local`, `u-disk` and `sd-card`, no drive inserted);
  that its used figure went from 18,276,352 to 32,940,032 bytes during the day
  with no change to the file list; and that the touchscreen shows 0.3GB used
  of 6.3GB. No LAN request known to the plugin returns the touchscreen's
  figure, so a "used of total" line would mislead. The plugin sends no `1048`
  and shows no capacity; the sanitized reply stays in the test fixtures. A
  file count and size summary is possible future work.
- All 221 tests pass on Python 3.14 and on OrcaSlicer's bundled Python 3.12.13
  with `paho-mqtt==2.1.0`. The built wheel's own page was also run in a real
  browser engine (headless Edge) against a stub of the host: no script errors,
  and the jog and light buttons posted the expected messages, including Z by
  -5mm and 5mm.

## 2026-12-19, later: a Z floor and fan percentages, 0.4.4

- A read-only status check of the printer at 00:45Z found Z at 10.33mm. It
  had been 97.33mm at 00:12Z, with X and Y unchanged. That is a move of
  -87mm, possible only with many 5mm negative Z steps (bed up, toward the
  nozzle) during the user's two short sessions on 0.4.3, which sends them
  without a dialog. If Z 0 is the nozzle contact (likely, unverified), the bed
  was left about 10mm below the nozzle.
- On the user's decision ("Floor at Z 5"), a negative Z step of any size is
  now refused, still without a dialog, when it would take Z below 5mm, and
  when the printer reports no Z. Positive Z steps and X and Y steps are not
  checked. A move's acknowledgement only means the printer accepted it, and
  the Z it reports lags the motion, so a run of quick clicks could each pass
  a check made against the reported Z alone and together cross the floor. The
  check therefore also counts the Z steps the plugin has already sent, using
  the lower of that expected Z and the reported Z, until the reported Z comes
  within 0.5mm of it or 30 seconds have passed (just over the 25 seconds the
  vendor panel allows a move). A step the printer rejects is not counted; one
  that is not acknowledged is. The refusal names the current Z and the floor.
  The floor has been tested only against simulators, including one whose
  reported Z lags the commanded move.
- The Fans table now shows whole percent instead of the printer's raw value,
  and the tab no longer receives the raw value. The scale was read from the
  Chamber fan on the real printer: set to 50% (the plugin sends 128) it reads
  back 127.0, and the Controller fan idles at 255.0, so the raw scale is 0 to
  255 and percent is round(raw x 100 / 255). Only the Chamber fan had been
  measured at that point.
- All 232 tests pass on Python 3.14 and on OrcaSlicer's bundled Python 3.12.13
  with `paho-mqtt==2.1.0`. Each new rule was also broken on purpose in memory
  (a floor that never refuses, one that always refuses, no memory of the steps
  sent, a missing Z allowed, positive steps refused below the floor, a floor
  off by a hair, a rejected step remembered, an unacknowledged step forgotten,
  no expiry, no release on arrival, a page that does not keep the memory, and
  a fan conversion that returns the raw value, truncates or keeps the raw
  value) and the tests failed each time. The built wheel's own page was run in
  a real browser engine (headless Edge) against a stub of the host: the Fans
  table showed 50%, 50%, 100%, a dash and 0% for raw 127, 128, 255, no
  speed and 0, no raw value or tooltip appeared, the Jog note and a refusal
  notice showed as sent, and there were no script errors.

## 2026-12-19, even later: Round 5 on the real printer, a new name, 0.5.0

- Round 5, done by the user (not by an agent) on a real printer (firmware
  02.02.00.03) with the 0.4.4 tab on 2026-12-19:
  - The light on and off buttons send without a dialog and work.
  - Jog Z +1mm, -1mm, +5mm and -5mm moved the bed as the tab says (negative
    up toward the nozzle, positive down); the reported Z went 62.33mm to
    63.33mm, 63.33mm to 62.33mm, 62.33mm to 67.33mm and 67.33mm to 62.33mm.
  - Jog X +5mm moved the head right and Y +5mm toward the back, seen from the
    front; the reported X and Y changed by the size and sign of each step for
    +1mm, -1mm, +5mm and -5mm on both axes.
  - Home with all axes asked for OrcaSlicer's confirmation and finished
    normally in about 20s. Right after it the tab reported X 52.5mm, Y 264mm
    and Z 5.33mm. With the 5mm floor, every negative Z step is refused until a
    positive step has raised Z.
  - Z floor: from Z 17.33mm three quick -5mm clicks gave two accepted and the
    third refused, with Z settling at 7.33mm within about 3s. Repeated -1mm
    presses stopped at Z 5.33mm, and every press that would have gone below
    5mm was refused without moving the bed (known from the Z reading and the
    bed; the user did not see the refusal text).
  - Fans table: with the Part, Auxiliary and Chamber fans each set to 50%
    (each asked for confirmation) it showed Part 50%, Auxiliary 50% and
    Chamber 50%, with Controller at 100% at idle; each went back to 0.
  - The nozzle set to 100°C and the bed to 40°C each asked for confirmation,
    reached the value and went back to 0.
  - Clearance: at Z 5.33mm the nozzle looked at least 5mm above the plate (by
    eye, not measured), and nothing touched or scraped. That Z 0 is the nozzle
    contact is not confirmed.
  - Still unconfirmed: the wording of the refusal and acknowledgement notices,
    anything below Z 5mm, Canvas operations, calibrations, USB storage,
    uploads, printing and time-lapses, speed, and pause, resume and stop. The
    user did not see the refusal text because the notice sat under the Pause,
    Resume and Stop buttons at the top of the page while the Jog form was
    scrolled into view in a window smaller than the screen.
- The notice (the result of a command, or the reason it was refused) now sits
  in a bar at the top of the tab that stays in view while the page scrolls. It
  keeps its role as a status region, reserves its height so nothing moves when
  a message arrives, is hidden while empty, and also shows while the printer
  is disconnected (it used to sit in the part of the page that is hidden
  then). With no dialog for the light and jog it is the only feedback besides
  the readings. A browser check at about 900 by 600 pixels (headless Edge,
  stubbed host) confirmed that the bar stays inside the viewport and clear of
  the Jog button at the default scroll position and with the Jog form scrolled
  into view.
- Renamed what the user sees. The project name is
  `ElegooCentauriCarbon2withCanvasLAN` (shown verbatim in File > Plugins; the
  wheel is `elegoocentauricarbon2withcanvaslan-0.5.0-py3-none-any.whl`), the
  tab and dialog title is `Elegoo Centauri Carbon 2 with Canvas LAN` (one
  constant), and the summary describes printing, controlling and monitoring
  over the local network only. The import package is now `centauri_canvas`
  (it was `cc2_lan_orca_plugin`), the package class is `CentauriCanvas`, and
  the variable that switches the page policy off is
  `CENTAURI_CANVAS_DISABLE_CSP`. OrcaSlicer identifies a plugin by its wheel
  file name, so this is a different plugin from 0.4.4: the old one,
  `cc2-lan-orca-plugin`, is deleted in File > Plugins before the new wheel is
  installed.
- Path length, measured on the real install on the author's machine after the
  first activation of 0.5.0 (by the hardware verification session):
  - OrcaSlicer names the folder under `__whl_extracted__` after the import
    package, so a wheel is extracted to
    `...\<wheel file name>\__whl_extracted__\<package>\<package>\` and the
    bytecode cache under `python\pycache` mirrors that path.
  - The longest installed file path is 216 characters.
  - The bytecode cache holds 11 of the 13 `.pyc` files. The two missing ones,
    `materials` and `telemetry`, are exactly the modules whose cache path is
    246 characters, the longest of the 13.
  - CPython writes each `.pyc` through a temporary name (the final path plus
    a dot and an id, about 14 characters), so the working limit on this
    machine is about 245 characters, not 259 (what the 260-character Windows
    path limit leaves).
  - The plugin is unaffected: CPython skips a failed bytecode write and
    compiles the module again at each load, and nothing is logged.
  - Each extra character in the Windows user name costs 2 characters (the
    data folder is in the cache path twice), so a user name one character
    longer would also lose `__init__` and `transfer`.
- `scripts/build_wheel.py` now builds the wheel. setuptools writes METADATA
  with CRLF on Windows and OrcaSlicer keeps the `\r` in the plugin's name and
  version. The script builds in a clean tree, rewrites METADATA (and any other
  dist-info text file with a CR) with LF, updates RECORD, keeps the entry order
  and verifies the result; METADATA had 239 CR bytes before and has 0 after.
- Units follow one rule: a unit symbol directly after its number with no space
  (3mm, 50%, 100°C, 20s, 105.9MiB, 21fps); spelled-out words keep their space
  (3 seconds, 24 files, 100 degrees Celsius). It is applied to the tab, every
  notice and dialog, README, SECURITY.md, the capability notes and this file (a
  literal quote of an old string is left as it was), recorded in AGENTS.md and
  enforced by a test on the shipped files. Positions are shown to at most two
  decimals (Z 5.33mm, not 5.331297); the floor still uses the exact reported
  values.
- All 238 tests pass on Python 3.14 and on OrcaSlicer's bundled Python 3.12.13
  with `paho-mqtt==2.1.0`. The new rules were also broken on purpose in memory
  (a spaced unit in the page, the README and the source, the old title, an old
  name in the README, a carriage return left in METADATA or not reported, a
  notice that is not sticky or sits under the buttons) and a test failed each
  time. The built wheel was extracted and imported as `centauri_canvas` under
  3.12, and its own page passed the browser check (27 checks in a window of
  876 by 508 pixels) while the same check failed on pages whose notice is not
  kept in view.

## 2026-12-19, and after: Round 6 on the real printer, Home, the Print button, 0.6.0

- The CC2 dashboard was added to the repository under `tools/cc2-dashboard/`:
  one HTML file that talks MQTT over WebSocket (port 9001) to the printer from
  a local file, with no server and nothing to install. It shows the printer's
  state and the camera and, behind an Unlock button, a confirmation and a
  fresh status read, sends seven commands: the chamber light, fans, heater
  targets, print speed, pause, resume and stop. Its 137 unit tests pass on
  Node 22 and on Node 24 (run again here); its builder also reports browser
  runs in Chrome, Edge and Firefox against a simulator and a mutation run of
  49 faults, all caught. On a real printer, while idle, its display, the
  light, the fans and the heater targets were used. README.md, AGENTS.md, the
  capability notes and SECURITY.md point to it. A usage comment in its
  simulator named an address of the development PC (a virtual network
  adapter, not the printer); it now holds a placeholder, and AGENTS.md says
  that no real address, access code, serial number or MAC address goes into a
  commit, a fixture, a document or a comment. The commit that added the
  dashboard keeps the old comment.
- Round 6, done by the user (not by an agent) on a real printer (firmware
  02.02.00.03) with the 0.5.0 tab on 2026-12-19:
  - The notice bar stayed in view in a window smaller than the screen,
    scrolled down to the Jog form.
  - A -1mm Z step at Z 5.33mm was refused with "Z is 5.33mm, so a -1mm step
    would take it below the 5mm floor. No command was sent.", and "Printer
    acknowledged the command." appeared after an X jog, the light, a fan
    command and Home all.
  - The tab and dialog titles read the full title, and File > Plugins listed
    the plugin as ElegooCentauriCarbon2withCanvasLAN 0.5.0.
  - X +1mm and then -1mm returned to 52.5mm. The light and every jog press had
    no dialog.
  - The Fans table showed 50% and then 0% for the Chamber fan.
  - Home all landed at X 52.5mm, Y 264mm and Z 5.33mm again, from Z 20.33mm.
    It took about 50s, timed to the acknowledgement; Round 5 had recorded
    about 20s for the same move, and the timed figure is the one used. The
    printer heated the nozzle and ran its fans by itself during it: the nozzle
    read 103°C shortly afterwards, and 60°C on the touchscreen a few minutes
    later.
  - On a narrow window OrcaSlicer's tab bar blanks the last tab's label and
    restores it when the window is widened.
  - Still unconfirmed: the wording of the refusal while earlier moves are
    still under way, of the notice for a printer that reports no Z, and of the
    notices for a printer that is not idle or an axis that is not homed;
    homing a single axis; the gap between nozzle and plate (there is no
    measuring device); the stock upload path and the plugin's handling of
    OrcaSlicer's upload events.
- Home: the acknowledgement limit was 50s, the vendor panel's value, which
  left almost no margin against a homing that takes about 50s; it is now 120s.
  The confirmation now reads "Home XYZ? The printer may heat the nozzle and
  run its fans while homing. Make sure the printer is clear." (with the axis
  in place of XYZ for a single axis), because the printer heats the nozzle by
  itself while homing.
- Printing from OrcaSlicer's own Print button. Reading OrcaSlicer 2.5.4's
  source and wiki (no printer contact) showed that, with printer agents off
  and an Elegoo Link host set, the button uploads the sliced file to the
  printer and never starts it, and that OrcaSlicer raises upload events to
  every loaded capability. The plugin now handles `UploadStarted` and
  `UploadFinished`:
  - The handler does no file, network or UI work and never raises. It writes
    one line to OrcaSlicer's Python log (the event and its code, never a file
    name or path), ignores every other event, and only while the tab is
    connected queues a record for the commands worker.
  - When the upload starts and the tab is connected and idle, the worker reads
    the printer's internal file list (20 entries per page, up to 10 pages) and
    keeps each sliced file's creation time and size. After a successful finish
    it reads the list again straight away and then every 2s for up to 20s,
    until exactly one `.gcode` or `.gcode.3mf` entry is new or differs. It
    inspects that file and puts it in the tab as a file uploaded from the tab
    would be, so the Canvas mapping, OrcaSlicer's confirmation, the readiness
    checks and the bed-leveling rules are unchanged. A banner in the file's
    details says that OrcaSlicer uploaded it, and OrcaSlicer shows one
    notification, from the worker thread, that names the printer-side file.
  - No entry, several entries, a finish the tab did not see begin, a printer
    that does not answer, and an error code from OrcaSlicer (its message,
    cleaned) are reported in the notice bar, and the user chooses the file in
    the list.
  - No print starts by itself in any of these paths, nothing is done while the
    tab is not connected, and the plugin asks for no new permission and opens
    no listener. The event does not say which printer an upload was for.
  - None of this has run in OrcaSlicer yet. Whether the events reach the
    plugin for this host is the open question, and the log line is there to
    answer it.
- The README describes printing from OrcaSlicer's own Print button: turn off
  *Use printer agents instead of print hosts*, set Host Type Elegoo Link in
  the Connection dialog, and use the system preset rather than a wizard-made
  copy, whose printer model fails OrcaSlicer's check for this printer.
  OrcaSlicer keeps the access code in the printer preset in plain text on the
  PC, and with printer agents on, **Print plate** goes to OrcaSlicer's
  built-in placeholder agent and does nothing.
- All 264 tests pass on Python 3.14 and on OrcaSlicer's bundled Python 3.12.13
  with `paho-mqtt==2.1.0` (238 before, plus the Home, observer, stand-in,
  lazy-import, banner and file-list tests). The test stand-in for OrcaSlicer's
  API now has the lifecycle events and codes, the event context and
  `push_notification`, and flags a printer request, a dialog, a notification
  or a file open inside a handler. The new rules were also broken on purpose
  in memory (the handler reading the printer or pushing the notification
  itself, queuing work while the tab is not connected, writing no log line or
  one with the file name, treating every event or an error code as an upload,
  an uncleaned error message, a print started after the offer, a notification
  with a path or without a guard, the first of several files taken, a changed
  file ignored, no polling window, a result or a baseline after the session
  ended, a missing or another session's baseline, a baseline surviving a
  warning, a busy tab taking a baseline, and the old Home prompt and limit)
  and a test failed each time. The built wheel was extracted and imported as
  `centauri_canvas` under 3.12 (one capability, the same permissions), and its
  own page passed the browser check (85 checks in a window of 876 by 508
  pixels, including the banner and the new notices) while the same check
  failed on pages whose banner ignores the printer state or the file, builds
  its text as HTML, or whose notice is not kept in view.
