// The page: project list, tabs and panes, and the forms.
import { drawArchive, transcript } from './archive.js';
import { FORM, clearForm, formFiles, formHasFiles, moveFiles, pick, takeFiles, uploadBox } from './files.js';
import { icon } from './icons.js';
import { drawSettings } from './settings.js';
import { onShortcut, shortcutName } from './shortcut.js';
import { TerminalView } from './terminal.js';
import { drawStrip, drawUsage, loadUsage } from './usage.js';
import { $, CLI_NAMES, ago, api, h, isPhone, onPhone, remember, socketUrl, toast } from './util.js';
import { voice } from './voice.js';

const app = $('#app');
const state = { projects: [], sessions: new Map(), external: [], limits: {}, host: true };
let options = { clis: [], github: false };
let settings = { handoff_percent: 80 };
const views = new Map(); // session id -> TerminalView
const saved = remember.get('layout', {});
// "recent" has the open tabs in the order they were looked at, the latest one last.
const layout = { tabs: saved.tabs || [], panes: saved.panes || [], recent: saved.recent || [], focus: 0 };
let seen = remember.get('seen', {}); // session id -> when its last change was looked at
let folded = new Set(remember.get('folded', []));
const expanded = new Set();
const foldedTabs = new Set(); // projects on screen whose tabs were folded by hand
const HUES = 8; // the outline colours in the style sheet
let hues = remember.get('hues', {}); // project -> which of them it has, for good
let startProject = null;
let startQuick = false; // whether that was chosen as Quick sessions
let ready = false;

const externalId = (item) => `ext:${item.cli}:${item.native_id}`;
const find = (id) => state.sessions.get(id) || state.external.find((item) => externalId(item) === id);

// Views

let trail = []; // the views opened so far, each once, the current one last

function go(view) {
  trail = [...trail.filter((other) => other !== view), view];
  show(view);
}

// Back to whatever was open before this view.
function goBack() {
  trail = trail.slice(0, -1).filter((view) => view !== 'sessions' || layout.panes.length);
  if (trail.length) show(trail.at(-1));
  else go(layout.panes.length ? 'sessions' : 'start');
}

function show(view) {
  app.dataset.view = view;
  if (isPhone()) sidebar(false);
  $('#back').hidden = view === 'sessions' || trail.length < 2;
  for (const button of document.querySelectorAll('[data-opens]')) button.setAttribute('aria-pressed', String(button.dataset.opens === view));
  if (view === 'usage') showUsage();
  if (view === 'archive') showArchive();
  if (view === 'settings') showSettings();
  if (view !== 'sessions') for (const item of views.values()) item.hide();
  else drawPanes();
  drawList();
}

// Beside the page on a computer, where it stays as it was left. On a phone it covers the page.
function sidebar(open) {
  app.dataset.sidebar = open ? 'open' : 'closed';
  if (!isPhone()) remember.set('sidebar', open);
  const button = $('#toggle-sidebar');
  button.setAttribute('aria-expanded', String(open));
  button.title = open ? 'Hide the sidebar' : 'Show the sidebar';
  if (isPhone()) redraw(); // what it covered counts as seen from now on
}

const isArchived = (item) => Boolean(item.archived) && !item.running;

function showArchive() {
  drawArchive({
    sessions: [...state.sessions.values()].filter((item) => !item.hidden).concat(state.external).filter(isArchived),
    projects: state.projects,
    open: (item) => open(item.id || externalId(item)),
    restore: async (item, button) => {
      button.disabled = true;
      try { await putAway(item, false); toast(`${item.title} is back in the list.`); } catch (error) { toast(error.message); button.disabled = false; }
    },
    dots,
  });
}

async function putAway(item, archived = true) {
  if (item.id) await act(item, archived ? 'archive' : 'unarchive');
  else await api('PATCH', '/api/past', { cli: item.cli, native_id: item.native_id, archived });
  if (archived && layout.tabs.includes(item.id || externalId(item))) closeTab(item.id || externalId(item));
}

async function showUsage(force = false) {
  if (!force) drawUsage({ limits: state.limits, days: remember.get('days', {}) }, showUsage);
  const report = await loadUsage(force).catch((error) => { toast(error.message); });
  if (!report || app.dataset.view !== 'usage') return;
  remember.set('days', report.days);
  state.limits = report.limits;
  drawStrip(state.limits);
  drawUsage(report, showUsage);
}

async function showSettings() {
  // Not the page from last time, as what is typed there would be gone once the answer is here.
  $('#view-settings').replaceChildren(h('h2', {}, 'Settings'));
  try {
    const answer = await api('GET', '/api/settings');
    settings = answer.settings;
    drawSettings($('#view-settings'), answer, {
      onSaved: (next) => { settings = next; drawPanes(); },
      onShortcut: redraw,
      onFont: (size) => { for (const view of views.values()) view.font(size); },
    });
  } catch (error) { toast(error.message); }
}

// Project list

const stateText = (item) => (voice.listening.has(item.id) ? 'Listening' : {
  working: 'Working', waiting: 'Needs input', starting: 'Starting', idle: 'Ready', running: 'Elsewhere',
}[item.status] || ago(item.updated));

const isCovered = () => isPhone() && app.dataset.sidebar === 'open';
const shownPanes = () => (isPhone() ? [layout.panes[layout.focus] || layout.panes[0]].filter(Boolean) : layout.panes);
const isVisible = (id) => app.dataset.view === 'sessions' && !document.hidden && !isCovered() && shownPanes().includes(id);
const isUnread = (item) => item.running && ['idle', 'waiting'].includes(item.status)
  && (!item.caller || item.status === 'waiting') && (seen[item.id] || 0) < item.status_since && !isVisible(item.id);

function row(item, depth) {
  const id = item.id || externalId(item);
  const over = !item.running && item.status !== 'running';
  const active = app.dataset.view === 'sessions' && layout.panes[layout.focus] === id;
  const parts = [CLI_NAMES[item.cli], item.model];
  if (item.context_percent >= settings.handoff_percent && item.running) parts.push(handoffText(item) || `${Math.round(item.context_percent)}% context`);
  const button = h('button', {
    type: 'button',
    class: ['row', `cli-${item.cli}`, depth && 'child', over && 'over', isUnread(item) && 'unread',
      layout.tabs.includes(id) && 'open', active && 'active'].filter(Boolean).join(' '),
    'aria-current': active ? 'true' : null,
    onclick: () => open(id),
    title: item.title,
  },
  h('span', { class: `mark${item.status === 'working' ? ' busy' : ''}` }),
  h('span', { class: 'title' }, item.title),
  h('span', { class: `state ${voice.listening.has(item.id) ? 'listening' : item.status}` }, stateText(item)),
  h('span', { class: 'detail' }, depth ? 'Called · ' : '', parts.filter(Boolean).join(' · ')));
  return h('div', { class: 'entry' }, button, dots(item));
}

const dots = (item) => h('button', { type: 'button', class: 'quiet dots', 'data-menu': `row ${item.id || externalId(item)}`, title: 'Options', 'aria-label': `Options for ${item.title}`, 'aria-haspopup': 'menu', onclick: (event) => listMenu(event, item) }, icon('ellipsis'));

