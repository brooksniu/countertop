// Conversations that are over: the archive page, and reading one.
import { $, CLI_NAMES, ago, api, h } from './util.js';

export function drawArchive({ sessions, projects, open, restore, dots }) {
  const page = $('#view-archive');
  const filter = $('#archive-filter')?.value || '';
  const input = h('input', { id: 'archive-filter', type: 'search', placeholder: 'Filter archived sessions', 'aria-label': 'Filter archived sessions', value: filter, oninput: () => list() });
  const box = h('div', { class: 'archive' });
  const list = () => {
    const wanted = input.value.trim().toLowerCase();
    const name = (path) => projects.find((project) => project.path === path)?.name || path.split('/').pop();
    const found = sessions.filter((item) => !wanted
      || `${item.title} ${name(item.project)} ${CLI_NAMES[item.cli]}`.toLowerCase().includes(wanted));
    const groups = Map.groupBy(found.toSorted((a, b) => b.archived - a.archived), (item) => item.project);
    box.replaceChildren(...[...groups].map(([path, items]) => h('section', {},
      h('h3', {}, name(path)),
      ...items.map((item) => h('div', { class: `archived cli-${item.cli}` },
        h('button', { type: 'button', class: 'row', title: item.title, onclick: () => open(item) },
          h('span', { class: 'mark' }), h('span', { class: 'title' }, item.title),
          h('span', { class: 'state' }, ago(item.archived)),
          h('span', { class: 'detail' }, [CLI_NAMES[item.cli], item.model, item.successor && 'Handed off'].filter(Boolean).join(' · '))),
        h('button', { type: 'button', class: 'quiet', 'aria-label': `Restore ${item.title}`, onclick: (event) => restore(item, event.target) }, 'Restore'), dots(item))))));
    if (!groups.size) box.append(h('p', { class: 'hint' }, wanted ? 'Nothing matches.' : 'Nothing here yet. Archive a session from its ⋯ menu to put it away without losing it.'));
  };
  page.replaceChildren(h('h2', {}, 'Archived sessions'),
    h('p', { class: 'lead' }, 'Out of the way, but not deleted. Open one to read it or carry on with it. Sessions that were handed off come here by themselves.'),
    input, box);
  list();
}

// Just enough formatting to read an agent's answer. Everything is still set as text.
function formatted(text) {
  return text.split(/^```.*$/m).map((part, index) => {
    if (index % 2) return h('pre', {}, part.replace(/^\n|\n$/g, ''));
    return h('span', {}, ...part.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`|^#{1,4} .+$)/m).map((piece) => {
      if (/^\*\*.+\*\*$/.test(piece)) return h('strong', {}, piece.slice(2, -2));
      if (/^`.+`$/.test(piece)) return h('code', {}, piece.slice(1, -1));
      if (/^#{1,4} /.test(piece)) return h('strong', {}, piece.replace(/^#+ /, ''));
      return piece;
    }));
  });
}

const texts = new Map(); // conversations already loaded, by CLI and id

export function transcript(item) {
  const box = h('div', { class: 'transcript', tabindex: 0, 'aria-label': 'Conversation' });
  const key = `${item.cli}:${item.native_id}:${item.updated}`;
  const show = ({ messages, count }) => {
    const missing = count - messages.length;
    box.replaceChildren(h('div', { class: 'talk' },
      missing > 0 && h('p', { class: 'hint' }, `The first ${missing.toLocaleString()} messages are not shown. Resume the session to see everything.`),
      ...messages.map(({ role, text }) => h('div', { class: `said ${role}` }, role === 'agent' ? formatted(text) : text)),
      !messages.length && h('p', { class: 'hint' }, 'There is nothing to read in this session.')));
    box.scrollTop = box.scrollHeight;
  };
  if (texts.has(key)) requestAnimationFrame(() => show(texts.get(key)));
  else if (!item.native_id) requestAnimationFrame(() => show({ messages: [], count: 0 }));
  else {
    box.append(h('p', { class: 'hint' }, 'Loading the conversation…'));
    api('GET', `/api/transcript?cli=${item.cli}&id=${encodeURIComponent(item.native_id)}`)
      .then((answer) => { texts.set(key, answer); show(answer); })
      .catch((error) => box.replaceChildren(h('p', { class: 'hint' }, error.message)));
  }
  return box;
}
