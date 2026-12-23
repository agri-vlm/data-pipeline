// Sample runs. A run is a list of steps on one clock, in seconds from its start; every state on
// screen is derived from that clock (screens/runs.js). Step order follows
// docs/architecture/pipeline-overview.md, and runs carry the stage names of LLD v10: Image Verification, Calibration,
// Translation, Validation, Batch Gate. A batch has one Translation run, then one Validation run. Numbers are samples, not pipeline output.
//
// step: actor + did (+ ref) read as one sentence.
//   par     steps sharing a value ran in parallel
//   chunks  Kaggle saves its output per chunk; `head` is the time of the last saved record
//   fail    { at, done, total, error }: where the step stopped, until the run is resumed
//   review  queue kinds this step sends to a person
//   route   { rules, n }: the reasons an item can be sent on with, and how many items got each one
//   cached  calls answered by the inference cache
// follow: one item's path, keyed by step index; a missing index means the step holds no record of it.
//   took    the reason recorded for the item, keyed by step index

// Rules are data so a first pass and a repair pass cannot disagree. `s` is the state colour.
const HUMAN = { to: 'HUMAN', s: 'person', then: 'go to the review queue' };
const DECIDE = [
  { when: 'A rule flag is set', ...HUMAN },
  { when: 'No image, or no readable Jev verdict', ...HUMAN },
  { when: 'Jev asks for a review', ...HUMAN },
  { when: 'Jev says a repair is possible', to: 'REPAIR', s: 'repair', then: 'get one new translation' },
  { when: 'The repair failed', ...HUMAN },
  { when: 'The Jev verdict is clear', to: 'PASS', s: 'ok', then: 'go to the batch gates' }
];
const LINK = [
  { when: 'Fewer than 40 matching points', to: 'DROP', s: 'none', then: 'show different leaves' },
  { when: '40 to 159 points', ...HUMAN },
  { when: '160 points or more, in two splits', to: 'HELD', s: 'person', then: 'get no split before a review' },
  { when: '160 points or more', to: 'LINK', s: 'ok', then: 'show the same leaf' }
];
const SPLIT = [
  { when: 'The group already has a split', to: 'KEEP', s: 'ok', then: 'keep their split' },
  { when: 'The group is new', to: 'ASSIGN', s: 'ok', then: 'get a split, 70/10/20' }
];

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
const RUNS = [
  { id: 'run_1210b', size: '74,600 images', name: 'Image Verification', state: 'SUCCESS', when: 'today', by: 'reviewer-02', startAt: '13:02', head: 3022,
    steps: [
      { phase: 'Read', actor: 'Pipeline', did: 'read images from', ref: '3 sources', on: 'local', start: 0, end: 120,
        in: '3 source folders', out: '74,600 images', review: ['label_conflict'] },
      { phase: 'Find candidates', actor: 'SSCD', did: 'searched for copies in', ref: '74,600 images', on: 'Kaggle', par: 'find', start: 120, end: 400,
        in: '74,600 images', out: '11,902 candidate pairs' },
      { phase: 'Find candidates', actor: 'DINOv2', did: 'searched for similar images in', ref: '74,600 images', on: 'Kaggle', par: 'find', start: 120, end: 480,
        in: '74,600 images', out: '9,716 candidate pairs' },
      { phase: 'Find candidates', actor: 'Linker', did: 'merged both lists into', ref: '18,240 pairs', on: 'local', start: 480, end: 490,
        in: '11,902 + 9,716 pairs', out: '18,240 unique pairs' },
      { phase: 'Match', actor: 'XFeat', did: 'compared leaf details in', ref: '18,240 pairs', on: 'Kaggle', start: 490, end: 2950, chunks: 8,
        in: '18,240 pairs', out: '2,963 links', route: { rules: LINK, n: [15275, 2, 2, 2961] }, review: ['link_pair', 'quarantine'] },
      { phase: 'Group and split', actor: 'Linker', did: 'put linked images into', ref: 'leaf groups', on: 'local', start: 2950, end: 3010,
        in: '2,963 links', out: '1,184 groups' },
      { phase: 'Group and split', actor: 'Ledger', did: 'assigned splits to', ref: 'whole groups', on: 'Neon', start: 3010, end: 3022,
        in: '1,184 groups', out: '1,184 groups with a split', route: { rules: SPLIT, n: [1102, 82] } }
    ],
    follow: [
      { id: 'img_5521', kind: 'quarantine', took: { 4: 2 }, path: {
        0: ['ok', 'Read from ExpertLeafVQA'],
        1: ['ok', 'Near-copy of img_2204'],
        2: ['ok', 'Looks like img_2204 and img_8807'],
        3: ['ok', 'Both pairs kept'],
        4: ['person', '212 points to img_2204 (TRAIN), 164 to img_8807 (TEST): held'],
        5: ['wait', 'Waits for the reviewer'],
        6: ['wait', 'Frozen TEST images cannot move, so no split yet'] } },
      { id: 'img_2204 ↔ img_7810', kind: 'link_pair', took: { 4: 1 }, path: {
        0: ['ok', 'Both images read'],
        2: ['ok', 'Found as similar images'],
        3: ['ok', 'Kept from one list'],
        4: ['person', '41 points, between 40 and 159: a reviewer decides'],
        5: ['wait', 'Waits for the reviewer'],
        6: ['wait', 'Waits for the reviewer'] } }
    ] },

  { id: 'run_1209b', batch: 'batch_2026-12', size: '812 pairs', name: 'Validation', state: 'SUCCESS', when: 'yesterday', by: 'Pipeline', startAt: '09:24', head: 1594,
    steps: [
      { phase: 'Read', actor: 'Pipeline', did: 'loaded', ref: '812 translations', on: 'local', start: 0, end: 4,
        in: 'Translation run', out: '812 pairs' },
      { phase: 'Validation', actor: 'Rules', did: 'checked text in', ref: '812 pairs', on: 'local', start: 4, end: 12,
        in: '812 pairs', out: '790 clean, 22 flagged' },
      { phase: 'Validation', actor: 'Judge A', did: 'voted on', ref: '790 pairs', on: 'LLM API', par: 'check', start: 12, end: 852,
        in: '790 pairs', out: '752 yes, 38 no' },
      { phase: 'Validation', actor: 'Judge B', did: 'voted on', ref: '790 pairs', on: 'LLM API', par: 'check', start: 12, end: 1032,
        in: '790 pairs', out: '739 yes, 51 no' },
      { phase: 'Validation', actor: 'Judge C', did: 'voted on', ref: '790 pairs', on: 'LLM API', par: 'check', start: 12, end: 772,
        in: '790 pairs', out: '747 yes, 43 no' },
      { phase: 'Validation', actor: 'Jev', did: 'read image, text and votes for', ref: '790 pairs', on: 'LLM API', start: 1032, end: 1352,
        in: '790 pairs, 3 votes each', out: '41 fixable, 37 to review' },
      { phase: 'Validation', actor: 'Decision', did: 'sorted', ref: '812 pairs', on: 'local', start: 1352, end: 1354,
        in: '812 pairs', out: '712 passed, 41 repair, 59 to review', route: { rules: DECIDE, n: [22, 3, 34, 41, 0, 712] } },
      { phase: 'Repair once', actor: 'Translator', did: 'translated again', ref: '41 pairs', on: 'LLM API', start: 1354, end: 1452,
        in: '41 pairs with Jev’s notes', out: '41 new translations' },
      { phase: 'Repair once', actor: 'Jev', did: 'reviewed again, after rules and judges,', ref: '41 pairs', on: 'LLM API', start: 1452, end: 1592,
        in: '41 new translations', out: '29 clear, 12 still failing' },
      { phase: 'Repair once', actor: 'Decision', did: 'closed the batch with', ref: '741 passed', on: 'local', start: 1592, end: 1594,
        in: '41 pairs', out: '29 passed, 12 to review', route: { rules: DECIDE, n: [4, 0, 1, 0, 7, 29] }, review: ['qa_validation'] }
    ],
    follow: [
      { id: 'pair_8f2c1b', kind: 'qa_validation', took: { 6: 3, 9: 0 }, path: {
        0: ['ok', '“Bệnh cháy sớm, do nấm Alternaria gây ra.”'],
        1: ['ok', 'No rule flag'],
        2: ['ok', 'Yes: meaning matches'],
        3: ['repair', 'No: disease name is not the glossary term'],
        4: ['repair', 'No: disease name is not the glossary term'],
        5: ['repair', '“Bệnh cháy sớm” is not the glossary term: fixable'],
        6: ['repair', 'Sent to repair'],
        7: ['ok', '“Bệnh đốm vòng (leaf spot), do nấm Alternaria gây ra.”'],
        8: ['person', 'Rule 5.1: English “leaf spot” left in. Judges 2 of 3'],
        9: ['person', 'Rule 5.1 is set, so a reviewer decides'] } },
      { id: 'pair_93d0e4', kind: 'qa_validation', took: { 6: 3, 9: 4 }, path: {
        0: ['ok', '“Không. Lá có vết bệnh muộn với mép xanh nhạt.”'],
        1: ['ok', 'No rule flag'],
        2: ['repair', 'No: “bệnh muộn” reads as “late illness”'],
        3: ['ok', 'Yes: meaning is close enough'],
        4: ['repair', 'No: disease name is missing'],
        5: ['repair', '“vết bệnh muộn” is a word-for-word translation: fixable'],
        6: ['repair', 'Sent to repair'],
        7: ['ok', '“Không. Lá có vết mốc sương với viền xanh nhạt.”'],
        8: ['person', 'Judges 1 of 3: “viền” or “mép” for margin'],
        9: ['person', 'The repair failed, so a reviewer decides'] } },
      { id: 'pair_a17c55', kind: 'qa_validation', took: { 6: 1 }, path: {
        0: ['ok', '“Bệnh đốm nâu, do nấm Bipolaris oryzae gây ra.”'],
        1: ['ok', 'No rule flag'],
        5: ['person', 'Rule 5.3: no image to look at'],
        6: ['person', 'No image, so a reviewer decides'] } }
    ] },

  { id: 'run_1209a', batch: 'batch_2026-12', size: '812 pairs', name: 'Translation', state: 'SUCCESS', when: 'yesterday', by: 'reviewer-01', startAt: '09:10', head: 852,
    steps: [
      { phase: 'Translation', actor: 'Pipeline', did: 'loaded', ref: '812 English pairs', on: 'local', start: 0, end: 12,
        in: 'Gold EN release', out: '812 pairs' },
      { phase: 'Translation', actor: 'Translator', did: 'translated with', ref: 'glossary v7', on: 'LLM API', start: 12, end: 852,
        in: '812 pairs', out: '812 translations', cached: '503 of 812' }
    ], follow: [] },

  { id: 'run_1208d', batch: 'batch_2026-11', size: '64 pairs', name: 'Validation', state: 'FAILED', when: '2 days ago', by: 'Pipeline', startAt: '16:46', head: 240,
    steps: [
      { phase: 'Read', actor: 'Pipeline', did: 'loaded', ref: '64 translations', on: 'local', start: 0, end: 1,
        in: 'Translation run', out: '64 pairs' },
      { phase: 'Validation', actor: 'Rules', did: 'checked text in', ref: '64 pairs', on: 'local', start: 1, end: 2,
        in: '64 pairs', out: '62 clean, 2 flagged' },
      { phase: 'Validation', actor: 'Judge A', did: 'voted on', ref: '62 pairs', on: 'LLM API', par: 'check', start: 2, end: 180,
        in: '62 pairs', out: '58 yes, 4 no' },
      { phase: 'Validation', actor: 'Judge B', did: 'voted on', ref: '62 pairs', on: 'LLM API', par: 'check', start: 2, end: 375,
        fail: { at: 240, done: 41, total: 62, error: 'The provider refused the calls (HTTP 429) after 3 retries. Resume starts at pair 42.' },
        in: '62 pairs', out: '56 yes, 6 no' },
      { phase: 'Validation', actor: 'Judge C', did: 'voted on', ref: '62 pairs', on: 'LLM API', par: 'check', start: 2, end: 195,
        in: '62 pairs', out: '57 yes, 5 no' },
      { phase: 'Validation', actor: 'Jev', did: 'read image, text and votes for', ref: '62 pairs', on: 'LLM API', start: 375, end: 440,
        in: '62 pairs, 3 votes each', out: '51 clear, 8 fixable, 3 to review' },
      { phase: 'Validation', actor: 'Decision', did: 'sorted', ref: '64 pairs', on: 'local', start: 440, end: 442,
        in: '64 pairs', out: '51 passed, 8 repair, 5 to review', route: { rules: DECIDE, n: [2, 0, 3, 8, 0, 51] } },
      { phase: 'Repair once', actor: 'Translator', did: 'translated again', ref: '8 pairs', on: 'LLM API', start: 442, end: 462,
        in: '8 pairs with Jev’s notes', out: '8 new translations' },
      { phase: 'Repair once', actor: 'Jev', did: 'reviewed again, after rules and judges,', ref: '8 pairs', on: 'LLM API', start: 462, end: 490,
        in: '8 new translations', out: '6 clear, 2 still failing' },
      { phase: 'Repair once', actor: 'Decision', did: 'closed the batch with', ref: '57 passed', on: 'local', start: 490, end: 492,
        in: '8 pairs', out: '6 passed, 2 to review', route: { rules: DECIDE, n: [0, 0, 0, 0, 2, 6] } }
    ], follow: [] },

  { id: 'run_1208c', batch: 'batch_2026-11', size: '64 pairs', name: 'Translation', state: 'SUCCESS', when: '2 days ago', by: 'reviewer-02', startAt: '16:40', head: 361,
    steps: [
      { phase: 'Translation', actor: 'Pipeline', did: 'loaded', ref: '64 English pairs', on: 'local', start: 0, end: 1,
        in: 'Gold EN release', out: '64 pairs' },
      { phase: 'Translation', actor: 'Translator', did: 'translated with', ref: 'glossary v7', on: 'LLM API', start: 1, end: 361,
        in: '64 pairs', out: '64 translations' }
    ], follow: [] },

  { id: 'run_1208b', size: '50 pairs', name: 'Dry run', state: 'SUCCESS', when: '2 days ago', by: 'reviewer-02', startAt: '11:02', head: 182,
    steps: [
      { phase: 'Translation', actor: 'Translator', did: 'translated', ref: '50 pairs', on: 'LLM API', start: 0, end: 60,
        in: '50 pairs', out: '50 translations' },
      { phase: 'Validation', actor: 'Rules', did: 'checked text in', ref: '50 pairs', on: 'local', start: 60, end: 61,
        in: '50 pairs', out: '49 clean, 1 flagged' },
      { phase: 'Validation', actor: 'Judge A', did: 'voted on', ref: '49 pairs', on: 'LLM API', par: 'check', start: 61, end: 120, in: '49 pairs', out: '44 yes, 5 no' },
      { phase: 'Validation', actor: 'Judge B', did: 'voted on', ref: '49 pairs', on: 'LLM API', par: 'check', start: 61, end: 138, in: '49 pairs', out: '42 yes, 7 no' },
      { phase: 'Validation', actor: 'Judge C', did: 'voted on', ref: '49 pairs', on: 'LLM API', par: 'check', start: 61, end: 112, in: '49 pairs', out: '43 yes, 6 no' },
      { phase: 'Validation', actor: 'Jev', did: 'read image, text and votes for', ref: '49 pairs', on: 'LLM API', start: 138, end: 180, in: '49 pairs, 3 votes each', out: '7 fixable, 2 to review' },
      { phase: 'Validation', actor: 'Decision', did: 'sorted', ref: '50 pairs', on: 'local', start: 180, end: 182, in: '50 pairs', out: '40 passed, 7 repair, 3 to review', route: { rules: DECIDE, n: [1, 0, 2, 7, 0, 40] } }
    ], follow: [] },

  { id: 'run_1207a', policy: 'policy_v3', size: '240 pairs', name: 'Calibration', state: 'SUCCESS', when: '3 days ago', by: 'reviewer-01', startAt: '09:30', head: 5520,
    steps: [
      { phase: 'Sample', actor: 'Pipeline', did: 'took', ref: '240 reviewed pairs', on: 'local', start: 0, end: 20, in: 'Reviewed images and pairs', out: '240 pairs' },
      { phase: 'Sample', actor: 'Splitter', did: 'set aside', ref: '60 held-out pairs', on: 'local', start: 20, end: 25, in: '240 pairs', out: '180 tuning pairs in 5 folds, 60 held-out pairs' },
      { phase: 'Trials', actor: 'Trials', did: 'ran', ref: '12 combinations', on: 'LLM API', start: 25, end: 4400, in: '180 pairs, 12 combinations', out: 'Results for 12 combinations on 5 folds' },
      { phase: 'Selection', actor: 'Metrics', did: 'measured', ref: '12 combinations', on: 'local', start: 4400, end: 4460, in: 'Results for 12 combinations', out: '4 combinations pass the limits' },
      { phase: 'Selection', actor: 'Selection', did: 'picked', ref: 'the cheapest combination', on: 'local', start: 4460, end: 4465, in: '4 combinations', out: '1 combination' },
      { phase: 'Confirmation', actor: 'Held-out', did: 'compared with the baseline on', ref: '60 pairs', on: 'LLM API', start: 4465, end: 5515, in: '60 held-out pairs', out: 'All limits passed' },
      { phase: 'Confirmation', actor: 'Lock', did: 'locked', ref: 'policy_v3', on: 'local', start: 5515, end: 5520, in: '1 combination', out: 'policy_v3 locked' }
    ], follow: [] }
];

