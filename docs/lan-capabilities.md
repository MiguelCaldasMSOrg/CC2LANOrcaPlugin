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
| Upload and print | Upload an exported `.gcode` or `.gcode.3mf`, inspect the stored job, map every reported tool, and explicitly start | SDK chunked `PUT /upload` and `1020`; ElegooSlicer's start path maps the sliced index to `t`, the CANVAS ID to `canvas_id`, and the tray ID to `tray_id`. Use the printer's reported tool IDs; never infer or auto-start. When the printer answers `1026` (no bed-leveling data), ElegooSlicer and the vendor panel resend with `bedlevel_force: true` on their own; the plugin explains the refusal and resends only after a separate confirmation. Upload errors `9000`–`9010` are reported by name. |
| Print and machine controls | Pause/resume/stop; nozzle/bed, part/aux/chamber fans, light, speed; home/jog, bed leveling, vibration, PID and self-check; rename | The ElegooSlicer LAN panel supplies the request shapes beyond the SDK adapter. Jogging requires an idle printer and reported homing of the axis, calibration requires idle, and controls are bounded. Every control asks for OrcaSlicer's confirmation dialog first except the light and jogging, which are sent at once. Jog steps are limited to -5, -1, 1 and 5 mm, and a negative Z step raises the bed toward the nozzle (see Physical verification). A negative Z step of any size is refused when it would take Z below 5 mm (the user's floor; Z 0 is believed to be the nozzle contact, which is unverified) and when the printer reports no Z. A move's acknowledgement means the printer accepted it, not that it finished, and the reported Z lags the motion, so the check also counts the Z steps already sent until the reported Z comes within 0.5 mm of where they lead or 30 s have passed; a step the printer rejects is not counted. |
| External spool and Canvas | Read or edit material metadata; load/unload; auto-refill; connected trays and active slot | LAN calls `1024`, `1025`, `1055`, `1061` (the reply carries `mono_filament_info`), `2001`–`2005`. Read-side nozzle-temperature field names differ from `filament_min_temp` and `filament_max_temp` on writes. The editor takes type, code and range from the vendor panel's filament table (50 entries), so the printer only receives combinations it knows. |
| Project filaments | Assign an existing compatible OrcaSlicer preset that matches a selected occupied tray to an existing project slot | Uses the confirmed CC2 material type and OrcaSlicer's preset transaction. No silent assignments, project recoloring, preset creation, or native **Sync** replacement. |
| Printer files and history | Internal storage and USB folders; inspect, download or delete files; recent print history and entry deletion | LAN `1044`, `1046`, `1047`, `1036` and `1038` take their request shapes from the vendor LAN panel (USB lists send `dir` with a trailing slash, USB file details send no `dir`), plus authenticated HTTP `/download`. The plugin shows no storage capacity: `1048` has no official source (the SDK's adapter has it commented out, and in the panel it is an enum entry and an unused wrapper), its answer from a real printer does not match the touchscreen, and no other LAN request known to the plugin reports the size of the file storage (see the firmware notes). Firmware can decline file-list or history requests (see the firmware notes). |
| Camera and time-lapses | Direct live camera, still preview/save, time-lapse generation and playback/download | Stock MJPEG reports use `8080`, which serves the stream without authentication. When connected, the plugin asks `1042` for the stream URL and accepts it only as `http://<the printer's IP>:8080/…`, otherwise it uses `/video`. ElegooSlicer's LAN panel uses `1051` to generate time-lapse media and internal `/download` for generated files. The plugin accepts only printer-local media references. |

This is not a full native Printer Agent: the upload/start workflow is in
**CC2 LAN**, and automated discovery is not implemented. The native Device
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
| 02.02.00.03 (measured here) | Read with a separate client and with the plugin's own client, idle printer, nothing homed, no filament loaded, no USB drive. **Access:** `/system/info` needs the code in the URL query (`X-Token=`): the same request with the code only in the `X-Token` header gets HTTP 401. **Registration:** `ok` on the first attempt in about 70 to 110 ms. **Replies:** `1001` has `hostname`, `machine_model`, `protocol_version`, `sn`, `ip` and `software_version{mcu_version, ota_version, soc_version}` (no `max_video_connections`); `1002` carries `external_device{camera, type, u_disk}`, five fans (`fan`, `aux_fan`, `box_fan`, `heater_fan`, `controller_fan`, floats), `ztemperature_sensor`, `led.status`, `extruder.filament_detected` as the integer 0 or 1, and `machine_status.exception_status` as an empty list; there is no `total_layer` while idle. **Fan speeds** (`fans.<name>.speed`) are floats on a 0 to 255 scale: the Chamber fan set to 50 % (the plugin sends 128) read back 127.0, and the Controller fan idled at 255.0. This is measured on the Chamber fan only; the Part and Auxiliary fans are not yet measured. The tab shows whole percent, round(raw x 100 / 255), and no raw value. **Capacity `1048`** answers `{"internal": {"total_bytes", "used_bytes"}}` with `total_bytes` 511,647,744, the same with or without `storage_media` and for each of `local`, `u-disk` and `sd-card` (no drive inserted). `used_bytes` was 18,276,352 at first and 32,940,032 later the same day, with no change to the file list, while the touchscreen showed 0.3 GB used of 6.3 GB. The figures do not match the touchscreen's, so the plugin neither requests nor shows them; the fixture keeps the first reply as captured. **Canvas `2005`** reports a tray's `status` 0 when no filament is loaded even though the tray keeps its brand, type and colour (vendor enum: 0 empty, 1 pre-loaded, 2 loaded); `active_tray_id` is -1. **External spool `1061`** answers `mono_filament_info` with empty strings and `min_nozzle_temp` and `max_nozzle_temp` of 0 when nothing is set. **Files `1044`** honour `offset` and `limit` and report `total`; entries carry `color_map`, `layer`, `print_time`, `size`, `total_filament_used` and `type: "file"`; `1046` returned identical details for one file across calls a minute apart. **History `1036`** rows have `task_status` 1 or 2 and `time_lapse_video_status` 0 or 1 (vendor enum: 0 not captured, 1 frames only, 2 generated, 3 failed); a row with frames stores a relative path, `picture/<name><timestamp>`, not a URL, and no video had ever been rendered. **Camera:** `1042` answers `http://<ip>:8080/?action=stream`; the stream is `HTTP/1.1 200` with `Connection: close`, `multipart/x-mixed-replace; boundary=frame`, a `Content-Length` in every part, about 20 frames per second, and a status request still answered in about 25 ms while it ran. **Unsolicited:** `6000` status deltas on `api_status` (the plugin does not subscribe to that topic) and `{"type":"PONG"}` on the reply topic every 10 s after the plugin's PING. After the client's DISCONNECT the printer closes its side within about 15 ms. Reply latencies for reads were 17 to 196 ms. Not measured: request bursts (F-03), USB, anything while printing. Sanitized copies of these replies are the fixtures in `tests/fixtures`. |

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
2. **Z direction**, with a clear gap and Z homed: jog +1 mm and then -1 mm,
   and note which way the bed moves and how the displayed Z changes.
   *Verified on hardware* at 1 mm: in a live plugin session on 0.4.2
   (firmware 02.02.00.03, printer already homed) the user used the plugin's
   own Jog with 1 mm steps and saw Z -1 move the tray up toward the nozzle and
   Z +1 move it down, which is the vendor panel's convention (a negative step
   raises the bed). No Z readings were taken and only 1 mm steps were tried.
   *Unverified:* 5 mm Z steps and the X and Y jog directions. *Z floor,
   unverified:* from a Z a few millimetres above 5, jog -1 and -5 and check
   that a step that would take Z below 5 mm is refused, with a notice that
   names the current Z and the 5 mm floor and no movement, that a positive
   step is still sent, and that quick -5 clicks stop at the floor while the
   reported Z lags.
