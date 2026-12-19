# Notes for coding agents

- **Run the tests** from the repository root with
  `.\.venv\Scripts\python.exe -B -m unittest discover -s tests`. This is also
  the shared PyCharm run configuration "CC2 LAN tests". Every test module
  imports `support` before `centauri_canvas`; keep that order, because
  `support` installs a strict stand-in for OrcaSlicer's `orca` module that
  fails a test when a dialog, a notification, a printer request, a network
  call, a file open or temporary-file work happens inside the script-message
  handler or the lifecycle handler.
- **Build the wheel** with `.\.venv\Scripts\python.exe scripts\build_wheel.py`.
  It runs `pip wheel` into a clean tree, rewrites the dist-info text files
  with LF (OrcaSlicer keeps a carriage return in the plugin's name and
  version otherwise), updates RECORD, and verifies the wheel before it prints
  its path, size and SHA-256. Do not build with a bare `pip wheel`.
- **Names.** The import package is `centauri_canvas`. What the user sees (the
  project name in File > Plugins, the tab title and the dialog title, which
  is `TITLE` in `page.py`) contains no "orca", "plugin" or "cc2-lan".
- **Units.** Everything shown (the tab, dialogs and notices, README and docs)
  writes a unit symbol directly after its number with no space: 3mm, 50%,
  100°C, 62.33mm, 20s, 105.9MiB, 21fps. Spelled-out words keep their space:
  3 seconds, 24 files, 100 degrees Celsius. A test fails on a spaced unit in
  the shipped files.
- **Keep Python 3.12 compatibility.** OrcaSlicer 2.5.4 embeds Python 3.12.13,
  although the local `.venv` is Python 3.14. Run the tests under 3.12 as well,
  with `paho-mqtt==2.1.0` installed.
- **LAN only.** Never add Elegoo Cloud or WAN use, or a fallback to either.
- **No real identifiers.** No real IP address, access code, serial number or
  MAC address goes into a commit, a fixture, a document or a comment.
  Examples use placeholders or documentation addresses (192.0.2.x,
  198.51.100.x, 203.0.113.x); a test that needs a private address uses an
  obviously synthetic one such as 192.168.1.50.
- **Dashboard.** `tools/cc2-dashboard/` is a separate JavaScript project
  (`.esproj`, Node 22 or later, no dependencies). Run its tests with
  `npm test` inside the folder, and rebuild `cc2-dashboard.html` with
  `npm run build` after any change under `src/` (`npm run check` fails on a
  stale file). It sends reads freely and the seven commands only after Unlock,
  a confirmation and a fresh status read; `src/protocol.js` holds the two
  tables.
- **Docs.** `README.md` describes current usage and status only; milestones go
  in `HISTORY.md`. The README never names versions other than the current one
  as narrative, never says what used to be broken or was fixed, and never
  corrects an earlier claim; that belongs in `HISTORY.md` and the commit
  message.
