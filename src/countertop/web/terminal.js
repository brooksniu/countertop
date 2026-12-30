// One terminal on screen, connected to one session.
import { Picker } from './picker.js';
import { isPhone, remember, socketUrl } from './util.js';

const THEME = {
  background: '#101217', foreground: '#e6e8ed', cursor: '#e6e8ed', cursorAccent: '#101217',
  selectionBackground: '#3a4356', black: '#1d212a', red: '#eb6263', green: '#3fb868', yellow: '#d9a33a',
  blue: '#5a9cf0', magenta: '#b48cf2', cyan: '#3dbdb4', white: '#cfd3dc', brightBlack: '#7b8394',
  brightRed: '#ff8a8b', brightGreen: '#67d68c', brightYellow: '#f5c563', brightBlue: '#86b8ff',
  brightMagenta: '#cdb0ff', brightCyan: '#6fdcd3', brightWhite: '#ffffff',
  scrollbarSliderBackground: '#ffffff12', scrollbarSliderHoverBackground: '#ffffff24', scrollbarSliderActiveBackground: '#ffffff30',
};
// What each CLI reads as "new line, don't send". Measured per CLI by the Switchboard project.
const NEW_LINE = { claude: '\x1b[13;2u', codex: '\x1b\r', agy: '\x1b[13;2u' };
const LONE_STEP = 38; // ms after which Claude Code takes a step of the wheel for a slow one
const COASTING = 325; // ms in which a flung page loses about two thirds of its speed
const MOST_HELD = 4e6; // bytes of output that wait while text is marked
const APPLE_TOUCH = /^(iP|Mac)/.test(navigator.platform) && navigator.maxTouchPoints > 1;
const FILLING = Array(120).fill('xxxxx').join(' '); // ends without a space, or two typed ones would become a full stop
const encoder = new TextEncoder();

