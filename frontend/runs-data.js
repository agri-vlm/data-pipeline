// Sample runs. A run is a list of steps on one clock, in seconds from its start; every state on
// screen is derived from that clock (screens/runs.js). Step order follows
// docs/architecture/pipeline-overview.md. Numbers are samples, not pipeline output.
//
// step: actor + did (+ ref) read as one sentence. `why` is the rule behind the result.
//   par     steps sharing a value ran in parallel
//   chunks  Kaggle output arrives per chunk
//   fail    { at, note, error }: where the step stopped, until the run is resumed
//   review  queue kinds this step sends to a person
//   route   { rules, n }: ordered rules (first match wins) and how many items each one caught
//   cached  calls answered by the inference cache
// follow: one item's path, keyed by step index; a missing index means the step holds no record of it.
//   took    the rule that caught the item, keyed by step index

// Rules are data so a first pass and a repair pass cannot disagree. `s` is the state colour.
const HUMAN = { to: 'HUMAN', s: 'person', then: 'waits in the review queue' };
const DECIDE = [
  { when: 'A mandatory rule flag is set', ...HUMAN },
  { when: 'The image is missing, or Jev’s verdict cannot be read', ...HUMAN },
  { when: 'Jev asks for a person', ...HUMAN },
  { when: 'Jev marks it fixable, retry unused', to: 'REPAIR', s: 'repair', then: 'translated again, then checked again' },
  { when: 'Still failing after its one retry', ...HUMAN },
  { when: 'None of the above', to: 'PASS', s: 'ok', then: 'goes on to the batch gates' }
];
const LINK = [
  { when: 'Fewer than 40 matching points', to: 'DROP', s: 'none', then: 'different leaves' },
  { when: '40 to 159 points', ...HUMAN },
  { when: '160 or more, but joins two splits', to: 'HELD', s: 'person', then: 'photo gets no split until a person decides' },
  { when: '160 or more', to: 'LINK', s: 'ok', then: 'same leaf, same group' }
];
const SPLIT = [
  { when: 'The group already has a split', to: 'KEEP', s: 'ok', then: 'new photos inherit it' },
  { when: 'The group is new', to: 'ASSIGN', s: 'ok', then: '70/10/20 by crop and disease' }
];