function listMenu(event, item) {
  menuAt(event.currentTarget,
    menuItem('Rename', () => rename(item)),
    menuItem('Copy session ID', () => copyId(item)),
    item.id && item.cli === 'claude' && menuItem('Move to another project…', () => move(item)),
    item.status !== 'running' && archiveItem(item),
    item.status !== 'running' && menuItem('Delete…', () => remove(item), 'danger'));
}

async function copyId(item) {
  if (!item.native_id) throw new Error('This session has no ID until its first prompt.');
  await navigator.clipboard.writeText(item.native_id);
  toast(`Copied ${item.native_id}`);
}

// Asks before something that cannot simply be taken back. Enter cancels, as Cancel has the focus.
function certain({ title, item, text, label, busy, action }) {
  const error = h('p', { class: 'error', role: 'alert' });
  const cancel = h('button', { type: 'button', onclick: () => $('#dialog').close() }, 'Cancel');
  const confirm = h('button', { type: 'button', class: 'danger', onclick: async () => {
    confirm.disabled = true;
    confirm.textContent = busy;
    try { await action(); $('#dialog').close(); } catch (problem) { error.textContent = problem.message; confirm.disabled = false; confirm.textContent = label; }
  } }, label);
  dialog(title, h('div', { class: 'form' }, h('p', {}, h('strong', {}, item.title)),
    h('p', { class: 'lead', style: 'margin:0' }, text), error, h('div', { class: 'actions' }, cancel, confirm)));
  cancel.focus();
}

const remove = (item) => certain({
  title: 'Delete this session?', item, label: 'Delete permanently', busy: 'Deleting…',
  text: `${item.running || item.job ? 'It is still running and will be stopped. ' : ''}The conversation is removed from the dashboard and from ${CLI_NAMES[item.cli]} itself. This cannot be undone. Files in the project are not touched. To keep it out of the way instead, archive it.`,
  action: async () => {
    const id = item.id || externalId(item);
    if (item.id) await api('DELETE', `/api/sessions/${item.id}`);
    else await api('DELETE', '/api/past', { cli: item.cli, native_id: item.native_id });
    if (layout.tabs.includes(id)) closeTab(id);
    toast(`Deleted ${item.title}.`);
  },
});

const stopAndArchive = (item) => certain({
  title: 'Stop and archive this session?', item, label: 'Stop and archive', busy: 'Stopping…',
  text: `${item.status === 'working' ? 'It is working right now, and what it is doing will be cut off. ' : ''}The session is stopped and moves to Archived sessions, with any idle sessions it called. You can resume it from there later.`,
  action: async () => { await putAway(item); toast(`${item.title} is in Archived sessions.`); },
});

// Archiving a session that is over changes nothing that Restore does not bring back.
const archiveItem = (item) => (isArchived(item) ? menuItem('Restore from the archive', () => putAway(item, false))
  : item.running || item.job ? menuItem('Stop and archive…', () => stopAndArchive(item), 'danger') : menuItem('Archive', () => putAway(item)));

// Where a session is listed. When its project's folder is gone, that is whatever was around it.
function homeOf(item) {
  if (state.projects.some((project) => project.path === item.project)) return item.project;
  return (around(item.project) || state.projects.find((project) => project.root))?.path;
}

// The deepest project or group that a folder is in.
function around(path) {
  const all = state.projects.filter((project) => path.startsWith(`${project.path}/`));
  return all.sort((a, b) => b.path.length - a.path.length)[0];
}

function drawList() {
  const wanted = $('#filter').value.trim().toLowerCase();
  const lists = [$('#projects'), $('#quick')];
  const scroll = lists.map((list) => list.scrollTop);
  const everything = [...state.sessions.values()].filter((item) => !item.hidden).concat(state.external)
    .filter((item) => !isArchived(item));
  const homes = new Map(everything.map((item) => [item, homeOf(item)]));
  const groups = state.projects.map((project) => {
    const named = project.name.toLowerCase().includes(wanted);
    const mine = everything.filter((item) => homes.get(item) === project.path
      && (!wanted || named || item.title.toLowerCase().includes(wanted) || CLI_NAMES[item.cli].toLowerCase().includes(wanted)));
    return { project, mine, inner: [], shown: !wanted || named || mine.length > 0 };
  });
  // A project inside another folder is listed under it, at any depth.
  for (const group of groups) group.outer = groups.find((other) => other.project.path === group.project.parent);
  for (const group of groups) if (group.shown) for (let up = group.outer; up; up = up.outer) up.shown = true;
  for (const group of groups) if (group.shown && group.outer) group.outer.inner.push(group);
  const top = groups.filter((group) => group.shown && !group.outer);
  const all = (group) => [...group.mine, ...group.inner.flatMap(all)];
  // By name only, whatever goes on in them, so that everything stays where it is.
  const order = (a, b) => a.project.name.localeCompare(b.project.name);
  const draw = (group) => {
    const { project, mine, inner, outer } = group;
    const closed = folded.has(project.path) && !wanted;
    const running = (closed ? all(group) : mine).filter((item) => item.running).length;
    const name = outer ? project.name.slice(outer.project.name.length + 1) : project.name;
    const mains = mine.filter((item) => !item.caller || !mine.some((other) => other.id === item.caller));
    mains.sort((a, b) => Boolean(b.running) - Boolean(a.running) || (a.running ? a.created - b.created : b.updated - a.updated));
    const few = Math.max(4, mains.filter((item) => item.running).length + 2);
    const rows = mains.slice(0, expanded.has(project.path) || wanted ? Infinity : few).flatMap((item) => [row(item, 0),
      ...mine.filter((other) => other.caller && other.caller === item.id).map((other) => row(other, 1))]);
    return h('section', { class: `project${project.group ? ' group' : ''}` },
      h('div', { class: 'project-head' },
        h('button', { class: 'quiet name', type: 'button', 'aria-expanded': String(!closed), title: project.path, onclick: () => {
          if (closed) folded.delete(project.path); else folded.add(project.path);
          remember.set('folded', [...folded]);
          drawList();
        } }, h('span', {}, name), h('span', { class: 'count' }, running ? `${running} running` : '')),
        (!project.group || mine.length > 0) && h('button', { class: 'quiet icon', type: 'button', 'data-menu': `project ${project.path}`, title: 'Options', 'aria-label': `Options for ${project.name}`, onclick: (event) => projectMenu(event, project) }, icon('ellipsis')),
        project.group ? h('button', { class: 'quiet icon new', type: 'button', 'aria-label': `New project in ${project.name}`, title: 'New project in here',
          onclick: () => newProject(project) }, icon('folder-plus'))
        : h('button', { class: 'quiet icon', type: 'button', 'aria-label': `New session in ${project.name}`, title: 'New session', 'aria-pressed': String(isStarting(project)),
          onclick: () => (isStarting(project) ? goBack() : newSession(project.path)) }, icon('plus'))),
      !closed && rows,
      !closed && !rows.length && !project.root && !inner.length && h('p', { class: 'empty' }, 'No sessions yet'),
      !closed && !wanted && mains.length > few && h('button', { class: 'quiet more', type: 'button', onclick: () => {
        if (!expanded.delete(project.path)) expanded.add(project.path);
        drawList();
      } }, expanded.has(project.path) ? 'Show fewer' : `Show ${mains.length - few} older`),
      !closed && inner.sort(order).map(draw));
  };
  const quick = top.filter((group) => group.project.root); // at the bottom, also without any session
  const projects = top.filter((group) => !group.project.root).sort(order);
  // It opens by itself for its next session, also when it was closed for the ones before.
  if (!wanted && quick.some((group) => !group.mine.length && folded.delete(group.project.path))) remember.set('folded', [...folded]);
  lists[0].replaceChildren(...projects.map(draw));
  lists[1].replaceChildren(...quick.map(draw));
  if (wanted ? !top.length : !projects.length) lists[0].append(h('p', { class: 'empty' }, wanted ? 'Nothing matches.' : 'No projects yet. Create one to start.'));
  lists.forEach((list, index) => { list.scrollTop = scroll[index]; });
  const waiting = [...state.sessions.values()].filter((item) => item.status === 'waiting' || isUnread(item)).length;
  $('#toggle-sidebar').classList.toggle('waiting', waiting > 0);
  document.title = waiting ? `(${waiting}) Countertop` : 'Countertop';
}

