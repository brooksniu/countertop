// Small helpers shared by every part of the page.

export const $ = (selector, root = document) => root.querySelector(selector);

// Build an element. Text is always set as text, because titles come from agents.
export function h(tag, props = {}, ...children) {
  const svg = ['svg', 'g', 'path', 'line', 'text', 'rect', 'circle'].includes(tag);
  const node = svg ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else if (name === 'value') node.value = value;
    else if (name === 'checked') node.checked = value;
    else node.setAttribute(name, value === true ? '' : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

export async function api(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error('The dashboard server is not answering.');
  }
  const text = await response.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { error: text || response.statusText }; }
  if (!response.ok) throw Object.assign(new Error(data.error || 'Something went wrong.'), { status: response.status });
  return data;
}

export function toast(message, onclick) {
  const node = h(onclick ? 'button' : 'div', { class: 'toast', type: onclick ? 'button' : null }, message);
  if (onclick) node.addEventListener('click', () => { node.remove(); onclick(); });
  $('#toasts').append(node);
  setTimeout(() => node.remove(), 7000);
}

export function ago(seconds) {
  const span = Math.max(0, Date.now() / 1000 - seconds);
  if (span < 60) return 'now';
  if (span < 3600) return `${Math.floor(span / 60)}m`;
  if (span < 86400) return `${Math.floor(span / 3600)}h`;
  return `${Math.floor(span / 86400)}d`;
}

export function until(seconds) {
  const span = seconds - Date.now() / 1000;
  if (span <= 0) return 'now';
  const minutes = Math.ceil(span / 60);
  if (minutes < 60) return `in ${minutes} min`;
  if (minutes < 1440) return `in ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  return new Date(seconds * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' });
}

export function compact(number) {
  return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(number);
}

export const remember = {
  get(key, fallback) {
    try { return JSON.parse(localStorage.getItem(`dashboard:${key}`)) ?? fallback; } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(`dashboard:${key}`, JSON.stringify(value)); } catch { /* private window */ }
  },
};

// A phone on its side, unfolded or asking for the desktop site is as wide as a small window, so its
// width alone does not tell. The style sheet uses the class.
const phone = matchMedia('(max-width: 760px), (pointer: coarse) and (max-width: 1100px)');
export const isPhone = () => phone.matches;
export function onPhone(change) {
  const apply = () => { document.documentElement.classList.toggle('phone', phone.matches); change(); };
  phone.addEventListener('change', apply);
  apply();
}

export const CLI_NAMES = { claude: 'Claude Code', codex: 'Codex', agy: 'Antigravity' };

export function socketUrl(path) {
  return `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${path}`;
}
