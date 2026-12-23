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
  { p: 'P0', kind: 'quarantine', id: 'img_5521', why: 'Links TRAIN and TEST in grp_0412', run: 'run_1210b', age: 26 },
  { p: 'P1', kind: 'qa_validation', id: 'pair_8f2c1b', why: 'Rule 5.1: English left in answer · Jev ESCALATE', run: 'run_1209a', age: 3 },
  { p: 'P1', kind: 'link_pair', id: 'img_2204 ↔ img_7810', why: '41 matches · TRAIN / VAL', run: 'run_1210b', age: 5 },
  { p: 'P1', kind: 'qa_validation', id: 'pair_93d0e4', why: 'Still failing after 1 REPAIR · judge 1/3', run: 'run_1209a', age: 2 },
  { p: 'P2', kind: 'label_conflict', id: 'img_3310', why: 'early_blight vs target_spot', run: 'run_1210b', age: 30 },
  { p: 'P2', kind: 'link_pair', id: 'img_0098 ↔ img_4471', why: '57 matches · TRAIN', run: 'run_1210b', age: 6 },
  { p: 'P2', kind: 'qa_validation', id: 'pair_a17c55', why: 'No image · rule 5.3', run: 'run_1209a', age: 1 },
  { p: 'P2', kind: 'label_conflict', id: 'img_6012', why: 'healthy vs powdery mildew', run: 'run_1210b', age: 28 }
];

const SOURCES = [
  { name: 'FieldLeafVQA', images: 21480, pairs: 98400, license: 'CC BY 4.0', err: 0.4, crops: 21, diseases: 64, split: [70, 20, 10], status: 'INGESTED' },
  { name: 'LabLeafVQA', images: 47250, pairs: 161300, license: 'CC BY-SA 4.0', err: 1.8, crops: 14, diseases: 38, split: [71, 19, 10], status: 'INGESTED' },
  { name: 'ExpertLeafVQA', images: 5870, pairs: 15900, license: 'CC BY-NC 4.0', err: 3.6, crops: 9, diseases: 27, split: [69, 21, 10], status: 'NEEDS REVIEW' }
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

const SERVICES = [
  { name: 'Pipeline API', detail: 'FastAPI · p95 120 ms', state: 'UP', icon: 'ph-plugs-connected' },
  { name: 'Review queue + ledger', detail: 'Neon Postgres · 38 ms', state: 'UP', icon: 'ph-database', to: 'queue' },
  { name: 'LLM provider', detail: '4% HTTP 429', state: 'DEGRADED', icon: 'ph-robot' },
  { name: 'Inference cache', detail: 'disk · 81% hit', state: 'UP', icon: 'ph-lightning', to: 'dryrun' },
  { name: 'Kaggle GPU', detail: 'SSCD · DINOv2 · XFeat', state: 'RUNNING', icon: 'ph-cpu' },
  { name: 'MLflow', detail: 'Databricks · last OK 14:02', state: 'DOWN', icon: 'ph-chart-line-up' }
];

const GROUP = {
  id: 'grp_0412', split: 'TRAIN', method: 'hash + SSCD + reviewer',
  images: [
    { id: 'img_2204', src: 'LabLeafVQA', split: 'TRAIN', how: 'SSCD · 212 matches' },
    { id: 'img_2205', src: 'LabLeafVQA', split: 'TRAIN', how: 'same hash' },
    { id: 'img_0098', src: 'FieldLeafVQA', split: 'TRAIN', how: 'XFeat · 188 matches' },
    { id: 'img_4471', src: 'FieldLeafVQA', split: 'TRAIN', how: 'reviewer · same leaf' },
    { id: 'img_5521', src: 'ExpertLeafVQA', split: 'HELD', how: 'held · links to TEST' }
  ]
};

// Gate wording follows docs/architecture/pipeline-overview.md; states are sample values.
const GATES = [
  { id: '7.1', name: 'Every EN pair has a final outcome', detail: '9 PENDING of 812', state: 'FAIL', go: 'queue' },
  { id: '7.2', name: 'Aliases do not leak answers', detail: 'Phase 2', state: 'NOT RUN' },
  { id: '7.3', name: 'One EN answer, one translation', detail: 'PASS + ACCEPTED pairs', state: 'PASS' },
  { id: '7.4', name: 'EN ↔ VI templates one-to-one', detail: 'Warning only', state: 'NOT RUN' },
  { id: '7.5', name: 'Text-only model: VI no easier than EN', detail: 'Phase 2', state: 'NOT RUN' },
  { id: '7.6', name: 'Human-audited error rate', detail: '118 / 200 · Wilson 95%', state: 'IN PROGRESS', go: 'qa_validation' },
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
    reasons: [['5.1', 'English “leaf spot” left in answer'], ['Jev', 'ESCALATE · term differs from glossary']] },
  pair_93d0e4: { img: 'img_7702', label: 'potato · late_blight', judge: '1/3',
    qEn: 'Is this potato leaf healthy?', aEn: 'No. It shows late blight lesions with pale green margins.',
    qVi: 'Lá khoai tây này có khoẻ không?', aVi: 'Không. Lá có vết mốc sương với viền xanh nhạt.',
    before: 'Không. Lá có vết bệnh muộn với mép xanh nhạt.',
    reasons: [['5.2', 'Judge 1/3: “viền” vs “mép”'], ['REPAIR', '1 repair, still failing']] },
  pair_a17c55: { img: null, label: 'rice · brown_spot', judge: '—',
    qEn: 'What causes the brown spots on this rice leaf?', aEn: 'Brown spot, caused by Bipolaris oryzae.',
    qVi: 'Điều gì gây ra các đốm nâu trên lá lúa này?', aVi: 'Bệnh đốm nâu, do nấm Bipolaris oryzae gây ra.',
    before: null,
    reasons: [['5.3', 'Image required · sent to HUMAN']] }
};