export class TerminalView {
  constructor(id, cli, { onGone, onFocus, onTalk, asks }) {
    this.id = id;
    this.asks = asks; // whether the session has a question open
    this.onTalk = onTalk;
    this.cli = cli;
    this.onGone = onGone;
    this.ctrl = false;
    this.claims = true;
    this.wait = 500;
    this.element = document.createElement('div');
    this.element.className = 'screen';
    this.term = new window.Terminal({
      theme: THEME,
      fontFamily: getComputedStyle(document.documentElement).getPropertyValue('--mono'),
      fontSize: remember.get('fontSize', 13),
      scrollback: 8000,
      allowProposedApi: true,
      macOptionIsMeta: true,
      cursorBlink: true,
    });
    this.fitter = new window.FitAddon.FitAddon();
    this.term.loadAddon(this.fitter);
    this.term.loadAddon(new window.Unicode11Addon.Unicode11Addon());
    this.term.unicode.activeVersion = '11';
    this.term.loadAddon(new window.WebLinksAddon.WebLinksAddon((event, url) => {
      if (/^https?:/i.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
    }));
    this.silenceReplies();
    this.term.onData((text) => this.type(text));
    this.term.onBinary((text) => this.send(Uint8Array.from(text, (char) => char.charCodeAt(0))));
    this.term.attachCustomKeyEventHandler((event) => this.key(event));
    this.element.addEventListener('focusin', () => { this.resize(true); onFocus(); });
    // The focus may never have left, so pressing and scrolling count as use too. Typing does by itself.
    for (const type of ['pointerdown', 'wheel']) this.element.addEventListener(type, (event) => { if (event.isTrusted) this.use(); }, { capture: true, passive: true });
    this.picker = new Picker(this);
    this.touchScroll();
    this.observer = new ResizeObserver(() => this.resize());
  }

  // The terminal host answers a program's questions about the terminal, once, whether or not a
  // browser is attached. The browser must stay quiet, or the answers arrive as typed text.
  silenceReplies() {
    const parser = this.term.parser;
    for (const query of [
      { final: 'c' }, { prefix: '>', final: 'c' }, { prefix: '=', final: 'c' }, { final: 'n' },
      { prefix: '?', final: 'n' }, { prefix: '>', final: 'q' },
      { intermediates: '$', final: 'p' }, { prefix: '?', intermediates: '$', final: 'p' },
    ]) parser.registerCsiHandler(query, () => true);
    parser.registerDcsHandler({ intermediates: '$', final: 'q' }, () => true);
    for (const code of [4, 10, 11, 12]) parser.registerOscHandler(code, (data) => data.includes('?'));
    parser.registerOscHandler(52, (data) => {
      const text = data.slice(data.indexOf(';') + 1);
      if (text && text !== '?') {
        try {
          const bytes = Uint8Array.from(atob(text), (char) => char.charCodeAt(0));
          navigator.clipboard?.writeText(new TextDecoder().decode(bytes)).catch(() => {});
        } catch { /* not valid base64 */ }
      }
      return true;
    });
  }

  show(parent) {
    if (this.element.parentNode !== parent) parent.append(this.element);
    if (!this.opened) {
      this.opened = true;
      this.term.open(this.element);
      this.holdDelete();
      if (!isPhone()) {
        try {
          const webgl = new window.WebglAddon.WebglAddon();
          webgl.onContextLoss(() => webgl.dispose());
          this.term.loadAddon(webgl);
        } catch { /* drawn without the graphics card instead */ }
      }
      this.observer.observe(this.element);
      this.connect();
    }
    requestAnimationFrame(() => this.resize());
  }

  hide() { this.halt(); this.picker.close(); this.element.remove(); }

  // The picture stands still while text is marked in it, and catches up afterwards.
  hold() { this.held ||= []; }
  release() {
    const held = this.held || [];
    this.held = null;
    for (const data of held) this.term.write(data);
  }

  print(data) {
    if (!this.held) { this.term.write(data); return; }
    this.held.push(data);
    if (this.held.reduce((size, part) => size + part.length, 0) > MOST_HELD) this.picker.close();
  }

  connect() {
    clearTimeout(this.retry);
    this.socket?.close();
    const socket = this.socket = new WebSocket(socketUrl(`/ws/terminal/${this.id}`));
    socket.binaryType = 'arraybuffer';
    socket.onmessage = ({ data }) => {
      if (socket !== this.socket) return;
      if (typeof data !== 'string') { this.print(new Uint8Array(data)); return; }
      const message = JSON.parse(data);
      if (message.type === 'replay') {
        this.picker.close();
        this.term.reset();
        this.live = false;
        this.wait = 500;
        this.alive = message.alive;
      } else if (message.type === 'live') {
        this.term.write('', () => { this.live = true; });
        this.size = '';
        this.shape = null;
        this.resize(this.claims); // only a screen someone just opened takes over the size
        this.claims = false;
        if (this.alive) this.order({ type: 'redraw' });
      } else if (message.type === 'shape') {
        this.shape = message;
        this.fit();
      } else if (message.type === 'passed') { // another screen is used now
        this.leads = false;
        this.halt();
      } else if (message.type === 'talk') {
        this.onTalk(message.error);
      } else if (message.type === 'gone') {
        this.gone = true;
        this.onGone();
      }
    };
    socket.onclose = () => {
      if (socket !== this.socket || this.gone || this.closed) return;
      this.live = false;
      this.retry = setTimeout(() => this.connect(), this.wait);
      this.wait = Math.min(this.wait * 1.7, 8000);
    };
  }

  // The session was started again under the same id.
  restart() { this.gone = false; if (this.opened) this.connect(); }

  order(message) { if (this.socket?.readyState === 1) this.socket.send(JSON.stringify(message)); }
  get connected() { return this.live && this.socket?.readyState === 1; }
  send(bytes) {
    this.picker.close(); // the answer would not show while the text stands still
    if (this.later) { this.later.push(bytes); return; }
    if (this.batch) { this.batch.push(bytes); return; }
    if (this.connected) this.socket.send(bytes);
  }

  // Keys of our own. What is typed meanwhile comes after them.
  put(text) { if (this.connected) this.socket.send(encoder.encode(text)); }
  pauseTyping() {
    const later = this.later ||= [];
    return () => {
      if (this.later !== later) return;
      this.later = null;
      for (const bytes of later) this.send(bytes);
    };
  }

  // A held delete key of an iPhone goes on only while there is something to delete, and the text
  // field of the terminal is always empty. So it is given something, and what goes from that is
  // deleted in the terminal. After a while the iPhone takes whole words, which are short ones here.
  holdDelete() {
    if (!APPLE_TOUCH) return;
    const field = this.term.textarea;
    let had = 0;
    const fill = () => {
      if (this.composing) return;
      if (field.value.length <= FILLING.length / 2) field.value = FILLING;
      had = field.value.length;
      // What is typed must not end up within the filling.
      if (field.selectionStart !== had) field.setSelectionRange(had, had);
    };
    field.addEventListener('compositionstart', () => { this.composing = true; });
    field.addEventListener('compositionend', () => { this.composing = false; });
    for (const type of ['focus', 'keyup', 'paste']) field.addEventListener(type, () => setTimeout(fill));
    field.addEventListener('input', ({ inputType }) => {
      const gone = had - field.value.length;
      had = field.value.length;
      if (!this.deletes || this.composing) return; // Chinese input takes back its own letters
      this.expect();
      if (gone > 0 && inputType.startsWith('delete')) this.takeBack(gone);
      if (had < 12) fill();
    });
    this.fill = fill;
    // Not for long, as dictation takes text back as well.
    this.expect = () => { clearTimeout(this.expected); this.expected = setTimeout(() => { this.deletes = false; }, 1500); };
  }

  // A held key goes on for a while at the start of the prompt. The server counts what is left by these.
  // What was just typed may not show yet.
  takeBack(count) {
    const now = Date.now() - (this.typedAt || 0) > 2000 && !this.picker.typed && this.picker.prompt.read();
    if (now?.cursor === 0 && now.steps.some((step) => !step.dim)) return;
    this.term.input('\x7f'.repeat(count));
  }

  type(text) {
    const deletes = /^\x7f+$/.test(text);
    if (deletes && this.picker.typed) { this.picker.erase(); return; }
    if (!deletes) this.typedAt = Date.now();
    if (this.ctrl && (text.length === 1 || deletes)) { // and not what the terminal tells of a tap
      const code = text.toUpperCase().charCodeAt(0);
      if (code >= 64 && code < 96) text = String.fromCharCode(code - 64);
      this.ctrl = false;
      this.onCtrl?.();
    }
    this.send(encoder.encode(text));
  }

  key(event) {
    const deletes = event.key === 'Backspace' && !event.ctrlKey && !event.altKey && !event.metaKey;
    if (this.fill && event.type === 'keydown') {
      this.deletes = deletes;
      this.fill();
      if (deletes) this.expect();
    }
    if (deletes && this.fill) return false; // and it goes on in the text field, see holdDelete
    if (event.key === 'Enter' && event.shiftKey && !event.ctrlKey && !event.altKey) {
      if (event.type === 'keydown') this.send(encoder.encode(NEW_LINE[this.cli]));
      event.preventDefault();
      return false;
    }
    const copies = event.ctrlKey && !event.altKey && event.key.toLowerCase() === 'c';
    if (copies && this.term.hasSelection()) {
      if (event.type === 'keydown') {
        navigator.clipboard?.writeText(this.term.getSelection()).catch(() => {});
        this.term.clearSelection();
      }
      event.preventDefault();
      return false;
    }
    // Leave paste to the browser, which has the clipboard's content.
    return !(event.ctrlKey && !event.altKey && event.key.toLowerCase() === 'v');
  }

  // A finger takes the text along, and can fling it.
  touchScroll() {
    let finger = null; // where it was last, and when
    let speed = 0; // pixels per ms
    let rolling = 0;
    let caught = false;
    this.owed = 0; // lines, kept from one movement to the next, or short ones would do nothing
    this.halt = () => { cancelAnimationFrame(rolling); rolling = 0; };
    const roll = (before) => {
      rolling = requestAnimationFrame((now) => {
        const span = Math.min(50, Math.max(0, now - before));
        this.scroll(speed * span, true);
        speed *= Math.exp(-span / COASTING);
        if (Math.abs(speed) > 0.03) roll(now); else rolling = 0;
      });
    };
    this.element.addEventListener('touchstart', (event) => {
      // Touching a rolling page only stops it, and with text marked it only ends that.
      caught = this.picker.start(event) || rolling !== 0;
      this.halt();
      speed = 0;
      const [touch] = event.touches;
      finger = event.touches.length === 1 ? { y: touch.clientY, at: performance.now() } : null;
    }, { passive: true });
    this.element.addEventListener('touchmove', (event) => {
      if (this.picker.move(event)) { finger = null; return; }
      if (!finger) return;
      event.preventDefault();
      const [touch] = event.touches;
      const now = performance.now();
      const moved = finger.y - touch.clientY;
      speed = 0.3 * speed + 0.7 * (moved / Math.max(1, now - finger.at));
      finger = { y: touch.clientY, at: now };
      this.touched = { clientX: touch.clientX, clientY: touch.clientY };
      this.scroll(moved);
    }, { passive: false });
    this.element.addEventListener('touchcancel', () => { this.picker.end(); finger = null; }, { passive: true });
    this.element.addEventListener('touchend', (event) => {
      // Without this the browser would go on to click, which brings up the keyboard.
      if (this.picker.end()) { event.preventDefault(); finger = null; return; }
      if (caught) event.preventDefault();
      if (finger && performance.now() - finger.at < 60 && Math.abs(speed) > 0.15) roll(performance.now());
      finger = null;
    }, { passive: false });
  }

  // Scroll by a distance on the glass. What is less than a line is kept for the next time.
  scroll(pixels, rolling = false) {
    const screen = this.term.element.querySelector('.xterm-screen');
    if (!screen.clientHeight) return; // another page was opened while the text still rolled
    this.owed += (pixels * this.term.rows) / screen.clientHeight;
    const lines = Math.trunc(this.owed);
    if (!lines) return;
    if (this.term.buffer.active.type === 'normal' && this.term.modes.mouseTrackingMode === 'none') {
      this.term.scrollLines(lines);
      this.owed -= lines;
      return;
    }
    // A full-screen program scrolls itself, by steps of the mouse wheel. One step is one line, but
    // Claude Code moves three for a step that comes alone.
    const now = performance.now();
    const alone = this.cli === 'claude' && now - (this.stepped || 0) > LONE_STEP;
    if (alone && Math.abs(lines) < 3) return;
    this.owed -= lines;
    this.stepped = now;
    const batch = this.batch = []; // sent as one message, so that they also arrive together
    for (let i = Math.abs(lines) - (alone ? 2 : 0); i > 0; i -= 1) {
      screen.dispatchEvent(new WheelEvent('wheel', {
        deltaY: Math.sign(lines), deltaMode: WheelEvent.DOM_DELTA_LINE, bubbles: true, cancelable: true, ...this.touched,
      }));
    }
    this.batch = null;
    // What only rolls on is told apart, or it would take the size back from a screen used since.
    if (!batch.length) return;
    if (rolling) this.order({ type: 'roll', data: batch.map((part) => new TextDecoder().decode(part)).join('') });
    else this.send(new Blob(batch));
  }

  // The server tells when another screen took over, also one of the same size.
  use() {
    const fits = this.shape && `${this.shape.rows}x${this.shape.cols}` === this.size;
    if (!this.leads || !fits) this.resize(true);
  }

  // The program has one size, however many screens show it. The one used last decides, and the
  // others show the same picture, scrolling if it is larger than they are.
  resize(claim = false) {
    if (!this.element.isConnected || !this.element.clientHeight) return;
    const best = this.fitter.proposeDimensions();
    if (!best || !best.rows || !best.cols) return;
    const size = `${best.rows}x${best.cols}`;
    if (this.live || this.size === '') {
      if (size !== this.size || claim) {
        this.size = size;
        this.order({ type: 'resize', rows: best.rows, cols: best.cols, claim });
        if (claim) this.leads = true;
        if (claim) this.shape = best; // the server always agrees, so there is no need to wait
      }
    }
    if (claim || !this.shape) this.become(best.rows, best.cols);
    this.fit();
  }

  fit() {
    if (!this.shape || !this.opened) return;
    const { rows, cols } = this.shape;
    this.become(rows, cols);
    this.element.classList.toggle('foreign', `${rows}x${cols}` !== this.size);
  }

  become(rows, cols) {
    if (rows === this.term.rows && cols === this.term.cols) return;
    this.picker.close(); // the text is somewhere else afterwards
    this.term.resize(cols, rows);
  }

  talk(on) { this.order({ type: 'talk', on }); }
  claim() { if (this.live) this.resize(true); else this.claims = true; }

  font(size) { this.term.options.fontSize = size; this.resize(); }
  focus() { this.term.focus(); }

  dispose() {
    this.closed = true;
    this.halt();
    this.picker.dispose();
    clearTimeout(this.retry);
    this.observer.disconnect();
    this.socket?.close();
    this.term.dispose();
    this.element.remove();
  }
}
