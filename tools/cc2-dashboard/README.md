# CC2 dashboard

A dashboard for the Elegoo Centauri Carbon 2 on your local network, as **one HTML file**. Open it from your computer in
Chrome, Edge or Firefox; it talks to the printer directly (MQTT over WebSocket) and shows much of what the printer's own
touchscreen shows. Behind an **Unlock** button and a confirmation box for every command it can also switch the chamber light,
set fan speeds and heater targets, change the print speed, and pause, resume or stop a print. There is no server, no helper
program and nothing to install, and the page makes no request to anything except the printer you connect to.

It is a separate project inside the CC2LANOrcaPlugin repository (a Visual Studio JavaScript project, `cc2-dashboard.esproj`).

**Status.** The display has been used with one real printer (firmware 02.02.00.03, idle, Canvas fitted) in Chrome and Firefox:
the WebSocket connection on port 9001, learning the serial number, registration, the reads, the display of an idle printer and
the camera work. Not yet confirmed on a real printer: the displays while printing, paused or faulted, a Canvas with filament
loaded, and the camera stopping when a tab is hidden. Of the controls, these have been used on a real printer while it was idle:
the chamber light (switched on and off), the model, auxiliary and case fans (each set to 50% and to 0; the page showed 50%, the
touchscreen agreed and the fans ran) and the nozzle and bed targets (nozzle 100°C and off, bed 40°C and off; the page and the
touchscreen agreed). Print speed, Pause, Resume and Stop have not been used on a real printer, and the page marks them "not
verified on the printer yet". The automated tests use a simulator that answers from replies captured on that printer.

## Use

1. Open `cc2-dashboard.html` (double-click it, or drag it into a browser window). It must be opened as a file, not from a
   website: the printer's WebSocket and camera ports are plain `ws://` and `http://`, which browsers block for `https` pages.
