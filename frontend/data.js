// Sample data for the prototype. Numbers show layout only; they are not pipeline output.
// UI copy is English; Vietnamese strings below are dataset content under review.

const LABEL_SCHEMA = {
  name: 'ImageRecord.labels',
  version: 'v3',
  glossary: 'glossary v7',
  fields: [
    { key: 'crop', label: 'Crop', type: 'enum', required: true, options: ['tomato', 'potato', 'rice', 'bottle_gourd', 'cucurbit'], help: 'Glossary label' },
    { key: 'disease', label: 'Disease', type: 'enum', required: true, dependsOn: 'crop',
      optionsBy: {
        tomato: ['healthy', 'early_blight', 'late_blight', 'target_spot', 'leaf_mold', 'unknown'],
        potato: ['healthy', 'early_blight', 'late_blight', 'unknown'],
        rice: ['healthy', 'brown_spot', 'leaf_blast', 'unknown'],
        bottle_gourd: ['healthy', 'downy_mildew', 'unknown'],
        cucurbit: ['healthy', 'powdery_mildew', 'downy_mildew', 'unknown']
      }, help: 'unknown is ignored in conflict checks' },
    { key: 'capture_setting', label: 'Capture', type: 'enum', required: true, options: ['lab', 'field', 'unknown'], help: 'Decides the field test slice' },
    { key: 'acquisition', label: 'Acquisition', type: 'enum', required: false, options: ['', 'web', 'field_survey', 'lab_capture'], help: 'Optional' },
    { key: 'group_key', label: 'group_key', type: 'readonly' },
    { key: 'license', label: 'license', type: 'readonly' }
  ]
};

const RELABEL = [
  { id: 'img_3310', why: 'label_conflict', from: 'Sources disagree on disease',
    current: { crop: 'tomato', disease: 'early_blight', capture_setting: 'lab', acquisition: 'web', group_key: 'leaf_0412', license: 'CC BY 4.0' },
    sources: [['LabLeafVQA', 'tomato · early_blight'], ['ExpertLeafVQA', 'tomato · target_spot']],
    suggest: { disease: 'target_spot', note: 'Most specific; ringed round lesions' } },
  { id: 'img_6012', why: 'label_conflict', from: 'Label says healthy, source answer says powdery mildew',
    current: { crop: 'cucurbit', disease: 'healthy', capture_setting: 'field', acquisition: '', group_key: 'none', license: 'CC BY-NC 4.0' },
    sources: [['FieldLeafVQA', 'cucurbit · healthy'], ['Source answer', 'Powdery mildew']],
    suggest: { disease: 'powdery_mildew', note: 'White powder on leaf surface' } },
  { id: 'img_1187', why: 'unknown', from: 'No disease in source',
    current: { crop: 'rice', disease: 'unknown', capture_setting: 'field', acquisition: 'field_survey', group_key: 'plot_17_leaf_3', license: 'CC BY 4.0' },
    sources: [['ExpertLeafVQA', 'rice · unknown']], suggest: null },
  { id: 'img_9020', why: 'human_flag', from: 'Flagged in translation review: field photo',
    current: { crop: 'potato', disease: 'late_blight', capture_setting: 'lab', acquisition: 'web', group_key: 'none', license: 'CC BY 4.0' },
    sources: [['LabLeafVQA', 'potato · late_blight']], suggest: { capture_setting: 'field', note: 'Soil background, daylight' } }
];

const QUEUE = [
  { p: 'P0', kind: 'quarantine', id: 'img_5521', why: 'Matches TRAIN and TEST', run: 'run_1210b', age: 26 },
  { p: 'P1', kind: 'qa_validation', id: 'pair_8f2c1b', why: 'Rule 5.1: English words in the answer', run: 'run_1209b', age: 3 },
  { p: 'P1', kind: 'link_pair', id: 'img_2204 ↔ img_7810', why: '41 matches, TRAIN and VAL', run: 'run_1210b', age: 5 },
  { p: 'P1', kind: 'qa_validation', id: 'pair_93d0e4', why: 'The repair failed. Judges 1 of 3', run: 'run_1209b', age: 2 },
  { p: 'P2', kind: 'label_conflict', id: 'img_3310', why: 'early_blight vs target_spot', run: 'run_1210b', age: 30 },
  { p: 'P2', kind: 'link_pair', id: 'img_0098 ↔ img_4471', why: '57 matches, TRAIN', run: 'run_1210b', age: 6 },
  { p: 'P2', kind: 'qa_validation', id: 'pair_a17c55', why: 'Rule 5.3: no image', run: 'run_1209b', age: 1 },
  { p: 'P2', kind: 'label_conflict', id: 'img_6012', why: 'healthy vs powdery mildew', run: 'run_1210b', age: 28 }
];