// Pressing a menu's own button again closes it. The press alone already does, as it is outside the
// menu, so what was open is noted first. Buttons are known by name, because the page redraws them.
const openMenu = () => ($('#menu').matches(':popover-open') ? $('#menu').dataset.of : null);
let menuBefore = null;
window.addEventListener('pointerdown', () => { menuBefore = openMenu(); }, true);
window.addEventListener('click', () => { menuBefore = null; }); // after the button itself had its turn

function menuAt(anchor, ...items) {
  const menu = $('#menu');
  const again = [openMenu(), menuBefore].includes(anchor.dataset.menu);
  menuBefore = null;
  if (again) { menu.hidePopover(); return; }
  menu.dataset.of = anchor.dataset.menu;
  menu.replaceChildren(...items.filter(Boolean));
  menu.style.maxHeight = '';
  menu.showPopover();
  // Below its button or above it, never over it. A second press there would choose something.
  const box = anchor.getBoundingClientRect();
  const [above, below] = [box.top - 12, innerHeight - box.bottom - 12];
  const under = menu.offsetHeight <= below || below >= above;
  menu.style.maxHeight = `${under ? below : above}px`;
  menu.style.left = `${Math.max(8, Math.min(box.left, innerWidth - menu.offsetWidth - 8))}px`;
  menu.style.top = `${under ? box.bottom + 4 : box.top - 4 - menu.offsetHeight}px`;
}

const menuItem = (label, action, kind) => h('button', { type: 'button', class: kind, onclick: async () => {
  $('#menu').hidePopover();
  try { await action(); } catch (error) { toast(error.message); }
} }, label);

function projectMenu(event, project) {
  menuAt(event.currentTarget,
    // The usual projects keep it already. Only folders elsewhere start without it.
    !project.root && !project.memory && menuItem('Store Claude’s memory in this project',
      () => api('PATCH', '/api/projects', { path: project.path, memory: true })),
    menuItem('Archive all ended sessions', async () => {
      const ended = [...state.sessions.values()].filter((item) => !item.hidden).concat(state.external)
        .filter((item) => homeOf(item) === project.path && !item.running && item.status !== 'running' && !item.archived);
      for (const item of ended) await putAway(item);
      toast(ended.length ? `Archived ${ended.length} ${ended.length === 1 ? 'session' : 'sessions'}.` : 'There are no ended sessions here.');
    }),
    // Only for what is not listed by itself, as everything else is what is on disk.
    project.added && menuItem('Remove from this list', () => api('PATCH', '/api/projects', { path: project.path, remove: true })));
}

// Tabs and panes

function keepLayout() { remember.set('layout', { tabs: layout.tabs, panes: layout.panes, recent: layout.recent }); }

function lookedAt(id) { layout.recent = [...layout.recent.filter((other) => other !== id && layout.tabs.includes(other)), id]; }

function open(id, { beside = false } = {}) {
  if (!layout.tabs.includes(id)) layout.tabs.push(id);
  lookedAt(id);
  foldedTabs.clear();
  const at = layout.panes.indexOf(id);
  if (at >= 0) layout.focus = at;
  else if (beside && !isPhone()) { layout.panes = [layout.panes[0], id].filter(Boolean); layout.focus = layout.panes.length - 1; }
  else { layout.focus = Math.min(layout.focus, Math.max(0, layout.panes.length - 1)); layout.panes[layout.focus] = id; }
  keepLayout();
  go('sessions');
  [...$('#tabs').querySelectorAll('.tab')].find((tab) => tab.dataset.id === id)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  views.get(id)?.claim();
  if (!isPhone()) views.get(id)?.focus();
}

function closeTab(id) {
  const beside = tabGroups().find((group) => group.ids.includes(id))?.ids || [];
  const place = beside.indexOf(id);
  const left = beside.filter((tab) => tab !== id);
  layout.tabs = layout.tabs.filter((tab) => tab !== id);
  layout.recent = layout.recent.filter((tab) => tab !== id);
  views.get(id)?.dispose();
  views.delete(id);
  const pane = layout.panes.indexOf(id);
  if (pane >= 0) {
    layout.panes.splice(pane, 1);
    // The one beside it in the same project, or else what was looked at before.
    const next = left[Math.min(place, left.length - 1)] || latest(layout.tabs);
    if (!layout.panes.length && next) { layout.panes = [next]; lookedAt(next); }
    layout.focus = 0;
  }
  keepLayout();
  if (app.dataset.view === 'sessions' && !layout.panes.length) newSession(startProject);
  else redraw();
}

function replaceTab(from, to) {
  if (!layout.tabs.includes(from)) return;
  layout.tabs = layout.tabs.map((id) => (id === from ? to : id));
  layout.panes = layout.panes.map((id) => (id === from ? to : id));
  layout.recent = layout.recent.map((id) => (id === from ? to : id));
  views.get(from)?.dispose();
  views.delete(from);
  keepLayout();
  if (app.dataset.view === 'sessions') drawPanes();
}

const latest = (ids) => layout.recent.findLast((id) => ids.includes(id)) || ids.at(-1);

// The open tabs of each project, in the order of the sidebar.
function tabGroups() {
  const groups = new Map();
  for (const id of layout.tabs) {
    const item = find(id);
    const path = (item && homeOf(item)) || item?.project || '';
    if (!groups.has(path)) {
      const project = state.projects.find((other) => other.path === path);
      const name = project?.name || path.split('/').at(-1) || 'Closed';
      groups.set(path, { path, name, short: name.split('/').at(-1), root: Boolean(project?.root), ids: [] });
    }
    groups.get(path).ids.push(id);
  }
  const all = [...groups.values()].sort((a, b) => a.root - b.root || a.name.localeCompare(b.name));
  // The folders around a project are left out, unless two have the same name.
  return all.map((group) => ({ ...group, label: all.filter((other) => other.short === group.short).length > 1 ? group.name : group.short }));
}

