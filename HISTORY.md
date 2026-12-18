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
  neighbor-table entry for the printer stayed in the Probe state) and worked
  as soon as the PC joined a non-MLO network of the same router. Recorded as
  an observation about that setup, not as a rule.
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
