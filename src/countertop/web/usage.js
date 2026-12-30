// What is left of each plan, and tokens per day.
import { icon } from './icons.js';
import { $, CLI_NAMES, ago, api, compact, h, toast, until } from './util.js';

const ORDER = ['claude', 'codex', 'agy'];
const DAYS = 30;
const LOW = 20; // percent left at which a limit is marked

const left = (limit) => Math.max(0, Math.round(100 - limit.used));
const byWindow = (a, b) => (b.window === '5-hour') - (a.window === '5-hour');
const past = (limit) => limit.resets_at && limit.resets_at * 1000 < Date.now();

// A ring that fills up as a limit is used.
function ring(limit) {
  const used = past(limit) ? 0 : Math.min(100, limit.used);
  const circle = (name, props) => h('circle', { class: name, cx: 8, cy: 8, r: 6, ...props });
  return h('span', { class: `limit${100 - used <= LOW ? ' low' : ''}` },
    h('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, circle('track'),
      used > 0 && circle('used', { pathLength: 100, 'stroke-dasharray': `${used} 100`, transform: 'rotate(-90 8 8)' })),
    limit.window === '5-hour' ? '5 hr' : limit.window);
}

export function drawStrip(limits) {
  const spoken = [];
  $('#strip').replaceChildren(...ORDER.map((cli) => {
    const known = (limits[cli]?.limits || []).filter((item) => item.group !== 'Other models').sort(byWindow);
    const text = `${CLI_NAMES[cli]}: ${known.map((item) => (past(item) ? `${item.window} limit has reset`
      : `${item.window} limit ${Math.round(item.used)}% used`)).join(', ') || 'not reported yet'}`;
    spoken.push(text);
    return h('span', { class: `plan cli-${cli}`, title: text }, h('b', {}, CLI_NAMES[cli]),
      ...(known.length ? known : [{ window: '5-hour', used: 0 }, { window: 'Weekly', used: 0 }]).map(ring));
  }));
  $('#strip').setAttribute('aria-label', `Plan usage. ${spoken.join('. ')}.`);
}

function meter(limit) {
  const reset = past(limit);
  const remaining = reset ? 100 : left(limit);
  return h('div', { class: 'meter' },
    h('span', {}, limit.window), h('strong', {}, `${remaining}% left`),
    h('div', { class: `bar${remaining <= LOW ? ' high' : ''}`, role: 'img', 'aria-label': `${remaining}% left` },
      h('i', { style: `width:${remaining}%` })),
    h('small', {}, reset ? 'Has reset since the last reading' : limit.resets_at ? `Resets ${until(limit.resets_at)}` : 'Not started'));
}

function planCard(cli, entry) {
  // Always in the same order. Antigravity reports its groups in a different one each way it is asked.
  const other = (item) => item.group === 'Other models';
  const groups = Map.groupBy((entry?.limits || []).toSorted((a, b) => other(a) - other(b)), (item) => item.group);
  return h('article', { class: `plan-card cli-${cli}` },
    h('h3', {}, h('span', { class: 'mark' }), CLI_NAMES[cli]),
    groups.size === 0 && h('p', { class: 'hint' }, cli === 'claude'
      ? 'Claude Code reports its limits after the first reply in a dashboard session.'
      : 'No reading yet.'),
    ...[...groups].flatMap(([group, items]) => [
      groups.size > 1 && h('p', { class: 'label' }, group), ...items.sort(byWindow).map(meter)]),
    entry && h('p', { class: 'hint' }, `Read ${ago(entry.as_of) === 'now' ? 'just now' : `${ago(entry.as_of)} ago`}`));
}

function lastDays() {
  const days = [];
  for (let i = DAYS - 1; i >= 0; i -= 1) {
    const day = new Date();
    day.setHours(12, 0, 0, 0);
    day.setDate(day.getDate() - i);
    const pad = (number) => String(number).padStart(2, '0');
    days.push({ key: `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`, date: day });
  }
  return days;
}

const shortDate = (date) => date.toLocaleDateString([], { month: 'short', day: 'numeric' });

function niceTop(value) {
  if (!value) return 1000;
  const unit = 10 ** Math.floor(Math.log10(value));
  return [1, 2, 4, 5, 10].map((step) => step * unit).find((step) => step >= value);
}

