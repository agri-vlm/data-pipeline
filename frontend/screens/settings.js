// The Settings screen: read the model settings of the pipeline, edit them and save them back.
// One draft object holds the edits. The key texts live next to it and never reach web storage.

const settings = { draft: null, busy: '', error: '', keys: {}, models: [], checks: {} };

// The thinking select keeps the types of the API: null, true, false or a level name, never their texts.
const THINKING = [
  ['null', 'Model default'], ['true', 'On'], ['false', 'Off'],
  ['minimal', 'minimal'], ['low', 'low'], ['medium', 'medium'], ['high', 'high'], ['xhigh', 'xhigh'], ['max', 'max'],
];
const THINKING_VALUES = { null: null, true: true, false: false };

const disabled = () => (settings.busy ? 'disabled' : '');

function roleLabel(role) {
  const words = role.replaceAll('_', ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

// Prices stay text in the draft, so an empty field never becomes zero and typing survives a redraw.
function textPrices(prices) {
  return Object.fromEntries(Object.entries(prices).map(([model, p]) => [model, {
    input_price: String(p.input_price), output_price: String(p.output_price),
  }]));
}

function applySettings(result) {
  settings.draft = { ...result, prices: textPrices(result.prices) };
}

async function requestSettings(label, path, method, body, apply) {
  if (settings.busy) return;
  settings.busy = label;
  settings.error = '';
  settings.checks = {};
  try {
    apply(await pipeline.request(path, body, method));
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

const priceOf = (model) => settings.draft.prices[model] || { input_price: '', output_price: '' };

// The distinct model names of the role rows, in row order. Each name owns one price row.
function rowModels() {
  return [...new Set(settings.draft.roles.map((role) => role.model).filter(Boolean))];
}

// The first model on screen with exactly one price.
function halfFilledPrice() {
  return rowModels().find((model) => {
    const price = priceOf(model);
    return !price.input_price.trim() !== !price.output_price.trim();
  });
}

function buildBody(confirm) {
  const draft = settings.draft;
  const prices = {};
  for (const [model, price] of Object.entries(draft.prices)) {
    const input = price.input_price.trim(), output = price.output_price.trim();
    // An empty text must not become zero. Only a model without a row can still have one price here.
    if (!input || !output) continue;
    prices[model] = { input_price: Number(input), output_price: Number(output) };
  }
  return {
    providers: draft.providers.map((p) => {
      const provider = { name: p.name, base_url: p.base_url || null };
      if (settings.keys[p.name]) provider.api_key = settings.keys[p.name];
      return provider;
    }),
    roles: draft.roles.map((r) => ({ role: r.role, model: r.model || null, thinking: r.thinking })),
    prices,
    confirm_policy_loss: confirm,
  };
}

function saveSettings(confirm) {
  const half = halfFilledPrice();
  if (half) {
    settings.error = `Enter both prices of ${half}, or leave both empty.`;
    return;
  }
  requestSettings('Saving settings', '/settings/models', 'PUT', buildBody(confirm), (result) => {
    applySettings(result);
    settings.keys = {};
    record({ did: 'saved', on: 'model settings' });
    toast('Settings saved. New runs use them.');
    // The run form and the dashboard read pipeline.config, so it follows the save.
    pipeline.request('/pipeline/config')
      .then((config) => { pipeline.config = config; })
      .catch(() => { /* The saved settings still apply. */ });
  });
}

ACTIONS.settings_save = (el) => saveSettings(el.dataset.confirm === 'true');
ACTIONS.settings_retry = () => requestSettings('Loading settings', '/settings/models', 'GET', undefined, applySettings);

ACTIONS.settings_model = (el) => {
  settings.draft.roles.find((role) => role.role === el.dataset.key).model = el.value.trim();
};

ACTIONS.settings_thinking = (el) => {
  const role = settings.draft.roles.find((r) => r.role === el.dataset.key);
  role.thinking = Object.hasOwn(THINKING_VALUES, el.value) ? THINKING_VALUES[el.value] : el.value;
};

ACTIONS.settings_price = (el) => {
  const price = (settings.draft.prices[el.dataset.key] ||= { input_price: '', output_price: '' });
  price[el.dataset.field] = el.value;
};

ACTIONS.settings_base_url = (el) => {
  settings.draft.providers.find((p) => p.name === el.dataset.key).base_url = el.value;
};

ACTIONS.settings_key = (el) => {
  settings.keys[el.dataset.key] = el.value;
};

ACTIONS.settings_check = (el) => {
  const name = el.dataset.key;
  const provider = settings.draft.providers.find((p) => p.name === name);
  const body = { provider: name, base_url: provider.base_url || null };
  if (settings.keys[name]) body.api_key = settings.keys[name];
  requestSettings('Checking the connection', '/settings/models/check', 'POST', body, (result) => {
    // The shared datalist offers the names of the last check, prefixed with the checked provider.
    settings.models = result.models.map((id) => `${name}:${id}`);
    settings.checks[name] = `The provider offers ${result.models.length} models.`;
  });
};

function overrideNote(draft) {
  if (draft.override === 'active') return '<p class="hint">These settings replace the models in the YAML file.</p>';
  if (draft.override === 'stale') {
    return '<p class="hint">The YAML file changed after the last save, so the saved models are not in use. Save to replace them.</p>';
  }
  return '';
}

function roleRow(role) {
  const label = esc(roleLabel(role.role)), key = esc(role.role);
  const options = THINKING.map(([value, text]) => opt(value, String(role.thinking), text)).join('');
  return `<tr><td><b>${label}</b></td>
    <td><input class="input" aria-label="${label} model" data-input="settings_model" data-key="${key}" data-live list="settings-models" value="${esc(role.model)}" ${disabled()}></td>
    <td><select class="input" aria-label="${label} thinking" data-change="settings_thinking" data-key="${key}" ${disabled()}>${options}</select></td></tr>`;
}

function priceRow(model) {
  const price = priceOf(model), name = esc(model);
  const field = (key, label) => `<td><input class="input" aria-label="${label} of ${name}" data-input="settings_price" data-key="${name}" data-field="${key}" value="${esc(price[key])}" inputmode="decimal" ${disabled()}></td>`;
  return `<tr><td>${name}</td>${field('input_price', 'Input price')}${field('output_price', 'Output price')}</tr>`;
}

function renderModels() {
  const alert = settings.error ? `<div role="alert" class="msg">${esc(settings.error)}</div>` : '';
  const draft = settings.draft;
  if (!draft) {
    const busy = settings.busy ? `<p role="status" class="hint">${esc(settings.busy)}</p>` : '';
    const retry = settings.error ? '<div class="cal-line"><button class="btn" data-act="settings_retry">Try again</button></div>' : '';
    return `${alert}${busy}${retry}`;
  }
  const confirm = draft.active_policy_version
    ? `<button class="btn danger" data-act="settings_save" data-confirm="true" ${disabled()}>Save and turn production off</button>`
    : '';
  const busy = settings.busy ? `<span role="status" class="hint">${esc(settings.busy)}</span>` : '';
  return `${overrideNote(draft)}${alert}
    ${card('Models', table(['Role', 'Model', 'Thinking'], draft.roles.map(roleRow).join(''), { cls: 'fixed' }), '', false)}
    ${card('Prices', table(['Model', 'Input price', 'Output price'], rowModels().map(priceRow).join(''), { cls: 'fixed', empty: 'Enter a model first.' }), '<span class="hint">USD per million tokens</span>', false)}
    <div class="cal-line">
      <button class="btn primary" data-act="settings_save" ${disabled()}>Save settings</button>
      ${confirm}${busy}
    </div>
    <datalist id="settings-models">${settings.models.map((model) => `<option value="${esc(model)}"></option>`).join('')}</datalist>`;
}

function renderConnection() {
  const draft = settings.draft;
  if (!draft) return '';
  return draft.providers.map((p) => {
    const state = p.key_source ? p.key_source.toUpperCase() : 'MISSING';
    const checked = settings.checks[p.name] ? `<span role="status" class="hint">${esc(settings.checks[p.name])}</span>` : '';
    return `<div class="row"><b>${esc(p.name)}</b>${tag(state)}</div>
      <label class="field">Base URL
        <input class="input" data-input="settings_base_url" data-key="${esc(p.name)}" value="${esc(p.base_url)}" placeholder="Provider default" ${disabled()}>
      </label>
      <label class="field">API key
        <input class="input" type="password" autocomplete="off" data-input="settings_key" data-key="${esc(p.name)}" value="${esc(settings.keys[p.name])}" placeholder="${p.key_source ? 'Leave empty to keep the current key' : ''}" ${disabled()}>
      </label>
      <div class="cal-line">
        <button class="btn" data-act="settings_check" data-key="${esc(p.name)}" ${disabled()}>Check connection</button>
        ${checked}
      </div>`;
  }).join('');
}

SCREENS.settings = {
  title: 'Settings',
  panes: true,
  render() {
    return pane('Models', renderModels()) + pane('Connection', renderConnection(), '', 'p-side');
  },
  mount(page, first) {
    if (!first || settings.draft || settings.busy) return;
    requestSettings('Loading settings', '/settings/models', 'GET', undefined, applySettings);
    // The first draw ran before the request started, so redraw to show the busy state.
    queueMicrotask(() => { if (route() === 'settings') render(); });
  },
  unmount() {
    // The draft survives a visit to another screen; the key never does.
    settings.keys = {};
  },
};