3. Read-only calls: external spool, file lists (internal and USB), history,
   and the camera (stream address, repeated start and stop).
   *Verified on hardware, field by field:* printer information, the
   external-spool read (empty on this printer because nothing is set, so a
   populated reply is still unseen), the internal file list with paging
   (`offset`, `limit` and `total` honoured), file detail (identical on
   repeated reads), print history, the stream address (`1042`) and the camera
   (live image within 1 to 2 s, five start and stop cycles, about 20 frames
   per second). *Storage capacity is not offered:* the printer's `1048` reply
   reports 511,647,744 bytes in total, which does not match the touchscreen
   (0.3 GB used of 6.3 GB), and gives the same figures for every
   `storage_media` value; no other LAN request known to the plugin reports the
   size of the file storage, so the plugin shows no storage capacity.
   *Also unverified:* USB lists (no drive was inserted), a populated external
   spool, and rendered time-lapses (no history row had a generated video).
4. Light, fans, temperatures, homing, jogging, Canvas load and unload, and
   auto-refill, noting how long each acknowledgement takes. *Light verified*
   on a build that still asked for confirmation: the native dialog sent
   nothing on No and turned the light on on Yes, and the page showed it after
   about 2 to 3 s. The light and jog buttons now send their command without a
   dialog, and that build has not yet been exercised on the printer.
   Everything else, including homing from the plugin, is *unverified*. The
   fan read-back scale is measured on the Chamber fan only (see the firmware
   notes); the Part and Auxiliary fans are not.
5. Upload without starting, inspect the file, compare a small multicolor
   file's tool IDs with the prepared Canvas assignments, then delete it.
   *Unverified.*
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
| Install from the wheel; activation downloads `paho-mqtt` (about 15 s) | verified |
| The tab renders with the Content-Security-Policy on | verified |
| First **Connect** is blocked once on the plugin's worker thread, OrcaSlicer prompts for the printer's address, and the next **Connect** works | verified, as predicted from the source |
| A targetless file-write prompt (`FsReadWrite:open`) when the tab is first shown | does not appear: with the cached bytecode deleted, the tab builds with no dialog, no new bytecode file and no event-level grant (verified on hardware); a test fails if building the page imports a module for the first time |
| A hidden tab for about 3 minutes keeps the session | verified (3 minutes, one platform) |