// Who does a step picks its colour. Anything not listed is the pipeline's own code, the blue spine of a run.
const HUE = { Translator: 'teal', 'Judge A': 'violet', 'Judge B': 'violet', 'Judge C': 'violet', Jev: 'pink', SSCD: 'teal', DINOv2: 'violet', XFeat: 'pink' };
const hueOf = (step) => HUE[step.actor] || 'blue';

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
const START_PATH = { 'Ingest and link': '/ingestion/runs', 'Translate and validate': '/generation/runs', 'Repair and validate': '/validation/runs', 'Dry run, 50 pairs': '/generation/runs?limit=50' };
const endpoints = (run) => [
  ['POST', `${API}${START_PATH[run.name]}`, 'Start this kind of run'],
  ['GET', `${API}/runs/${run.id}`, 'Steps, times and counts on this screen'],
  ['GET', `${API}/runs/${run.id}/items/{item_id}`, 'One item’s path, for Follow'],
  ['POST', `${API}/runs/${run.id}/cancel`, 'Stop, keeping finished calls'],
  ['POST', `${API}/runs/${run.id}/resume`, 'Continue from the step that stopped'],
  ['PATCH', `${API}/validation/reviews/{item_id}`, 'Reviewer accepts or rejects']
];
const RUNS = [
  { id: 'run_1210b', name: 'Ingest and link', state: 'RUNNING', when: 'running', by: 'reviewer-02', startAt: '14:02', head: 1480,
    steps: [
      { phase: 'Read', actor: 'Pipeline', did: 'read images from', ref: '3 sources', on: 'local', start: 0, end: 120,
        in: '3 source folders', out: '74,600 images', why: 'Each source row becomes one image record. Two images carry labels that disagree, so a person decides.', review: ['label_conflict'] },
      { phase: 'Find candidates', actor: 'SSCD', did: 'searched for copies in', ref: '74,600 images', on: 'Kaggle', par: 'find', start: 120, end: 400,
        in: '74,600 images', out: '11,902 candidate pairs', why: 'Finds near-duplicates: crops, resizes and recompressed files of the same photo.' },
      { phase: 'Find candidates', actor: 'DINOv2', did: 'searched for look-alikes in', ref: '74,600 images', on: 'Kaggle', par: 'find', start: 120, end: 480,
        in: '74,600 images', out: '9,716 candidate pairs', why: 'Finds the same leaf shot from another angle, which a copy detector misses.' },
      { phase: 'Find candidates', actor: 'Linker', did: 'merged both lists into', ref: '18,240 pairs', on: 'local', start: 480, end: 490,
        in: '11,902 + 9,716 pairs', out: '18,240 unique pairs', why: 'A pair found by either model is kept. 3,378 pairs were found by both.' },
      { phase: 'Match', actor: 'XFeat', did: 'compared leaf details in', ref: '18,240 pairs', on: 'Kaggle', start: 490, end: 2950, chunks: 8,
        in: '18,240 pairs', out: '2,963 links', why: '160 matching points or more links a pair. 40 to 159 goes to a person. Below 40 the pair is dropped.', route: { rules: LINK, n: [15275, 2, 2, 2961] }, review: ['link_pair', 'quarantine'] },
      { phase: 'Group and split', actor: 'Linker', did: 'grouped linked photos into', ref: 'leaf groups', on: 'local', start: 2950, end: 3010,
        in: '2,963 links', out: '1,184 groups', why: 'Photos joined by any chain of links belong to the same leaf.' },
      { phase: 'Group and split', actor: 'Ledger', did: 'assigned splits to', ref: 'whole groups', on: 'Neon', start: 3010, end: 3022,
        in: '1,184 groups', out: '1,184 groups with a split', why: 'A group moves as a whole, so one leaf never sits in both TRAIN and TEST.', route: { rules: SPLIT, n: [1102, 82] } }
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
        2: ['ok', 'Found as look-alikes'],
        3: ['ok', 'Kept from one list'],
        4: ['person', '41 points, between 40 and 159: a person decides'],
        5: ['wait', 'Waits for the reviewer'],
        6: ['wait', 'Waits for the reviewer'] } }
    ] },

  { id: 'run_1209a', name: 'Translate and validate', state: 'SUCCESS', when: 'yesterday', by: 'reviewer-01', startAt: '09:10', head: 2442,
    steps: [
      { phase: 'Translate', actor: 'Pipeline', did: 'loaded', ref: '812 English pairs', on: 'local', start: 0, end: 12,
        in: 'Gold EN release', out: '812 pairs', why: 'Every pair arrives with its split already fixed. The batch fails here if one is missing.' },
      { phase: 'Translate', actor: 'Translator', did: 'translated with', ref: 'glossary v7', on: 'LLM API', start: 12, end: 852,
        in: '812 pairs', out: '812 translations', why: 'Disease names come from the glossary, not the model. 503 answers were reused from the cache (62%).', cached: '503 of 812' },
      { phase: 'Check', actor: 'Rules', did: 'checked text in', ref: '812 pairs', on: 'local', par: 'check', start: 852, end: 860,
        in: '812 pairs', out: '790 clean, 22 flagged', why: 'Step 5.1 flags a wrong diagnosis, changed numbers, leftover English or the wrong answer type.' },
      { phase: 'Check', actor: 'Judge A', did: 'voted on', ref: '812 pairs', on: 'LLM API', par: 'check', start: 852, end: 1700,
        in: '812 pairs', out: '774 yes, 38 no', why: 'Step 5.2 asks three different models separately, so one model’s blind spot is outvoted.' },
      { phase: 'Check', actor: 'Judge B', did: 'voted on', ref: '812 pairs', on: 'LLM API', par: 'check', start: 852, end: 1880,
        in: '812 pairs', out: '761 yes, 51 no', why: 'Step 5.2 asks three different models separately, so one model’s blind spot is outvoted.' },
      { phase: 'Check', actor: 'Judge C', did: 'voted on', ref: '812 pairs', on: 'LLM API', par: 'check', start: 852, end: 1620,
        in: '812 pairs', out: '769 yes, 43 no', why: 'Step 5.2 asks three different models separately, so one model’s blind spot is outvoted.' },
      { phase: 'Decide', actor: 'Jev', did: 'read image, text and votes for', ref: '812 pairs', on: 'LLM API', start: 1880, end: 2200,
        in: '812 pairs, rule flags, 3 votes each', out: '41 fixable, 37 to a person', why: 'Step 5.3 sees everything the earlier checks found. The image can raise a doubt but never pass a pair.' },
      { phase: 'Decide', actor: 'Decision', did: 'sorted', ref: '812 pairs', on: 'local', start: 2200, end: 2202,
        in: '812 pairs', out: '712 pass, 41 repair, 59 to a person', why: 'Step 6 applies rule flags first (22), then follows Jev (37 to a person, 41 to repair).', route: { rules: DECIDE, n: [22, 3, 34, 41, 0, 712] } },
      { phase: 'Repair once', actor: 'Translator', did: 'translated again', ref: '41 pairs', on: 'LLM API', start: 2202, end: 2300,
        in: '41 pairs with Jev’s notes', out: '41 new translations', why: 'A pair gets one retry. A second failure goes to a person instead of looping.' },
      { phase: 'Repair once', actor: 'Jev', did: 'reviewed again, after rules and judges,', ref: '41 pairs', on: 'LLM API', start: 2300, end: 2440,
        in: '41 new translations', out: '29 clear, 12 still failing', why: 'The repaired text goes through the same rules, judges and Jev as before.' },
      { phase: 'Repair once', actor: 'Decision', did: 'closed the batch with', ref: '741 passed', on: 'local', start: 2440, end: 2442,
        in: '41 pairs', out: '741 passed, 71 to a person', why: '712 + 29 repaired = 741 passed. 59 + 12 still failing = 71 for reviewers.', route: { rules: DECIDE, n: [4, 0, 1, 0, 7, 29] }, review: ['qa_validation'] }
    ],
    follow: [
      { id: 'pair_8f2c1b', kind: 'qa_validation', took: { 7: 3, 10: 0 }, path: {
        0: ['ok', 'Answer: “Early blight, caused by the fungus Alternaria.”'],
        1: ['ok', '“Bệnh cháy sớm, do nấm Alternaria gây ra.”'],
        2: ['ok', 'No rule flag'],
        3: ['ok', 'Yes: meaning matches'],
        4: ['repair', 'No: disease name is not the glossary term'],
        5: ['repair', 'No: disease name is not the glossary term'],
        6: ['repair', '“Bệnh cháy sớm” is not the glossary term: fixable'],
        7: ['repair', 'Sent to repair'],
        8: ['ok', '“Bệnh đốm vòng (leaf spot), do nấm Alternaria gây ra.”'],
        9: ['person', 'Rule 5.1: English “leaf spot” left in. Judges 2 of 3'],
        10: ['person', 'Retry used, so a person decides'] } },
      { id: 'pair_93d0e4', kind: 'qa_validation', took: { 7: 3, 10: 4 }, path: {
        0: ['ok', 'Answer: “No. It shows late blight lesions with pale green margins.”'],
        1: ['ok', '“Không. Lá có vết bệnh muộn với mép xanh nhạt.”'],
        2: ['ok', 'No rule flag'],
        3: ['repair', 'No: “bệnh muộn” reads as “late illness”'],
        4: ['ok', 'Yes: meaning is close enough'],
        5: ['repair', 'No: disease name is missing'],
        6: ['repair', '“vết bệnh muộn” is a word-for-word translation: fixable'],
        7: ['repair', 'Sent to repair'],
        8: ['ok', '“Không. Lá có vết mốc sương với viền xanh nhạt.”'],
        9: ['person', 'Judges 1 of 3: “viền” or “mép” for margin'],
        10: ['person', 'Retry used, so a person decides'] } },
      { id: 'pair_a17c55', kind: 'qa_validation', took: { 7: 1 }, path: {
        0: ['ok', 'Loaded without an image'],
        1: ['ok', '“Bệnh đốm nâu, do nấm Bipolaris oryzae gây ra.”'],
        2: ['ok', 'No rule flag'],
        6: ['person', 'Rule 5.3: no image to look at'],
        7: ['person', 'Missing image always goes to a person'] } }
    ] },

  { id: 'run_1208c', name: 'Repair and validate', state: 'FAILED', when: '2 days ago', by: 'reviewer-02', startAt: '16:40', head: 600,
    steps: [
      { phase: 'Repair', actor: 'Pipeline', did: 'loaded', ref: '64 pairs to repair', on: 'local', start: 0, end: 1,
        in: 'Pairs marked repair', out: '64 pairs', why: 'Only pairs with their one retry left are loaded.' },
      { phase: 'Repair', actor: 'Translator', did: 'translated again', ref: '64 pairs', on: 'LLM API', start: 1, end: 361,
        in: '64 pairs with Jev’s notes', out: '64 new translations', why: 'A pair gets one retry.' },
      { phase: 'Check', actor: 'Rules', did: 'checked text in', ref: '64 pairs', on: 'local', par: 'check', start: 361, end: 362,
        in: '64 pairs', out: '62 clean, 2 flagged', why: 'Step 5.1 flags a wrong diagnosis, changed numbers, leftover English or the wrong answer type.' },
      { phase: 'Check', actor: 'Judge A', did: 'voted on', ref: '64 pairs', on: 'LLM API', par: 'check', start: 361, end: 540,
        in: '64 pairs', out: '60 yes, 4 no', why: 'Three different models vote separately.' },
      { phase: 'Check', actor: 'Judge B', did: 'voted on', ref: '64 pairs', on: 'LLM API', par: 'check', start: 361, end: 735,
        fail: { at: 600, note: 'stopped at 41 of 64', error: 'The provider refused calls (HTTP 429) after 3 retries. Resume continues from pair 42; finished calls come from the cache.' },
        in: '64 pairs', out: '58 yes, 6 no', why: 'All three votes are required, so the run stops when one judge cannot finish.' },
      { phase: 'Check', actor: 'Judge C', did: 'voted on', ref: '64 pairs', on: 'LLM API', par: 'check', start: 361, end: 555,
        in: '64 pairs', out: '59 yes, 5 no', why: 'Three different models vote separately.' },
      { phase: 'Decide', actor: 'Jev', did: 'read image, text and votes for', ref: '64 pairs', on: 'LLM API', start: 735, end: 800,
        in: '64 pairs, 3 votes each', out: '51 clear, 8 still failing, 3 to a person, 2 flagged by rules', why: 'Jev needs all three votes before it starts.' },
      { phase: 'Decide', actor: 'Decision', did: 'sorted', ref: '64 pairs', on: 'local', start: 800, end: 802,
        in: '64 pairs', out: '51 pass, 13 to a person', why: 'Nothing goes back to repair: the retry is used.', route: { rules: DECIDE, n: [2, 0, 3, 0, 8, 51] } }
    ], follow: [] },

  { id: 'run_1208b', name: 'Dry run, 50 pairs', state: 'SUCCESS', when: '2 days ago', by: 'reviewer-02', startAt: '11:02', head: 182,
    steps: [
      { phase: 'Translate', actor: 'Translator', did: 'translated', ref: '50 pairs', on: 'LLM API', start: 0, end: 60,
        in: '50 pairs', out: '50 translations', why: 'A dry run uses the real config on a small sample.' },
      { phase: 'Check', actor: 'Rules', did: 'checked text in', ref: '50 pairs', on: 'local', par: 'check', start: 60, end: 61,
        in: '50 pairs', out: '49 clean, 1 flagged', why: 'Step 5.1 flags a wrong diagnosis, changed numbers, leftover English or the wrong answer type.' },
      { phase: 'Check', actor: 'Judge A', did: 'voted on', ref: '50 pairs', on: 'LLM API', par: 'check', start: 60, end: 120, in: '50 pairs', out: '45 yes, 5 no', why: 'Three different models vote separately.' },
      { phase: 'Check', actor: 'Judge B', did: 'voted on', ref: '50 pairs', on: 'LLM API', par: 'check', start: 60, end: 138, in: '50 pairs', out: '43 yes, 7 no', why: 'Three different models vote separately.' },
      { phase: 'Check', actor: 'Judge C', did: 'voted on', ref: '50 pairs', on: 'LLM API', par: 'check', start: 60, end: 112, in: '50 pairs', out: '44 yes, 6 no', why: 'Three different models vote separately.' },
      { phase: 'Decide', actor: 'Jev', did: 'read image, text and votes for', ref: '50 pairs', on: 'LLM API', start: 138, end: 180, in: '50 pairs, 3 votes each', out: '7 fixable, 2 to a person, 1 flagged by rules', why: 'Jev sees the image, both texts and the votes.' },
      { phase: 'Decide', actor: 'Decision', did: 'sorted', ref: '50 pairs', on: 'local', start: 180, end: 182, in: '50 pairs', out: '40 pass, 7 repair, 3 to a person', why: 'A dry run stops here, so nothing is repaired or released.', route: { rules: DECIDE, n: [1, 0, 2, 7, 0, 40] } }
    ], follow: [] }
];
