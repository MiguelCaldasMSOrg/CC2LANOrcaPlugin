# Notes for coding agents

- **Run the tests** from the repository root with
  `.\.venv\Scripts\python.exe -B -m unittest discover -s tests`. This is also
  the shared PyCharm run configuration "CC2 LAN tests". Every test module
  imports `support` before `cc2_lan_orca_plugin`; keep that order, because
  `support` installs a strict stand-in for OrcaSlicer's `orca` module that
  fails a test when a dialog, a network call or temporary-file work happens
  inside the script-message handler.
- **Build the wheel** with
  `.\.venv\Scripts\python.exe -m pip wheel --no-deps --wheel-dir dist .`.
- **Keep Python 3.12 compatibility.** OrcaSlicer 2.5.4 embeds Python 3.12.13,
  although the local `.venv` is Python 3.14. Run the tests under 3.12 as well,
  with `paho-mqtt==2.1.0` installed.
- **LAN only.** Never add Elegoo Cloud or WAN use, or a fallback to either.
- **Docs.** `README.md` describes current usage and status only; milestones go
  in `HISTORY.md`. The README never names versions other than the current one
  as narrative, never says what used to be broken or was fixed, and never
  corrects an earlier claim; that belongs in `HISTORY.md` and the commit
  message.
