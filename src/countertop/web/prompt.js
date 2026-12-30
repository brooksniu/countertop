// Deleting a marked part of what is typed in a CLI's prompt. Only the CLI can change its prompt, so
// the cursor is taken there with the arrow keys. The way over the marked part is counted, and as
// many are deleted. A chip like [Image #1] is one step and one deletion, as measured in every CLI.
// The keys and what they do pass a network, so the way is also gone back. Nothing is deleted unless
// both agree and the prompt was the same all along.
const SIGN = /[❯>›!]/; // what a prompt starts with. Its text is two columns in, on every line
const RULE = /^─{8}/;
const CHIP = /\[(?:Image|Pasted)[^\]\n]*\d[^\]\n]*\]/g;
const TRIES = 6;
const LATE = 4000; // ms to wait for what a key does
const PATIENT = 1500; // ms that a cursor may rest on its way, as the network and the CLI both take breaks
const QUIET = 200; // ms without a change, after which nothing more is expected

const LEFT = '\x1b[D';
const RIGHT = '\x1b[C';
const DELETE = '\x7f';

const REFUSED = 'Nothing was deleted, as the prompt changed or did not answer. Please try again.';
const UNSEEN = 'The prompt did not answer. Please check whether the marked text is gone.';

const pause = (time) => new Promise((done) => { setTimeout(done, time); });
const letters = (text) => text.replace(/\s/g, ''); // spaces at the end of a line come and go with the cursor

export class Prompt {
  constructor(view) { this.view = view; this.term = view.term; }

  // The steps that the cursor can take in the prompt it is in, from the first character on.
  read() {
    const { cols } = this.term;
    const buffer = this.term.buffer.active;
    const row = buffer.baseY + buffer.cursorY;
    const text = (at) => buffer.getLine(at)?.translateToString(true) ?? '';
    const goesOn = (at) => /^\s\s/.test(text(at).padEnd(2)) && !RULE.test(text(at));
    let top = row;
    while (top > 0 && goesOn(top)) top -= 1;
    if (!SIGN.test(text(top)[0]) || !/^\s?$/.test(text(top)[1] ?? '')) return null;
    // It ends at a line below it, or where its background does. Without either, at the first gap.
    const back = (at) => { const cell = buffer.getLine(at)?.getCell(0); return cell && (cell.isBgDefault() ? '' : `${cell.getBgColorMode()} ${cell.getBgColor()}`); };
    let end = row + 1;
    while (goesOn(end) && back(end) === back(top)) end += 1;
    const closed = back(top) || RULE.test(text(end));
    let bottom = row;
    for (let at = row + 1; at < end && (closed || text(at).trim()); at += 1) if (text(at).trim()) bottom = at;
    const steps = [];
    for (let at = top; at <= bottom; at += 1) {
      const line = [];
      let last = 0;
      for (let col = 2; col < cols; col += 1) {
        const cell = buffer.getLine(at).getCell(col);
        if (cell.getWidth() === 0) continue;
        line.push({ row: at - top, col, text: cell.getChars() || ' ', width: cell.getWidth(), dim: Boolean(cell.isDim()) });
        if (cell.getChars().trim()) last = line.length;
      }
      line.length = Math.max(last, at === row ? line.filter((step) => step.col < buffer.cursorX).length : 0);
      const before = steps.at(-1);
      const gap = at > top && this.gap(steps, line, at - 1 - top);
      if (gap) steps.push({ row: at - 1 - top, col: before?.row === at - 1 - top ? before.col + before.width : 2, text: gap, width: 0 });
      steps.push(...line);
    }
    this.chips(steps);
    const place = { row: row - top, col: buffer.cursorX };
    const cursor = steps.findIndex((step) => step.row > place.row || (step.row === place.row && step.col >= place.col));
    return { top, steps, cursor: cursor < 0 ? steps.length : cursor, text: steps.map((step) => step.text).join(''),
      // At the end of a line the cursor can be where no step is. Then the next one counts, but it is not there yet.
      exact: steps[cursor]?.row === place.row && steps[cursor].col === place.col, place: place.row * cols + place.col };
  }

  // A chip is one step, also one that goes over the end of a line.
  chips(steps) {
    const which = steps.flatMap((step, index) => (step.text ? [index] : [])); // for each letter of the text
    const text = which.map((index) => (steps[index].text.length === 1 ? steps[index].text : 'x')).join('');
    for (const { index, 0: { length } } of [...text.matchAll(CHIP)].reverse()) {
      const [first, last] = [which[index], which[index + length - 1]];
      const { row, col } = steps[last];
      steps.splice(first, last - first + 1, { ...steps[first], text: text.slice(index, index + length), end: [row, col + 1] });
    }
  }

  // What is between two lines and not on the screen: a space, if the next word had no room any more, a
  // new line that someone typed, or nothing within a word that is too long for any line.
  gap(steps, line, row) {
    const { cols } = this.term;
    const before = steps.at(-1);
    if (before?.row !== row || !before.width || !line.length) return '\n';
    const wide = (part) => part.reduce((sum, step) => sum + step.width, 0);
    const start = line.findIndex((step) => !step.text.trim());
    const next = wide(start < 0 ? line : line.slice(0, start));
    if (!before.text.trim() || !next || before.col + before.width + 1 + next <= cols - 4) return '\n';
    const own = steps.slice(steps.findLastIndex((step) => !step.text.trim()) + 1);
    // Codex also ends a line within a word, after a hyphen or a slash and next to a Chinese character.
    const within = this.view.cli === 'codex' && ((/[-/]/.test(before.text) && steps.at(-2)?.text.trim()) || (before.width === 2 || line[0].width === 2));
    // A word is only broken where the line is full. All but Claude Code start such a word on a new one.
    const full = before.col + before.width >= cols - 4 && (this.view.cli === 'claude' || own[0].col === 2);
    return within || (full && wide(own) + next > cols - 5) ? '' : ' ';
  }

