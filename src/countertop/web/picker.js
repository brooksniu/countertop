// Marking text in a terminal with a finger, to copy or cut it, and pasting without a keyboard. The terminal
// draws its text anew all the time, so the phone's own way of marking text cannot be used in it.
import { Prompt } from './prompt.js';
import { h, toast } from './util.js';

const HOLD = 450; // ms until a resting finger marks something
const STILL = 10; // pixels that a resting finger may move. Safari tells of every single one
const LATE = 5000; // ms that a paste waits for the connection, and a cut for the clipboard
const EDGE = 30; // pixels from the top or bottom where the text goes on moving
const BETWEEN = /[\s()[\]{}'"`,;<>|\u2500-\u259f]/; // not part of a word. Paths and addresses are one

const late = () => new Promise((_, refuse) => { setTimeout(refuse, LATE); });

// A place in the text is one number: its line times the width, plus its column.
export class Picker {
  constructor(view) {
    this.view = view;
    this.term = view.term;
    this.prompt = new Prompt(view);
    const button = (label, action) => {
      const node = h('button', { type: 'button', onpointerdown: (event) => event.preventDefault(), onclick: action }, label);
      // An iPhone puts its keyboard away before it clicks. The program is told, the terminal gets another size, and
      // either closes this bar, so the click would go nowhere. With the keyboard up the touch itself counts instead.
      node.addEventListener('touchend', (event) => {
        if (!view.element.contains(document.activeElement)) return;
        event.preventDefault();
        const [touch] = event.changedTouches;
        if (document.elementFromPoint(touch.clientX, touch.clientY) === node) action();
      }, { passive: false });
      return node;
    };
    this.cutButton = button('Cut', () => this.cut());
    this.copyButton = button('Copy', () => this.copy());
    this.bar = h('div', { class: 'pick-bar', role: 'toolbar', 'aria-label': 'Marked text', hidden: true }, this.cutButton, this.copyButton, button('Paste', () => this.paste()));
    this.handles = [0, 1].map((end) => this.handle(end));
    for (const type of ['touchstart', 'touchmove', 'touchend']) this.bar.addEventListener(type, (event) => event.stopPropagation(), { passive: true });
    view.element.append(this.bar, ...this.handles);
    // Android would open its own menu as well.
    view.element.addEventListener('contextmenu', (event) => { if (this.pressed) { event.preventDefault(); event.stopPropagation(); } }, true);
    this.term.onScroll(() => this.place());
    // Typing, for example, makes the terminal forget its own marks. The key that did it comes right after,
    // and may be the one to delete them.
    this.term.onSelectionChange(() => setTimeout(() => { if (this.range && !this.term.hasSelection()) this.close(); }));
    this.over = new AbortController();
    for (const type of ['resize', 'scroll']) window.visualViewport?.addEventListener(type, () => this.place(), { signal: this.over.signal });
  }

  get open() { return this.moving || !this.bar.hidden; }

  // The terminal passes its touches on. Each answers whether it was meant for this.

  start({ touches: [touch, second] }) {
    clearTimeout(this.timer);
    const was = this.open;
    if (was) this.close();
    this.pressed = !second;
    if (this.pressed) {
      this.from = { x: touch.clientX, y: touch.clientY };
      this.touched = this.at(touch.clientX, touch.clientY); // the text may still move a line until it is held
      this.timer = setTimeout(() => this.hold(), HOLD);
    }
    return was;
  }

  move(event) {
    const [touch] = event.touches;
    if (this.from && Math.hypot(touch.clientX - this.from.x, touch.clientY - this.from.y) > STILL) {
      clearTimeout(this.timer);
      this.rests = false;
    }
    if (!this.moving) return false;
    event.preventDefault();
    if (!this.rests) this.reach(touch.clientX, touch.clientY);
    return true;
  }

  end() {
    clearTimeout(this.timer);
    clearInterval(this.edge);
    this.pressed = false;
    if (!this.moving) return false;
    this.moving = null;
    this.typed = this.range && this.prompt.find(this.range); // the part of the prompt that is marked, if it is
    this.bar.hidden = false;
    this.place();
    return true;
  }

  hold() {
    if (this.prompt.busy) return; // it waits for output, which would be held back
    this.view.hold();
    navigator.vibrate?.(10);
    this.rests = true;
    const [first, last] = this.word(this.touched);
    this.range = null;
    // Moving on keeps the whole first word, in either direction.
    this.moving = (to) => [Math.min(first, to), Math.max(last, to + 1)];
    if (first < last) this.mark([first, last]);
  }

  // Mark up to a place on the glass. A finger that goes to the top or bottom moves the text on.
  reach(x, y) {
    const { top, bottom } = this.seen();
    const go = () => this.mark(this.moving(this.at(x, y)));
    clearInterval(this.edge);
    const up = y < top + EDGE && y < this.from.y - STILL;
    const down = y > bottom - EDGE && y > this.from.y + STILL;
    if (up || down) this.edge = setInterval(() => { this.term.scrollLines(up ? -1 : 1); go(); }, 60);
    go();
  }

  // The part of the terminal that is in sight. The keyboard of a phone may cover the rest.
  seen() {
    const box = this.view.element.getBoundingClientRect();
    const { offsetTop = 0, offsetLeft = 0, height = innerHeight, width = innerWidth } = window.visualViewport || {};
    return { left: Math.max(box.left, offsetLeft), top: Math.max(box.top, offsetTop),
      right: Math.min(box.right, offsetLeft + width), bottom: Math.min(box.bottom, offsetTop + height) };
  }

  screen() { return this.term.element.querySelector('.xterm-screen'); }

  at(x, y) {
    const box = this.screen().getBoundingClientRect();
    const { cols, rows } = this.term;
    const within = (value, count) => Math.max(0, Math.min(count - 1, Math.floor(value * count)));
    return (this.term.buffer.active.viewportY + within((y - box.top) / box.height, rows)) * cols + within((x - box.left) / box.width, cols);
  }

  line(place) { return this.term.buffer.active.getLine(Math.floor(place / this.term.cols)); }
  // How many columns a character has. The second half of a wide one has none, and no text either.
  width(place) { return this.line(place)?.getCell(place % this.term.cols)?.getWidth(); }

  word(place) {
    const { cols } = this.term;
    // A line that was too long goes on in the next one.
    const joined = (at) => at % cols !== 0 || this.line(at)?.isWrapped;
    const inside = (at) => {
      const text = this.line(at)?.getCell(at % cols)?.getChars();
      if (text) return !BETWEEN.test(text);
      // Nothing is also left at the end of a line where a wide character did not fit any more.
      return this.width(at) === 0 || ((at + 1) % cols === 0 && joined(at + 1) && this.width(at + 1) === 2);
    };
    if (!inside(place)) return [place, place];
    let [first, last] = [place, place + 1];
    while (joined(first) && inside(first - 1)) first -= 1;
    while (joined(last) && inside(last)) last += 1;
    return [first, last];
  }

  mark([first, last]) {
    if (this.width(first) === 0) first -= 1; // wide characters only as a whole
    if (this.width(last) === 0) last += 1;
    this.range = [first, last];
    this.term.select(first % this.term.cols, Math.floor(first / this.term.cols), last - first);
    this.place();
  }

  // A handle moves its end, and the other one stays. They can pass each other.
  handle(end) {
    const node = h('div', { class: `pick-handle ${end ? 'last' : 'first'}`, hidden: true });
    let off = null; // from the finger to the text it moves, which would be under the finger
    node.addEventListener('touchstart', (event) => {
      event.stopPropagation();
      const [touch] = event.targetTouches; // another finger may rest somewhere else
      const fixed = this.range[1 - end];
      const spot = this.spot(end ? this.range[1] - 1 : this.range[0]);
      off = { x: spot.x + spot.width / 2 - touch.clientX, y: spot.y + spot.height / 2 - touch.clientY };
      this.from = { x: touch.clientX + off.x, y: touch.clientY + off.y };
      this.bar.hidden = true;
      this.moving = (to) => [Math.min(fixed, to), Math.max(fixed, to + 1)];
    }, { passive: true });
    node.addEventListener('touchmove', (event) => {
      event.stopPropagation();
      event.preventDefault();
      const [touch] = event.targetTouches;
      if (this.moving) this.reach(touch.clientX + off.x, touch.clientY + off.y);
    }, { passive: false });
    for (const type of ['touchend', 'touchcancel']) node.addEventListener(type, (event) => { event.stopPropagation(); event.preventDefault(); this.end(); }, { passive: false });
    return node;
  }

  // Where a place in the text is on the glass.
  spot(place) {
    const box = this.screen().getBoundingClientRect();
    const { cols, rows, buffer } = this.term;
    const [width, height] = [box.width / cols, box.height / rows];
    const row = Math.floor(place / cols) - buffer.active.viewportY;
    return { x: box.left + (place % cols) * width, y: box.top + row * height, width, height, shown: row >= 0 && row < rows };
  }

  place() {
    if (!this.open) return;
    const outer = this.view.element;
    const box = outer.getBoundingClientRect();
    const seen = this.seen();
    const [left, top] = [outer.scrollLeft - box.left, outer.scrollTop - box.top];
    const ends = this.range && [this.spot(this.range[0]), this.spot(this.range[1] - 1)];
    this.handles.forEach((node, end) => {
      node.hidden = !ends?.[end].shown;
      if (node.hidden) return;
      // Within reach also at the edges and on the last line.
      const x = Math.max(seen.left + 18, Math.min(ends[end].x + (end ? ends[end].width : 0), seen.right - 18));
      node.style.left = `${x + left}px`;
      node.style.top = `${Math.min(ends[end].y + ends[end].height, seen.bottom - 18) + top}px`;
    });
    if (this.bar.hidden) return;
    this.copyButton.hidden = !this.term.getSelection().trim();
    this.cutButton.hidden = this.copyButton.hidden || !this.typed;
    const [first, last] = ends || [0, 1].map(() => ({ x: this.from.x, y: this.from.y, width: 0, height: 0 }));
    const middle = first.y === last.y ? (first.x + last.x + last.width) / 2 : (seen.left + seen.right) / 2;
    const { offsetWidth: wide, offsetHeight: high } = this.bar;
    const over = first.y - high - 10;
    const under = last.y + last.height + 34; // clear of the handles
    const fits = (y) => y >= seen.top + 4 && y + high <= seen.bottom - 4;
    const y = [over, under].find(fits) ?? (seen.top + seen.bottom - high) / 2;
    this.bar.style.left = `${Math.max(seen.left + 4, Math.min(middle - wide / 2, seen.right - wide - 4)) + left}px`;
    this.bar.style.top = `${y + top}px`;
  }

  async copy() {
    // In the prompt it is known where a line only ended for want of room.
    const text = this.typed?.text ?? this.term.getSelection();
    this.close();
    try { await Promise.race([navigator.clipboard.writeText(text), late()]); return true; } catch { toast('The browser did not allow copying.'); return false; }
  }

  cut() { return this.erase(this.typed, this.copy()); }

  async erase(typed = this.typed, copied = true) {
    this.close();
    const problem = await this.prompt.erase(typed, copied);
    if (problem && !this.view.closed) toast(problem);
  }

  async paste() {
    let text = null;
    try { text = await navigator.clipboard.readText(); } catch { toast('Nothing was pasted. If the browser asks for it, choose Paste.'); }
    this.close();
    if (text === '') toast('There is no text to paste. For a picture or a file, use the paperclip.');
    if (!text) return;
    // Coming back from another app often finds the connection closed.
    for (const end = Date.now() + LATE; !this.view.connected && Date.now() < end;) await new Promise((done) => { setTimeout(done, 100); });
    if (this.view.connected) this.term.paste(text);
    else toast('Nothing was pasted, as there is no connection. Try again in a moment.');
  }

  close() {
    clearTimeout(this.timer);
    clearInterval(this.edge);
    if (!this.open) return;
    this.moving = this.range = this.typed = null;
    for (const node of [this.bar, ...this.handles]) node.hidden = true;
    this.term.clearSelection();
    this.view.release();
  }

  dispose() { this.close(); this.over.abort(); }
}