2. On the printer, turn on **Settings > LAN Only** and note the access code. Close other programs that use the printer
   (the OrcaSlicer plugin, the slicer's device tab, the Matrix app): the printer accepts only a few clients.
3. Type the printer's private IPv4 address (10.x.x.x, 172.16-31.x.x or 192.168.x.x) and the access code, then **Connect**.
   Typing the serial number is optional: if it is empty the page listens for the printer's first status message to learn it
   (an idle printer publishes only when a value changes, so this can take up to 90 seconds), and says so if it cannot.
4. Read the dashboard. To send a command, see **Controls** below. **Disconnect** (or closing the tab) tells the printer goodbye.

Nothing you type is saved. The access code, the serial number and the address are kept in memory while the page is
connected; the fields are emptied when you press **Connect**, and everything (including the readings on the page) is
forgotten on **Disconnect**.

## What it shows

State and progress (percentage, layer and total layers, elapsed and remaining time, estimated finish, file creation time),
temperatures, fans, light, print speed, Canvas trays (colour, material, loaded or empty, a "?" for trays that are not
set up) and the external spool, filament sensor, fault codes with short descriptions, files on internal storage with a total
line ("24 files, 106MiB": the count the printer reports for its file list and the sum of the sizes read so far, partial while
pages are still to be read; it is the list's total, not the storage capacity or the free space), print history, the printer's
name, model and firmware, and on demand the camera. Times from the printer are shown in UTC. There is no storage capacity or
free-space figure: no request the page makes returns the number the touchscreen shows.

The top of the page says **Live**, **Not updating** or **Disconnected**, with the age of the last update. When the data is not
current it is dimmed, the finish time is replaced by a dash, and a banner says how old it is. There is no automatic
reconnect: **Reconnect** is a button.

## Controls

The controls are locked every time the page starts, and the Controls card says what they do. **Unlock controls** opens them for
as long as you keep using them: they lock again by themselves after 10 minutes without use, when the connection ends, when
you press **Disconnect** or **Lock controls**, and when the tab is hidden. They cannot be unlocked while the data is not current.

A command goes through four steps, and nothing is sent before the last of the first three:

1. **Offer.** A button is enabled only if the printer's reported state allows the command (the table below). A command that
   would change nothing (the light is already on, a fan is already at that percentage) is refused, because the page could
   not tell it from a result.
2. **Confirm.** A box states what will happen, what the printer reports now, a warning where one applies, what has been seen
   of this command on a real printer (or that nothing has), and the request (a fan's request is stated in percent). **Cancel**
   has the focus and Escape cancels. **Stop** also asks you to
   type `STOP`. The box is good for one minute and for one command.
3. **Check and send.** After **Send command** the page reads the printer's status again and refuses ("Nothing was sent") if
   the state no longer allows the command or, for the print commands, if the file or the elapsed time shows it is not the print the
   box was opened for. It sends the command once, at least 2.5 seconds after that read, only one command at a time. It never
   repeats or queues a command, whatever happens; **Cancel** still stops it until it is on the wire.
4. **Verify.** The result is judged only from the printer's own status (its pushes, plus a status read every 5 seconds for up to
   30 seconds, 60 for pause, resume and stop). "Confirmed by the printer's status: ..." means the status shows it; a refusal
   from the printer, a missing acknowledgment or a status that does not change is reported as such, with "check the printer".
   An acknowledgment alone is never shown as success.

| Command | Request sent | Offered when | On a real printer |
|---|---|---|---|
| Chamber light on or off | `1029` `{"power": 1 or 0}` | idle, or in any print state | verified |
| Fan speed (model, auxiliary, case), 0 to 100% | `1030` `{"fan" or "aux_fan" or "box_fan": 0 to 255}` | idle, or in any print state | verified while idle |
| Heater target (nozzle 0 to 300°C, bed 0 to 110°C), 0 turns it off | `1028` `{"extruder" or "heater_bed": whole number}` | idle, or in any print state | verified while idle |
| Print speed mode (Silent, Balanced, Sport, Ludicrous) | `1031` `{"mode": 0 to 3}` | a print that is running | not verified yet |
| Pause | `1021` `{}` | a print that is running | not verified yet |
| Resume | `1023` `{}` | a print that is paused | not verified yet |
| Stop | `1022` `{}`, after typing `STOP` | a print that is running or paused | not verified yet |

"Verified" means what the page says in the confirmation box and in the badge on each group of the Controls card: the chamber
light was switched on and off from this page and from the OrcaSlicer plugin; the model, auxiliary and case fans were each set
to 50% and to 0 while the printer was idle, the page showed 50%, the touchscreen agreed and the fans ran; the nozzle target
was set to 100°C and to 0 and the bed target to 40°C and to 0 while the printer was idle, and the page and the touchscreen
agreed. The temperatures the heaters reached have not been recorded, and the fans and heaters have not been tried during a print.

The request shapes and the limits are those of the OrcaSlicer plugin in this repository. A fan's percentage is sent on the
0 to 255 scale the plugin uses; the page itself shows every fan only as a whole percentage (the printer's reading times 100,
divided by 255, rounded) and never the reading or the 0 to 255 value. The page never starts a print, homes or moves an axis, runs a calibration, loads or
unloads Canvas filament, edits a tray, renames the printer or touches files or history. The printer may return to Balanced
speed at the next filament change or when the print ends. A command may be acknowledged before the machine has finished
the operation: keep the build plate clear and the printer's own touchscreen within reach.

## What it sends to the printer

Registration, a keepalive ping every 10 seconds, read requests at least 2.5 seconds apart, and, only after you unlocked the
controls and confirmed one, the commands above. Nothing else can be sent. The table of reads holds eight requests, and the page
uses all of them.

| Request | Reads |
|---|---|
| 1001 | name, model, firmware |
| 1002 | full status (afterwards the printer's own pushes are used) |
| 2005 | Canvas trays |
| 1061 | external spool |
| 1044, 1046 | files on internal storage (20 per page), one file's details |
| 1036 | print history |
| 1042 | the camera's address |

The commands are in a second, separate table: a read cannot be sent as a command or the other way round.

## Camera

Press **Start camera**. The printer's stream is 640 x 360 at about 20 frames per second. Chrome and Edge show it as an image.
Firefox rewrites the address of an image on a local file to `https`, which the printer does not speak, so the page shows the
stream to Firefox in a frame at its own size instead (any browser that shows no picture within six seconds falls back to the
frame too) and offers a link to open it in a tab. **Stop camera**, hiding the tab, losing the connection and closing the page
all stop the stream.

## Limits

- LAN only. Only private IPv4 addresses are accepted, no hostnames, and nothing is sent anywhere else. Once connected, the
  page narrows its own Content-Security-Policy to that one address (a different printer needs a reload).
- The connection is cleartext, like the printer's own protocol: the access code and the data can be read by anyone who can
  see your local network traffic.
- No thumbnails, time-lapse videos, uploads or downloads (they need HTTP), and no USB file list.
- A browser may stop timers in a tab that has been hidden for minutes; the printer then drops the connection and the page
  shows **Disconnected**.
- Fans are shown only as whole percentages: the printer reports a fan on a 0 to 255 scale and the page shows that reading times
  100, divided by 255, rounded. The model, auxiliary and case fans each showed 50% on the page after being set to 50%
  on a real printer. Compare the percentages with the touchscreen.
- The controls need a browser that shows the confirmation box (the HTML `dialog` element: any current Chrome, Edge or
  Firefox); otherwise they stay locked.

## Build and test

Node 22 or later; there are no dependencies, so there is nothing to install.

```powershell
npm run build   # writes cc2-dashboard.html from src/ (deterministic; refuses forbidden code)
npm test        # unit tests and tests against the simulator
npm run check   # static checks, "is the built file fresh", secret scan
```

`src/` holds small ES modules, a stylesheet and an HTML template; `scripts/build.mjs` inlines them into one file and computes
the hashes for its Content-Security-Policy. In Visual Studio open `cc2-dashboard.esproj`: Build runs `npm run build`, Test
runs `npm test`, and Start opens the file in your browser.

`test/sim/printer-sim.mjs` is a dependency-free simulator of the printer (MQTT over WebSocket on 9001, the MJPEG camera on
8080, `/system/info`), driven by `test/fixtures/cc2_fw_02_02_00_03.json`. The idle state is real; the printing, paused and
faulted states are synthetic. To try the page, controls included, without a printer, run
`node test/sim/printer-sim.mjs --host <a private address of this computer> --ws 9001 --cam 8080 --controls yes [--scenario printing]`
and connect to that address with the access code the simulator prints and, if you like, its serial number. Without
`--controls yes` the simulator treats any command as a violation, which is how the tests prove that a read-only session never
sends one.

## License

The Unlicense, like the rest of the repository. The page contains no third-party code; the MQTT client was written from the
MQTT 3.1.1 specification.
