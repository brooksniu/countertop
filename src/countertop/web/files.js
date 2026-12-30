// Files that someone adds to a session: pasted, dropped or picked. They are sent in pieces, one
// file after the other, and go on by themselves when the connection was lost.
import { icon } from './icons.js';
import { $, api, h, toast } from './util.js';

const PIECE = 50 * 1024 * 1024; // Cloudflare refuses more than 100 MB in one request
const LONGEST_WAIT = 15000;
export const FORM = 'form'; // the target of files for a session that is not started yet

const lists = new Map(); // session id or FORM -> its files that are not in a prompt yet
const boxes = new Map(); // the same -> the element that shows them, kept while the page redraws
const lines = new Map(); // the same -> the end of its queue
let added = () => {}; // told when a file is in a prompt

const listOf = (target) => lists.get(target) || lists.set(target, []).get(target);

export function uploadBox(target) {
  if (!boxes.has(target)) boxes.set(target, h('div', { class: 'uploads', role: 'group', 'aria-label': 'Files' }));
  return boxes.get(target);
}

const size = (bytes) => (bytes < 1024 ** 2 ? `${Math.max(1, Math.round(bytes / 1024))} KB`
  : bytes < 1024 ** 3 ? `${(bytes / 1024 ** 2).toFixed(bytes < 10 * 1024 ** 2 ? 1 : 0)} MB` : `${(bytes / 1024 ** 3).toFixed(1)} GB`);

// One line per file. It is built once and then only filled in, as a button that is replaced while
// it is pressed never gets the click.
function build(job) {
  job.parts = {
    name: h('span', { class: 'name' }), what: h('span', { class: 'what', role: 'status' }),
    again: h('button', { type: 'button', onclick: () => add(job) }, 'Try again'),
    away: h('button', { type: 'button', class: 'quiet', title: 'Remove', onclick: () => remove(job) }, icon('x')),
    bar: h('progress', { max: 100 }),
  };
  job.row = h('div', {}, ...Object.values(job.parts));
}

function fill(job) {
  const { name, what, again, away, bar } = job.parts;
  const share = job.size ? Math.floor((job.at / job.size) * 100) : 0;
  job.row.className = `upload ${job.state}`;
  name.textContent = name.title = job.name;
  what.textContent = { waiting: 'Waiting', sending: `${share}% of ${size(job.size)}`, offline: 'No connection. It goes on by itself.', held: job.error, adding: 'Adding', ready: size(job.size) }[job.state] || job.error;
  again.hidden = job.state !== 'failed' || !job.id;
  away.hidden = job.state === 'adding'; // it may be in the prompt already
  away.setAttribute('aria-label', `Remove ${job.name}`);
  bar.hidden = !['sending', 'offline'].includes(job.state);
  bar.value = share;
}

function show(job, state, error = '') {
  Object.assign(job, { state, error });
  fill(job);
}

function leave(job) {
  lists.set(job.target, listOf(job.target).filter((other) => other !== job));
  job.row.remove();
}

function remove(job) {
  job.removed = true;
  job.request?.abort();
  job.wake?.();
  if (job.id) api('DELETE', `/api/uploads/${job.id}`).catch(() => {}); // else it is tidied up later
  leave(job);
}

// One piece. fetch cannot tell how much has left, so this is the older way.
function put(job, piece) {
  return new Promise((resolve, reject) => {
    const request = job.request = new XMLHttpRequest();
    const from = job.at;
    request.open('PUT', `/api/uploads/${job.id}?at=${from}`);
    request.upload.onprogress = ({ loaded }) => { job.at = Math.min(job.size, from + loaded); fill(job); };
    request.onload = () => {
      let answer = {};
      try { answer = JSON.parse(request.responseText); } catch { /* not from the dashboard */ }
      if ([200, 409].includes(request.status) && Number.isInteger(answer.at)) resolve(answer);
      else reject(Object.assign(new Error(answer.error || 'The file could not be sent.'), { status: request.status }));
    };
    request.onerror = request.onabort = () => reject(new Error('The connection was lost.'));
    request.send(piece);
  });
}

const pause = (job, time) => new Promise((resolve) => {
  job.wake = resolve;
  setTimeout(resolve, time);
  window.addEventListener('online', resolve, { once: true });
});

async function send(job) {
  let wait = 1000;
  let known = true; // whether job.at is what the server has
  let broken = 0; // answers in a row that say that the server itself has a problem
  let reached = 0;
  while (!job.removed) {
    try {
      if (!job.id) {
        const { id } = await api('POST', '/api/uploads', { name: job.name, size: job.size, session: job.target === FORM ? null : job.target });
        Object.assign(job, { id, at: 0 });
        if (job.removed) { remove(job); return false; }
      } else if (!known) job.at = (await api('GET', `/api/uploads/${job.id}`)).at;
      known = true;
      if (job.at > reached) [reached, broken] = [job.at, 0]; // it moves on in spite of them
      show(job, 'sending');
      do {
        const answer = await put(job, job.file.slice(job.at, job.at + PIECE));
        job.at = answer.at;
        job.name = answer.name;
        [wait, broken] = [1000, 0];
      } while (job.at < job.size && !job.removed);
      return !job.removed;
    } catch (error) {
      if (job.removed) return false;
      known = false;
      if (error.status === 404 && job.id) { job.id = null; continue; } // it was away for more than a day
      let reason = error.status < 500 || (error.status === 500 && (broken += 1) > 2) ? error.message : '';
      // A file that was changed meanwhile, such as a log, fails just like a lost connection.
      if (!error.status) await job.file.slice(job.at, job.at + 1).arrayBuffer().catch(() => { reason = 'This file was changed or removed while it was sent. Add it again.'; });
      if (reason) {
        if (job.id) api('DELETE', `/api/uploads/${job.id}`).catch(() => {});
        job.id = null;
        show(job, 'failed', reason);
        return false;
      }
      show(job, 'offline');
      await pause(job, wait);
      wait = Math.min(wait * 2, LONGEST_WAIT);
    }
  }
  return false;
}