function chart(days, totals) {
  const box = h('div', { class: 'chart' });
  const draw = () => {
    const width = box.clientWidth || 700;
    const height = 230;
    const [leftEdge, bottom, top] = [48, height - 24, 8];
    const highest = Math.max(...days.map((day) => ORDER.reduce((sum, cli) => sum + (totals[cli]?.[day.key] || 0), 0)));
    const ceiling = niceTop(highest);
    const y = (value) => bottom - (value / ceiling) * (bottom - top);
    const band = (width - leftEdge) / days.length;
    const bar = Math.min(24, Math.max(3, band - 4));
    const svg = h('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': `Tokens per day over the last ${DAYS} days` });
    for (const share of [0, 0.5, 1]) {
      svg.append(
        h('line', { class: 'grid', x1: leftEdge, x2: width, y1: y(ceiling * share), y2: y(ceiling * share) }),
        h('text', { x: leftEdge - 8, y: y(ceiling * share) + 4, 'text-anchor': 'end' }, compact(ceiling * share)));
    }
    days.forEach((day, index) => {
      const x = leftEdge + band * index + (band - bar) / 2;
      const parts = ORDER.map((cli) => [cli, totals[cli]?.[day.key] || 0]).filter(([, value]) => value > 0);
      let base = bottom;
      parts.forEach(([cli, value], place) => {
        const last = place === parts.length - 1;
        const tall = Math.max(1.5, (value / ceiling) * (bottom - top));
        const size = Math.max(1, tall - (last ? 0 : 2)); // a gap of 2 keeps the parts distinct
        const round = last ? Math.min(4, size, bar / 2) : 0;
        svg.append(h('path', {
          style: `fill:var(--${cli})`,
          d: `M${x},${base}v${-(size - round)}q0,${-round} ${round},${-round}h${bar - 2 * round}q${round},0 ${round},${round}v${size - round}z`,
        }));
        base -= tall;
      });
      const every = width < 520 ? 10 : 5;
      if ((days.length - 1 - index) % every === 0) {
        const end = index === days.length - 1;
        svg.append(h('text', { x: end ? width : x + bar / 2, y: height - 6, 'text-anchor': end ? 'end' : 'middle' }, shortDate(day.date)));
      }
      const show = () => {
        tip.replaceChildren(h('b', {}, day.date.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })),
          ...ORDER.map((cli) => h('div', { class: `cli-${cli}` }, h('span', { class: 'mark' }), h('span', {}, CLI_NAMES[cli]),
            h('span', {}, compact(totals[cli]?.[day.key] || 0)))));
        tip.hidden = false;
        const at = x + bar / 2;
        tip.style.left = `${at > width / 2 ? at - tip.offsetWidth - 14 : at + 14}px`;
        tip.style.top = '8px';
      };
      svg.append(h('rect', {
        class: 'hit', x: leftEdge + band * index, y: top, width: band, height: bottom - top, tabindex: 0,
        'aria-label': `${shortDate(day.date)}: ${ORDER.map((cli) => `${CLI_NAMES[cli]} ${compact(totals[cli]?.[day.key] || 0)}`).join(', ')}`,
        onpointerenter: show, onfocus: show, onpointerleave: () => { tip.hidden = true; }, onblur: () => { tip.hidden = true; },
      }));
    });
    box.replaceChildren(svg, tip);
  };
  const tip = h('div', { class: 'tip', hidden: true });
  new ResizeObserver(draw).observe(box);
  return box;
}

export function drawUsage(report, reload) {
  const days = lastDays();
  const table = h('div', { class: 'table-box', hidden: true }, h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'Day'), ...ORDER.map((cli) => h('th', {}, CLI_NAMES[cli])))),
    h('tbody', {}, ...days.toReversed().map((day) => h('tr', {}, h('td', {}, shortDate(day.date)),
      ...ORDER.map((cli) => h('td', {}, (report.days[cli]?.[day.key] || 0).toLocaleString())))))));
  const plot = chart(days, report.days);
  const toggle = h('button', { class: 'quiet', type: 'button', onclick: () => {
    table.hidden = !table.hidden;
    plot.hidden = !table.hidden;
    toggle.textContent = table.hidden ? 'Show table' : 'Show chart';
  } }, 'Show table');
  $('#view-usage').replaceChildren(
    h('div', { class: 'chart-head' }, h('h2', {}, 'Usage'),
      h('button', { type: 'button', class: 'quiet', title: 'Refresh', 'aria-label': 'Refresh', onclick: async ({ currentTarget: button }) => {
        button.disabled = true;
        try { await reload(true); } catch (error) { toast(error.message); button.disabled = false; }
      } }, icon('refresh-cw'))),
    h('p', { class: 'lead' }, 'What is left of each plan before its limits reset.'),
    h('div', { class: 'plans' }, ...ORDER.map((cli) => planCard(cli, report.limits[cli]))),
    h('div', { class: 'chart-head' }, h('h3', {}, 'Tokens per day'), toggle),
    h('p', { class: 'hint' }, 'Includes context read from cache, which makes up most of it. Claude Code and Antigravity are counted from the logs on this machine. Codex reports its whole account.'),
    h('div', { class: 'legend' }, ...ORDER.map((cli) => h('span', { class: `cli-${cli}` }, h('span', { class: 'mark' }), CLI_NAMES[cli]))),
    plot, table);
}

export const loadUsage = (force) => api('GET', `/api/usage${force ? '?force' : ''}`);