// A new project gets the colour that is used least, first of all among the open tabs.
function hueOf(path, open) {
  if (!(path in hues)) {
    hues = Object.fromEntries(Object.entries(hues).filter(([known]) => state.projects.some((project) => project.path === known)));
    const used = (paths, hue) => paths.filter((other) => hues[other] === hue).length;
    hues[path] = [...Array(HUES).keys()]
      .sort((a, b) => used(open, a) - used(open, b) || used(Object.keys(hues), a) - used(Object.keys(hues), b) || a - b)[0];
    remember.set('hues', hues);
  }
  return hues[path];
}

function drawTab(id) {
  const item = find(id);
  const shown = layout.panes.includes(id);
  return h('div', { class: `tab cli-${item?.cli}${shown ? ' shown' : ''}`, 'data-id': id },
    h('button', { class: 'pick', type: 'button', role: 'tab', 'aria-selected': String(shown), title: item?.title, onclick: () => open(id),
      onauxclick: (event) => { if (event.button === 1) closeTab(id); } },
    h('span', { class: `mark${item?.status === 'working' ? ' busy' : ''}` }),
    h('span', { class: item?.status === 'waiting' ? 'needs' : null }, item?.title || 'Closed session')),
    h('button', { class: 'close', type: 'button', 'aria-label': `Close tab ${item?.title || ''}`, title: 'Close tab. The session keeps running.', onclick: () => closeTab(id) }, icon('x')));
}

// Only a project that is on screen shows its tabs. The others are a name, which leads to what was
// last looked at there.
function drawTabs() {
  const groups = tabGroups();
  $('#tabs').replaceChildren(...groups.map(({ path, name, label, root, ids }) => {
    const current = ids.some((id) => layout.panes.includes(id));
    const unfolded = current && !foldedTabs.has(path);
    const waiting = !unfolded && ids.some((id) => find(id)?.status === 'waiting');
    const press = () => {
      if (!current) { open(latest(ids)); return; }
      if (!foldedTabs.delete(path)) foldedTabs.add(path);
      drawTabs();
      views.get(layout.panes[layout.focus])?.focus(); // carry on typing there
    };
    const hue = root || !path ? 'none' : hueOf(path, groups.map((group) => group.path)); // quick sessions stay grey
    return h('div', { class: `tab-group hue-${hue}${current ? ' current' : ''}${unfolded ? ' unfolded' : ''}`, style: `--tabs: ${ids.length}` },
      h('button', { class: 'tab-project', type: 'button', 'aria-expanded': String(unfolded), title: `${name}, ${ids.length} open ${ids.length === 1 ? 'tab' : 'tabs'}`, onclick: press },
        h('span', { class: waiting ? 'needs' : null }, label), !unfolded && h('span', { class: 'count' }, String(ids.length))),
      unfolded && h('div', { class: 'tab-row', role: 'tablist', 'aria-label': `Open sessions in ${name}` }, ids.map(drawTab)));
  }));
}

function handoffText(item) {
  const text = { asked: 'Handing off', reminded: 'Handing off', failed: 'Handoff failed', due: 'Handoff due' }[item.handoff];
  if (text !== 'Handing off' || !item.subagents) return text;
  return `Handoff waits for ${item.subagents} subagent${item.subagents === 1 ? '' : 's'}`;
}

// Full means the handoff, not the end of the context window, unless this session is never handed off.
function contextMeter(item) {
  if (item.context_percent === null || item.context_percent === undefined) return null;
  const end = item.auto_handoff ? settings.handoff_percent : 100;
  const share = Math.min(100, Math.round((item.context_percent / end) * 100));
  const high = item.context_percent >= settings.handoff_percent;
  const what = item.auto_handoff ? `${share}% of the way to the handoff` : `${share}% of the context window, with automatic handoff turned off`;
  const tokens = `${item.context_tokens.toLocaleString()} of ${item.context_limit.toLocaleString()} tokens`;
  return h('span', { class: 'context', title: `${what}\n${tokens}`, role: 'img', 'aria-label': what },
    h('span', { class: `bar${high ? ' high' : ''}` }, h('i', { style: `width:${share}%` })),
    h('span', { class: high ? 'needs' : null }, handoffText(item) || `${share}%`));
}

const act = (item, action) => api('POST', `/api/sessions/${item.id}/${action}`);

function sessionMenu(event, item) {
  const other = layout.panes.length > 1;
  menuAt(event.currentTarget,
    item.running && menuItem('Hand off now', () => act(item, 'handoff')),
    item.running && menuItem(item.auto_handoff ? `Turn off automatic handoff at ${settings.handoff_percent}%` : `Turn on automatic handoff at ${settings.handoff_percent}%`,
      () => api('PATCH', `/api/sessions/${item.id}`, { auto_handoff: !item.auto_handoff })),
    !item.running && item.successor && menuItem('Resume this one anyway', () => resume(item.id, item)),
    menuItem('Rename', () => rename(item)),
    !isPhone() && (other ? menuItem('Close the split', () => {
      layout.panes = [item.id]; layout.focus = 0; keepLayout(); drawPanes(); drawList();
    }) : menuItem('Split and pick a second session', () => pickSecond(item))),
    item.cli === 'claude' && menuItem('Move to another project…', () => move(item)),
    item.predecessor && state.sessions.has(item.predecessor) && menuItem('Open the session before the handoff', () => open(item.predecessor)),
    item.running && menuItem('Stop session', () => act(item, 'stop')),
    archiveItem(item));
}

function pickSecond(item) {
  const others = [...state.sessions.values()].filter((other) => other.id !== item.id && other.running);
  // A caller and its called session are the pair most worth watching together.
  others.sort((a, b) => (b.caller === item.id || item.caller === b.id) - (a.caller === item.id || item.caller === a.id));
  if (!others.length) { toast('There is no other running session to show beside this one.'); return; }
  dialog('Show beside this session', h('div', { class: 'form' }, others.map((other) => h('button', { type: 'button', class: `row cli-${other.cli}`, onclick: () => {
    $('#dialog').close();
    layout.panes = [item.id]; layout.focus = 0;
    open(other.id, { beside: true });
  } }, h('span', { class: 'mark' }), h('span', { class: 'title' }, other.title), h('span', { class: 'state' }, stateText(other))))));
}

function rename(item) {
  const input = h('input', { value: item.title, maxlength: 80, 'aria-label': 'Session name' });
  dialog('Rename session', form([input], 'Rename', async () => {
    if (item.id) await api('PATCH', `/api/sessions/${item.id}`, { title: input.value });
    else await api('PATCH', '/api/past', { cli: item.cli, native_id: item.native_id, title: input.value });
    $('#dialog').close();
  }));
  input.select();
}