// ---------- runs a person starts ----------
// The steps of a new run. Counts follow the rates of the sample runs, so every total adds up for any size.
const share = (n, rate) => Math.round(n * rate);
function inOrder(steps) {
  let t = 0;
  return steps.flatMap((group) => {
    const start = t, set = [group].flat();
    t += Math.max(...set.map((s) => s.time));
    return set.map(({ time, ...s }) => ({ ...s, start, end: start + time }));
  });
}
function translationSteps(n) {
  return inOrder([
    { phase: 'Translation', actor: 'Pipeline', did: 'loaded', ref: `${fmt(n)} English pairs`, on: 'local', time: 12, in: 'Gold EN release', out: `${fmt(n)} pairs` },
    { phase: 'Translation', actor: 'Translator', did: 'translated with', ref: 'glossary v7', on: 'LLM API', time: Math.max(5, n), in: `${fmt(n)} pairs`, out: `${fmt(n)} translations` }
  ]);
}
function validationSteps(n) {
  const flagged = share(n, 0.027), noVerdict = share(n, 0.004), asked = share(n, 0.042), fix = share(n, 0.05), passed = n - flagged - noVerdict - asked - fix;
  const m = n - flagged, failed = share(fix, 0.3), pairs = (k) => `${fmt(k)} pairs`, review = flagged + noVerdict + asked;
  const vote = (actor, no, time) => ({ phase: 'Validation', actor, did: 'voted on', ref: pairs(m), on: 'LLM API', par: 'check', time: Math.max(2, m * time), in: pairs(m), out: `${fmt(m - share(m, no))} yes, ${fmt(share(m, no))} no` });
  return inOrder([
    { phase: 'Read', actor: 'Pipeline', did: 'loaded', ref: `${fmt(n)} translations`, on: 'local', time: 4, in: 'Translation run', out: pairs(n) },
    { phase: 'Validation', actor: 'Rules', did: 'checked text in', ref: pairs(n), on: 'local', time: 8, in: pairs(n), out: `${fmt(m)} clean, ${fmt(flagged)} flagged` },
    [vote('Judge A', 0.048, 1), vote('Judge B', 0.065, 1.3), vote('Judge C', 0.054, 0.9)],
    { phase: 'Validation', actor: 'Jev', did: 'read image, text and votes for', ref: pairs(m), on: 'LLM API', time: Math.max(3, m * 0.4), in: `${pairs(m)}, 3 votes each`, out: `${fmt(fix)} fixable, ${fmt(noVerdict + asked)} to review` },
    { phase: 'Validation', actor: 'Decision', did: 'sorted', ref: pairs(n), on: 'local', time: 2, in: pairs(n), out: `${fmt(passed)} passed, ${fmt(fix)} repair, ${fmt(review)} to review`, route: { rules: DECIDE, n: [flagged, noVerdict, asked, fix, 0, passed] } },
    ...(fix ? [
      { phase: 'Repair once', actor: 'Translator', did: 'translated again', ref: pairs(fix), on: 'LLM API', time: Math.max(3, fix * 2), in: `${pairs(fix)} with Jev’s notes`, out: `${fmt(fix)} new translations` },
      { phase: 'Repair once', actor: 'Jev', did: 'reviewed again, after rules and judges,', ref: pairs(fix), on: 'LLM API', time: Math.max(3, fix * 3), in: `${fmt(fix)} new translations`, out: `${fmt(fix - failed)} clear, ${fmt(failed)} still failing` },
      { phase: 'Repair once', actor: 'Decision', did: 'closed the batch with', ref: `${fmt(passed + fix - failed)} passed`, on: 'local', time: 2, in: pairs(fix), out: `${fmt(fix - failed)} passed, ${fmt(failed)} to review`, route: { rules: DECIDE, n: [0, 0, 0, 0, failed, fix - failed] } }
    ] : [])
  ]);
}
function imageSteps(n, sources) {
  const copies = share(n, 0.16), similar = share(n, 0.13), pairs = share(n, 0.245), links = share(n, 0.04), unsure = share(n, 0.003), groups = share(links, 0.4);
  const images = `${fmt(n)} images`, find = { phase: 'Find candidates', on: 'Kaggle', par: 'find', ref: images, in: images };
  return inOrder([
    { phase: 'Read', actor: 'Pipeline', did: 'read images from', ref: sources, on: 'local', time: 20, in: sources, out: images },
    [{ ...find, actor: 'SSCD', did: 'searched for copies in', time: 60 + n * 0.004, out: `${fmt(copies)} candidate pairs` },
      { ...find, actor: 'DINOv2', did: 'searched for similar images in', time: 80 + n * 0.005, out: `${fmt(similar)} candidate pairs` }],
    { phase: 'Find candidates', actor: 'Linker', did: 'merged both lists into', ref: `${fmt(pairs)} pairs`, on: 'local', time: 5, in: `${fmt(copies)} + ${fmt(similar)} pairs`, out: `${fmt(pairs)} unique pairs` },
    { phase: 'Match', actor: 'XFeat', did: 'compared leaf details in', ref: `${fmt(pairs)} pairs`, on: 'Kaggle', time: 80 + pairs * 0.13, chunks: 8, in: `${fmt(pairs)} pairs`, out: `${fmt(links)} links`, route: { rules: LINK, n: [pairs - links - unsure, unsure, 0, links] } },
    { phase: 'Group and split', actor: 'Linker', did: 'put linked images into', ref: 'leaf groups', on: 'local', time: 10, in: `${fmt(links)} links`, out: `${fmt(groups)} groups` },
    { phase: 'Group and split', actor: 'Ledger', did: 'assigned splits to', ref: 'whole groups', on: 'Neon', time: 4, in: `${fmt(groups)} groups`, out: `${fmt(groups)} groups with a split`, route: { rules: SPLIT, n: [0, groups] } }
  ]);
}
