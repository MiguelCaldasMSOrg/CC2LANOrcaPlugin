// The camera is on demand. An <img> shows the printer's MJPEG stream. Firefox rewrites the address of an image
// on a page opened from a file to https, which the printer does not speak, so Firefox is shown the stream in
// an <iframe> from the start (the printer is never sent the failed https attempt). Any other browser that
// shows no picture within a few seconds falls back to the frame as well. Stopping removes the address, which
// is what closes the connection.
const FIRST_FRAME_MS = 6000;

export class CameraController {
  #view;
  #doc;
  #timers;
  #mode; // 'image' until it fails once, then 'frame' for the rest of the page's life
  #state = 'stopped'; // stopped | starting | image | frame
  #img = null;
  #frame = null;
  #timer = null;
  #counter = 0;
  onchange = () => {};

  constructor({ view, doc = document, timers = globalThis, preferFrame = false }) {
    this.#view = view;
    this.#doc = doc;
    this.#timers = timers;
    this.#mode = preferFrame ? 'frame' : 'image';
  }

  get state() {
    return this.#state;
  }

  get active() {
    return this.#state !== 'stopped';
  }

  start(url) {
    this.stop();
    this.#view.hidden = false;
    if (this.#mode === 'frame') {
      this.#showFrame(url);
      return;
    }
    const img = this.#doc.createElement('img');
    img.alt = 'Live view from the printer camera';
    img.referrerPolicy = 'no-referrer';
    img.addEventListener('load', () => {
      if (this.#img !== img) return;
      this.#timers.clearTimeout(this.#timer);
      this.#state = 'image';
      this.onchange();
    });
    img.addEventListener('error', () => {
      if (this.#img === img) this.#fallBack(url);
    });
    this.#img = img;
    this.#state = 'starting';
    this.#timer = this.#timers.setTimeout(() => {
      if (this.#img === img && this.#state === 'starting') this.#fallBack(url);
    }, FIRST_FRAME_MS);
    this.#view.replaceChildren(img);
    this.#counter += 1;
    img.src = `${url}${url.includes('?') ? '&' : '?'}_t=${this.#counter}`;
    this.onchange();
  }

  stop() {
    this.#timers.clearTimeout(this.#timer);
    this.#timer = null;
    this.#dropImage();
    this.#dropFrame();
    this.#view.replaceChildren();
    this.#view.hidden = true;
    if (this.#state !== 'stopped') {
      this.#state = 'stopped';
      this.onchange();
    }
  }

  #fallBack(url) {
    this.#timers.clearTimeout(this.#timer);
    this.#dropImage();
    this.#mode = 'frame';
    this.#showFrame(url);
  }

  #showFrame(url) {
    const frame = this.#doc.createElement('iframe');
    frame.setAttribute('sandbox', '');
    frame.referrerPolicy = 'no-referrer';
    frame.title = 'Live view from the printer camera';
    this.#frame = frame;
    this.#view.replaceChildren(frame);
    frame.src = url;
    this.#state = 'frame';
    this.onchange();
  }

  #dropImage() {
    if (!this.#img) return;
    this.#img.removeAttribute('src');
    this.#img.remove();
    this.#img = null;
  }

  #dropFrame() {
    if (!this.#frame) return;
    this.#frame.removeAttribute('src');
    this.#frame.remove();
    this.#frame = null;
  }
}
