#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BillGuard web demo (Streamlit)."""

import html
from pathlib import Path

import pandas as pd
import streamlit as st

from subscription_agent import (
    BillDataError,
    LLM,
    SubscriptionGuardAgent,
)

st.set_page_config(
    page_title="BillGuard | Subscription & charge review",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="expanded",
)

SAMPLE_PATH = Path(__file__).with_name("sample_bills.csv")

st.markdown(
    """
    <style>
      :root {
        --navy: #0B1F3A;
        --teal: #0F766E;
        --mint: #DDF3EF;
        --slate: #475569;
        --line: #DCE7EF;
      }
      .block-container {padding-top: 1.4rem; padding-bottom: 2rem; max-width: 1500px;}
      header[data-testid="stHeader"] {background: transparent;}
      [data-testid="stToolbar"] {visibility: hidden;}
      [data-testid="stDecoration"] {display: none;}
      .hero {
        background: linear-gradient(120deg, #0B1F3A 0%, #123B5A 62%, #0F766E 130%);
        border-radius: 20px;
        color: white;
        padding: 1.7rem 2rem 1.55rem 2rem;
        margin-bottom: 1.15rem;
        box-shadow: 0 12px 30px rgba(11,31,58,.14);
      }
      .hero .eyebrow {
        color: #8FE3D6;
        font-size: .72rem;
        letter-spacing: .16em;
        font-weight: 700;
        text-transform: uppercase;
        margin-bottom: .35rem;
      }
      .hero h1 {color: white; font-size: 2.55rem; line-height: 1.02; margin: 0 0 .35rem 0; letter-spacing: -.03em;}
      .hero p {color: #D9E8F0; margin: 0; font-size: 1rem; max-width: 900px;}
      .pills {margin-top: .95rem;}
      .pill {
        display: inline-block;
        border: 1px solid rgba(255,255,255,.25);
        background: rgba(255,255,255,.08);
        color: #E7F7F4;
        padding: .28rem .65rem;
        border-radius: 999px;
        font-size: .75rem;
        margin-right: .35rem;
        margin-bottom: .25rem;
      }
      div[data-testid="stMetric"] {
        background: white;
        border: 1px solid var(--line);
        border-radius: 14px;
        padding: 1rem 1.05rem;
        box-shadow: 0 4px 14px rgba(15,23,42,.04);
      }
      div[data-testid="stMetricLabel"] {color: var(--slate);}
      .feature {
        background: white;
        border: 1px solid var(--line);
        border-radius: 16px;
        padding: 1.1rem 1.15rem;
        min-height: 150px;
      }
      .feature h4 {margin: .2rem 0 .45rem 0; color: var(--navy);}
      .feature p {color: var(--slate); margin: 0; font-size: .9rem; line-height: 1.45;}
      .feature .num {
        color: var(--teal);
        font-size: .72rem;
        letter-spacing: .14em;
        font-weight: 800;
        text-transform: uppercase;
      }
      .review-card {
        background: white;
        border: 1px solid var(--line);
        border-left: 5px solid #0F766E;
        border-radius: 12px;
        padding: 1rem 1.1rem;
        margin-bottom: .8rem;
      }
      .review-card.high {border-left-color: #DC2626;}
      .review-card.medium {border-left-color: #D97706;}
      .badge {
        display: inline-block;
        font-size: .68rem;
        font-weight: 800;
        letter-spacing: .08em;
        text-transform: uppercase;
        padding: .22rem .55rem;
        border-radius: 999px;
        background: #E2F5F0;
        color: #0F766E;
        margin-right: .35rem;
      }
      .badge.high {background: #FEE2E2; color: #B91C1C;}
      .badge.medium {background: #FEF3C7; color: #92400E;}
      .review-card h4 {margin: .5rem 0 .25rem 0; color: var(--navy);}
      .review-card .meta {color: var(--slate); font-size: .83rem; margin-bottom: .45rem;}
      .review-card p {color: #334155; font-size: .88rem; margin: .3rem 0;}
      .small-note {color: #64748B; font-size: .8rem;}
      .answer-box {
        background: #F0FDFA;
        border: 1px solid #B7E8DF;
        border-radius: 14px;
        padding: 1rem 1.1rem;
        color: #134E4A;
      }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_data(ttl=30, show_spinner=False)
def local_llm_available() -> bool:
    return LLM().probe()


def feature_card(number: str, title: str, text: str) -> str:
    return (
        '<div class="feature"><div class="num">%s</div>'
        "<h4>%s</h4><p>%s</p></div>" % (number, html.escape(title), html.escape(text))
    )


def render_review_card(item: dict) -> None:
    severity = item.get("severity", "Medium").lower()
    evidence = html.escape(item.get("evidence", ""))
    action = html.escape(item.get("suggested_action", ""))
    st.markdown(
        """
        <div class="review-card {severity}">
          <span class="badge {severity}">{severity_label}</span>
          <span class="badge">{type_label}</span>
          <h4>{merchant} · CNY {amount}</h4>
          <div class="meta">{date} · {confidence} confidence</div>
          <p><strong>Evidence:</strong> {evidence}</p>
          <p><strong>Next step:</strong> {action}</p>
        </div>
        """.format(
            severity=severity,
            severity_label=html.escape(item.get("severity", "")),
            type_label=html.escape(item.get("type", "")),
            merchant=html.escape(item.get("merchant", "")),
            amount=format_money(item.get("amount", 0)),
            date=html.escape(item.get("date", "")),
            confidence=html.escape(item.get("confidence", "")),
            evidence=evidence,
            action=action,
        ),
        unsafe_allow_html=True,
    )


def format_money(value) -> str:
    return "{:,.2f}".format(abs(float(value)))


# ---------------------------------------------------------------------------
# Sidebar: input and controls
# ---------------------------------------------------------------------------

with st.sidebar:
    st.markdown("## Input statement")
    uploaded = st.file_uploader(
        "Upload a bank / card statement (CSV)",
        type=["csv"],
        help="Required columns: date, amount and merchant. Chinese headers are also accepted.",
    )
    load_sample = st.button("Load the sample statement", use_container_width=True)

    st.markdown("---")
    st.markdown("## Agent controls")
    llm_ok = local_llm_available()
    use_llm_toggle = st.toggle(
        "Use local LLM for explanations",
        value=llm_ok,
        disabled=not llm_ok,
        help="The optional Ollama model only rewrites verified results. It never creates findings.",
    )
    if llm_ok:
        st.success("Ollama is reachable. The LLM layer can explain the report.")
    else:
        st.info(
            "No local Ollama model detected. BillGuard is running the full deterministic "
            "analysis and a rule-based question-answering fallback."
        )

    st.markdown("---")
    st.caption(
        "BillGuard is read-only. It never logs in to a bank, cancels a service, "
        "or initiates a payment. Sample data is synthetic; a public demo should "
        "use synthetic data only."
    )

# ---------------------------------------------------------------------------
# State: keep the current analysis across reruns
# ---------------------------------------------------------------------------

if "analysis" not in st.session_state:
    st.session_state.analysis = None
if "source_label" not in st.session_state:
    st.session_state.source_label = ""
if "upload_id" not in st.session_state:
    st.session_state.upload_id = None
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []
if "load_error" not in st.session_state:
    st.session_state.load_error = None

analysis = st.session_state.analysis
agent = SubscriptionGuardAgent(llm=LLM(timeout=20), use_llm=False)


def load_source(source, label: str) -> None:
    try:
        with st.spinner("Reading and reviewing the statement..."):
            result = agent.analyze(source)
        st.session_state.analysis = result
        st.session_state.source_label = label
        st.session_state.chat_history = []
        st.session_state.load_error = None
    except BillDataError as exc:
        st.session_state.load_error = str(exc)
        st.session_state.analysis = None


if load_sample:
    load_source(SAMPLE_PATH, "Sample statement · 24 synthetic transactions")
    # Keep the sample visible even if an older upload is still present in the widget.
    if uploaded is not None:
        st.session_state.upload_id = getattr(uploaded, "file_id", None) or "%s:%s" % (uploaded.name, uploaded.size)
    else:
        st.session_state.upload_id = None

if uploaded is not None:
    upload_id = getattr(uploaded, "file_id", None) or "%s:%s" % (uploaded.name, uploaded.size)
    if st.session_state.upload_id != upload_id:
        with st.spinner("Reading and reviewing your statement..."):
            try:
                result = agent.analyze(uploaded)
                st.session_state.analysis = result
                st.session_state.source_label = uploaded.name
                st.session_state.chat_history = []
                st.session_state.load_error = None
                st.session_state.upload_id = upload_id
            except BillDataError as exc:
                st.session_state.load_error = str(exc)
                st.session_state.analysis = None
                st.session_state.upload_id = upload_id
    analysis = st.session_state.analysis

# The demo query parameter lets a reviewer open the populated dashboard directly.
try:
    demo_requested = str(st.query_params.get("demo", "")).lower() in {"1", "true", "yes"}
except Exception:
    demo_requested = False
if demo_requested and analysis is None and uploaded is None and not load_sample:
    load_source(SAMPLE_PATH, "Sample statement · 24 synthetic transactions")
    analysis = st.session_state.analysis

# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

st.markdown(
    """
    <div class="hero">
      <div class="eyebrow">Agentic AI Group Project · BS00288 &amp; BS10025</div>
      <h1>BillGuard</h1>
      <p>A read-only agent that reviews subscriptions and unusual charges—and leaves the final decision to you.</p>
      <div class="pills">
        <span class="pill">Deterministic review tools</span>
        <span class="pill">Optional local LLM</span>
        <span class="pill">Evidence before advice</span>
        <span class="pill">Human in the loop</span>
      </div>
    </div>
    """,
    unsafe_allow_html=True,
)

if st.session_state.load_error:
    st.error("BillGuard could not read this statement: %s" % st.session_state.load_error)

# ---------------------------------------------------------------------------
# Landing state
# ---------------------------------------------------------------------------

if analysis is None:
    st.markdown("### Start with a statement")
    cols = st.columns(3)
    with cols[0]:
        st.markdown(
            feature_card(
                "01 / Read",
                "Upload a CSV",
                "The reader validates the schema, normalises dates and amounts, "
                "and skips unusable rows with an explicit issue.",
            ),
            unsafe_allow_html=True,
        )
    with cols[1]:
        st.markdown(
            feature_card(
                "02 / Review",
                "Run the agent",
                "Four deterministic tools identify subscription candidates, "
                "duplicate charges, amount changes and unknown large charges.",
            ),
            unsafe_allow_html=True,
        )
    with cols[2]:
        st.markdown(
            feature_card(
                "03 / Decide",
                "Ask and verify",
                "The report shows evidence and a next step for each item. "
                "The optional LLM only explains; the user decides.",
            ),
            unsafe_allow_html=True,
        )
    st.info("Use **Load the sample statement** in the sidebar to see the complete workflow, or upload your own CSV.")
    st.stop()

# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

summary = analysis["summary"]
st.caption("Source: %s" % st.session_state.source_label)

metric_cols = st.columns(4)
metric_cols[0].metric("Total spending", "CNY %s" % format_money(summary["total_spend"]))
metric_cols[1].metric("Subscription merchants", str(summary["subscription_merchants"]))
metric_cols[2].metric(
    "Subscription-related charges",
    "CNY %s" % format_money(summary["subscription_actual_total"]),
    "regular CNY %s" % format_money(summary["subscription_regular_total"]),
    delta_color="off",
)
metric_cols[3].metric(
    "Items for review",
    str(summary["review_items"]),
    "%d high priority" % summary["high_priority"],
    delta_color="off",
)

if analysis["issues"]:
    with st.expander("Data quality issues · %d row(s) skipped" % len(analysis["issues"]), expanded=True):
        for issue in analysis["issues"]:
            st.write("Row %s: %s" % (issue["row"], issue["message"]))

tabs = st.tabs(["Overview", "Subscriptions", "Review items", "Ask BillGuard", "Agent trace"])

with tabs[0]:
    left, right = st.columns([1.15, 1])
    with left:
        st.markdown("#### Spending by category")
        spend_rows = [row for row in analysis["rows"] if row["amount"] < 0]
        spend_df = pd.DataFrame(spend_rows)
        if not spend_df.empty:
            spend_df["Spend"] = -spend_df["amount"]
            categories = (
                spend_df.groupby("category", dropna=False)["Spend"]
                .sum()
                .sort_values(ascending=False)
                .reset_index()
            )
            categories["category"] = categories["category"].replace("", "Uncategorised")
            st.bar_chart(categories.set_index("category")["Spend"], height=310, color="#0F766E")
            st.caption("Sample period: %s to %s. Currency: CNY." % (summary["date_from"], summary["date_to"]))
        else:
            st.info("No expense transactions were found.")
    with right:
        st.markdown("#### Statement at a glance")
        st.markdown(
            """
            - **%d** transactions parsed
            - **%d** expense transactions
            - **%d** rows for review
            - **%d** rows skipped during validation
            """
            % (
                summary["transactions"],
                summary["expense_transactions"],
                summary["review_items"],
                summary["data_issues"],
            )
        )
        if analysis["subscriptions"]:
            st.markdown("#### Largest subscription charges")
            sub_df = pd.DataFrame(analysis["subscriptions"])[
                ["merchant", "actual_total", "confidence"]
            ].head(6)
            sub_df.columns = ["Merchant", "Observed (CNY)", "Confidence"]
            st.dataframe(sub_df, hide_index=True, use_container_width=True)
    st.markdown("---")
    st.markdown("#### Statement rows")
    table_df = pd.DataFrame(analysis["rows"])
    if not table_df.empty:
        table_df["amount"] = table_df["amount"].map(lambda value: "%.2f" % value)
        table_df = table_df[["date", "merchant", "category", "note", "amount", "source_row"]]
        table_df.columns = ["Date", "Merchant", "Category", "Note", "Amount (CNY)", "Source row"]
        st.dataframe(table_df, hide_index=True, use_container_width=True, height=330)

with tabs[1]:
    st.markdown("#### Subscription / recurring candidates")
    st.caption(
        "The regular amount is the amount that recurs. Observed charges may be higher because of a "
        "duplicate or a plan change."
    )
    if analysis["subscriptions"]:
        sub_table = pd.DataFrame(analysis["subscriptions"])
        sub_table = sub_table[[
            "merchant", "regular_amount", "regular_count", "occurrences",
            "actual_total", "regular_total", "confidence", "basis", "last_date",
        ]]
        sub_table.columns = [
            "Merchant", "Regular amount", "Regular count", "Observed count",
            "Observed total", "Regular total", "Confidence", "Basis", "Last seen",
        ]
        st.dataframe(sub_table, hide_index=True, use_container_width=True)
        with st.expander("Confidence and evidence"):
            st.markdown(
                """
                - **High** — the regular amount recurs **and** the merchant's note or category contains a subscription keyword.
                - **Medium** — the amount recurs without a keyword.
                - **Low** — only a keyword supports the candidate.

                A candidate is a prompt for review. It is not proof of a binding contract.
                """
            )
    else:
        st.info("No subscription candidate was detected.")

with tabs[2]:
    st.markdown("#### Items for human review")
    if analysis["anomalies"]:
        st.caption("Ordered by severity. Each card shows the evidence and the next step.")
        for item in analysis["anomalies"]:
            render_review_card(item)
    else:
        st.info("No rule-based item was detected. This is not proof that every charge is correct.")

with tabs[3]:
    st.markdown("#### Ask BillGuard")
    st.caption(
        "Questions are answered from the verified report. The optional LLM never changes a finding."
    )
    question = st.text_input(
        "Question",
        placeholder="Why was iCloud charged more? / Show me duplicate charges.",
        label_visibility="collapsed",
    )
    ask = st.button("Ask BillGuard", type="primary")
    if ask and question.strip():
        answering_agent = SubscriptionGuardAgent(
            llm=LLM(timeout=20), use_llm=bool(use_llm_toggle and llm_ok)
        )
        answer = answering_agent.answer(question.strip(), analysis)
        st.session_state.chat_history.append(("You", question.strip()))
        st.session_state.chat_history.append(("BillGuard", answer))

    if st.session_state.chat_history:
        for speaker, message in st.session_state.chat_history[-6:]:
            if speaker == "You":
                st.markdown("**You:** %s" % message)
            else:
                st.markdown(
                    '<div class="answer-box"><strong>BillGuard:</strong> %s</div>'
                    % html.escape(message).replace("\n", "<br>"),
                    unsafe_allow_html=True,
                )
    else:
        st.markdown(
            """
            Try one of these:
            - Which subscriptions do I have?
            - Show me duplicate charges.
            - Why was iCloud charged more?
            - What is the total spend?
            """
        )

with tabs[4]:
    st.markdown("#### Agent trace")
    st.caption("The trace is recorded during the run. Each action is a deterministic Python tool.")
    trace_df = pd.DataFrame(analysis["trace"])
    if not trace_df.empty:
        trace_df.columns = ["Step", "Tool", "Result"]
        st.dataframe(trace_df, hide_index=True, use_container_width=True)
    st.markdown(
        """
        **Tool contract**

        1. `parse_transactions` validates the schema, normalises dates, signs and amounts, and reports skipped rows.
        2. `detect_subscriptions` compares merchant-level amount patterns with keyword evidence.
        3. `detect_anomalies` applies duplicate, amount-change and unknown-large-charge rules.
        4. `generate_report` turns the verified results into a reviewable report.

        The LLM layer is optional and receives only the verified report and structured findings.
        """
    )
    st.download_button(
        "Download the text report",
        data=analysis["report"],
        file_name="BillGuard_report.txt",
        mime="text/plain",
        use_container_width=True,
    )