async function move(item) {
  const others = usable().filter((project) => project.path !== item.cwd);
  if (!others.length) throw new Error('There is no other project yet. Create one first.');
  const from = state.projects.find((project) => project.path === item.project);
  const { notes } = await api('GET', `/api/memories?session=${item.id}`);
  const target = select(others.map((project) => [project.path, project.name]), others[0].path);
  const bring = h('input', { type: 'checkbox', id: 'bring-memories', checked: notes.length > 0 });
  dialog('Move to another project', form([
    field('Project', target),
    notes.length > 0 && h('label', { class: 'check', for: 'bring-memories' }, bring, h('span', {}, `Copy Claude’s ${notes.length === 1 ? 'memory' : `${notes.length} memories`} from ${from?.name || 'its project'} as well`,
      h('span', { class: 'hint', style: 'display:block' }, notes.join(', ')))),
    h('p', { class: 'hint' }, 'The conversation moves as a whole and keeps its ID. The session restarts once, so that it uses the project’s own memory.'),
  ].filter(Boolean), 'Move session', async () => {
    await api('POST', `/api/sessions/${item.id}/move`, { project: target.value, memories: bring.checked });
    $('#dialog').close();
    open(item.id);
    toast('Moving. If Claude Code asks whether you trust the folder, answer it here.');
  }));
}

async function resume(id, item) {
  if (item.id) { await act(item, 'resume'); return; }
  const session = await api('POST', '/api/sessions', { cli: item.cli, native_id: item.native_id });
  state.sessions.set(session.id, session);
  state.external = state.external.filter((other) => externalId(other) !== id);
  replaceTab(id, session.id);
}

function paneHead(id, item, index) {
  const permission = options.clis.find((cli) => cli.id === item.cli)?.permissions[item.permission];
  const facts = [CLI_NAMES[item.cli], item.model, item.effort && !item.model?.endsWith(item.effort) && `${item.effort} effort`, permission];
  return h('header', { class: `pane-head cli-${item.cli}`, onpointerdown: () => focusPane(index) },
    h('span', { class: `mark${item.status === 'working' ? ' busy' : ''}` }),
    h('span', { class: 'title' }, item.title),
    h('span', { class: 'facts' }, facts.filter(Boolean).join(' · ')),
    contextMeter(item),
    item.running && h('button', { class: 'quiet', type: 'button', title: 'Add files', 'aria-label': 'Add files', onclick: () => pick(item.id) }, icon('paperclip')),
    item.running && talkButton(item),
    item.id && h('button', { class: 'quiet', type: 'button', 'data-menu': `pane ${item.id}`, title: 'Options', 'aria-label': 'Session options', onclick: (event) => sessionMenu(event, item) }, icon('ellipsis')));
}

// Voice

const starting = new Map(); // sessions asked to listen that do not yet, with a timer to give up

function talkButton(item) {
  const on = voice.listening.has(item.id);
  const soon = !on && starting.has(item.id);
  const what = on ? 'Stop listening' : { claude: 'Dictate a prompt', agy: 'Dictate a prompt', codex: 'Start a spoken conversation' }[item.cli];
  return h('button', { type: 'button', class: `talk-button${on ? ' on' : ' quiet'}`, 'aria-pressed': String(on), 'aria-busy': String(soon), disabled: soon,
    title: `${what} (${shortcutName()})`, 'aria-label': what, onclick: () => talk(item.id, !voice.listening.has(item.id)) }, icon(on ? 'square' : soon ? 'loader-circle' : 'mic'));
}

function notStarting(id) {
  clearTimeout(starting.get(id));
  if (starting.delete(id)) redraw();
}

function gaveUp(id, message) {
  notStarting(id);
  if (!voice.listening.size) voice.stop();
  if (message) toast(message);
}

async function talk(id, on) {
  if (on && starting.has(id)) return;
  try {
    if (on) {
      starting.set(id, null);
      redraw();
      await voice.start(); // the browser may ask for permission first, which can take a while
      starting.set(id, setTimeout(() => gaveUp(id, 'The session did not start listening.'), 12000));
    }
    voice.here();
    views.get(id)?.talk(on);
    // The session reports when it has stopped, a moment later, so the last words still arrive.
    if (!on) setTimeout(() => { if (!starting.size) voice.stop(); }, 2500);
    if (!isPhone()) views.get(id)?.focus();
  } catch (error) { gaveUp(id, error.message); }
}

// One combination for every CLI: it stops whatever is listening, or starts the open session.
onShortcut(() => {
  const listening = [...voice.listening].filter((id) => views.has(id));
  if (listening.length) { for (const id of listening) talk(id, false); return; }
  const item = app.dataset.view === 'sessions' && state.sessions.get(layout.panes[layout.focus]);
  if (item?.running) talk(item.id, true);
  else toast(`Open a running session first, then press ${shortcutName()} to talk to it.`);
});

// The microphone is open exactly as long as a session listens to this page.
function voiceChanged({ listening = [], speaking = [], heard = false } = {}) {
  const before = voice.listening;
  voice.listening = new Set(listening);
  voice.speaking = new Set(speaking);
  for (const id of listening) notStarting(id);
  if (!listening.length && !starting.size) voice.stop();
  // Someone used the CLI's own key, for example by holding Space, which this page knows nothing of.
  if (!heard && listening.some((id) => !before.has(id) && isVisible(id))) {
    toast(`The microphone is off. Use the microphone button or ${shortcutName()} to speak from here.`);
  }
  redraw();
}

function focusPane(index) {
  if (layout.focus === index) return;
  layout.focus = index;
  document.querySelectorAll('.pane').forEach((pane, at) => pane.classList.toggle('focused', at === index));
  drawList();
}

function ending(id, item, large) {
  const button = h('button', { class: 'primary', type: 'button', onclick: async () => {
    button.disabled = true;
    try { await resume(id, item); } catch (error) { toast(error.message); button.disabled = false; }
  } }, 'Resume');
  const elsewhere = item.status === 'running';
  if (large && elsewhere) {
    return h('div', { class: 'card' }, h('h3', {}, 'Running in another terminal'),
      h('p', {}, 'It was started without the dashboard, so it cannot be shown here. Exit it there, then resume it here or in a terminal that shares its sessions. Settings explains how.'));
  }
  const next = item.successor && state.sessions.has(item.successor);
  const what = next ? 'This session was handed off.' : item.notice || (isArchived(item) ? 'This session is archived.' : `This session has ended. It was last active ${ago(item.updated) === 'now' ? 'just now' : `${ago(item.updated)} ago`}.`);
  return h('div', { class: 'notice' }, h('p', {}, what),
    next && h('button', { type: 'button', onclick: () => open(item.successor) }, 'Open the new session'), !next && button);
}

