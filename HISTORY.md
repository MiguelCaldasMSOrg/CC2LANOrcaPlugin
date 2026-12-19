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
  2.5 s apart, plus one camera connection). Everything the plugin reads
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
  status request is still answered in about 25 ms while it runs. The details
  of one file were identical across reads a minute apart, so the check that a
  file has not changed is safe on this firmware.
- The plugin's MQTT close could be a reset on Windows, losing the DISCONNECT,
  when a reply arrived at the wrong moment (found through a flaky test, not on
  the printer). It now winds the connection down before closing; the printer
  closes its side within about 15 ms.
- Sanitized copies of the printer's replies (names, ids, times, serial number
  and address replaced) are now test fixtures, and tests run them through the
  whole stack, including the camera's own framing.

## 2026-12-19: light and jog without a dialog, 0.4.3

- On the user's decision, the light buttons and **Jog** (X, Y or Z by -5, -1,
  1 or 5 mm) now send their command at once, without OrcaSlicer's confirmation
  dialog. Every other command that changes the printer still asks first.
  What still applies to these two: the fixed set of actions the tab can
  select, validated parameters, the fresh status read and readiness check
  before sending, the homed-axis check for jogs, one operation at a time, the
  pending state and the result notice. The no-dialog build has been tested
  only against simulators.
- The Z direction was observed on the printer. In a live plugin session on
  0.4.2 (firmware 02.02.00.03, printer already homed) the user used the
  plugin's own Jog with 1 mm steps and saw Z -1 move the tray up toward the
  nozzle and Z +1 move it down, as the vendor panel's convention has it. No Z
  readings were taken and only 1 mm steps were tried. On that basis the 1 mm
  limit on Z jogs and the "direction unverified" label and warning are gone,
  and the tab says which way Z moves. 5 mm Z steps, the X and Y directions,
  homing from the plugin and the no-dialog light and jog have not been
  exercised on the printer.
- Removed the storage capacity button and request, including the 0.4.2 reading
  of the nested reply. A read-only probe of the printer found that `1048`
  reports 511,647,744 bytes in total, and the same figures for every
  `storage_media` value (`local`, `u-disk` and `sd-card`, no drive inserted);
  that its used figure went from 18,276,352 to 32,940,032 bytes during the day
  with no change to the file list; and that the touchscreen shows 0.3 GB used
  of 6.3 GB. No LAN request known to the plugin returns the touchscreen's
  figure, so a "used of total" line would mislead. The plugin sends no `1048`
  and shows no capacity; the sanitized reply stays in the test fixtures. A
  file count and size summary is possible future work.
- All 221 tests pass on Python 3.14 and on OrcaSlicer's bundled Python 3.12.13
  with `paho-mqtt==2.1.0`. The built wheel's own page was also run in a real
  browser engine (headless Edge) against a stub of the host: no script errors,
  and the jog and light buttons posted the expected messages, including Z by
  -5 and 5 mm.

## 2026-12-19, later: a Z floor and fan percentages, 0.4.4

- A read-only status check of the printer at 00:45Z found Z at 10.33 mm. It
  had been 97.33 mm at 00:12Z, with X and Y unchanged. That is a move of
  -87 mm, possible only with many 5 mm negative Z steps (bed up, toward the
  nozzle) during the user's two short sessions on 0.4.3, which sends them
  without a dialog. If Z 0 is the nozzle contact (likely, unverified), the bed
  was left about 10 mm below the nozzle.
- On the user's decision ("Floor at Z 5"), a negative Z step of any size is
  now refused, still without a dialog, when it would take Z below 5 mm, and
  when the printer reports no Z. Positive Z steps and X and Y steps are not
  checked. A move's acknowledgement only means the printer accepted it, and
  the Z it reports lags the motion, so a run of quick clicks could each pass
  a check made against the reported Z alone and together cross the floor. The
  check therefore also counts the Z steps the plugin has already sent, using
  the lower of that expected Z and the reported Z, until the reported Z comes
  within 0.5 mm of it or 30 seconds have passed (just over the 25 seconds the
  vendor panel allows a move). A step the printer rejects is not counted; one
  that is not acknowledged is. The refusal names the current Z and the floor.
  The floor has been tested only against simulators, including one whose
  reported Z lags the commanded move.
- The Fans table now shows whole percent instead of the printer's raw value,
  and the tab no longer receives the raw value. The scale was read from the
  Chamber fan on the real printer: set to 50 % (the plugin sends 128) it reads
  back 127.0, and the Controller fan idles at 255.0, so the raw scale is 0 to
  255 and percent is round(raw x 100 / 255). Only the Chamber fan has been
  measured so far.
- All 232 tests pass on Python 3.14 and on OrcaSlicer's bundled Python 3.12.13
  with `paho-mqtt==2.1.0`. Each new rule was also broken on purpose in memory
  (a floor that never refuses, one that always refuses, no memory of the steps
  sent, a missing Z allowed, positive steps refused below the floor, a floor
  off by a hair, a rejected step remembered, an unacknowledged step forgotten,
  no expiry, no release on arrival, a page that does not keep the memory, and
  a fan conversion that returns the raw value, truncates or keeps the raw
  value) and the tests failed each time. The built wheel's own page was run in
  a real browser engine (headless Edge) against a stub of the host: the Fans
  table showed 50 %, 50 %, 100 %, a dash and 0 % for raw 127, 128, 255, no
  speed and 0, no raw value or tooltip appeared, the Jog note and a refusal
  notice showed as sent, and there were no script errors.
