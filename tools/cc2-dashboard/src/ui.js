// Renders the session's snapshot into the page and wires the controls. Printer-supplied text is only ever
// assigned with textContent; colours reach CSSOM only after they were validated as #RRGGBB.
import { parsePrinterAddress } from './address.js';
import { HARDWARE } from './controls.js';
import { HEATERS } from './protocol.js';
import { SPEED_MODES, summarizeFiles } from './status.js';
import { DASH, formatAge, formatBytes, formatClock, formatDuration, formatTemperature, formatUtc } from './util.js';

const TIMELAPSE = Object.freeze({ 0: 'no time-lapse', 1: 'time-lapse frames', 2: 'time-lapse video ready', 3: 'time-lapse failed' });
const THEMES = Object.freeze([['auto', 'Auto'], ['light', 'Light'], ['dark', 'Dark']]);
const CONTROL_FANS = Object.freeze([['fan', 'Model fan'], ['aux_fan', 'Auxiliary fan'], ['box_fan', 'Case fan']]);
const CONTROL_HEATERS = Object.freeze([['extruder', 'Nozzle'], ['heater_bed', 'Heated bed']]);
const RESULT_KIND = Object.freeze({
  checking: 'info', queued: 'info', sent: 'info', waiting: 'info', cancelled: 'info', confirmed: 'ok', rejected: 'bad', unconfirmed: 'warn', interrupted: 'warn', refused: 'warn',
});

