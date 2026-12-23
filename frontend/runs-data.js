// Runs and the fixed text about each step. A run is a list of steps on one clock, in seconds from its start; every state
// on screen is derived from that clock (screens/runs.js). Step order follows docs/architecture/pipeline-overview.md, and
// runs carry the stage names of LLD v10: Image Verification, Calibration, Translation, Validation, Batch Gate.
// A batch has one Translation run, then one Validation run.
//
// run: { id, name, batch, policy, size, state, when, by, startAt, head, steps, follow }
// step: actor + did (+ ref) read as one sentence.
//   par     steps sharing a value ran in parallel
//   chunks  Kaggle saves its output per chunk; `head` is the time of the last saved record
//   fail    { at, done, total, error }: where the step stopped, until the run is resumed
//   review  queue kinds this step sends to a person
//   route   { rules, n }: the reasons an item can be sent on with, and how many items got each one.
//           A rule is { when, to, s, then }; `s` is the state colour
//   cached  calls answered by the inference cache
// follow: one item's path, keyed by step index; a missing index means the step holds no record of it.
//   took    the reason recorded for the item, keyed by step index

// Who does a step picks its colour. Anything not listed is the pipeline's own code, the blue spine of a run.
const HUE = { Translator: 'teal', 'Judge A': 'violet', 'Judge B': 'violet', 'Judge C': 'violet', Jev: 'pink', SSCD: 'teal', DINOv2: 'violet', XFeat: 'pink' };
const hueOf = (step) => HUE[step.actor] || 'blue';

// What each actor is for: fixed text, the same in every run.
const VOTES = 'One of three models. Each model votes alone. Jev uses the votes.';
const ROLE = {
  Pipeline: 'Reads the input.',
  Translator: 'Translates each pair with the glossary. In validation, repairs a pair one time only.',
  Rules: 'Finds wrong labels, changed numbers, English words and wrong answer types.',
  'Judge A': VOTES, 'Judge B': VOTES, 'Judge C': VOTES,
  Jev: 'Reads the image, the text, the rule flags and the votes. Then gives a verdict.',
  Decision: 'Uses the rule flags first. Then uses the Jev verdict.',
  SSCD: 'Finds copies of an image.',
  DINOv2: 'Finds similar images.',
  XFeat: 'Counts the points that match in two images.',
  Linker: 'Joins matched images into groups.',
  Ledger: 'Gives one split to each group.',
  Splitter: 'Sets the held-out pairs aside, then makes folds. One leaf group is in one fold only.',
  Trials: 'Runs each combination of models and prompts on the tuning folds.',
  Metrics: 'Measures recall, missed errors, cost and time for each combination.',
  Selection: 'Picks the cheapest combination that passes the limits.',
  'Held-out': 'Compares the selected combination with the baseline, one time only.',
  Lock: 'Saves models, prompts, glossary, rules and limits as one policy version.'
};

// What each actor calls. TextModel.generate and CallContext exist in backend/src/inference/text_model.py;
// the rest follows the docs and is planned. `gets` is a shape, not sample output.
const CONTEXT = 'CallContext(sample_id, prompt_version, glossary_version, rules_version';
const llm = (role, by, sends, gets, image) => ({ by, call: `${role}.generate(prompt${image ? ', image' : ''}, context)`, sends: `${sends}\n${CONTEXT}${image ? ', image_hash' : ''})`, gets, cache: true });
const judge = (role) => llm(role, 'backend/src/validation/service.py', 'q_en, a_en, q_vi, a_vi', '{ vote: yes | no, reason }');
const kaggleJob = (sends, gets) => ({ by: 'backend/src/ingestion/', call: 'Kaggle GPU job, internet off', sends, gets });
const CALLS = {
  Translator: llm('translator', 'backend/src/generation/service.py', 'q_en, a_en, labels, glossary terms', '{ q_vi, a_vi, mt_flags }'),
  Rules: { by: 'backend/src/validation/rules.py', call: 'Plain function, no model', sends: 'pair, labels, glossary', gets: '[ rule flags ]' },
  'Judge A': judge('judge_a'), 'Judge B': judge('judge_b'), 'Judge C': judge('judge_c'),
  Jev: llm('jev', 'backend/src/validation/service.py', 'both texts, rule flags, 3 votes, mt_flags', '{ verdict: clear | fixable | human, reason }', true),
  Decision: { by: 'backend/src/validation/decision.py', call: 'decide(rule_flags, jev, attempt)', sends: 'rule flags, Jev’s verdict, attempt number', gets: 'PASS | REPAIR | HUMAN' },
  SSCD: kaggleJob('images, sscd_k = 5', 'candidate pairs (Parquet)'),
  DINOv2: kaggleJob('images, dino_k = 20', 'candidate pairs (Parquet)'),
  XFeat: kaggleJob('candidate pairs, in 8 chunks', 'matching points per pair (Parquet)'),
  Linker: { by: 'backend/src/ingestion/', call: 'Plain function, no model', sends: 'pairs', gets: 'merged pairs, or groups by union-find' },
  Ledger: { by: 'backend/src/ingestion/', call: 'PostgreSQL split ledger, one transaction', sends: 'image_id, split_group_id, split', gets: 'rows with split, frozen, held' }
};
// Paths are proposals: the backend has only GET /health and empty /runs, /generation and /validation routers.
// The version prefix is real: backend/src/main.py mounts every feature router under it.
const API = '/api/v1';
// Calibration is offline and has no route.
const START_PATH = { 'Image Verification': '/ingestion/runs', Translation: '/generation/runs', Validation: '/validation/runs', 'Dry run': '/generation/runs?limit=50' };
const endpoints = (run) => [
  ...(START_PATH[run.name] ? [['POST', `${API}${START_PATH[run.name]}`, 'Start this kind of run']] : []),
  ['GET', `${API}/runs/${run.id}`, 'Steps, times and counts on this screen'],
  ['GET', `${API}/runs/${run.id}/items/{item_id}`, 'One item’s path, for Follow'],
  ['POST', `${API}/runs/${run.id}/cancel`, 'Stop, keeping finished calls'],
  ['POST', `${API}/runs/${run.id}/resume`, 'Continue from the step that stopped'],
  ['PATCH', `${API}/validation/reviews/{item_id}`, 'Reviewer accepts or rejects']
];
const RUNS = [];   // newest first; empty until the backend lists runs
