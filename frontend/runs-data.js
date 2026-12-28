// The development server uses a separate API. A reverse proxy serves both on the same origin.
const SERVER = location.port === '5173' ? 'http://127.0.0.1:8000' : location.origin;
const API = '/api/v1';

const HUE = { Translator: 'teal', 'Judge A': 'violet', 'Judge B': 'violet', 'Judge C': 'violet', Jev: 'pink', SSCD: 'teal', DINOv2: 'violet', XFeat: 'pink' };
const hueOf = (step) => HUE[step.actor] || 'blue';
const RUNS = [];   // newest first; empty until the backend lists runs
