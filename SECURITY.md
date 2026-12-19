# Security policy

## Reporting a problem

Please report a suspected vulnerability privately, not in a public issue.
Use **Report a vulnerability** on the repository's **Security** tab (GitHub
private vulnerability reporting). If that option is not available, open an
issue that says only that you have a security report and ask for a private
way to send it; do not include details, access codes or addresses.

Only the latest release (currently 0.6.x) is supported.

## Trust model

The plugin is for a Centauri Carbon 2 on a **trusted local network** in LAN
Only mode. It never uses a cloud service and never falls back to WAN.

- The CC2's LAN protocol is cleartext: MQTT on port 1883, HTTP on port 80 and
  an unauthenticated camera stream on port 8080. Anyone who can observe or
  spoof traffic on that network can read the access code and what is sent.
  The access code also appears in the query string of the system-information
  and download requests, which is how Elegoo's own software sends it.
  Firmware 02.02.00.03 requires it there: a system-information request with
  the code only in the `X-Token` header is refused with HTTP 401.
- Only dotted-decimal private IPv4 addresses (10/8, 172.16/12, 192.168/16)
  are ever contacted. There is no DNS, no proxy, no redirect following and no
  discovery broadcast, and the access code is never sent to the camera port.
- The plugin does not store the access code. It lives in memory for the
  session and is cleared when the session ends.
- OrcaSlicer's own confirmation dialog, requested by the plugin's Python code
  and not by the web page, is required before every command that changes the
  printer, including uploads, with two exceptions: the light buttons and a jog
  are sent as soon as they are selected, with no dialog. For every other
  command only the exact answer "Yes" proceeds. An unacknowledged command is
  never retried automatically.
- Nothing asks before a light or jog command, so these limits are what remain
  for them. The tab can only select from the plugin's fixed set of actions,
  and the plugin validates the parameters itself: the light is on or off, and
  a jog is X, Y or Z by exactly -5mm, -1mm, 1mm or 5mm. Before sending, the
  plugin reads the printer's current status and refuses unless the printer is
  in a state that accepts the command; a jog also needs an idle printer and
  the axis already homed. A negative Z step is also refused if it would take Z
  below 5mm, judged from the Z the printer reports and the Z steps the
  plugin has already sent (the reported Z lags the motion), or if the printer
  reports no Z. Only one operation runs at a time. The page's
  Content-Security-Policy and the sanitized printer text (below) apply as to
  everything else. Anything that could run script in the tab could still send
  these two commands, within those limits.
- The plugin receives OrcaSlicer's upload events (a lifecycle handler on its
  tab capability) so that it can offer a file uploaded with OrcaSlicer's own
  Print button. It opens no listener and asks for no permission beyond those
  above. OrcaSlicer waits for the handler on its upload thread, so the handler
  writes one log line (the event and its code, never a file name or path) and
  queues a record; it does no file, network or UI work. Only while the tab is
  connected does a plugin thread read the printer's file list and inspect one
  file, and nothing starts a print: starting needs the tab's filament choices
  and OrcaSlicer's confirmation dialog, as for every other print. The event
  does not say which printer an upload was for.
- Printer-supplied text is sanitized before it is stored, shown, placed in a
  dialog or used in a file name. Size, rate and time limits bound what a
  hostile or broken printer can make the plugin do.
- The tab's page carries a Content-Security-Policy that allows only its own
  script and blocks every network request, as defense in depth. It also
  contains no dynamic code sinks.
- OrcaSlicer's permission model is an audit policy, not a sandbox, and
  OrcaSlicer's plugin package folder is shared by every plugin. A malicious
  plugin or package in that folder is outside what this plugin can defend.
- The browser dashboard in `tools/cc2-dashboard/` follows the same trust model
  and adds the printer's cleartext WebSocket port 9001; its README lists what
  it sends.

## Known limits

- Cleartext transport and the access code in URL queries (above); firmware
  02.02.00.03 does not accept the code in the header alone, so the query
  form cannot be dropped.
- `paho-mqtt` is pinned to the exact version `2.1.0`. The plugin relies on
  some of its internals (proxy lookup, socket creation and packet reads), so
  upgrading is a deliberate change that needs its tests re-run. OrcaSlicer
  installs it without hash checking into the shared package folder.
- Free-text values sent to the printer (printer name, brand) are limited to
  letters, digits, spaces and `. _ - +`; how the firmware treats other
  characters has not been tested.
- The plugin has been exercised against one real printer and OrcaSlicer only
  in part: installation, status, printer information, the internal file list,
  history, the external-spool read, the camera, the notice bar, the light and
  jog buttons sent without a dialog, homing all axes (which asks for
  confirmation), the Z floor, the nozzle and bed temperature targets and the
  fan controls. Behavior that depends on the rest of the plugin is unverified
  on a real printer, including anything below Z 5mm, the wording of the
  refusal while earlier moves are under way and of the notices for no Z, a
  printer that is not idle and an axis that is not homed, homing a single
  axis, uploads and printing, and printing from OrcaSlicer's own Print button
  with the plugin's handling of its upload events. See the README and the
  capability notes.
- The Z floor is a software check on values the printer reports and on the
  steps the plugin has sent. On a real printer, quick -5mm clicks from Z
  17.33mm stopped at 7.33mm, presses that would have gone below 5mm were
  refused without moving the bed, and a -1mm step at Z 5.33mm was refused with
  "Z is 5.33mm, so a -1mm step would take it below the 5mm floor. No command
  was sent." The check cannot see motion the printer makes for other reasons,
  and that Z 0 is the nozzle contact is not confirmed (the nozzle looked at
  least 5mm above the plate at Z 5.33mm, judged by eye).
- Homing makes the printer heat the nozzle and run its fans by itself. The
  confirmation says so; on the tested printer the nozzle read 103°C shortly
  after homing and 60°C a few minutes later, and the plugin cannot prevent it.
- If you print with OrcaSlicer's own Print button, OrcaSlicer stores the
  access code in the printer preset, in plain text, on your PC. That file is
  OrcaSlicer's, outside this plugin's control; the plugin does not store the
  access code.

## Handling secrets

Do not put access codes, serial numbers or IP addresses in issues, logs or
test fixtures. The repository holds none; `.gitignore` excludes `.env` files.
