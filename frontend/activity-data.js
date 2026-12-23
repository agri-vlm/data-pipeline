// Sample activity, newest first. One entry is one change to the dataset, a run or the glossary.
//   by    a reviewer, or the pipeline step that made the change (same names as in runs-data.js)
//   did   reads as a sentence with `by` and `on`
//   from, to   the value before and after; `why` is the rule or the reason given
// Model calls that change nothing stay in MLflow and are not listed here.
const ACTIVITY = [
  { day: 'Today', t: '13:52', by: 'Pipeline', did: 'finished', on: 'run_1210b', run: 'run_1210b', from: 'RUNNING', to: 'SUCCESS', why: '' },
  { day: 'Today', t: '13:28', by: 'XFeat', did: 'held', on: 'img_5521', run: 'run_1210b', from: 'No split', to: 'HELD', why: '212 points to img_2204 (TRAIN) and 164 to img_8807 (TEST), so it joins two splits.' },
  { day: 'Today', t: '13:22', by: 'XFeat', did: 'sent to review', on: 'img_2204 ↔ img_7810', run: 'run_1210b', from: 'Candidate pair', to: 'In review', why: '41 matching points, between 40 and 159.' },
  { day: 'Today', t: '13:02', by: 'reviewer-02', did: 'started', on: 'run_1210b', run: 'run_1210b', from: '', to: 'RUNNING', why: '' },
  { day: 'Yesterday', t: '09:50', by: 'Decision', did: 'sent to review', on: 'pair_93d0e4', run: 'run_1209b', from: 'REPAIR', to: 'In review', why: 'The repair failed. Judges 1 of 3.' },
  { day: 'Yesterday', t: '09:50', by: 'Decision', did: 'sent to review', on: 'pair_8f2c1b', run: 'run_1209b', from: 'REPAIR', to: 'In review', why: 'Rule 5.1: English “leaf spot” left in the answer.' },
  { day: 'Yesterday', t: '09:48', by: 'Translator', did: 'rewrote the answer of', on: 'pair_93d0e4', run: 'run_1209b', from: 'Không. Lá có vết bệnh muộn với mép xanh nhạt.', to: 'Không. Lá có vết mốc sương với viền xanh nhạt.', why: 'Jev: “vết bệnh muộn” is a word-for-word translation.' },
  { day: 'Yesterday', t: '09:48', by: 'Translator', did: 'rewrote the answer of', on: 'pair_8f2c1b', run: 'run_1209b', from: 'Bệnh cháy sớm, do nấm Alternaria gây ra.', to: 'Bệnh đốm vòng (leaf spot), do nấm Alternaria gây ra.', why: 'Jev: “Bệnh cháy sớm” is not the glossary term.' },
  { day: 'Yesterday', t: '09:46', by: 'Decision', did: 'sent to review', on: 'pair_a17c55', run: 'run_1209b', from: 'Checked', to: 'In review', why: 'Rule 5.3: no image to look at.' },
  { day: 'Yesterday', t: '09:46', by: 'Decision', did: 'sent to repair', on: 'pair_93d0e4', run: 'run_1209b', from: 'Checked', to: 'REPAIR', why: 'Jev says a repair is possible.' },
  { day: 'Yesterday', t: '09:46', by: 'Decision', did: 'sent to repair', on: 'pair_8f2c1b', run: 'run_1209b', from: 'Checked', to: 'REPAIR', why: 'Jev says a repair is possible.' },
  { day: 'Yesterday', t: '09:24', by: 'Pipeline', did: 'started', on: 'run_1209b', run: 'run_1209b', from: '', to: 'RUNNING', why: '' },
  { day: 'Yesterday', t: '09:24', by: 'Pipeline', did: 'finished', on: 'run_1209a', run: 'run_1209a', from: 'RUNNING', to: 'SUCCESS', why: '' },
  { day: 'Yesterday', t: '09:10', by: 'reviewer-01', did: 'started', on: 'run_1209a', run: 'run_1209a', from: '', to: 'RUNNING', why: '' },
  { day: '2 days ago', t: '16:50', by: 'Judge B', did: 'stopped', on: 'run_1208d', run: 'run_1208d', from: 'RUNNING', to: 'FAILED', why: 'The provider refused the calls (HTTP 429) after 3 retries.' },
  { day: '2 days ago', t: '16:46', by: 'Pipeline', did: 'started', on: 'run_1208d', run: 'run_1208d', from: '', to: 'RUNNING', why: '' },
  { day: '2 days ago', t: '16:46', by: 'Pipeline', did: 'finished', on: 'run_1208c', run: 'run_1208c', from: 'RUNNING', to: 'SUCCESS', why: '' },
  { day: '2 days ago', t: '16:40', by: 'reviewer-02', did: 'started', on: 'run_1208c', run: 'run_1208c', from: '', to: 'RUNNING', why: '' },
  { day: 'Earlier', t: '12-02', by: 'reviewer-01', did: 'saved', on: 'glossary', from: 'v6', to: 'v7', why: '+ tomato.leaf_mold' },
  { day: 'Earlier', t: '11-25', by: 'reviewer-02', did: 'saved', on: 'glossary', from: 'v5', to: 'v6', why: '~ tomato.late_blight' }
].map((e, i, all) => ({ ...e, seq: all.length - i }));