function drawPanes() {
  if (app.dataset.view !== 'sessions') return;
  layout.panes = layout.panes.filter((id) => layout.tabs.includes(id));
  const visible = shownPanes();
  const box = $('#panes');
  box.classList.toggle('split', visible.length > 1);
  for (const [id, view] of views) if (!visible.includes(id)) view.hide();
  for (const pane of [...box.children]) if (!visible.includes(pane.dataset.id)) pane.remove();
  visible.forEach((id, index) => {
    const item = find(id);
    const place = layout.panes.indexOf(id); // not the index, as a phone shows only one of them
    let pane = [...box.children].find((node) => node.dataset.id === id);
    if (!pane) pane = h('div', { class: 'pane', 'data-id': id });
    if (box.children[index] !== pane) box.insertBefore(pane, box.children[index] || null);
    pane.classList.toggle('focused', place === layout.focus);
    for (const node of pane.querySelectorAll(':scope > .pane-head, :scope > .notice, :scope > .card')) node.remove();
    if (!item) { pane.append(h('div', { class: 'card' }, h('h3', {}, 'This session is no longer in the list'))); return; }
    pane.prepend(paneHead(id, item, place));
    const readable = !item.running && item.status !== 'running' && !item.notice;
    if (readable) {
      views.get(id)?.dispose();
      views.delete(id);
      if (pane.reading !== item.updated) {
        pane.querySelector(':scope > .transcript')?.remove();
        pane.append(transcript(item));
        pane.reading = item.updated;
      }
      pane.append(ending(id, item, false));
      return;
    }
    pane.querySelector(':scope > .transcript')?.remove();
    pane.reading = null;
    if (!item.id) { pane.append(ending(id, item, true)); return; }
    let view = views.get(id);
    if (!view) {
      view = new TerminalView(id, item.cli, { onGone: () => drawPanes(), onFocus: () => { focusPane(layout.panes.indexOf(id)); voice.here(); }, onTalk: (error) => gaveUp(id, error), asks: () => find(id)?.status === 'waiting' });
      views.set(id, view);
    }
    if (view.gone && !item.running) { view.hide(); pane.append(ending(id, item, false)); return; }
    view.show(pane);
    if (uploadBox(id).parentNode !== pane) pane.append(uploadBox(id));
    if (!item.running) pane.append(ending(id, item, false));
    if (isVisible(id)) { seen[id] = Date.now() / 1000; remember.set('seen', seen); }
  });
  $('#keys').hidden = !visible.some((id) => find(id)?.running);
  drawTabs();
}

// Keys a phone keyboard lacks

function drawKeys() {
  const current = () => views.get(layout.panes[layout.focus] || layout.panes[0]);
  const press = (text) => (event) => { event.preventDefault(); current()?.type(text); };
  const ctrl = h('button', { type: 'button', 'aria-pressed': 'false', onpointerdown: (event) => {
    event.preventDefault();
    const view = current();
    if (!view) return;
    view.ctrl = !view.ctrl;
    ctrl.setAttribute('aria-pressed', String(view.ctrl));
    view.onCtrl = () => ctrl.setAttribute('aria-pressed', 'false');
  } }, 'Ctrl');
  const keys = [['Esc', '\x1b'], ['Tab', '\t'], ['⇧Tab', '\x1b[Z'], null, ['↑', '\x1b[A'], ['↓', '\x1b[B'], ['←', '\x1b[D'], ['→', '\x1b[C'], ['Enter', '\r']];
  $('#keys').replaceChildren(...keys.map((key) => (key ? h('button', { type: 'button', onpointerdown: press(key[1]) }, key[0]) : ctrl)));
}

// Forms

function form(fields, label, submit) {
  const error = h('p', { class: 'error', role: 'alert' });
  const button = h('button', { class: 'primary', type: 'submit' }, label);
  return h('form', { class: 'form', onsubmit: async (event) => {
    event.preventDefault();
    button.disabled = true;
    error.textContent = '';
    try { await submit(); } catch (problem) { error.textContent = problem.message; }
    button.disabled = false;
  } }, ...fields, error, h('div', { class: 'actions' }, button));
}

function dialog(title, ...content) {
  const box = $('#dialog');
  box.replaceChildren(h('h2', {}, title), ...content);
  if (!box.open) box.showModal();
}

const field = (label, input, hint) => {
  input.id ||= `field-${label.toLowerCase().replaceAll(' ', '-')}`;
  return h('div', { class: 'field' }, h('label', { for: input.id }, label), input, hint && h('p', { class: 'hint' }, hint));
};
const select = (choices, value, onchange) => h('select', { onchange }, ...choices.map(([key, label]) => h('option', { value: key, selected: key === value }, label)));

const usable = (path) => state.projects.filter((project) => !project.group || project.path === path); // a group is not offered
const usualProject = () => usable().find((project) => !project.root) || usable()[0];
const isStarting = (project) => app.dataset.view === 'start' && startProject === project.path;

function newSession(path) {
  startIn(projectOf(path) || usualProject());
  // Closing the page does not lose what was filled in, least of all a stricter permission level.
  drawStart(carried());
  go('start');
  if (!isPhone()) $('#view-start textarea')?.focus();
}

// What the form starts with where nothing was chosen before, as the user wants it. "Default" in the
// lists is something else: whatever the CLI itself uses.
const PRESETS = {
  claude: { model: 'opus', effort: 'high' },
  codex: { model: 'gpt-6.3-astra', effort: 'high' },
  agy: { model: 'gemini-4-neon', effort: 'high' },
};

let filled = null; // reads what the form holds now
let written = null; // the project it was drawn for

function startIn(project) {
  startProject = project?.path || null;
  startQuick = Boolean(project?.root);
}

// What was written for a project does not go to another one because that left the list. Starting it
// says so then, and the project can be chosen by hand.
function projectOf(path) {
  const project = state.projects.find((item) => item.path === path);
  return project || (filled?.().prompt || formHasFiles() ? written : null);
}

// What stays when the form is drawn for another project: the prompt, and the permission level if it
// is stricter. The rest only if it was picked by hand, and that project has no last choice of its own.
function carried() {
  const now = filled?.() || {};
  const own = state.projects.find((item) => item.path === startProject)?.last?.cli;
  return now.project === startProject || (now.byHand && !own) ? now : { prompt: now.prompt, permission: now.permission };
}

