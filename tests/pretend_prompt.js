// Many random cuts at the same time, each in a terminal of its own with a prompt that is drawn and
// changed like that in conftest.py. Used by test_random_cuts.py.
async (cases) => {
  const app = document.querySelector('script[type=module]').src;
  const { Prompt } = await import(app.replace('app.js', 'prompt.js'));
  const wide = (part) => (part.length > 1 ? part.length : 1 + (part.codePointAt(0) > 0x2e80));
  const blank = (part) => part === ' ' || part === '\n';

  // The lines, and where in them the cursor is in front of each item.
  function layout(items, width) {
    const parts = items.flatMap((item, n) => [...item].map((part) => [n, part]));
    const lines = [''];
    const places = [];
    let col = 0;
    const next = () => { lines.push(''); col = 0; };
    parts.forEach(([n, part], k) => {
      let rest = 0;
      for (let m = k; m < parts.length && !blank(parts[m][1]); m += 1) rest += wide(parts[m][1]);
      const word = (k === 0 || blank(parts[k - 1][1])) && rest <= width && col + rest > width;
      if (col && (word || (col + wide(part) > width && part !== ' '))) next();
      if (places.length === n) places.push([lines.length - 1, col]);
      if (part === '\n') { next(); return; }
      lines[lines.length - 1] += part;
      col += wide(part);
    });
    return { lines, places: [...places, [lines.length - 1, col]] };
  }

  async function cut({ items, at, first, last, cols, delay, breaks, stray }) {
    const term = new window.Terminal({ cols, rows: 40, allowProposedApi: true });
    const typed = [];
    items = [...items];
    const draw = () => {
      const { lines, places } = layout(items, cols - 4);
      const [row, col] = places[at];
      const rule = '─'.repeat(cols - 1);
      const body = lines.map((line, n) => (n ? '  ' : '❯ ') + line.trimEnd());
      const cursor = `\x1b[${row + 3};${Math.min(col, cols - 4) + 3}H`;
      return `\x1b[2J\x1b[H${['above', rule, ...body, rule, '  a hint'].join('\r\n')}${cursor}`;
    };
    const press = (key) => {
      if (key === '\x1b[D') at = Math.max(0, at - 1);
      else if (key === '\x1b[C') at = Math.min(items.length, at + 1);
      else if (key === '\x7f') { if (at) items.splice(at -= 1, 1); } else items.splice(at, 0, key), at += 1;
    };
    let due = 0;
    let shown = Promise.resolve();
    const show = (wait) => { // later, but strictly in order, also within a millisecond
      const picture = draw();
      const then = due = Math.max(due, Date.now() + wait);
      shown = shown.then(async () => {
        while (Date.now() < then) await new Promise((done) => setTimeout(done, then - Date.now()));
        term.write(picture);
      });
    };
    let sent = 0;
    const put = (text) => { // drawn in two pictures, if there is a break in it
      const keys = text.match(/\x1b\[.|[^]/g);
      const pause = keys.length > 3 ? breaks[sent % breaks.length] : 0;
      const part = pause ? Math.ceil(keys.length * 0.6) : keys.length;
      sent += 1;
      keys.slice(0, part).forEach(press);
      show(delay);
      if (pause) { keys.slice(part).forEach(press); show(delay + pause); }
    };
    await new Promise((done) => term.write(draw(), done));
    const { places } = layout(items, cols - 4);
    const cell = (n) => (2 + places[n][0]) * cols + 2 + places[n][1];
    const end = items[last].length > 1 ? cell(last) + 1 : cell(last) + wide(items[last]);
    const prompt = new Prompt({ term, put, cli: 'claude', element: {}, asks: () => false, pauseTyping: () => () => {} });
    const before = items.join('');
    const marked = prompt.find([cell(first), end]);
    if (stray) setTimeout(() => { stray.keys.forEach((key) => { press(key); typed.push(key); }); show(0); }, stray.after);
    const told = marked ? await prompt.erase(marked) : 'cannot be cut';
    await new Promise((done) => setTimeout(done, 80));
    term.dispose();
    return { told, before, copied: marked?.text, left: items.join('') };
  }
  return Promise.all(cases.map((one) => cut(one).catch((error) => ({ told: `failed: ${error}` }))));
}
