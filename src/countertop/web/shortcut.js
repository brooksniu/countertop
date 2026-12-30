// The key combination that starts and stops talking. Kept per browser, as keyboards differ.
import { h, remember } from './util.js';

const USUAL = { ctrlKey: true, altKey: false, shiftKey: false, metaKey: false, code: 'Space' };
const HELD = ['ctrlKey', 'altKey', 'shiftKey', 'metaKey'];
const onMac = /Mac|iPhone|iPad/.test(navigator.platform);
const NAMES = { ctrlKey: 'Ctrl', altKey: onMac ? 'Option' : 'Alt', shiftKey: 'Shift', metaKey: onMac ? 'Cmd' : 'Win' };

let current = remember.get('talkShortcut', USUAL);
let recording = false;

export function shortcutName(keys = current) {
  const key = keys.code.replace(/^Key|^Digit/, '').replace(/^Arrow/, '').replace(/([a-z])([A-Z])/g, '$1 $2');
  return [...HELD.filter((name) => keys[name]).map((name) => NAMES[name]), key].join(' + ');
}

const matches = (event) => event.code === current.code && HELD.every((name) => event[name] === current[name]);

// Listens before the terminal does, so the combination never reaches the program in it.
export function onShortcut(action) {
  window.addEventListener('keydown', (event) => {
    if (recording || !matches(event)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!event.repeat) action();
  }, true);
}

// A field that takes the next combination pressed in it.
export function shortcutField(id, onchange) {
  const field = h('button', { id, type: 'button', class: 'shortcut' });
  const note = h('p', { class: 'hint', role: 'status' });
  const show = (text = '') => { field.textContent = recording ? 'Press the keys…' : shortcutName(); note.textContent = text; };
  const finish = (text) => { recording = false; show(text); };
  const keep = (keys, text) => { current = keys; remember.set('talkShortcut', keys); finish(text); onchange(); };
  field.addEventListener('click', () => { recording = true; show('Press Esc to keep the current one.'); });
  field.addEventListener('blur', () => { if (recording) finish(); });
  field.addEventListener('keydown', (event) => {
    if (!recording) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.code === 'Escape') { finish(); return; }
    if (/^(Control|Alt|Shift|Meta|OS)/.test(event.code)) return; // waiting for the key itself
    const keys = { code: event.code };
    for (const name of HELD) keys[name] = event[name];
    if (!(event.ctrlKey || event.altKey || event.metaKey) && !/^F\d+$/.test(event.code)) {
      show('Include Ctrl, Alt or Cmd, or use a function key. Otherwise you could not type that key any more.');
      return;
    }
    keep(keys, 'Saved in this browser.');
  });
  show();
  return h('div', { class: 'field' }, h('span', { class: 'label', id: `${id}-label` }, 'Shortcut to start and stop talking'),
    h('div', { class: 'actions' }, field, h('button', { type: 'button', class: 'quiet', onclick: () => keep(USUAL, 'Back to the usual one.') }, `Use ${shortcutName(USUAL)}`)), note);
}