function drawStart(kept = {}) {
  const page = $('#view-start');
  // It may have become a group meanwhile. The prompt still does not go anywhere else by itself.
  const project = projectOf(startProject) || usualProject();
  if (!project) {
    page.replaceChildren(h('h2', {}, 'Create your first project'), h('p', { class: 'lead' }, 'A project is a folder. Its sessions are listed together.'),
      h('button', { class: 'primary', type: 'button', onclick: () => newProject() }, 'New project'));
    return;
  }
  written = project;
  if (startProject !== project.path) startIn(project);
  const last = project.last || {};
  const cli = options.clis.find((item) => item.id === (kept.cli || last.cli || 'claude')) || options.clis[0];
  if (!cli) return;
  const chosen = kept.model !== undefined ? kept : cli.id === last.cli ? last : PRESETS[cli.id] || {};
  let byHand = Boolean(kept.byHand); // whether the CLI, model or effort was changed
  const changed = () => { byHand = true; };
  // A stricter level is never given up by itself. Every CLI knows "ask", but not every other level.
  const strict = kept.permission && kept.permission !== 'bypass' && (kept.permission in cli.permissions ? kept.permission : 'ask');
  const prompt = h('textarea', { placeholder: 'What should it do? Leave empty to start with a blank session.', rows: 4, value: kept.prompt || '',
    onkeydown: (event) => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) event.target.form.requestSubmit(); } });
  const model = select([['', 'Default'], ...cli.models.map((item) => [item.id, item.name])], chosen.model || '', () => { changed(); drawEffort(); });
  const permission = select(Object.entries(cli.permissions), strict || chosen.permission || 'bypass');
  const effortBox = h('div');
  let effort = null;
  const drawEffort = () => {
    const picked = cli.models.find((item) => item.id === model.value);
    const levels = picked ? picked.efforts : [...new Set(cli.models.flatMap((item) => item.efforts))];
    effort = levels.length ? select([['', picked?.default_effort ? `Default (${picked.default_effort})` : 'Default'], ...levels.map((level) => [level, level])], effort?.value ?? (chosen.effort || ''), changed) : null;
    effortBox.replaceChildren(...(effort ? [field('Effort', effort)] : []));
    effortBox.hidden = !effort;
  };
  drawEffort();
  filled = () => ({ project: project.path, byHand, cli: cli.id, prompt: prompt.value, permission: permission.value,
    ...(cli.models.length ? { model: model.value, effort: effort?.value || '' } : {}) }); // before that there was no choice
  page.replaceChildren(h('h2', {}, project.root ? 'New quick session' : 'New session'),
    h('p', { class: 'lead' }, project.root ? `For anything that belongs to no project. Runs in ${project.path}` : `Runs in ${project.path}`),
    form([
      field('Project', select([...new Set([...usable(project.path), project])].map((item) => [item.path, item.name]), project.path, (event) => { startIn(projectOf(event.target.value)); drawStart(carried()); })),
      h('fieldset', { class: 'choice', 'aria-label': 'CLI' }, ...options.clis.map((item) => h('label', { class: `cli-${item.id}` },
        h('input', { type: 'radio', name: 'cli', value: item.id, checked: item.id === cli.id, onchange: () => { drawStart({ cli: item.id, byHand: true, prompt: prompt.value, permission: permission.value }); $(`#view-start input[value=${item.id}]`).focus(); } }),
        h('span', { class: 'mark' }), item.name))),
      h('div', { class: 'prompt' }, field('First prompt', prompt), uploadBox(FORM),
        h('button', { type: 'button', class: 'quiet', onclick: () => pick(FORM) }, icon('paperclip'), 'Add files')),
      h('div', { class: 'pair' }, field('Model', model), effortBox, field('Permissions', permission,
        'Full bypass runs every command without asking.')),
    ], 'Start session', async () => {
      const uploads = formFiles();
      const session = await api('POST', '/api/sessions', { project: project.path, cli: cli.id, model: model.value, effort: effort?.value || '', permission: permission.value, prompt: prompt.value.trim(), uploads });
      clearForm(uploads);
      state.sessions.set(session.id, session);
      // The list may have been read again since the form was drawn.
      (state.projects.find((item) => item.path === project.path) || project).last = { cli: cli.id, model: model.value, effort: effort?.value || '', permission: permission.value };
      drawStart();
      open(session.id);
    }));
}

