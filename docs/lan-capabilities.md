# Centauri Carbon 2 LAN capabilities

The plugin targets stock CC2 firmware in **LAN Only** mode. It uses
authenticated HTTP and MQTT to the selected private IP, and the local MJPEG
feed when present. It does not sign in, discover cloud printers, use Agora,
or fall back to WAN. The printer's LAN access code is not stored by the
plugin or sent to its unauthenticated camera port.

| Area | Plugin surface | LAN evidence and limits |
|---|---|---|
| Connection and information | Explicit private IPv4, printer name and firmware | SDK `/system/info`, MQTT registration and heartbeat; attributes `1001`. |
| Live status | Job, layers, progress, temperatures, fans, light, position, speed, Canvas, fault codes, filament sensor, and the raw state and sub-state codes | Full MQTT status `1002`; optional Canvas `2005`. State and sub-state names follow the vendor panel's tables (states −1 to 17). Faults come from `machine_status.exception_status` and `exception.exception_code`; the sensor from `extruder.filament_detected`. No dependence on WAN updates or discovery. |
| Upload and print | Upload an exported `.gcode` or `.gcode.3mf`, inspect the stored job, map every reported tool, and explicitly start | SDK chunked `PUT /upload` and `1020`; ElegooSlicer's start path maps the sliced index to `t`, the CANVAS ID to `canvas_id`, and the tray ID to `tray_id`. Use the printer's reported tool IDs; never infer or auto-start. When the printer answers `1026` (no bed-leveling data), ElegooSlicer and the vendor panel resend with `bedlevel_force: true` on their own; the plugin explains the refusal and resends only after a separate confirmation. Upload errors `9000`–`9010` are reported by name. OrcaSlicer's own **Print** button (Host Type Elegoo Link, printer agents off) uploads a `.gcode` through the same `PUT /upload` and never starts the print: OrcaSlicer 2.5.4's Elegoo Link host declares no post-upload action for this printer. The plugin receives OrcaSlicer's `UploadStarted` and `UploadFinished` events (a lifecycle handler; no listener and no extra permission). While the tab is connected and idle it reads the internal file list when the upload starts (`1044`, 20 entries per page, up to 10 pages, at the plugin's normal request pace) and, after a successful finish, reads it again straight away and then every 2s for up to 20s, until exactly one `.gcode` or `.gcode.3mf` entry is new or has another size or creation time than before. It then reads that file's details (`1046`) and offers it in the tab, where the Canvas mapping, OrcaSlicer's confirmation, the readiness checks and the bed-leveling rules are the same as for any stored file. When no entry or several entries qualify, when the tab did not see the upload begin, or when OrcaSlicer reports an error code, the notice bar says so and the user chooses the file in the list; nothing is started. The event does not say which printer an upload was for. Not yet confirmed on a real printer: the whole path, including whether the events reach the plugin for this host. |
| Print and machine controls | Pause/resume/stop; nozzle/bed, part/aux/chamber fans, light, speed; home/jog, bed leveling, vibration, PID and self-check; rename | The ElegooSlicer LAN panel supplies the request shapes beyond the SDK adapter. Jogging requires an idle printer and reported homing of the axis, calibration requires idle, and controls are bounded. Every control asks for OrcaSlicer's confirmation dialog first except the light and jogging, which are sent at once. Jog steps are limited to -5mm, -1mm, 1mm and 5mm, and a negative Z step raises the bed toward the nozzle (see Physical verification). A negative Z step of any size is refused when it would take Z below 5mm (the user's floor; Z 0 is believed to be the nozzle contact, which is not confirmed) and when the printer reports no Z. A move's acknowledgement means the printer accepted it, not that it finished, and the reported Z lags the motion, so the check also counts the Z steps already sent until the reported Z comes within 0.5mm of where they lead or 30s have passed; a step the printer rejects is not counted. Home asks for confirmation, which warns that the printer may heat the nozzle and run its fans while homing. The printer acknowledges `1026` only when homing has finished (about 50s for all axes on firmware 02.02.00.03), so the plugin waits up to 120s for it. |
| External spool and Canvas | Read or edit material metadata; load/unload; auto-refill; connected trays and active slot | LAN calls `1024`, `1025`, `1055`, `1061` (the reply carries `mono_filament_info`), `2001`–`2005`. Read-side nozzle-temperature field names differ from `filament_min_temp` and `filament_max_temp` on writes. The editor takes type, code and range from the vendor panel's filament table (50 entries), so the printer only receives combinations it knows. |
| Project filaments | Assign an existing compatible OrcaSlicer preset that matches a selected occupied tray to an existing project slot | Uses the confirmed CC2 material type and OrcaSlicer's preset transaction. No silent assignments, project recoloring, preset creation, or native **Sync** replacement. |
| Printer files and history | Internal storage and USB folders; inspect, download or delete files; recent print history and entry deletion | LAN `1044`, `1046`, `1047`, `1036` and `1038` take their request shapes from the vendor LAN panel (USB lists send `dir` with a trailing slash, USB file details send no `dir`), plus authenticated HTTP `/download`. The plugin shows no storage capacity: `1048` has no official source (the SDK's adapter has it commented out, and in the panel it is an enum entry and an unused wrapper), its answer from a real printer does not match the touchscreen, and no other LAN request known to the plugin reports the size of the file storage (see the firmware notes). Firmware can decline file-list or history requests (see the firmware notes). |
| Camera and time-lapses | Direct live camera, still preview/save, time-lapse generation and playback/download | Stock MJPEG reports use `8080`, which serves the stream without authentication. When connected, the plugin asks `1042` for the stream URL and accepts it only as `http://<the printer's IP>:8080/…`, otherwise it uses `/video`. ElegooSlicer's LAN panel uses `1051` to generate time-lapse media and internal `/download` for generated files. The plugin accepts only printer-local media references. |
| Browser dashboard | A separate one-file page, `tools/cc2-dashboard/cc2-dashboard.html`, opened from a local file in Chrome, Edge or Firefox; it is not part of the plugin | MQTT over WebSocket on port `9001`, and the camera on `8080` as for the plugin. Eight reads (`1001`, `1002`, `2005`, `1061`, `1044`, `1046`, `1036`, `1042`) and seven commands, sent only after Unlock, a confirmation and a fresh status read: chamber light `1029`, fan speed `1030`, heater targets `1028`, print speed `1031`, pause `1021`, resume `1023` and stop `1022`. Used on a real printer (firmware 02.02.00.03) while it was idle: the display, the light, the fans and the heater targets, and the camera works in Chrome and Firefox (Firefox shows the stream in a frame). Not yet used on a real printer: print speed, pause, resume and stop. It accepts only private IPv4 addresses and keeps the access code in memory only; see the dashboard's README. |

This is not a full native Printer Agent: the upload/start workflow is in the
**Elegoo Centauri Carbon 2 with Canvas LAN** tab, and automated discovery is
not implemented. The native Device
web panel is separate and does not count towards plugin coverage. Other
stock functions such as firmware updates, vendor AI features, and cloud
account controls are not exposed here. Compiled enum entries alone are not
proof that a command is callable on stock LAN firmware. Hardware- and
firmware-specific operations can be rejected; the plugin surfaces that
result instead of reporting success or retrying through another transport.

## Authoritative sources

- **ElegooSlicer**, pinned to
  [`2d507e39`](https://github.com/elegooofficial/ElegooSlicer/tree/2d507e39a96ab9562b35d06b23ef5df8fe613297):
  [`ElegooLink.cpp`](https://github.com/elegooofficial/ElegooSlicer/blob/2d507e39a96ab9562b35d06b23ef5df8fe613297/src/slic3r/Utils/Elegoo/ElegooLink.cpp)
  explicitly selects `NetworkMode::LAN` for a LAN connection, maps the three
  Canvas IDs and calls the SDK start/upload methods.
  [`PrinterMmsManager.cpp`](https://github.com/elegooofficial/ElegooSlicer/blob/2d507e39a96ab9562b35d06b23ef5df8fe613297/src/slic3r/Utils/Elegoo/PrinterMmsManager.cpp)
  and [`PrinterMmsSyncView.cpp`](https://github.com/elegooofficial/ElegooSlicer/blob/2d507e39a96ab9562b35d06b23ef5df8fe613297/src/slic3r/GUI/Elegoo/PrinterMmsSyncView.cpp)
  describe material and tray matching. The
  [bundled LAN web panel](https://github.com/elegooofficial/ElegooSlicer/blob/2d507e39a96ab9562b35d06b23ef5df8fe613297/resources/web/elegoolink/lan_service_web/index.html)
  supplies actual MQTT write parameters for Canvas and other controls.
  Its file is byte-identical to OrcaSlicer 2.5.4's LAN bundle. Only its
  local MQTT/HTTP call sites were used as protocol references; its WAN/RTM
  functions and fallbacks are not implemented by this plugin.
- **Elegoo Link SDK**, pinned to
  [`ec2d226`](https://github.com/elegooofficial/elegoo-link/tree/ec2d2269b588608a1b9ccb4ff9627ddb758ea482):
  the CC2 [LAN protocol](https://github.com/elegooofficial/elegoo-link/blob/ec2d2269b588608a1b9ccb4ff9627ddb758ea482/src/lan/adapters/elegoo_fdm_cc2/elegoo_fdm_cc2_protocol.cpp),
  [message adapter](https://github.com/elegooofficial/elegoo-link/blob/ec2d2269b588608a1b9ccb4ff9627ddb758ea482/src/lan/adapters/elegoo_fdm_cc2/elegoo_fdm_cc2_message_adapter.cpp),
  and [HTTP transfer](https://github.com/elegooofficial/elegoo-link/blob/ec2d2269b588608a1b9ccb4ff9627ddb758ea482/src/lan/adapters/elegoo_fdm_cc2/elegoo_fdm_cc2_http_transfer.cpp).
  Some methods are commented out in this adapter even though the stock
  slicer's local web panel sends them. The
  [cloud example](https://github.com/elegooofficial/elegoo-link/blob/ec2d2269b588608a1b9ccb4ff9627ddb758ea482/examples/cloud_service_test.cpp)
  documents a separate service, not a way to fill gaps in LAN support.
- **OrcaSlicer 2.5.4**: [wheel and Pages API](https://github.com/OrcaSlicer/OrcaSlicer/wiki/plugin_development),
  [preset transactions](https://github.com/OrcaSlicer/OrcaSlicer/blob/v2.5.4/docs/HLSD/preset-plugin-api.md),
  and the [Elegoo Link host](https://github.com/OrcaSlicer/OrcaSlicer/blob/v2.5.4/src/slic3r/Utils/ElegooLink.cpp),
  which does not declare a post-upload start action for the CC2.
  The plugin does not change or save the stock Device connection settings.
- **Supplementary evidence:** Elegoo's
  [LAN-only time-lapse instructions](https://wiki.elegoo.com/en/centauri-carbon-2-combo/how-to-use-time-lapse-photography)
  and two community protocol notes, used as corroboration only:
  [pycentauri](https://github.com/brandonrthomas/pycentauri/blob/8f1c1d3258d676f1f33f492a5cc2f6910bf78917/docs/PROTOCOL.md)
  (stock firmware 01.03.02.51 and 02.01.00.00) and
  [elegoo-homeassistant](https://github.com/danielcherubini/elegoo-homeassistant/blob/88847ec315117877e1b205144574ec226df469de/docs/CC2_PROTOCOL.md)
  (stock firmware 02.01.01.07 and 02.01.01.13). OrcaSlicer
  [issue 13934](https://github.com/OrcaSlicer/OrcaSlicer/issues/13934) is a
  Device-page registration report, not a camera report: it mentions the
  `:8080` stream working on firmware 02.00.02.00 only in passing, and its
  registration problem was a webview bug fixed in OrcaSlicer, not a printer
  fault. The [community cloud plugin](https://github.com/0xpraet0rian/orca-elegoo-cc2-cloud/tree/ea251873c4e6b0d9e4eee0c3457872a40f6d9395)
  informed the layout only and is not LAN evidence. No vendor or community
  source code is bundled.

## Firmware notes

Community reports of stock behavior that differs between firmware versions,
plus our own first observations. The community rows have not been checked on
a real printer by this project; the last row is what was seen with the plugin.
Record your firmware with **Read printer info** first.

| Firmware | Reported behavior |
|---|---|
| 01.03.02.51 | File list `1044`, delete `1047` and stream address `1042` get no answer. Three or more rapid requests start a cooldown of about five seconds in which replies are dropped. `/system/info` needs the access code in both header and query. The speed mode is reset to Balanced at each Canvas filament change. |
| 02.00.02.00 | `/system/info` answers 200 with the serial number, the `:8080` stream works, and MQTT over WebSocket on `:9001` accepts the access code. |
| 02.01.00.00 | `1042` answers `{"url":"http://<ip>:8080/?action=stream"}`. The pushed speed mode is the current move's factor and alternates between 1 and 2. A partial or out-of-range Canvas `slot_map` entry is acknowledged with error code 0 and the printer prints from tray 0, so an acknowledgement cannot validate a mapping; that a complete map is honoured is inferred, not measured. |
| 02.01.01.07 / .13 | Downloading the file being printed gets no answer, and a missing file gives silence instead of an error. `/download` replies carry both `Content-Length` and chunked framing. `1038` removes only the history row, not the recorded video. Printer time can be about eight hours off UTC. After a print ends the status returned to idle about half a second later (.13). |
| 02.02.00.03 (measured here) | Read with a separate client and with the plugin's own client, idle printer, nothing homed, no filament loaded, no USB drive. **Access:** `/system/info` needs the code in the URL query (`X-Token=`): the same request with the code only in the `X-Token` header gets HTTP 401. **Registration:** `ok` on the first attempt in about 70 to 110ms. **Replies:** `1001` has `hostname`, `machine_model`, `protocol_version`, `sn`, `ip` and `software_version{mcu_version, ota_version, soc_version}` (no `max_video_connections`); `1002` carries `external_device{camera, type, u_disk}`, five fans (`fan`, `aux_fan`, `box_fan`, `heater_fan`, `controller_fan`, floats), `ztemperature_sensor`, `led.status`, `extruder.filament_detected` as the integer 0 or 1, and `machine_status.exception_status` as an empty list; there is no `total_layer` while idle. **Fan speeds** (`fans.<name>.speed`) are floats on a 0 to 255 scale: the Chamber fan set to 50% (the plugin sends 128) read back 127.0, and the Controller fan idled at 255.0. The tab shows whole percent, round(raw x 100 / 255), and no raw value; with the Part, Auxiliary and Chamber fans each set to 50% it showed 50% for each (see Physical verification). **Capacity `1048`** answers `{"internal": {"total_bytes", "used_bytes"}}` with `total_bytes` 511,647,744, the same with or without `storage_media` and for each of `local`, `u-disk` and `sd-card` (no drive inserted). `used_bytes` was 18,276,352 at first and 32,940,032 later the same day, with no change to the file list, while the touchscreen showed 0.3GB used of 6.3GB. The figures do not match the touchscreen's, so the plugin neither requests nor shows them; the fixture keeps the first reply as captured. **Canvas `2005`** reports a tray's `status` 0 when no filament is loaded even though the tray keeps its brand, type and colour (vendor enum: 0 empty, 1 pre-loaded, 2 loaded); `active_tray_id` is -1. **External spool `1061`** answers `mono_filament_info` with empty strings and `min_nozzle_temp` and `max_nozzle_temp` of 0 when nothing is set. **Files `1044`** honour `offset` and `limit` and report `total`; entries carry `color_map`, `layer`, `print_time`, `size`, `total_filament_used` and `type: "file"`; `1046` returned identical details for one file across calls a minute apart. **History `1036`** rows have `task_status` 1 or 2 and `time_lapse_video_status` 0 or 1 (vendor enum: 0 not captured, 1 frames only, 2 generated, 3 failed); a row with frames stores a relative path, `picture/<name><timestamp>`, not a URL, and no video had ever been rendered. **Camera:** `1042` answers `http://<ip>:8080/?action=stream`; the stream is `HTTP/1.1 200` with `Connection: close`, `multipart/x-mixed-replace; boundary=frame`, a `Content-Length` in every part, about 20 frames per second, and a status request still answered in about 25ms while it ran. **Unsolicited:** `6000` status deltas on `api_status` (the plugin does not subscribe to that topic) and `{"type":"PONG"}` on the reply topic every 10s after the plugin's PING. After the client's DISCONNECT the printer closes its side within about 15ms. Reply latencies for reads were 17 to 196ms. Not measured: request bursts (F-03), USB, anything while printing. Sanitized copies of these replies are the fixtures in `tests/fixtures`. |

## Not implemented

- **Discovery.** The SDK sends UDP `{"id":0,"method":7000}` to port 52700 and
  reads `lan_status` and `token_status`; community notes say the CC2 does not
  answer broadcasts, which is unresolved without hardware. The plugin omits
  discovery by design. A unicast query to the IP you enter could confirm LAN
  Only without a broadcast.
- **Other LAN calls in the vendor client**: urgent stop `1007`, file
  thumbnails `1045`, firmware update `1039` (excluded by design), upload to
  USB and SD storage, the history *Reprint* shortcut, and the read-only
  spaghetti and foreign-object detection state in the status stream.
- **Not LAN:** the AI-detection settings calls `1062` and `1063` exist only in
  the vendor panel's cloud client, so they are not added.

## Physical verification

Loopback tests cover the protocol and request guards, not stock firmware
behavior. **Network path:** some routers drop traffic between a Wi-Fi 7 MLO or
6 GHz connection and devices on other bands, and guest or IoT networks with
client isolation do the same. If the first **Connect** times out ("Nothing
answered on port 80") and neither ping nor a TCP connection reaches the
printer, try a non-MLO or wired connection before suspecting the printer or
the plugin.

With **LAN Only** enabled, record the firmware reported by
**Read printer info**, then work through these in order, keeping the build
plate clear and the printer's own Stop within reach. Each item says what has
been exercised on the real device so far: OrcaSlicer 2.5.4 (build 74449c73)
on Windows 11 and a Centauri Carbon 2 with firmware 02.02.00.03.

1. Connect and watch status for a minute. Values should match the
   touchscreen, with no timeout or rate-limit messages, and the Canvas trays
   and filament sensor should match what is fitted. *Verified on hardware*
   with the printer idle: the values and the Canvas trays and filament
   matched, and no timeout or rate-limit message appeared. The raw status
   carries five fans, a chamber temperature, the filament sensor as an
   integer and an empty fault list, and the plugin reads each of them. Not yet
   seen while printing.
2. **Z direction and jogging**, with a clear gap and Z homed: jog +1mm and
   then -1mm, and note which way the bed moves and how the displayed Z changes.
   *Verified on hardware* by the user on 2026-12-19 with the 0.4.4 tab
   (firmware 02.02.00.03): Jog Z +1mm, -1mm, +5mm and -5mm moved the bed as
   the tab says (negative up toward the nozzle, positive down), and the
   reported Z went 62.33mm to 63.33mm, 63.33mm to 62.33mm, 62.33mm to 67.33mm
   and 67.33mm to 62.33mm. Jog X +5mm moved the head right and Y +5mm toward
   the back, seen from the front, and the reported X and Y changed by the
   size and sign of each step for +1mm, -1mm, +5mm and -5mm on both axes. An
   earlier session on 0.4.2 (printer already homed, 1mm steps, no Z readings)
   agrees: Z -1 moved the tray up toward the nozzle and Z +1 moved it down,
   which is also the vendor panel's convention.
   **Home** with all axes asks for OrcaSlicer's confirmation. *Verified on
   hardware* by the user on 2026-12-19 with the 0.5.0 tab: from Z 20.33mm it
   landed at X 52.5mm, Y 264mm and Z 5.33mm, as after the first homing, and it
   took about 50s, timed to the printer's acknowledgement. The printer heated
   the nozzle and ran its fans by itself during it: the nozzle read 103°C
   shortly afterwards and 60°C on the touchscreen a few minutes later. With the
   5mm Z floor every negative Z step is refused after homing until a positive
   step has raised Z. With the same tab, X +1mm and then -1mm returned to
   52.5mm, and the light and every jog press were sent without a dialog.
   *Z floor, verified on hardware* (same user, 0.4.4 tab): from Z 17.33mm three
   quick -5mm clicks gave two accepted and the third refused, with Z settling
   at 7.33mm within about 3s; repeated -1mm presses stopped at Z 5.33mm, and
   every press that would have gone below 5mm was refused without moving the
   bed (known from the Z reading and the bed). With the 0.5.0 tab the user
   then saw the refusal text for a -1mm step at Z 5.33mm: "Z is 5.33mm, so a
   -1mm step would take it below the 5mm floor. No command was sent."
   *Clearance:* at Z 5.33mm the nozzle looked at least 5mm above the plate (by
   eye, not measured) and nothing touched or scraped. That Z 0 is the nozzle
   contact is *not confirmed*. *Unverified:* anything below Z 5mm, the wording
   of the refusal while earlier moves are still under way, of the notice for a
   printer that reports no Z, and of the notices for a printer that is not idle
   or an axis that is not homed.
3. Read-only calls: external spool, file lists (internal and USB), history,
   and the camera (stream address, repeated start and stop).
   *Verified on hardware, field by field:* printer information, the
   external-spool read (empty on this printer because nothing is set, so a
   populated reply is still unseen), the internal file list with paging
   (`offset`, `limit` and `total` honoured), file detail (identical on
   repeated reads), print history, the stream address (`1042`) and the camera
   (live image within 1 to 2s, five start and stop cycles, about 20 frames
   per second). *Storage capacity is not offered:* the printer's `1048` reply
   reports 511,647,744 bytes in total, which does not match the touchscreen
   (0.3GB used of 6.3GB), and gives the same figures for every
   `storage_media` value; no other LAN request known to the plugin reports the
   size of the file storage, so the plugin shows no storage capacity.
   *Also unverified:* USB lists (no drive was inserted), a populated external
   spool, and rendered time-lapses (no history row had a generated video).
4. Light, fans, temperatures, homing, jogging, Canvas load and unload, and
   auto-refill, noting how long each acknowledgement takes. *Verified on
   hardware* by the user on 2026-12-19 with the 0.4.4 tab (firmware
   02.02.00.03): the light on and off buttons send without a dialog and work
   (on an earlier build the page showed the light after about 2 to 3s); with
   the Part, Auxiliary and Chamber fans each set to 50% (each asked for
   confirmation) the Fans table showed Part 50%, Auxiliary 50% and Chamber
   50%, with Controller at 100% at idle, and each went back to 0; the nozzle
   set to 100°C and the bed to 40°C each asked for confirmation, reached the
   value and went back to 0. With the 0.5.0 tab (same user and printer) the
   notice "Printer acknowledged the command." appeared after an X jog, the
   light, a fan command and Home all, and the Fans table showed 50% and then
   0% for the Chamber fan. *Unverified:* homing a single axis, Canvas load and
   unload, auto-refill, the calibrations, speed and rename.
5. Upload without starting, inspect the file, compare a small multicolor
   file's tool IDs with the prepared Canvas assignments, then delete it.
   *Unverified.* **OrcaSlicer's own Print button** (printer agents off, Host
   Type Elegoo Link, the system preset): with the tab connected and idle,
   upload a small file with it and check OrcaSlicer's Python log for
   `OrcaSlicer upload event UploadStarted, code Ok` and `UploadFinished, code
   Ok`, then the notice bar, the file's details under Upload, files, and
   printing and OrcaSlicer's notification; then try an upload that adds no new
   file and one that adds two. *Unverified:* the upload through the stock host,
   that the events reach the plugin, and the identification rules and timings.
6. A first print from internal storage. On a printer without leveling data,
   confirm the error 1026 refusal and the forced-leveling start.
   *Unverified.*
7. During a print: pause, resume, stop and speed. Status, file and history
   requests should keep answering. *Unverified.*
8. After a print: how long the printer reports "finished", then a time-lapse
   render and its download. *Unverified.*

Do not treat a command acknowledgment as confirmation that a physical
operation finished.

The plugin inside OrcaSlicer 2.5.4 on Windows (not a printer check):

| Item | Status |
|---|---|
| Install from the wheel; activation downloads `paho-mqtt` (about 15s) | verified |
| The tab renders with the Content-Security-Policy on | verified |
| First **Connect** is blocked once on the plugin's worker thread, OrcaSlicer prompts for the printer's address, and the next **Connect** works | verified, as predicted from the source |
| A targetless file-write prompt (`FsReadWrite:open`) when the tab is first shown | does not appear: with the cached bytecode deleted, the tab builds with no dialog, no new bytecode file and no event-level grant (verified on hardware); a test fails if building the page imports a module for the first time |
| A hidden tab for about 3 minutes keeps the session | verified (3 minutes, one platform) |
| The plugin is listed as `ElegooCentauriCarbon2withCanvasLAN` 0.5.0 in File > Plugins, and the tab and the dialogs carry the full title | verified by the user on 2026-12-19 |
| The notice bar stays in view in a window smaller than the screen, scrolled down to the Jog form | verified by the user on 2026-12-19 |
| On a narrow OrcaSlicer window the tab bar blanks the last tab's label and restores it when the window is widened | observed by the user on 2026-12-19; OrcaSlicer's behavior, not the plugin's |
| OrcaSlicer's `UploadStarted` and `UploadFinished` events reach the plugin when its Print button uploads to this printer | not yet confirmed; the plugin logs one line per event so that this can be checked |
