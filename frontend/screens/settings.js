// The Settings screen: pick the model of each role from the list in the YAML file.
// One draft object holds the choices. A save replaces every saved choice.

const settings = { draft: null, busy: '', error: '' };

const disabled = () => (settings.busy ? 'disabled' : '');

function roleLabel(role) {
  const words = role.replaceAll('_', ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

async function requestSettings(label, path, method, body, done) {
  if (settings.busy) return;
  settings.busy = label;
  settings.error = '';
  try {
    settings.draft = await pipeline.request(path, body, method);
    done?.();
  } catch (error) {
    settings.error = error instanceof TypeError
      ? `The console cannot connect to the pipeline API at ${SERVER}. Try again when the API runs.`
      : error.message;
  } finally {
    settings.busy = '';
    // A response that arrives on another screen updates the draft and leaves that screen alone.
    if (route() === 'settings') render();
  }
}

const loadSettings = () => requestSettings('Loading settings', '/settings/models', 'GET');

function saveSettings() {
  const choices = {};
  for (const role of settings.draft.roles) choices[role.role] = role.choice;
  requestSettings('Saving settings', '/settings/models', 'PUT', { choices }, () => {
    record({ did: 'saved', on: 'model settings' });
    toast('Settings saved. New runs use them.');
  });
}

ACTIONS.settings_save = saveSettings;
ACTIONS.settings_retry = loadSettings;

ACTIONS.settings_choice = (el) => {
  settings.draft.roles.find((role) => role.role === el.dataset.key).choice = el.value || null;
};

function roleRow(role) {
  const label = esc(roleLabel(role.role)), key = esc(role.role);
  const current = role.choice || '';
  // The first entry returns the role to its YAML model, or says that the YAML sets none.
  const first = role.yaml_model ? `YAML file (${role.yaml_model})` : 'Not set';
  const options = [opt('', current, first), ...settings.draft.options.map((name) => opt(name, current, name))].join('');
  return `<tr><td><b>${label}</b></td>
    <td><select class="input" aria-label="${label} model" data-change="settings_choice" data-key="${key}" ${disabled()}>${options}</select></td></tr>`;
}

function renderSettings() {
  const alert = settings.error ? `<div role="alert" class="msg">${esc(settings.error)}</div>` : '';
  const draft = settings.draft;
  if (!draft) {
    const busy = settings.busy ? `<p role="status" class="hint">${esc(settings.busy)}</p>` : '';
    const retry = settings.error ? '<div class="cal-line"><button class="btn" data-act="settings_retry">Try again</button></div>' : '';
    return `${alert}${busy}${retry}`;
  }
  const empty = draft.options.length ? '' : '<p class="hint">Add models to model_options in the YAML file.</p>';
  const busy = settings.busy ? `<span role="status" class="hint">${esc(settings.busy)}</span>` : '';
  return `${empty}${alert}
    ${card('Models', table(['Role', 'Model'], draft.roles.map(roleRow).join(''), { cls: 'fixed' }), '', false)}
    <p class="hint">Production needs the models of the locked configuration. Another choice turns production off.</p>
    <div class="cal-line">
      <button class="btn primary" data-act="settings_save" ${disabled()}>Save settings</button>
      ${busy}
    </div>`;
}

SCREENS.settings = {
  title: 'Settings',
  panes: true,
  render() {
    return pane('Models', renderSettings());
  },
  mount(page, first) {
    if (!first || settings.draft || settings.busy) return;
    loadSettings();
    // The first draw ran before the request started, so redraw to show the busy state.
    queueMicrotask(() => { if (route() === 'settings') render(); });
  },
};