// Where the project goes is chosen by opening folders, from the projects folder on. It is a new
// folder there, or the open one itself.
function newProject(group) {
  // The open folder. A group's own button starts in that group.
  let at = { path: group?.path || '', short: group?.name || '', project: true, group: Boolean(group), repository: '' };
  const name = h('input', { placeholder: 'my-app, or folder/my-app', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', oninput: () => explain() });
  const visibility = select([['private', 'Private'], ['public', 'Public']], 'private');
  const visible = field('Visibility', visibility);
  const github = h('input', { type: 'checkbox', id: 'make-repo', onchange: () => explain() });
  const why = h('span', { class: 'hint' });
  const above = h('div', { class: 'above' });
  const folders = h('div', { class: 'folders', tabindex: -1, role: 'group', 'aria-label': 'Folders' });
  const what = field('Name', name, ' ');
  const browser = h('div', { class: 'browser' }, above, folders);
  let making = false;
  const fields = form([
    browser, what,
    h('label', { class: 'check', for: 'make-repo' }, github, h('span', {}, 'Also create a GitHub repository', why)),
    visible,
  ], 'Create project', async () => {
    making = true;
    const answer = await api('POST', '/api/projects', { parent: at.path, name: name.value.trim(), github: github.checked && !github.disabled, private: visibility.value !== 'public' })
      .finally(() => { making = false; });
    $('#dialog').close();
    if (answer.warning) toast(answer.warning);
    apply(await api('GET', '/api/state'));
    const parentOf = (path) => state.projects.find((project) => project.path === path)?.parent;
    for (let up = parentOf(answer.path); up; up = parentOf(up)) folded.delete(up);
    remember.set('folded', [...folded]);
    newSession(answer.path);
  });
  const [submit, error] = ['[type=submit]', '.error'].map((part) => fields.querySelector(part));
  const explain = () => {
    const made = name.value.trim();
    const itself = !made && !at.project && !at.group; // the open folder becomes the project
    const place = [at.short, made].filter(Boolean).join('/');
    const part = `It is part of the Git repository ${at.repository}.`;
    const text = made ? `Creates ${place}${at.repository ? `. ${part}` : ' and starts Git in it, on this machine only.'}`
      : itself ? `Leave this empty to use ${place}. ${!at.repository ? 'Git is started in it, on this machine only.' : at.repository === place ? 'It stays as it is.' : part}`
        : at.short ? `${at.short} ${at.group ? 'holds projects' : 'is a project already'}. Type a name to create one inside it.`
          : 'Type a name, or open a folder first.';
    const outer = (made || itself) && around(made ? `${at.path}/${made}` : at.path);
    const opens = outer && !outer.root && !outer.group && !outer.git;
    what.querySelector('.hint').textContent = text + (opens ? ` ${outer.name} becomes a heading, and every folder in it a project.` : '');
    submit.textContent = itself ? 'Use this folder' : 'Create project';
    name.required = !itself;
    github.disabled = !options.github || Boolean(at.repository);
    why.textContent = !options.github ? ' (sign in with gh first)' : at.repository ? ' (it has Git already)' : '';
    visible.hidden = !github.checked || github.disabled;
  };
  let asked = 0;
  const enter = async (path, event) => {
    // The second half of a double click would open what is there by then.
    if (making || event?.detail > 1) return;
    const mine = ++asked;
    submit.disabled = true; // or the project could still go into the folder before
    const found = await api('GET', `/api/folders?path=${encodeURIComponent(path)}`).catch((problem) => ({ problem }));
    if (mine !== asked) return; // another folder was opened meanwhile
    submit.disabled = false;
    error.textContent = found.problem?.message || '';
    // A heading's folder may have just been moved. Then the way starts at the top.
    if (found.problem) { if (path && !above.childElementCount) enter(''); return; }
    at = found;
    const held = browser.contains(document.activeElement); // the button is about to be replaced
    above.replaceChildren(...at.above.map((folder, index) => h('button', { type: 'button', class: 'quiet', 'aria-current': index === at.above.length - 1 ? 'location' : null, onclick: (click) => enter(folder.path, click) }, folder.name)));
    folders.replaceChildren(...at.folders.map((folder) => h('button', { type: 'button', class: 'quiet', onclick: (click) => enter(folder.path, click) },
      icon('folder'), h('span', {}, folder.name), folder.project && h('small', {}, 'Project'))));
    if (!at.folders.length) folders.append(h('p', { class: 'empty' }, 'No folders in here.'));
    folders.scrollTop = 0;
    if (held) folders.focus();
    explain();
  };
  explain();
  dialog('New project', fields);
  if (!isPhone()) name.focus();
  enter(at.path);
}

// Alerts

function alertUser({ session: id, kind, text }) {
  const item = state.sessions.get(id);
  if (!item || isVisible(id) || (kind === 'finished' && item.caller)) return; // its caller is told
  const message = `${item.title}: ${text}`;
  if (document.hidden && window.Notification?.permission === 'granted') {
    const project = state.projects.find((entry) => entry.path === item.project)?.name || '';
    const note = new Notification(`${item.title}`, { body: `${text}\n${CLI_NAMES[item.cli]} in ${project}`, tag: id });
    note.onclick = () => { window.focus(); open(id); note.close(); };
  } else toast(message, () => open(id));
}

// Live state

function apply(next) {
  // A quick session that is being written goes along when the projects folder changes.
  state.projects = next.projects;
  const quick = state.projects.find((project) => project.root);
  if (startQuick && startProject !== quick.path) { startIn(quick); drawStart(filled?.()); }
  state.external = next.external;
  state.limits = next.limits;
  state.host = next.host;
  settings = { ...settings, handoff_percent: next.handoff_percent };
  const before = state.sessions;
  state.sessions = new Map(next.sessions.map((item) => [item.id, item]));
  for (const [id, item] of state.sessions) restarted(before.get(id), item);
  offline(next.host ? '' : 'The terminal service is not running, so sessions cannot be shown or started. Start it with: systemctl --user start countertop-host');
  if (!ready) {
    ready = true;
    layout.tabs = layout.tabs.filter(find);
    layout.panes = layout.panes.filter((id) => layout.tabs.includes(id));
    startIn(usualProject());
    drawStart();
    go(layout.panes.length ? 'sessions' : 'start');
    if (isPhone() && !layout.panes.length) sidebar(true);
  } else if (app.dataset.view === 'start' && !$('#view-start').contains(document.activeElement)) drawStart(filled?.());
  drawStrip(state.limits);
  voiceChanged(next.voice);
  redraw();
}

function restarted(before, now) {
  if (!before || before.running || !now.running) return;
  views.get(now.id)?.restart();
  if (!isVisible(now.id) || isPhone() || layout.panes[layout.focus] !== now.id) return;
  setTimeout(() => { // once its terminal is on the page again, carry on typing there
    if (document.activeElement === document.body) { views.get(now.id)?.claim(); views.get(now.id)?.focus(); }
  }, 300);
}
function offline(text) { $('#offline').textContent = text; $('#offline').hidden = !text; }

// A button that is replaced between press and release never gets the click, so drawing waits for it.
let pressedAt = -Infinity;
window.addEventListener('pointerdown', () => { pressedAt = performance.now(); }, true);
window.addEventListener('click', () => { pressedAt = -Infinity; }, true);

let drawing = false;
function redraw() {
  if (drawing) return;
  drawing = true;
  const held = pressedAt + 300 - performance.now();
  if (held > 0) { setTimeout(() => { drawing = false; redraw(); }, held); return; }
  requestAnimationFrame(() => {
    drawing = false;
    if (pressedAt + 300 > performance.now()) { redraw(); return; } // pressed since it was asked for
    drawPanes();
    drawList();
    if (app.dataset.view === 'archive' && document.activeElement?.id !== 'archive-filter') showArchive();
  });
}

async function loadOptions() {
  options = await api('GET', '/api/options');
  if (ready && app.dataset.view === 'start' && !$('#view-start').contains(document.activeElement)) drawStart(filled?.());
}

let wait = 500;
function listen() {
  const socket = new WebSocket(socketUrl('/ws/events'));
  socket.onmessage = ({ data }) => {
    const event = JSON.parse(data);
    wait = 500;
    if (event.type === 'state') apply(event);
    else if (event.type === 'session') {
      const before = state.sessions.get(event.session.id);
      state.sessions.set(event.session.id, event.session);
      state.external = state.external.filter((item) => item.cli !== event.session.cli || item.native_id !== event.session.native_id);
      restarted(before, event.session);
      redraw();
    } else if (event.type === 'limits') { state.limits = event.limits; drawStrip(state.limits); }
    else if (event.type === 'options') loadOptions().catch(() => {});
    else if (event.type === 'handoff') { moveFiles(event.from, event.to); replaceTab(event.from, event.to); }
    else if (event.type === 'voice') voiceChanged(event);
    else if (event.type === 'note') toast(event.text);
    else if (event.type === 'alert') alertUser(event);
  };
  socket.onclose = () => {
    // An expired Cloudflare sign-in also closes the connection, and only a page load can renew it.
    const remote = !['localhost', '127.0.0.1'].includes(location.hostname);
    offline(`Lost the connection to the dashboard. Your agents keep running. Reconnecting…${remote ? ' If this stays, reload the page to sign in again.' : ''}`);
    setTimeout(listen, wait);
    wait = Math.min(wait * 1.7, 8000);
  };
}

for (const button of document.querySelectorAll('[data-icon]')) button.append(icon(button.dataset.icon));
$('#new-project').addEventListener('click', () => newProject());
takeFiles((node) => {
  if ($('#dialog').open) return null;
  if (app.dataset.view === 'start') return FORM;
  if (app.dataset.view !== 'sessions') return null;
  const id = node.closest?.('.pane')?.dataset.id || shownPanes()[layout.focus] || shownPanes()[0];
  return state.sessions.get(id)?.running ? id : null;
}, (id) => { // so that Enter sends the prompt, and does not press the paperclip again
  if (!isPhone() && isVisible(id) && !$('#dialog').open) views.get(id)?.focus();
});
$('#back').addEventListener('click', goBack);
$('#toggle-sidebar').addEventListener('click', () => sidebar(app.dataset.sidebar !== 'open'));
$('#scrim').addEventListener('click', () => sidebar(false));
// Any button that opens a page goes back when that page is open already.
for (const button of document.querySelectorAll('[data-opens]')) {
  button.addEventListener('click', () => (app.dataset.view === button.dataset.opens ? goBack() : go(button.dataset.opens)));
}
$('#filter').addEventListener('input', drawList);
// The tab bar has no scrollbar, and most mice have no wheel for going sideways.
$('#tabs').addEventListener('wheel', (event) => { if (!event.deltaX) $('#tabs').scrollLeft += event.deltaY; }, { passive: true });
$('#dialog').addEventListener('click', (event) => { if (event.target === event.currentTarget) event.currentTarget.close(); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) redraw(); });
onPhone(() => { sidebar(!isPhone() && remember.get('sidebar', true)); redraw(); });
setInterval(drawList, 30000);
drawKeys();

listen();
api('GET', '/api/settings').then((answer) => { settings = answer.settings; redraw(); }).catch(() => {});
loadOptions().catch(() => {});