const SOURCES = [
  { name: 'FieldLeafVQA', images: 21480, pairs: 98400, license: 'CC BY 4.0', err: 0.4, status: 'INGESTED' },
  { name: 'LabLeafVQA', images: 47250, pairs: 161300, license: 'CC BY-SA 4.0', err: 1.8, status: 'INGESTED' },
  { name: 'ExpertLeafVQA', images: 5870, pairs: 15900, license: 'CC BY-NC 4.0', err: 3.6, status: 'NEEDS REVIEW' }
];

// The file that Add source reads: [crop, disease, place, images] as another team wrote them, with two questions per image.
const SAMPLE_FILE = [
  ['Tomato', 'Early Blight', 'field', 84], ['tomato', 'healthy', 'field', 120], ['Tomato', 'Late blight', 'field', 61],
  ['Tomato', 'Alternaria leaf spot', 'field', 31], ['Tomato', 'Septoria leaf spot', 'field', 47], ['Tomato', '', 'field', 9],
  ['Potato', 'Late Blight', 'greenhouse', 38], ['Potato', 'Healthy', 'greenhouse', 52], ['Rice', 'Leaf Blast', 'field', 73],
  ['Rice', 'brown spot', 'field', 66], ['Cucumber', 'Powdery mildew', 'greenhouse', 44]
].flatMap(([plant, condition, place, n], k) => Array.from({ length: n }, (_, i) => {
  // Every 30th image is a byte copy of the one before it, and every 40th answer is empty.
  const file = `IMG_${k + 1}${String(i).padStart(3, '0')}.jpg`, hash = `md5:${k + 1}f${String(i && i % 30 === 0 ? i - 1 : i).padStart(4, '0')}`;
  const row = { file, plant, condition, place, leaf_no: i % 5 !== 4 ? `L${k + 1}-${Math.floor(i / 3)}` : '', hash };
  return [{ ...row, question: 'What disease is shown on this leaf?', answer: i % 40 === 39 ? '' : condition || 'Not sure' },
    { ...row, question: 'Is this leaf healthy?', answer: !condition ? 'Not sure' : /healthy/i.test(condition) ? 'Yes' : 'No' }];
}).flat());

// Images per class. Each source total matches SOURCES. FieldLeafVQA (`field`) is all field photos and
// LabLeafVQA (`lab`) all lab photos; ExpertLeafVQA mixes both, as [field, lab].
// `batch` is the translated pairs of batch_2026-12, in the order of OUTCOMES.
const CLASSES = [
  { crop: 'tomato', disease: 'healthy', field: 3120, lab: 9120, expert: [250, 170], batch: [131, 1, 0, 0] },
  { crop: 'tomato', disease: 'early_blight', field: 1480, lab: 6240, expert: [300, 210], batch: [84, 6, 1, 8] },
  { crop: 'tomato', disease: 'late_blight', field: 1910, lab: 8130, expert: [280, 200], batch: [108, 4, 0, 4] },
  { crop: 'tomato', disease: 'target_spot', field: 0, lab: 4810, expert: [0, 390], batch: [50, 4, 0, 4] },
  { crop: 'tomato', disease: 'leaf_mold', field: 0, lab: 3260, expert: [0, 210], batch: [34, 2, 0, 2] },
  { crop: 'tomato', disease: 'unknown', field: 130, lab: 0, expert: [60, 0], batch: [0, 0, 0, 0] },
  { crop: 'potato', disease: 'healthy', field: 640, lab: 1140, expert: [110, 70], batch: [21, 0, 0, 0] },
  { crop: 'potato', disease: 'early_blight', field: 720, lab: 5060, expert: [150, 110], batch: [62, 2, 0, 2] },
  { crop: 'potato', disease: 'late_blight', field: 1160, lab: 4980, expert: [210, 130], batch: [66, 4, 1, 3] },
  { crop: 'potato', disease: 'unknown', field: 40, lab: 0, expert: [20, 0], batch: [0, 0, 0, 0] },
  { crop: 'rice', disease: 'healthy', field: 2840, lab: 620, expert: [300, 160], batch: [42, 0, 0, 0] },
  { crop: 'rice', disease: 'brown_spot', field: 2310, lab: 540, expert: [480, 210], batch: [35, 3, 1, 3] },
  { crop: 'rice', disease: 'leaf_blast', field: 2960, lab: 480, expert: [420, 190], batch: [40, 3, 0, 2] },
  { crop: 'rice', disease: 'unknown', field: 420, lab: 0, expert: [240, 0], batch: [0, 0, 0, 0] },
  { crop: 'bottle_gourd', disease: 'healthy', field: 310, lab: 210, expert: [60, 30], batch: [7, 0, 0, 0] },
  { crop: 'bottle_gourd', disease: 'downy_mildew', field: 64, lab: 0, expert: [22, 0], batch: [1, 1, 0, 1] },
  { crop: 'bottle_gourd', disease: 'unknown', field: 0, lab: 0, expert: [8, 0], batch: [0, 0, 0, 0] },
  { crop: 'cucurbit', disease: 'healthy', field: 1150, lab: 980, expert: [170, 100], batch: [26, 0, 0, 0] },
  { crop: 'cucurbit', disease: 'powdery_mildew', field: 1290, lab: 1680, expert: [240, 140], batch: [25, 4, 0, 2] },
  { crop: 'cucurbit', disease: 'downy_mildew', field: 880, lab: 0, expert: [150, 40], batch: [9, 2, 0, 1] },
  { crop: 'cucurbit', disease: 'unknown', field: 56, lab: 0, expert: [40, 0], batch: [0, 0, 0, 0] }
];
const OUTCOMES = [['Passed', '--s-pass'], ['Accepted', '--s-accepted'], ['Pending', '--s-pending'], ['Rejected', '--s-rejected']];
// Pairs per question type: the batch, then each of SOURCES.
const QUESTION_TYPES = [
  ['Diagnosis', 360, 41900, 74200, 5300],
  ['Health status', 288, 37300, 56700, 4200],
  ['Symptom', 164, 19200, 30400, 6400]
];

