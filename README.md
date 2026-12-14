# BillGuard

**A read-only agent for subscription and abnormal-charge review.**

BS00288 & BS10025 Agentic AI Group Project · Shenzhen Technology University

**Authors:** 刘天成 (202300702079) · 朱铭亮 (202300702076)

**Repository:** https://github.com/yunyunyunyunsuan/billguard-agent

**Live demo:** [https://billguard-agent-fvzr3wikzew5jib9xvotkx.streamlit.app/](https://billguard-agent-fvzr3wikzew5jib9xvotkx.streamlit.app/)

**Demo with the sample preloaded:** [https://billguard-agent-fvzr3wikzew5jib9xvotkx.streamlit.app/?demo=1](https://billguard-agent-fvzr3wikzew5jib9xvotkx.streamlit.app/?demo=1)

## What it is

BillGuard reads a personal bank or card statement in CSV format, identifies subscription candidates and unusual charges, and returns an evidence-backed report. It is a code-based agent with deterministic review tools; the optional local LLM only explains verified findings and never creates them.

The demo opens with evidence rather than a chat prompt. The user can inspect the summary, subscription table, review cards and tool trace, and can ask a grounded question.

## Project contents

| Path | Purpose |
|---|---|
| `streamlit_app.py` | Report-first Streamlit demo |
| `subscription_agent.py` | Parser, review tools, report, optional Ollama wrapper and orchestration |
| `sample_bills.csv` | Synthetic 24-row statement used in the evaluation |
| `requirements.txt` | Pinned Python dependencies |
| `.streamlit/config.toml` | Light theme used by the submitted demo |
| `tests/test_billguard.py` | 15 unit tests |
| `assets/` | Architecture diagram and application screenshots |
| `docs/BillGuard_Term_Paper.docx` / `.pdf` | Term paper |
| `docs/BillGuard_Presentation.pptx` / `.pdf` | Presentation with speaker notes |
| `docs/sample_report.txt` | Text report generated from the sample |

## Sample result

- 24 transactions; CNY 1,387.50 total spending
- 6 subscription merchants
- CNY 583.00 observed subscription-related charges
- CNY 455.00 regular-price portion
- 3 items for review (High 1, Medium 2)
- 0 data-quality issues

The known one-off Steam purchase (CNY 199, Games) is deliberately not flagged as an unknown large merchant.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run streamlit_app.py
```

Optional: add `?demo=1` to the local URL to preload the synthetic sample. The local Ollama model is optional; without it, the deterministic core and rule-based question answering still run.

Command-line review:

```bash
python subscription_agent.py sample_bills.csv
python subscription_agent.py sample_bills.csv "Show me duplicate charges."
```

Tests:

```bash
python -m unittest discover -s tests
```

## Deploy

This repository is ready for Streamlit Community Cloud:

1. Create a Streamlit Community Cloud app from this repository.
2. Select branch `main` and entry point `streamlit_app.py`.
3. Use Python 3.11 or 3.12 if prompted; no secrets are needed.
4. Deploy, test the sample in an incognito window, and submit the public URL as the Agent Access Link.

A hosted deployment normally runs the deterministic core and the rule-based question-answering fallback. The app says so explicitly.

## Privacy and scope

- BillGuard does not log in to a bank, make a payment or cancel a subscription.
- The sample statement is synthetic.
- In local mode, the core analysis stays on the machine; the only optional network call is to a local Ollama server.
- **Hosted use should be limited to synthetic or non-sensitive data.** A hosted app processes uploads on the host.
- CSV input only; PDF / OCR ingestion is future work.

## Notes

This is an academic prototype. A rule match is a candidate for review, not proof of fraud or a legal finding.
