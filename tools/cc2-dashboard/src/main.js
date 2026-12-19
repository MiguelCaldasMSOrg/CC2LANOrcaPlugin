// Entry point: builds the session, the camera and the page, and narrows the Content-Security-Policy to the
// one printer once a connection to it has succeeded.
import { CameraController } from './camera.js';
import { CAMERA_PORT, WS_PORT } from './protocol.js';
import { Session } from './session.js';
import { createUi } from './ui.js';

const policy = {
  address: '',
  check(address) {
    if (this.address === '' || this.address === address) return { ok: true };
    return { ok: false, message: 'Reload this page to connect to a different printer address.' };
  },
  // A second policy can only narrow the first, so after this the browser itself refuses every other destination.
  lock(address) {
    if (this.address !== '') return;
    this.address = address;
    const meta = document.createElement('meta');
    meta.httpEquiv = 'Content-Security-Policy';
    meta.content = `connect-src ws://${address}:${WS_PORT}; img-src http://${address}:${CAMERA_PORT}; frame-src http://${address}:${CAMERA_PORT}`;
    document.head.append(meta);
  },
};

const session = new Session({
  openSocket: (url) => new WebSocket(url, ['mqtt']),
  onChange: () => ui.render(),
});
const camera = new CameraController({ view: document.getElementById('camera-view'), preferFrame: 'mozInnerScreenX' in window });
const ui = createUi({ doc: document, win: window, session, camera, policy });
ui.render();
window.setInterval(ui.tick, 1000);
