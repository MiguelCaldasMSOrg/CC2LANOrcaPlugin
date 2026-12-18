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
