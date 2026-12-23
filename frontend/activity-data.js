// Activity, newest first. One entry is one change to the dataset, a run or the glossary; record() in app.js adds to it.
//   by    a reviewer, or the pipeline step that made the change (same names as in runs-data.js)
//   did   reads as a sentence with `by` and `on`
//   from, to   the value before and after; `why` is the rule or the reason given
// Model calls that change nothing stay in MLflow and are not listed here.
const ACTIVITY = [];