const SOURCE_ROWS = [
  { row: 18, raw: 'Bottle Gourd · healthy · health_status', q: 'Is this leaf healthy or diseased?', label: 'bottle_gourd · healthy', flag: '' },
  { row: 19, raw: 'Tomato · Target Spot · diagnosis', q: 'What disease is shown on this leaf?', label: 'tomato · target_spot', flag: '' },
  { row: 20, raw: 'Rice · (empty) · diagnosis', q: 'What disease affects this rice leaf?', label: 'rice · unknown', flag: 'UNKNOWN' },
  { row: 21, raw: 'Cucurbit · Healthy · diagnosis', q: 'Which disease is visible?', label: 'cucurbit · healthy', flag: 'CONFLICT' },
  { row: 22, raw: 'Potato · Late blight · (empty)', q: '', label: 'potato · late_blight', flag: 'EMPTY Q/A' },
  { row: 23, raw: 'Tomato · Leaf Mold · symptom', q: 'Describe the symptoms on this leaf.', label: 'tomato · leaf_mold', flag: '' }
];

const GLOSSARY = [
  { key: 'tomato.early_blight', en: 'Early blight', vi: 'Bệnh đốm vòng', alias: 'Alternaria leaf spot' },
  { key: 'tomato.target_spot', en: 'Target spot', vi: 'Bệnh đốm mục tiêu', alias: 'Corynespora leaf spot' },
  { key: 'tomato.late_blight', en: 'Late blight', vi: 'Bệnh mốc sương', alias: 'Phytophthora blight' },
  { key: 'tomato.leaf_mold', en: 'Leaf mold', vi: 'Bệnh mốc lá', alias: '' },
  { key: 'cucurbit.powdery_mildew', en: 'Powdery mildew', vi: 'Bệnh phấn trắng', alias: 'white mold' },
  { key: 'rice.brown_spot', en: 'Brown spot', vi: 'Bệnh đốm nâu', alias: 'Helminthosporium' },
  { key: 'bottle_gourd.healthy', en: 'Healthy', vi: 'Khoẻ mạnh', alias: '' }
];

const UNSEEN = [
  { term: 'leaf spot', n: 14, src: 'ExpertLeafVQA' },
  { term: 'sooty mold', n: 6, src: 'FieldLeafVQA' },
  { term: 'downy mildew', n: 3, src: 'LabLeafVQA' }
];

// `ms` is the time of the last answer. A check stops at SERVICE_TIMEOUT, so one silent service cannot hold up the page.
const SERVICE_TIMEOUT = 3000;
const SERVICES = [
  { name: 'Pipeline API', state: 'HEALTHY', ms: 120 },
  { name: 'Postgres', state: 'HEALTHY', ms: 38 },
  { name: 'Inference cache', state: 'HEALTHY', ms: 6 },
  { name: 'Kaggle GPU', state: 'HEALTHY', ms: 640 },
  { name: 'LLM provider', state: 'DEGRADED', ms: 2400, note: '4% errors' },
  { name: 'MLflow', state: 'DOWN', ms: SERVICE_TIMEOUT }
];

