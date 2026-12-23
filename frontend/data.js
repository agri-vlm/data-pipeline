// What the screens show. The lists stay empty until the backend has endpoints that fill them; no sample values here.
// UI copy is English; the dataset content under review is Vietnamese.

const REVIEWER = 'reviewer';   // the backend has no user accounts

// Crops and diseases (crop -> diseases) come from the glossary, so they stay empty too.
const LABEL_SCHEMA = {
  name: 'ImageRecord.labels',
  version: '',    // set when the backend sends a schema
  glossary: '',
  fields: [
    { key: 'crop', label: 'Crop', type: 'enum', required: true, options: [], help: 'Glossary label' },
    { key: 'disease', label: 'Disease', type: 'enum', required: true, dependsOn: 'crop', optionsBy: {}, help: 'unknown is ignored in conflict checks' },
    { key: 'capture_setting', label: 'Capture', type: 'enum', required: true, options: ['lab', 'field', 'unknown'], help: 'Decides the field test slice' },
    { key: 'acquisition', label: 'Acquisition', type: 'enum', required: false, options: ['', 'web', 'field_survey', 'lab_capture'], help: 'Optional' },
    { key: 'group_key', label: 'group_key', type: 'readonly' },
    { key: 'license', label: 'license', type: 'readonly' }
  ]
};

// Review work
const QUEUE = [];         // { p, kind, id, why, run, age }, plus the evidence each review screen reads
const RELABEL = [];       // { id, why, from, current, sources, suggest }
const QA = {};            // pair_id -> { img, label, judge, qEn, aEn, qVi, aVi, before, flagged, reasons }
const GROUPS = [];        // { id, split, method, images: [{ id, src, split, how }] }
const AUDIT = [];         // { id, a, b, sa, sb, rot }

// Sources
const SOURCES = [];       // { name, images, pairs, license, err, status }
const SOURCE_ROWS = [];   // { row, raw, q, label, flag, run }
const CLASSES = [];       // { crop, disease, field, lab, expert: [field, lab], batch: counts in the order of OUTCOMES }
const QUESTION_TYPES = [];   // [label, pairs in the batch, then pairs in each of SOURCES]
const OUTCOMES = [['Passed', '--s-pass'], ['Accepted', '--s-accepted'], ['Pending', '--s-pending'], ['Rejected', '--s-rejected']];

// Glossary
const GLOSSARY = [];      // { key, en, vi, alias }
const UNSEEN = [];        // { term, n, src }

// Batches. Gate wording follows docs/architecture/pipeline-overview.md.
const GATE_BATCH = null;  // the batch that the gate results below belong to
const GATES = [
  { id: '7.1', name: 'Every EN pair has a final outcome', detail: '', state: 'NOT RUN', go: 'queue' },
  { id: '7.2', name: 'Aliases do not leak answers', detail: '', state: 'NOT RUN' },
  { id: '7.3', name: 'One EN answer, one translation', detail: '', state: 'NOT RUN' },
  { id: '7.4', name: 'EN ↔ VI templates one-to-one', detail: '', state: 'NOT RUN' },
  { id: '7.5', name: 'Text-only model: VI no easier than EN', detail: '', state: 'NOT RUN' },
  { id: '7.6', name: 'Human-audited error rate', detail: '', state: 'NOT RUN', go: 'qa_validation' },
  { id: '7.7', name: 'Answers need the image', detail: '', state: 'NOT RUN' },
  { id: '7.8', name: 'No leaf in two splits', detail: '', state: 'NOT RUN', go: 'audit' }
];
const ALIAS_LEAKS = [];   // [question type, TRAIN, VAL, TEST]
const QUALITY = [];       // [measure, value]
