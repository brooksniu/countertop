// The settings page.
import { shortcutField } from './shortcut.js';
import { api, h, remember, toast } from './util.js';

export function drawSettings(page, { settings, defaults }, { onSaved, onFont, onShortcut }) {
  const input = (name, props = {}) => h('input', { id: `set-${name}`, value: settings[name], ...props });
  const field = (label, node, hint) => h('div', { class: 'field' }, h('label', { for: node.id }, label), node, hint && h('p', { class: 'hint' }, hint));
  const check = (label, node) => h('label', { class: 'check', for: node.id }, node, h('span', {}, label));

  let folderNow = settings.projects_folder || defaults.projects_folder;
  const folder = input('projects_folder', { value: folderNow, placeholder: defaults.projects_folder, autocapitalize: 'none', spellcheck: 'false' });
  const percent = input('handoff_percent', { type: 'number', min: 10, max: 95, step: 1, inputmode: 'numeric' });
  const auto = h('input', { id: 'set-auto', type: 'checkbox', checked: settings.auto_handoff });
  const prompt = h('textarea', { id: 'set-prompt', rows: 12, value: settings.handoff_prompt });
  const calls = input('max_called_sessions', { type: 'number', min: 1, max: 20, step: 1, inputmode: 'numeric' });
  const hostname = input('public_hostname', { placeholder: 'agents.example.com', autocapitalize: 'none', spellcheck: 'false' });
  const team = input('access_team_domain', { placeholder: 'your-team.cloudflareaccess.com', autocapitalize: 'none', spellcheck: 'false' });
  const audience = input('access_audience', { placeholder: '64 letters and numbers', autocapitalize: 'none', spellcheck: 'false' });
  const font = h('input', { id: 'set-font', type: 'number', min: 9, max: 24, value: remember.get('fontSize', 13), oninput: () => {
    const size = Number(font.value);
    if (size >= 9 && size <= 24) { remember.set('fontSize', size); onFont(size); }
  } });
  const error = h('p', { class: 'error', role: 'alert' });

  const notices = h('div', { class: 'actions' });
  const drawNotices = () => {
    const permission = window.Notification?.permission;
    notices.replaceChildren(permission === 'granted' ? h('p', {}, 'Notifications are on in this browser.')
      : permission === 'default' ? h('button', { type: 'button', onclick: async () => { await Notification.requestPermission(); drawNotices(); } }, 'Turn on notifications')
        : h('p', { class: 'hint' }, permission === 'denied' ? 'This browser blocks notifications for the dashboard. Allow them in its site settings.' : 'This browser has no notifications.'));
  };
  drawNotices();

  page.replaceChildren(h('h2', {}, 'Settings'), h('p', { class: 'lead' }, 'These apply to every project.'),
    h('form', { class: 'form', onsubmit: async (event) => {
      event.preventDefault();
      error.textContent = '';
      try {
        const answer = await api('PUT', '/api/settings', {
          // Only when it was changed here. It may have been changed on another device meanwhile.
          ...(folder.value.trim() !== folderNow && { projects_folder: folder.value }),
          handoff_percent: Number(percent.value), auto_handoff: auto.checked, handoff_prompt: prompt.value,
          max_called_sessions: Number(calls.value), public_hostname: hostname.value,
          access_team_domain: team.value, access_audience: audience.value,
        });
        onSaved(answer.settings);
        folder.value = folderNow = answer.settings.projects_folder || defaults.projects_folder;
        toast('Settings saved.');
      } catch (problem) { error.textContent = problem.message; }
    } },
    h('fieldset', { class: 'group' }, h('h3', {}, 'Projects'),
      field('Projects folder', folder, `Every folder in it is a project, and quick sessions run in it. Leave it empty for the usual one, ${defaults.projects_folder}. Changing it moves and deletes nothing. A project elsewhere stays on the list as long as it has a session that was started or resumed here and is not archived.`)),
    h('fieldset', { class: 'group' }, h('h3', {}, 'Handoffs'),
      field('Hand off at this much of the context window, in percent', percent, 'The session is asked during its turn. It finishes the step it is on, and its own subagents, first.'),
      check('Hand off automatically in new sessions', auto),
      field('What to ask the session', prompt, 'The project’s own docs decide what gets written. The prompt must end by asking for complete_handoff. The dashboard adds what to do about subagents that still run.'),
      h('div', { class: 'actions' }, h('button', { type: 'button', onclick: () => { prompt.value = defaults.handoff_prompt; } }, 'Restore the original text'))),
    h('fieldset', { class: 'group' }, h('h3', {}, 'Calls between CLIs'),
      field('Called sessions that may run at once', calls, 'Subagents inside a CLI are not counted.')),
    h('fieldset', { class: 'group' }, h('h3', {}, 'Voice'),
      h('p', { class: 'hint' }, 'The microphone button uses each CLI’s own voice feature with the microphone of the device you are on. Claude Code and Antigravity write what you say into the prompt. Codex holds a spoken conversation and answers aloud.'),
      shortcutField('set-shortcut', onShortcut),
      h('p', { class: 'hint' }, 'Press it once to talk and again to stop, in any session. The microphone is on only in between. The CLIs’ own voice keys do not turn it on.')),
    h('fieldset', { class: 'group' }, h('h3', {}, 'Your own terminal'),
      h('p', { class: 'hint' }, 'Add this line to ~/.zshrc or ~/.bashrc on this machine. After that, sessions you start with claude, codex or agy are shared: you can read and type in both places.'),
      h('p', {}, h('code', {}, 'source ~/.local/share/countertop/shell.sh')),
      h('p', { class: 'hint' }, 'Closing the terminal, or pressing Ctrl+], only disconnects it. To show a running session in a terminal, use ', h('code', {}, 'countertop attach'), '.')),
    h('fieldset', { class: 'group' }, h('h3', {}, 'Remote access'),
      h('p', { class: 'hint' }, 'The dashboard refuses every remote request until all three fields are filled in and match your Cloudflare Access application.'),
      h('ol', { class: 'steps' },
        h('li', {}, 'In Cloudflare Zero Trust, add an Access application for the hostname and allow only yourself.'),
        h('li', {}, 'Copy its Application Audience (AUD) tag here, with your team domain.'),
        h('li', {}, 'Then add the hostname to your tunnel, pointing to ', h('code', {}, `http://localhost:${location.port || 7420}`), '.')),
      field('Public hostname', hostname), field('Team domain', team), field('Application Audience (AUD) tag', audience)),
    error, h('div', { class: 'actions' }, h('button', { class: 'primary', type: 'submit' }, 'Save settings'))),
    h('fieldset', { class: 'group' }, h('h3', {}, 'This browser'), notices, field('Terminal text size', font)));
}
