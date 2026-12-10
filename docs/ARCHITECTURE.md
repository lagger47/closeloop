# Architecture

```
            ┌────────────── web/ (vanilla JS, SVG charts) ──────────────┐
            │ command centre · tabs per report type · chat · memo · ⌘K │
            └──────────────────────────┬───────────────────────────────┘
                                       │ JSON
┌──────────────────────────────── api.py (FastAPI) ────────────────────────────────┐
│ upload → detect kind → ingest → store            report → engine | subledger      │
│ template learn/calibrate/render                  ask / memo → assistant (+ llm)   │
└───────┬──────────────┬──────────────┬──────────────┬──────────────┬──────────────┘
   ingest.py      subledger.py     engine.py      template.py    assistant.py ─ llm.py
   mapping.py     (AR / AP)        checks.py      formulas.py    (offline intents,   (HF router /
                                   narrative.py                   grounding guard)    local model)
                          store.py (SQLite, WAL) · export.py (Excel / HTML)
```

## Data flow

1. **Ingest.** `ingest.read_table` finds the header row, guesses the delimiter, maps column aliases and parses amounts (parentheses, CR/DR, currency symbols) and periods (many formats, including the filename). Ledger lines are normalised to `period, account_code, account_name, department, amount, budget`. `subledger.detect_kind` routes invoice or bill registers to `ingest_docs` instead.
2. **Store.** Each workspace keeps lines or docs per period. Re-uploading a month replaces it. Notes, checklist state, mapping overrides, custom KPIs, the learned template and an audit log are stored next to the data.
3. **Report.** For ledgers, `engine.build_report` detects the sign convention, converts YTD to monthly, maps accounts (`mapping.classify`: rules first, then code ranges, then manual overrides), and computes metrics for current, prior, budget, YTD and trend. It then runs flux (with automatic materiality), robust z-score anomalies, the EBITDA bridge, the forecast, `checks.run_checks`, the checklist and the score. `narrative.generate` writes the commentary. For AR/AP, `subledger.build_subledger_report` produces aging, DSO/DPO, risk scores, the forecast, the allowance and duplicates.
4. **Template.** `template.learn` assigns column roles and binds each label to a metric, account or formula (synonyms, token-sort and fuzzy match). `calibrate` compares against the report for the template's own month to learn scale and per-row sign, then records the reconciliation rate. `render` fills any month and `to_excel` writes it back in the original layout.
5. **Assistant.** `answer_offline` maps a question to an intent and returns text plus chart/table specs. With a provider configured, the model only rephrases the facts it is given, and `verify_numbers` rejects any figure that is not in those facts.

## Design choices

- **Deterministic first, AI second.** Finance users need every number to trace back to its source, so the LLM is never the source of a figure.
- **The report is stateless and the workspace holds the state.** Reports are rebuilt on request from stored lines (milliseconds at mid-market sizes), so mapping or settings changes apply to every month immediately.
- **No frontend build.** One HTML file, one CSS file and one JS file, served by the API. Easy to audit and to deploy.