  // The marked steps, if all of the marked text is typed text in the prompt.
  find([first, last]) {
    const { cols } = this.term;
    const found = !this.view.asks() && this.read();
    if (!found) return null;
    const at = (row, col) => (found.top + row) * cols + col;
    const marked = found.steps.map((step, index) => ({ ...step, index }))
      .filter(({ row, col, width, end = [row, col + width] }) => width && at(row, col) < last && at(...end) > first);
    const outside = Math.floor(first / cols) < found.top || Math.floor((last - 1) / cols) > found.top + (found.steps.at(-1)?.row ?? 0);
    if (outside || marked.some((step) => step.dim) || !marked.some((step) => step.text.trim())) return null;
    const [from, to] = [marked[0].index, marked.at(-1).index];
    return { from: this.name(found, from), to: this.name(found, to), all: found.text, text: found.steps.slice(from, to + 1).map((step) => step.text).join('') };
  }

  // A step is known by the letter before it, or itself, and how far it is from there. Its number would
  // not do, as spaces at the end of a line only count while the cursor is behind them.
  name({ steps }, index) {
    const before = steps.slice(0, index + 1);
    const letter = before.findLastIndex((step) => step.text.trim());
    return { count: before.filter((step) => step.text.trim()).length, on: index - letter };
  }

  where({ steps }, { count, on }) {
    let seen = 0;
    return (count ? steps.findIndex((step) => step.text.trim() && (seen += 1) === count) : -1) + on;
  }

  get busy() { return this.view.element.ariaBusy === 'true'; }

  // Delete the marked part, once it is copied. One at a time, and until the deletion shows, or the next
  // one would start from what was before. Answers with what is to be told, which mostly is nothing.
  async erase({ from, to, all }, copied = true) {
    if (this.busy) return REFUSED;
    this.view.element.ariaBusy = 'true';
    this.all = letters(all);
    this.trip = 0;
    this.end = Date.now() + 3 * LATE; // typing waits all the while
    try {
      const resume = this.view.pauseTyping();
      try {
        if (!await copied) return '';
        await new Promise((done) => { this.term.write('', done); }); // what was held back shows first
        const steps = await this.count(from, to);
        if (!steps) return REFUSED;
        this.view.put(RIGHT.repeat(steps) + DELETE.repeat(steps));
      } finally { resume(); }
      for (const end = Date.now() + LATE; Date.now() < end;) {
        await pause(20);
        const now = this.read();
        if (now && !this.same(now)) return '';
      }
      return UNSEEN;
    } catch { return REFUSED; } finally { this.view.element.ariaBusy = null; }
  }

  same(now) { return now !== null && letters(now.text) === this.all; }

  // How many steps the marked part has, with the cursor in front of it. Nothing if that is not certain.
  async count(from, to) {
    if (await this.go(from) === null) return 0;
    const steps = await this.go(to);
    if (steps === null || steps < 0) return 0;
    if (steps) {
      const now = this.read();
      this.view.put(LEFT.repeat(steps));
      const back = await this.settle(now, from, true);
      if (!back?.exact || back.cursor !== this.where(back, from) || !this.same(back)) return 0;
    }
    return steps + 1;
  }

  // Take the cursor in front of a step. Answers how many it took to the right, or null.
  async go(target) {
    let taken = 0;
    let now = this.read();
    for (let tries = 0; tries < TRIES && this.same(now); tries += 1) {
      const goal = this.where(now, target);
      if (now.cursor === goal && now.exact) return taken;
      const away = goal - now.cursor || 1;
      this.view.put((away < 0 ? LEFT : RIGHT).repeat(Math.abs(away)));
      now = await this.settle(now, target, tries > 0);
      taken += away;
    }
    return null;
  }

  // Wait until the cursor went somewhere else and stays there. Where it was sent is soon believed, unless
  // it has to be sure. Short of that it is still on its way. Anywhere else, the steps were not as expected.
  async settle(start, target, sure = false) {
    const sent = Date.now();
    let [last, since] = [start.place, sent];
    while (Date.now() - since < LATE && Date.now() < this.end) {
      await pause(20);
      const now = this.read();
      if (!now) continue;
      if (now.place !== last) {
        if (last === start.place) this.trip = Math.max(this.trip, Date.now() - sent);
        [last, since] = [now.place, Date.now()];
      }
      if (last === start.place) continue;
      const goal = this.where(now, target);
      const there = now.cursor === goal && now.exact && this.same(now);
      const coming = (now.cursor - goal) * (start.cursor - this.where(start, target)) > 0;
      const rest = coming ? PATIENT : there && !sure ? 60 : QUIET;
      if (Date.now() - since > Math.max(rest, there && !sure ? 0 : 2 * this.trip)) return now;
    }
    return null;
  }
}