function countdown(milliseconds) {
  const seconds = Math.max(0, Math.ceil(milliseconds / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

function node(doc, tag, className, text) {
  const element = doc.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function row(doc, name, value, className = 'row') {
  const item = node(doc, 'div', className);
  item.append(node(doc, 'span', 'name', name), node(doc, 'span', 'val', value));
  return item;
}

function finishText(finish, now) {
  const sameDay = finish.toDateString() === now.toDateString();
  const next = new Date(now);
  next.setDate(next.getDate() + 1);
  if (sameDay) return formatClock(finish);
  return finish.toDateString() === next.toDateString() ? `${formatClock(finish)} tomorrow` : `${finish.toLocaleDateString()} ${formatClock(finish)}`;
}

export function createUi({ doc, win, session, camera, policy }) {
  const $ = (id) => doc.getElementById(id);
  const el = {
    chip: $('chip'), age: $('age'), banner: $('banner'), title: $('title'), connect: $('connect'), form: $('connect-form'),
    address: $('in-address'), code: $('in-code'), serial: $('in-serial'), formError: $('form-error'), main: $('dashboard'),
    btnTheme: $('btn-theme'), btnReconnect: $('btn-reconnect'), btnDisconnect: $('btn-disconnect'), btnCamera: $('btn-camera'),
    cameraLink: $('camera-link'), cameraNote: $('camera-note'), live: $('live'),
  };
  let themeIndex = 0;
  let announced = '';
  let cameraStarting = false;
  let pendingAddress = ''; // the validated address, held until the connection succeeds and the policy is narrowed to it

  // ------------------------------------------------------------------ rendering
  function chrome(snap) {
    const labels = { live: 'Live', stale: 'Not updating', disconnected: 'Disconnected', connecting: 'Connecting' };
    // After the user's own Disconnect the page is simply back at the start.
    const userLeft = snap.phase === 'ended' && snap.reason !== null && snap.reason.kind === 'user';
    const idle = snap.phase === 'idle' || userLeft;
    const health = idle ? 'idle' : snap.health;
    el.chip.dataset.health = health;
    el.chip.textContent = health === 'idle' ? 'Not connected' : labels[health];
    const hasData = snap.view !== null;
    el.age.textContent = hasData && snap.statusAt > 0 ? `Updated ${formatAge(snap.now - snap.statusAt)}` : '';
    const fresh = snap.health === 'live';
    el.main.dataset.fresh = String(fresh);
    el.main.hidden = !hasData;
    const showForm = snap.phase === 'idle' || ((snap.phase === 'ended' || snap.phase === 'failed') && !snap.canReconnect);
    el.connect.hidden = !showForm;
    el.btnReconnect.hidden = !snap.canReconnect;
    el.btnDisconnect.hidden = snap.phase === 'idle' || showForm;
    el.title.textContent = snap.attributes && snap.attributes.name ? snap.attributes.name : 'CC2 dashboard';

    let banner = '';
    let bannerKind = 'connecting';
    if (snap.phase === 'connecting') banner = 'Connecting to the printer\u2026';
    else if (snap.phase === 'discovering') banner = "Looking for the printer's serial number\u2026 an idle printer can take up to 90 seconds; typing the serial number in skips the wait.";
    else if (snap.phase === 'registering') banner = 'Registering with the printer\u2026';
    else if (snap.phase === 'online' && !hasData) banner = 'Connected. Reading the printer\u2026';
    else if (snap.health === 'stale') {
      banner = `Not updating: nothing heard from the printer for ${formatAge(snap.now - snap.lastHeardAt).replace(' ago', '')}. The values below may be out of date.`;
      bannerKind = 'stale';
    } else if (snap.health === 'disconnected' && snap.reason && !userLeft) {
      banner = hasData && snap.statusAt > 0
        ? `${snap.reason.message} The values below are from ${formatClock(new Date(snap.statusAt))} (${formatAge(snap.now - snap.statusAt)}) and are not current.`
        : snap.reason.message;
      bannerKind = 'disconnected';
    }
    el.banner.hidden = banner === '';
    el.banner.textContent = banner;
    el.banner.dataset.kind = bannerKind;
    announce(snap, idle);
  }

  function announce(snap, idle) {
    const message = idle ? '' : `${el.chip.textContent}${snap.view ? `. ${snap.view.stateLabel}` : ''}`;
    if (message !== announced) {
      announced = message;
      el.live.textContent = message;
    }
  }

  function printCard(snap) {
    const view = snap.view;
    const live = $('print-live');
    const fresh = snap.health === 'live';
    live.dataset.kind = view ? view.kind : 'offline';
    $('state-label').textContent = view ? view.stateLabel : 'Waiting for the printer';
    const job = view ? view.job : null;
    $('job').hidden = !(job && job.active);
    $('idle-note').hidden = !(view && !job.active);
    if (job && job.active) {
      const progress = job.progress;
      $('progress-value').textContent = progress === null ? DASH : `${Math.round(progress)}%`;
      $('progress-fill').style.setProperty('--p', String(progress === null ? 0 : progress));
      const track = $('progress-track');
      if (progress === null) track.removeAttribute('aria-valuenow');
      else track.setAttribute('aria-valuenow', String(Math.round(progress)));
      $('job-file').textContent = job.fileName;
      const layers = job.layer === null ? DASH : (job.totalLayers === null ? String(job.layer) : `${job.layer} / ${job.totalLayers}`);
      $('m-layer').textContent = layers;
      $('m-elapsed').textContent = formatDuration(job.elapsed);
      $('m-remaining').textContent = fresh ? formatDuration(job.remaining) : DASH;
      $('m-finish').textContent = fresh && job.remaining !== null ? finishText(new Date(snap.statusAt + job.remaining * 1000), new Date(snap.now)) : DASH;
      const detail = job.requestName ? snap.details.get(job.requestName) : undefined;
      $('m-created').textContent = detail ? formatUtc(detail.created) : DASH;
      $('m-total').textContent = detail ? formatDuration(detail.printSeconds) : DASH;
    }
    const faults = $('faults');
    faults.replaceChildren(...(view ? view.faults : []).map((fault) => node(doc, 'li', '', `Error ${fault.code}: ${fault.label}`)));
  }

  function tempsCard(snap) {
    const rows = [];
    const temps = snap.view ? snap.view.temps : {};
    for (const [key, label] of [['nozzle', 'Nozzle'], ['bed', 'Heated bed'], ['chamber', 'Chamber']]) {
      const t = temps[key];
      if (!t) continue;
      const item = node(doc, 'div', 'row temp');
      const value = node(doc, 'span', 'val', formatTemperature(t.current));
      if (t.target !== null) value.append(node(doc, 'span', 'sub', t.target > 0 ? `target ${formatTemperature(t.target)}` : 'heater off'));
      item.append(node(doc, 'span', 'name', label), value);
      rows.push(item);
    }
    $('temps').replaceChildren(...rows);
  }

  function fansCard(snap) {
    const view = snap.view;
    const rows = [];
    if (view) {
      for (const fan of view.fans) {
        const item = node(doc, 'div', 'row');
        const meter = node(doc, 'span', 'meter');
        const fill = node(doc, 'span');
        fill.style.setProperty('--p', String(fan.percent ?? 0));
        meter.append(fill);
        item.append(node(doc, 'span', 'name', fan.label), meter, node(doc, 'span', 'val', fan.percent === null ? DASH : `${fan.percent}%`));
        rows.push(item);
      }
      rows.push(row(doc, 'Chamber light', view.light === null ? DASH : (view.light ? 'On' : 'Off')));
      if (view.speed.label) {
        const moving = view.speed.moveSpeedMmS === null ? '' : `, moving at ${view.speed.moveSpeedMmS}mm/s`;
        rows.push(row(doc, 'Print speed', `${view.speed.label} (${view.speed.factor}%)${moving}`));
      }
    }
    $('fans').replaceChildren(...rows);
  }

  function trayNode(tray, active) {
    const item = node(doc, 'div', 'tray');
    item.dataset.active = String(active);
    const swatch = node(doc, 'span', 'swatch');
    if (tray.color) swatch.style.setProperty('--c', tray.color);
    swatch.dataset.empty = String(!tray.color);
    const head = node(doc, 'div', 't-head');
    head.append(node(doc, 'span', '', `Slot ${tray.id + 1}`));
    const badges = node(doc, 'span');
    if (tray.needsSetup) badges.append(node(doc, 'span', 'badge warn', '?'));
    if (active) badges.append(node(doc, 'span', 'badge ok', 'In use'));
    head.append(badges);
    item.append(swatch, head, node(doc, 'div', 't-line', tray.state));
    const what = [tray.material, tray.name && tray.name !== tray.material ? tray.name : ''].filter(Boolean).join(' \u00B7 ');
    if (what) item.append(node(doc, 'div', 't-line', what));
    if (tray.brand) item.append(node(doc, 'div', 't-line', tray.brand));
    if (tray.minTemp !== null && tray.maxTemp !== null && tray.maxTemp > 0) item.append(node(doc, 'div', 't-line', `${tray.minTemp}\u2013${tray.maxTemp}\u00B0C`));
    if (tray.needsSetup) item.append(node(doc, 'div', 't-line', 'Material or colour not set'));
    return item;
  }

  function canvasCard(snap) {
    const box = $('canvas');
    const view = snap.view;
    const children = [];
    if (!view) {
      children.push(node(doc, 'p', 'muted', 'Waiting for the printer\u2026'));
    } else if (!view.canvas) {
      children.push(node(doc, 'p', 'muted', snap.errors.canvas ? `Canvas information is not available: ${snap.errors.canvas}.` : (view.canvasPresent === false ? 'No Canvas is connected.' : 'Reading the Canvas\u2026')));
    } else if (view.canvas.units.length === 0) {
      children.push(node(doc, 'p', 'muted', 'No Canvas is connected.'));
    } else {
      for (const unit of view.canvas.units) {
        children.push(node(doc, 'h3', '', `Canvas ${unit.id + 1}${unit.connected ? '' : ' (not connected)'}`));
        const trays = node(doc, 'div', 'trays');
        for (const tray of unit.trays) trays.append(trayNode(tray, unit.id === view.canvas.activeCanvas && tray.id === view.canvas.activeTray));
        children.push(trays);
      }
      if (view.canvas.autoRefill !== null) children.push(node(doc, 'p', 'muted small', `Automatic refill: ${view.canvas.autoRefill ? 'on' : 'off'}`));
    }
    box.replaceChildren(...children);

    const rows = [];
    const spool = snap.externalSpool;
    if (spool) {
      const text = [spool.material, spool.name, spool.brand].filter(Boolean).join(' \u00B7 ');
      rows.push(row(doc, 'External spool', text || 'Nothing set'));
    }
    if (view && view.filamentDetected !== null) rows.push(row(doc, 'Filament sensor', view.filamentDetected ? 'Filament detected' : 'No filament detected'));
    $('spool').replaceChildren(...rows);
  }

  function fileSummaryText(summary) {
    const count = `${summary.total} ${summary.total === 1 ? 'file' : 'files'}`;
    if (summary.more) return `${count}; the ${summary.loaded} read so far add up to ${formatBytes(summary.bytes)}`;
    if (summary.missing > 0) return `${count}, at least ${formatBytes(summary.bytes)} (${summary.missing} without a size)`;
    return `${count}, ${formatBytes(summary.bytes)}`;
  }

  function filesCard(snap) {
    const files = snap.files;
    const summary = summarizeFiles(files);
    $('files-total').textContent = summary === null ? DASH : fileSummaryText(summary);
    $('files').replaceChildren(...(files ? files.entries : []).map((entry) => {
      const item = node(doc, 'li');
      item.append(node(doc, 'div', 'title', entry.name));
      const bits = [];
      if (entry.layers !== null) bits.push(`${entry.layers} layers`);
      if (entry.printSeconds !== null) bits.push(formatDuration(entry.printSeconds));
      if (entry.size !== null) bits.push(formatBytes(entry.size));
      if (entry.created !== null) bits.push(formatUtc(entry.created));
      const meta = node(doc, 'div', 'meta', bits.join(' \u00B7 '));
      const dots = node(doc, 'span', 'dots');
      for (const tool of entry.tools) {
        const dot = node(doc, 'i');
        if (tool.color) dot.style.setProperty('--c', tool.color);
        dots.append(dot);
      }
      if (entry.tools.length) meta.append(' ', dots);
      item.append(meta);
      return item;
    }));
    $('files-note').textContent = snap.errors.files ? `The file list is not available: ${snap.errors.files}.`
      : (files ? `Showing ${files.entries.length} of ${files.total} files.` : (snap.phase === 'online' ? 'Reading the file list\u2026' : ''));
    $('btn-files-more').hidden = !(files && files.more);
  }

  function historyCard(snap) {
    const rows = snap.history;
    $('history').replaceChildren(...(rows ? rows.slice(0, 20) : []).map((entry) => {
      const item = node(doc, 'li');
      const status = entry.status === 1 ? 'Completed' : (entry.status === 2 ? 'Stopped' : `Status ${entry.status ?? DASH}`);
      item.append(node(doc, 'div', 'title', entry.name || DASH));
      const bits = [status];
      if (entry.began !== null) bits.push(formatUtc(entry.began));
      if (entry.began !== null && entry.ended !== null && entry.ended >= entry.began) bits.push(formatDuration(entry.ended - entry.began));
      if (entry.timelapse !== null && Object.hasOwn(TIMELAPSE, entry.timelapse) && entry.timelapse > 0) bits.push(TIMELAPSE[entry.timelapse]);
      item.append(node(doc, 'div', 'meta', bits.join(' \u00B7 ')));
      return item;
    }));
    $('history-note').textContent = snap.errors.history ? `The history is not available: ${snap.errors.history}.`
      : (rows ? (rows.length === 0 ? 'No prints recorded.' : `Showing the latest ${Math.min(20, rows.length)} of ${rows.length}.`) : (snap.phase === 'online' ? 'Reading the history\u2026' : ''));
  }

  function detailsCard(snap) {
    const view = snap.view;
    const items = [];
    const add = (name, value) => items.push(node(doc, 'dt', '', name), node(doc, 'dd', '', value));
    if (snap.attributes) {
      add('Model', snap.attributes.model || DASH);
      add('Firmware', snap.attributes.firmware || DASH);
    }
    if (view) {
      add('State code', `${view.stateCode ?? DASH} / sub-state ${view.subCode ?? DASH}`);
      const p = view.position;
      add('Position', `X ${p.x ?? DASH}  Y ${p.y ?? DASH}  Z ${p.z ?? DASH}`);
      add('Homed axes', view.homed === null ? DASH : (view.homed === '' ? 'none' : view.homed.toUpperCase().split('').join(' ')));
      add('USB drive', view.usb === null ? DASH : (view.usb ? 'inserted' : 'none'));
      add('Camera fitted', view.camera === null ? DASH : (view.camera ? 'yes' : 'no'));
      add('Canvas fitted', view.canvasPresent === null ? DASH : (view.canvasPresent ? 'yes' : 'no'));
      for (const fan of view.internalFans) add(fan.label, fan.percent === null ? DASH : `${fan.percent}%`);
    }
    $('details').replaceChildren(...items);
  }

  function cameraCard(snap) {
    const online = snap.phase === 'online';
    el.btnCamera.disabled = !online && !camera.active;
    el.btnCamera.textContent = camera.active ? 'Stop camera' : 'Start camera';
    el.cameraLink.hidden = !(snap.cameraUrl && camera.active);
    if (snap.cameraUrl) el.cameraLink.setAttribute('href', snap.cameraUrl);
    if (cameraStarting) el.cameraNote.textContent = "Asking the printer for the camera address\u2026";
    else if (camera.state === 'starting') el.cameraNote.textContent = 'Waiting for the first picture\u2026';
    else if (camera.state === 'frame') el.cameraNote.textContent = 'Shown in a frame at its own size, because this browser does not show the live image inline. Use the link to see it larger.';
    else if (camera.state === 'image') el.cameraNote.textContent = 'Live view. Stop it when you are done: the printer allows only a few viewers.';
    else el.cameraNote.textContent = snap.errors.cameraUrl ? `The camera address is not available: ${snap.errors.cameraUrl}.` : 'The camera loads only while it is on.';
  }

  function logCard(snap) {
    $('log').textContent = snap.log.map((line) => `${new Date(line.at).toLocaleTimeString()}  ${line.text}`).join('\n');
  }

  // ------------------------------------------------------------------ controls card and confirmation box
  const dialog = $('confirm');
  const canConfirm = typeof dialog.showModal === 'function';
  const typedInput = $('in-typed');
  const sendButton = $('btn-confirm-send');
  const ctl = { items: [], fans: new Map(), heaters: new Map(), notes: {} };
  let confirmation = null; // the open confirmation box: { token, preview }
  let said = null; // a message from the page itself, for a value that is not a number: { text, kind, at }

  function say(text, kind) {
    said = { text, kind, at: Date.now() };
    controlResult(session.snapshot());
  }

  function groupNode(key, title, hardwareName) {
    const section = node(doc, 'div', 'ctl-group');
    const heading = node(doc, 'h3', '', title);
    heading.id = `ctl-h-${key}`;
    section.setAttribute('role', 'group');
    section.setAttribute('aria-labelledby', heading.id);
    const verified = HARDWARE[hardwareName] === 'verified';
    heading.append(' ', node(doc, 'span', verified ? 'badge ok' : 'badge warn', verified ? 'verified on this printer' : 'not verified on the printer yet'));
    ctl.notes[key] = node(doc, 'p', 'muted small ctl-why');
    section.append(heading);
    return section;
  }

  // `makeArgs` returns what to ask for, or null when there is nothing valid to ask for yet.
  function addButton(parent, name, label, className, makeArgs, isCurrent) {
    const button = node(doc, 'button', className, label);
    button.type = 'button';
    button.addEventListener('click', () => {
      const args = makeArgs();
      if (args !== null) openConfirmation(name, args);
    });
    ctl.items.push({ name, button, isCurrent });
    parent.append(button);
    return button;
  }

  function wholeNumber(input, max, what) {
    const text = input.value.trim();
    if (!/^[0-9]{1,3}$/.test(text) || Number(text) > max) {
      say(`Enter a whole number from 0 to ${max} for the ${what}.`, 'refused');
      input.focus();
      return null;
    }
    return Number(text);
  }

  function numberRow(key, label, unit, max) {
    const row = node(doc, 'div', 'ctl-row');
    const id = `in-${key}`;
    const field = node(doc, 'label', '', `${label} (${unit})`);
    field.htmlFor = id;
    const input = node(doc, 'input');
    input.id = id;
    input.type = 'number';
    input.min = '0';
    input.max = String(max);
    input.step = '1';
    input.setAttribute('inputmode', 'numeric');
    row.append(field, input);
    return { row, input };
  }

  function buildControls() {
    const groups = $('ctl-groups');

    const light = groupNode('light', 'Chamber light', 'light');
    const lightButtons = node(doc, 'div', 'actions');
    addButton(lightButtons, 'light', 'Turn on', '', () => ({ on: true }), (view) => view.light === true);
    addButton(lightButtons, 'light', 'Turn off', '', () => ({ on: false }), (view) => view.light === false);
    light.append(lightButtons, ctl.notes.light);

    const fans = groupNode('fan', 'Fans', 'fan');
    for (const [key, label] of CONTROL_FANS) {
      const { row, input } = numberRow(`fan-${key}`, label, '%', 100);
      addButton(row, 'fan', 'Set', '', () => {
        const percent = wholeNumber(input, 100, `${label.toLowerCase()} speed`);
        return percent === null ? null : { fan: key, percent };
      });
      ctl.fans.set(key, input);
      fans.append(row);
    }
    fans.append(ctl.notes.fan);

    const heaters = groupNode('temperature', 'Heater targets', 'temperature');
    for (const [key, label] of CONTROL_HEATERS) {
      const { row, input } = numberRow(`heat-${key}`, label, '\u00B0C', HEATERS[key].max);
      addButton(row, 'temperature', 'Set', '', () => {
        const target = wholeNumber(input, HEATERS[key].max, `${label.toLowerCase()} target`);
        return target === null ? null : { heater: key, target };
      });
      addButton(row, 'temperature', 'Heater off', '', () => ({ heater: key, target: 0 }), (view) => {
        const heater = key === 'extruder' ? view.temps.nozzle : view.temps.bed;
        return heater !== null && heater.target === 0;
      });
      ctl.heaters.set(key, input);
      heaters.append(row);
    }
    heaters.append(ctl.notes.temperature);

    const speed = groupNode('speed', 'Print speed', 'speed');
    const speedButtons = node(doc, 'div', 'actions');
    SPEED_MODES.forEach(([label, factor], mode) => {
      addButton(speedButtons, 'speed', `${label} ${factor}%`, '', () => ({ mode }), (view) => view.speed.mode === mode);
    });
    speed.append(speedButtons, ctl.notes.speed);

    const print = groupNode('print', 'Print', 'pause');
    const printButtons = node(doc, 'div', 'actions');
    addButton(printButtons, 'pause', 'Pause', '', () => ({}));
    addButton(printButtons, 'resume', 'Resume', '', () => ({}));
    addButton(printButtons, 'stop', 'Stop\u2026', 'danger', () => ({}));
    print.append(printButtons, ctl.notes.print);

    groups.replaceChildren(light, fans, heaters, speed, print);
  }

  function controlResult(snap) {
    const status = snap.controls.status;
    const entries = [];
    if (status !== null && status.busy) {
      entries.push({ at: Infinity, text: status.text, kind: RESULT_KIND[status.kind] ?? 'info' });
    } else if (status !== null) {
      entries.push({ at: status.at, text: status.title ? `${status.title}. ${status.text}` : status.text, kind: RESULT_KIND[status.kind] ?? 'info' });
    }
    if (said !== null) entries.push({ at: said.at, text: said.text, kind: RESULT_KIND[said.kind] ?? 'info' });
    entries.sort((a, b) => b.at - a.at);
    const shown = entries[0] ?? null;
    const line = $('control-result');
    line.hidden = shown === null;
    line.textContent = shown === null ? '' : shown.text;
    line.dataset.kind = shown === null ? '' : shown.kind;
  }

  function controlsCard(snap) {
    const c = snap.controls;
    const view = snap.view;
    const live = snap.health === 'live';
    $('controls-locked').hidden = c.unlocked;
    $('controls-open').hidden = !c.unlocked;
    $('btn-unlock').disabled = !(snap.phase === 'online' && live && canConfirm);
    $('lock-note').textContent = canConfirm ? c.lockNote : 'This browser cannot show the confirmation box, so the controls stay locked.';
    $('lock-note').hidden = $('lock-note').textContent === '';
    // Nothing typed before the controls locked is carried into the next time they are unlocked.
    if (!c.unlocked) for (const input of [...ctl.fans.values(), ...ctl.heaters.values()]) if (input.value !== '') input.value = '';
    if (c.unlocked && view) {
      $('lock-timer').textContent = `Locks itself in ${countdown(c.lockInMs)} without use.`;
      for (const item of ctl.items) {
        item.button.disabled = !live || c.busy || !c.available[item.name].ok || (item.isCurrent !== undefined && item.isCurrent(view));
      }
      for (const [key, input] of ctl.fans) {
        const fan = view.fans.find((entry) => entry.key === key);
        input.placeholder = fan && fan.percent !== null ? String(fan.percent) : '';
      }
      for (const [key, input] of ctl.heaters) {
        const heater = key === 'extruder' ? view.temps.nozzle : view.temps.bed;
        input.placeholder = heater && heater.target !== null ? String(Math.round(heater.target)) : '';
      }
      const why = (name) => (live && !c.available[name].ok ? c.available[name].why : '');
      ctl.notes.light.textContent = why('light');
      ctl.notes.fan.textContent = why('fan');
      ctl.notes.temperature.textContent = why('temperature');
      ctl.notes.speed.textContent = why('speed');
      ctl.notes.print.textContent = why('stop');
    }
    if (confirmation !== null && snap.controls.status !== null && snap.controls.status.busy) $('confirm-state').textContent = snap.controls.status.text;
    controlResult(snap);
  }

  function closeConfirmation() {
    confirmation = null;
    if (dialog.open) dialog.close();
  }

  function openConfirmation(name, args) {
    said = null;
    const prepared = session.prepareControl(name, args);
    if (!prepared.ok) {
      render();
      return;
    }
    const { preview } = prepared;
    confirmation = { token: prepared.token, preview };
    $('confirm-title').textContent = preview.title;
    $('confirm-lines').replaceChildren(...preview.lines.map((line) => node(doc, 'li', '', line)));
    const warning = $('confirm-warning');
    warning.textContent = preview.warning;
    warning.hidden = preview.warning === '';
    $('confirm-hardware').textContent = preview.hardwareNote;
    $('confirm-request').textContent = `Request sent to the printer: ${preview.request}`;
    $('confirm-typed').hidden = preview.typedWord === '';
    $('confirm-word').textContent = preview.typedWord;
    $('confirm-state').textContent = '';
    typedInput.value = '';
    typedInput.disabled = false;
    sendButton.disabled = preview.typedWord !== '';
    dialog.showModal();
    render();
  }

  async function sendConfirmed() {
    const current = confirmation;
    if (current === null) return;
    sendButton.disabled = true;
    typedInput.disabled = true;
    $('confirm-state').textContent = "Re-reading the printer's status first\u2026";
    const result = await session.confirmControl(current.token, { typed: typedInput.value });
    if (confirmation !== current) return; // closed while the status was being re-read
    if (!result.ok && /^Type /.test(result.message)) {
      $('confirm-state').textContent = result.message;
      typedInput.disabled = false;
      sendButton.disabled = false;
      typedInput.focus();
      return;
    }
    if (result.ok) for (const input of [...ctl.fans.values(), ...ctl.heaters.values()]) input.value = ''; // the live value shows as the hint
    closeConfirmation();
    render();
  }

  function cancelConfirmation() {
    session.cancelControl();
    closeConfirmation();
    render();
  }

  function unlock() {
    said = null;
    const result = session.unlockControls();
    if (!result.ok) say(result.message, 'refused');
    render();
    if (result.ok) $('btn-lock').focus();
  }

  function lock() {
    session.lockControls('user');
    render();
    $('btn-unlock').focus();
  }

  function render() {
    const snap = session.snapshot();
    if (snap.health !== 'live' && snap.health !== 'stale' && camera.active) camera.stop();
    if (pendingAddress !== '') {
      if (snap.phase === 'online') {
        policy.lock(pendingAddress);
        pendingAddress = '';
      } else if (snap.phase === 'ended' || snap.phase === 'failed') {
        pendingAddress = '';
      }
    }
    chrome(snap);
    printCard(snap);
    tempsCard(snap);
    fansCard(snap);
    if (confirmation !== null && !snap.controls.unlocked) closeConfirmation();
    controlsCard(snap);
    canvasCard(snap);
    filesCard(snap);
    historyCard(snap);
    detailsCard(snap);
    cameraCard(snap);
    logCard(snap);
  }

  // The once-a-second refresh of the age labels and of the freshness state.
  function tick() {
    const snap = session.snapshot();
    chrome(snap);
    if (snap.view) {
      printCard(snap);
      controlsCard(snap);
    }
  }

  // ------------------------------------------------------------------ controls
  function showFormError(message) {
    el.formError.textContent = message;
  }

  function connect(event) {
    event.preventDefault();
    showFormError('');
    const address = parsePrinterAddress(el.address.value);
    if (!address.ok) {
      showFormError(address.message);
      return;
    }
    const allowed = policy.check(address.address);
    if (!allowed.ok) {
      showFormError(allowed.message);
      return;
    }
    const result = session.connect({ address: el.address.value, accessCode: el.code.value, serial: el.serial.value });
    if (!result.ok) {
      showFormError(result.message);
      return;
    }
    pendingAddress = address.address;
    el.code.value = '';
    el.serial.value = '';
    el.address.value = '';
    render();
  }

  async function toggleCamera() {
    if (camera.active) {
      camera.stop();
      render();
      return;
    }
    let url = session.snapshot().cameraUrl;
    if (!url) {
      cameraStarting = true;
      render();
      await session.request('cameraUrl');
      cameraStarting = false;
      url = session.snapshot().cameraUrl;
    }
    if (url && session.phase === 'online') camera.start(url);
    render();
  }

  function cycleTheme() {
    themeIndex = (themeIndex + 1) % THEMES.length;
    const [name, label] = THEMES[themeIndex];
    if (name === 'auto') doc.documentElement.removeAttribute('data-theme');
    else doc.documentElement.dataset.theme = name;
    el.btnTheme.textContent = `Theme: ${label}`;
  }

  function reconnect() {
    const result = session.reconnect();
    if (!result.ok) el.banner.textContent = result.message;
    render();
  }

  function leave() {
    camera.stop();
    session.goodbye();
  }

  el.form.addEventListener('submit', connect);
  el.btnTheme.addEventListener('click', cycleTheme);
  $('btn-unlock').addEventListener('click', unlock);
  $('btn-lock').addEventListener('click', lock);
  sendButton.addEventListener('click', sendConfirmed);
  $('btn-confirm-cancel').addEventListener('click', cancelConfirmation);
  typedInput.addEventListener('input', () => {
    if (confirmation !== null) sendButton.disabled = typedInput.value.trim().toUpperCase() !== confirmation.preview.typedWord;
  });
  // Escape: the browser fires `cancel`, then closes the box. The command is taken back at once from `cancel`, not when the
  // `close` event happens to be delivered (a browser can deliver it late), and a late `close` never touches a newer box.
  dialog.addEventListener('cancel', () => {
    if (confirmation === null) return;
    confirmation = null;
    session.cancelControl();
    render();
  });
  dialog.addEventListener('close', () => {
    if (dialog.open || confirmation === null) return;
    confirmation = null;
    session.cancelControl();
    render();
  });
  buildControls();
  el.btnReconnect.addEventListener('click', reconnect);
  el.btnDisconnect.addEventListener('click', () => {
    camera.stop();
    session.disconnect();
    render();
  });
  el.btnCamera.addEventListener('click', toggleCamera);
  $('btn-files-more').addEventListener('click', () => {
    const files = session.snapshot().files;
    if (files) session.request('files', { offset: files.nextOffset });
  });
  $('btn-files-refresh').addEventListener('click', () => {
    session.request('files', { offset: 0 });
  });
  $('btn-history-refresh').addEventListener('click', () => session.request('history'));
  doc.addEventListener('visibilitychange', () => {
    if (doc.visibilityState !== 'hidden') return;
    session.lockControls('hidden');
    if (camera.active) camera.stop();
    render();
  });
  // Both events: one browser delivers the goodbye only from beforeunload when the page is replaced.
  win.addEventListener('beforeunload', leave);
  win.addEventListener('pagehide', leave);
  camera.onchange = render;

  return { render, tick };
}