// Puts it into the prompt. The server says when it has to wait, for example for an open question.
async function add(job) {
  let lost = false; // a request whose answer never came may have done it
  show(job, 'adding');
  while (!job.removed) {
    try {
      const { wait } = await api('POST', `/api/uploads/${job.id}/add`);
      if (!wait) { leave(job); added(job.target); return; }
      show(job, 'held', wait);
    } catch (error) {
      if (error.status === 404 && lost) { leave(job); return; }
      if (error.status && error.status < 500) { show(job, 'failed', error.message); return; }
      lost = true;
      show(job, 'offline');
    }
    await pause(job, 1500);
  }
}

// iPhones take pictures in a format that the CLIs do not know, but that their browser does.
async function asJpeg(file) {
  if (!/hei[cf]/i.test(file.type) && !/\.hei[cf]$/i.test(file.name)) return file;
  try {
    const picture = await createImageBitmap(file);
    const canvas = h('canvas', { width: picture.width, height: picture.height });
    canvas.getContext('2d').drawImage(picture, 0, 0);
    const data = await new Promise((resolve) => { canvas.toBlob(resolve, 'image/jpeg', 0.92); });
    if (!data) return file; // too large for a canvas
    return new File([data], file.name.replace(/\.\w+$/, '') + '.jpg', { type: 'image/jpeg' });
  } catch { return file; } // the agent may still have a tool for it
}

export function addFiles(target, files) {
  for (const file of files) {
    const job = { target, file, name: file.name, size: file.size, at: 0, id: null };
    build(job);
    show(job, 'waiting');
    listOf(target).push(job);
    uploadBox(target).append(job.row);
    lines.set(target, (lines.get(target) || Promise.resolve()).then(async () => {
      if (job.removed) return;
      job.file = await asJpeg(file);
      Object.assign(job, { name: job.file.name, size: job.file.size });
      if (!await send(job)) return;
      if (job.target === FORM) show(job, 'ready');
      else await add(job);
    }).catch((error) => show(job, 'failed', error.message)));
  }
}

export const formHasFiles = () => listOf(FORM).length > 0;

// What a new session starts with.
export function formFiles() {
  const files = listOf(FORM);
  if (files.some((job) => job.state === 'failed')) throw new Error('One of the files did not arrive. Remove it, or add it again.');
  if (files.some((job) => job.state !== 'ready')) throw new Error('Wait until the files have arrived.');
  return files.map((job) => job.id);
}

// Only what the session has got. Something may have been added since.
export function clearForm(ids) { for (const job of listOf(FORM).filter((other) => ids.includes(other.id))) leave(job); }

// A handoff: what is still on its way belongs to the session that takes over.
export function moveFiles(from, to) {
  for (const job of listOf(from)) {
    job.target = to;
    listOf(to).push(job);
    uploadBox(to).append(job.row);
  }
  lists.delete(from);
  // What is added from now on comes after them.
  lines.set(to, Promise.all([lines.get(from), lines.get(to)]));
  lines.delete(from);
}

let picking = null;
export function pick(target) {
  picking = target;
  $('#picker').value = ''; // so that the same file can be chosen again
  $('#picker').click();
}

const stamp = () => new Date().toLocaleString('sv').replaceAll(':', '').replace(' ', '-');

// `find` gives the target for a place on the page, or nothing where files mean nothing. `done` is
// told where a file has just been added.
export function takeFiles(find, done) {
  added = done;
  $('#picker').addEventListener('change', ({ target: input }) => { if (picking) addFiles(picking, [...input.files]); });

  // Before the terminal sees it. Text wins, as office programs copy a picture of the text as well.
  document.addEventListener('paste', (event) => {
    const files = [...event.clipboardData?.files || []];
    const text = event.clipboardData?.getData('text/plain').trim();
    const named = files.some((file) => file.name === text); // some browsers add the name of a copied file
    const target = files.length && (!text || named) && find(event.target);
    if (!target) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    addFiles(target, files.map((file) => (/^image\.\w+$/.test(file.name) ? new File([file], `pasted-${stamp()}.${file.name.split('.').pop()}`, { type: file.type }) : file)));
  }, true);

  let marked = null;
  const mark = (node) => { if (node === marked) return; marked?.classList.remove('dropping'); node?.classList.add('dropping'); marked = node; };
  const place = (event) => event.target.closest?.('.pane, #view-start') || null;
  document.addEventListener('dragover', (event) => {
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault(); // a miss would otherwise open the file instead of the dashboard
    const target = find(event.target);
    event.dataTransfer.dropEffect = target ? 'copy' : 'none';
    mark(target ? place(event) : null);
  });
  document.addEventListener('dragleave', (event) => { if (!event.relatedTarget) mark(null); });
  document.addEventListener('drop', (event) => {
    mark(null);
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault();
    const target = find(event.target);
    if (!target) return;
    const folder = (item) => item.webkitGetAsEntry?.()?.isDirectory;
    const items = [...event.dataTransfer.items].filter((item) => item.kind === 'file');
    if (items.some(folder)) toast('A folder cannot be added. Put it in a ZIP file, or add its files.');
    addFiles(target, items.filter((item) => !folder(item)).map((item) => item.getAsFile()).filter(Boolean));
  });

  window.addEventListener('beforeunload', (event) => {
    if ([...lists.values()].flat().some((job) => ['waiting', 'sending', 'offline', 'adding', 'held'].includes(job.state))) event.preventDefault();
  });
}