const GROUP = {
  id: 'grp_0412', split: 'TRAIN', method: 'hash + SSCD + reviewer',
  images: [
    { id: 'img_2204', src: 'LabLeafVQA', split: 'TRAIN', how: 'SSCD, 212 matches' },
    { id: 'img_2205', src: 'LabLeafVQA', split: 'TRAIN', how: 'same hash' },
    { id: 'img_0098', src: 'FieldLeafVQA', split: 'TRAIN', how: 'XFeat, 188 matches' },
    { id: 'img_4471', src: 'FieldLeafVQA', split: 'TRAIN', how: 'reviewer, same leaf' },
    { id: 'img_5521', src: 'ExpertLeafVQA', split: 'HELD', how: 'linked to TEST' }
  ]
};

// Gate wording follows docs/architecture/pipeline-overview.md; states are sample values.
const GATES = [
  { id: '7.1', name: 'Every EN pair has a final outcome', detail: '', state: '', go: 'queue' },
  { id: '7.2', name: 'Aliases do not leak answers', detail: 'Phase 2', state: 'NOT RUN' },
  { id: '7.3', name: 'One EN answer, one translation', detail: 'Passed and accepted pairs', state: 'PASS' },
  { id: '7.4', name: 'EN ↔ VI templates one-to-one', detail: 'Warning only', state: 'NOT RUN' },
  { id: '7.5', name: 'Text-only model: VI no easier than EN', detail: 'Phase 2', state: 'NOT RUN' },
  { id: '7.6', name: 'Human-audited error rate', detail: '118 / 200 pairs checked, 9 errors', state: 'IN PROGRESS', go: 'qa_validation' },
  { id: '7.7', name: 'Answers need the image', detail: 'Phase 2', state: 'NOT RUN' },
  { id: '7.8', name: 'No leaf in two splits', detail: 'Blind audit', state: 'IN PROGRESS', go: 'audit' }
];

const AUDIT = [
  { id: 'audit_01', a: 'img_2290', b: 'img_8121', sa: 'TRAIN', sb: 'TEST', rot: 14 },
  { id: 'audit_02', a: 'img_0412', b: 'img_6650', sa: 'TRAIN', sb: 'VAL', rot: -8 },
  { id: 'audit_03', a: 'img_1733', b: 'img_9902', sa: 'VAL', sb: 'TEST', rot: 22 },
  { id: 'audit_04', a: 'img_3021', b: 'img_5100', sa: 'TRAIN', sb: 'TEST', rot: 0 }
];

// Translation review samples keyed by pair_id.
const QA = {
  pair_8f2c1b: { img: 'img_4410', label: 'tomato · early_blight', judge: '2/3',
    qEn: 'What disease is shown on this tomato leaf?', aEn: 'Early blight, caused by the fungus Alternaria.',
    qVi: 'Lá cà chua này bị bệnh gì?', aVi: 'Bệnh đốm vòng (leaf spot), do nấm Alternaria gây ra.',
    before: 'Bệnh cháy sớm, do nấm Alternaria gây ra.',
    reasons: [['5.1', 'The answer has the English words “leaf spot”'], ['Jev', 'The term is not in the glossary']] },
  pair_93d0e4: { img: 'img_7702', label: 'potato · late_blight', judge: '1/3',
    qEn: 'Is this potato leaf healthy?', aEn: 'No. It shows late blight lesions with pale green margins.',
    qVi: 'Lá khoai tây này có khoẻ không?', aVi: 'Không. Lá có vết mốc sương với viền xanh nhạt.',
    before: 'Không. Lá có vết bệnh muộn với mép xanh nhạt.',
    reasons: [['5.2', 'Judges 1 of 3: “viền” or “mép”'], ['REPAIR', 'The repair failed']] },
  pair_a17c55: { img: null, label: 'rice · brown_spot', judge: '—',
    qEn: 'What causes the brown spots on this rice leaf?', aEn: 'Brown spot, caused by Bipolaris oryzae.',
    qVi: 'Điều gì gây ra các đốm nâu trên lá lúa này?', aVi: 'Bệnh đốm nâu, do nấm Bipolaris oryzae gây ra.',
    before: null,
    reasons: [['5.3', 'No image, so a reviewer decides']] }
};
