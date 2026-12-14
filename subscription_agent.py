#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BillGuard - a read-only subscription and abnormal-charge review agent.

The project deliberately separates three concerns:

1. Perception: read and validate a CSV statement.
2. Action: run deterministic review tools and record an agent trace.
3. Expression: present evidence, answer questions, and fall back to a
   rule-based explainer when the optional local LLM is unavailable.

The core review is deterministic. The LLM never invents or changes a finding;
it only rewrites the verified tool output. This makes the project useful as a
small agentic workflow rather than a prompt-only chatbot.

Run:
    python subscription_agent.py sample_bills.csv
    python subscription_agent.py sample_bills.csv "Which subscriptions are active?"
    python subscription_agent.py sample_bills.csv --json
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

VERSION = "2.0"

# The UI is English-first, but the reader accepts both English and Chinese
# statements because individual bank exports are not standardised.
COLUMN_ALIASES = {
    "date": {
        "date", "transactiondate", "transdate", "datetime", "postingdate",
        "日期", "交易日期", "交易时间", "记账日期",
    },
    "amount": {
        "amount", "transactionamount", "value", "money",
        "金额", "交易金额", "金额(元)", "金额（元）",
    },
    "direction": {
        "direction", "type", "debitcredit", "收支", "收/支", "方向", "类型",
    },
    "merchant": {
        "merchant", "payee", "counterparty", "vendor",
        "商户", "商户名称", "交易对方", "收款方", "商家",
    },
    "category": {
        "category", "classification", "分类", "类别",
    },
    "note": {
        "note", "notes", "memo", "description", "remark", "reference",
        "备注", "摘要", "附言", "说明",
    },
}

REQUIRED_COLUMNS = ("date", "amount", "merchant")
SUPPORTED_EXTENSIONS = {".csv", ".txt"}

SUBSCRIPTION_KEYWORDS = (
    "subscription", "subscribe", "membership", "member", "renewal",
    "recurring", "monthly fee", "monthly plan", "annual fee", "auto-pay",
    "autopay", "auto renewal", "会员", "订阅", "续费", "月费", "年费", "自动扣",
)

UNKNOWN_MARKERS = (
    "unknown", "unrecognised", "unrecognized", "unidentified", "misc",
    "uncategorised", "uncategorized", "未知", "不明", "未识别", "其他", "未分类",
)

DEFAULT_LARGE_CHARGE_THRESHOLD = 100.0
SEVERITY_ORDER = {"High": 3, "Medium": 2, "Low": 1}

DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S", "%d %b %Y", "%b %d, %Y",
)


class BillDataError(ValueError):
    """Raised when a statement cannot be read safely."""


# ---------------------------------------------------------------------------
# Perception: read, normalise and validate the statement
# ---------------------------------------------------------------------------

def _normalise_header(value: str) -> str:
    return re.sub(r"[\s_\-/（）()]+", "", str(value).strip().lower())


def _canonical_column_map(fieldnames: Iterable[str]) -> Dict[str, str]:
    alias_to_canonical = {}
    for canonical, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            alias_to_canonical[_normalise_header(alias)] = canonical

    result = {}
    for field in fieldnames or []:
        canonical = alias_to_canonical.get(_normalise_header(field))
        if canonical and canonical not in result:
            result[canonical] = field
    return result


def _decode_bytes(data: bytes, label: str = "statement") -> str:
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "utf-8", "gb18030")

    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    raise BillDataError(
        "Could not decode %s. Please export the statement as UTF-8 CSV." % label
    )


def _read_source_text(source) -> Tuple[str, str]:
    """Read a path or an uploaded file-like object as text."""
    if hasattr(source, "read"):
        data = source.read()
        label = getattr(source, "name", "uploaded file")
        if isinstance(data, bytes):
            return _decode_bytes(data, label), str(label)
        return str(data), str(label)

    path = Path(source).expanduser()
    if not path.exists():
        raise BillDataError("Statement file not found: %s" % path)
    if path.is_dir():
        raise BillDataError("Please provide a CSV file, not a directory: %s" % path)
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise BillDataError(
            "Unsupported file type '%s'. BillGuard accepts CSV files only."
            % (path.suffix or "no extension")
        )
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise BillDataError("Could not read %s: %s" % (path, exc)) from exc
    if not data.strip():
        raise BillDataError("The statement is empty.")
    return _decode_bytes(data, str(path)), str(path)


def _parse_date(value: str) -> str:
    text = str(value).strip()
    if not text:
        raise ValueError("date is empty")
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError("unsupported date format '%s'" % text)


def _parse_amount(value: str) -> float:
    text = str(value).strip()
    if not text:
        raise ValueError("amount is empty")

    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    text = text.replace(",", "").replace(" ", "")
    for token in ("CNY", "RMB", "¥", "￥", "$", "元"):
        text = text.replace(token, "")
    number = float(text)
    if negative:
        number = -abs(number)
    if number != number:  # NaN
        raise ValueError("amount is not a number")
    return round(number, 2)


def _direction_kind(value: str) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if any(token in text for token in ("支出", "消费", "转出", "debit", "expense", "outflow")):
        return "expense"
    if any(token in text for token in ("收入", "转入", "credit", "income", "inflow")):
        return "income"
    if text in ("out", "dr", "d"):
        return "expense"
    if text in ("in", "cr", "c"):
        return "income"
    return ""


def parse_transactions(source) -> Tuple[List[dict], List[dict]]:
    """
    Parse a CSV statement into normalised rows and data-quality issues.

    Missing required columns are a hard failure because silently guessing them
    would make the later findings unreliable. Bad individual rows are skipped
    with an explicit issue so the rest of the statement can still be reviewed.
    """
    text, label = _read_source_text(source)
    if not text.strip():
        raise BillDataError("The statement is empty.")

    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    try:
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        fieldnames = reader.fieldnames or []
    except csv.Error as exc:
        raise BillDataError("Could not parse the CSV header: %s" % exc) from exc

    if not fieldnames:
        raise BillDataError("No CSV header was found in %s." % label)

    column_map = _canonical_column_map(fieldnames)
    missing = [name for name in REQUIRED_COLUMNS if name not in column_map]
    if missing:
        raise BillDataError(
            "Missing required column(s): %s. Expected date, amount and merchant "
            "(English or Chinese headers are accepted). Found: %s"
            % (", ".join(missing), ", ".join(fieldnames))
        )

    rows: List[dict] = []
    issues: List[dict] = []

    for row_number, raw in enumerate(reader, start=2):
        try:
            date_value = raw.get(column_map["date"], "")
            amount_value = raw.get(column_map["amount"], "")
            merchant_value = raw.get(column_map["merchant"], "")
            direction_value = raw.get(column_map.get("direction", ""), "")
            category_value = raw.get(column_map.get("category", ""), "")
            note_value = raw.get(column_map.get("note", ""), "")

            date = _parse_date(date_value)
            amount = _parse_amount(amount_value)
            merchant = str(merchant_value or "").strip()
            if not merchant:
                raise ValueError("merchant is empty")

            direction = _direction_kind(direction_value)
            if direction == "expense" and amount > 0:
                amount = -amount
            elif direction == "income" and amount < 0:
                amount = abs(amount)

            rows.append({
                "date": date,
                "amount": amount,
                "direction": direction or ("expense" if amount < 0 else "income"),
                "merchant": merchant,
                "category": str(category_value or "").strip(),
                "note": str(note_value or "").strip(),
                "source_row": row_number,
            })
        except (TypeError, ValueError) as exc:
            issues.append({
                "row": row_number,
                "message": str(exc),
            })

    if not rows:
        detail = ""
        if issues:
            detail = " First issue: row %s: %s" % (issues[0]["row"], issues[0]["message"])
        raise BillDataError("No valid transactions were found in %s.%s" % (label, detail))

    return rows, issues


def load_transactions(path) -> List[dict]:
    """Backward-compatible convenience wrapper around parse_transactions."""
    rows, _ = parse_transactions(path)
    return rows


# ---------------------------------------------------------------------------
# Action: deterministic review tools
# ---------------------------------------------------------------------------

def _amount(value: float) -> float:
    return round(abs(float(value)), 2)


def _is_subscription_keyword(row: dict) -> bool:
    text = ("%s %s" % (row.get("category", ""), row.get("note", ""))).lower()
    return any(keyword in text for keyword in SUBSCRIPTION_KEYWORDS)


def _regular_note(items: List[dict], regular_amount: float) -> str:
    notes = Counter(
        item.get("note", "").strip()
        for item in items
        if abs(item["amount"]) == regular_amount and item.get("note", "").strip()
    )
    if not notes:
        return ""
    return max(notes, key=lambda note: (notes[note], note)).strip()


def detect_subscriptions(rows: List[dict], min_occurrences: int = 2) -> List[dict]:
    """
    Find subscription candidates.

    A merchant qualifies when the same amount appears at least twice, or when a
    subscription keyword is present in the category / note. The returned object
    keeps both the regular-price evidence and the actual cash observed, because
    these are different quantities when a plan changes.
    """
    by_merchant: Dict[str, List[dict]] = defaultdict(list)
    for row in rows:
        if row["amount"] < 0:
            by_merchant[row["merchant"]].append(row)

    subscriptions = []
    for merchant, items in by_merchant.items():
        amount_counts = Counter(_amount(item["amount"]) for item in items)
        most_common = max(amount_counts.values())
        candidates = [amount for amount, count in amount_counts.items() if count == most_common]
        # Deterministic tie-break: prefer the amount seen most recently.
        regular_amount = max(
            candidates,
            key=lambda amount: max(
                item["date"] for item in items if _amount(item["amount"]) == amount
            ),
        )
        regular_count = amount_counts[regular_amount]
        keyword_count = sum(1 for item in items if _is_subscription_keyword(item))

        if regular_count < min_occurrences and keyword_count == 0:
            continue

        subscription_like = [
            item for item in items
            if _amount(item["amount"]) == regular_amount or _is_subscription_keyword(item)
        ]
        actual_total = round(sum(_amount(item["amount"]) for item in subscription_like), 2)
        regular_total = round(regular_amount * regular_count, 2)

        dates = sorted(item["date"] for item in subscription_like)
        other_amounts = [
            {
                "date": item["date"],
                "amount": _amount(item["amount"]),
                "note": item.get("note", ""),
            }
            for item in subscription_like
            if _amount(item["amount"]) != regular_amount
        ]

        if regular_count >= min_occurrences and keyword_count > 0:
            confidence = "High"
            basis = "recurring + keyword"
        elif regular_count >= min_occurrences:
            confidence = "Medium"
            basis = "recurring"
        else:
            confidence = "Low"
            basis = "keyword"

        latest = max(subscription_like, key=lambda item: item["date"])
        subscriptions.append({
            "merchant": merchant,
            "category": latest.get("category", ""),
            "regular_amount": regular_amount,
            "regular_count": regular_count,
            "occurrences": len(subscription_like),
            "actual_total": actual_total,
            "regular_total": regular_total,
            "first_date": dates[0],
            "last_date": dates[-1],
            "confidence": confidence,
            "basis": basis,
            "note": latest.get("note", ""),
            "regular_note": _regular_note(items, regular_amount),
            "other_amounts": other_amounts,
        })

    return sorted(subscriptions, key=lambda item: (-item["actual_total"], item["merchant"]))


def _is_unrecognised(row: dict) -> bool:
    text = ("%s %s %s" % (row["merchant"], row.get("category", ""), row.get("note", ""))).lower()
    return any(marker in text for marker in UNKNOWN_MARKERS)


def detect_anomalies(
    rows: List[dict],
    subs: List[dict],
    large_threshold: float = DEFAULT_LARGE_CHARGE_THRESHOLD,
) -> List[dict]:
    """Return evidence-backed items that deserve human review."""
    anomalies: List[dict] = []
    sub_map = {item["merchant"]: item for item in subs}

    # 1) Same merchant, same date, same amount: potential duplicate charge.
    by_key: Dict[Tuple[str, str, float], List[dict]] = defaultdict(list)
    for row in rows:
        if row["amount"] < 0:
            by_key[(row["merchant"], row["date"], _amount(row["amount"]))].append(row)

    for (merchant, date, amount), items in by_key.items():
        if len(items) < 2:
            continue
        extra_count = len(items) - 1
        anomalies.append({
            "type": "Duplicate charge",
            "merchant": merchant,
            "amount": amount,
            "date": date,
            "severity": "High",
            "confidence": "High",
            "evidence": (
                "%d separate charges with the same merchant, date and amount were found."
                % len(items)
            ),
            "potential_extra": round(amount * extra_count, 2),
            "suggested_action": (
                "Compare against your receipt. If you intended only one payment, "
                "contact the merchant and request a review of the extra charge."
            ),
        })

    # 2) Subscription merchant charge that differs from its regular amount.
    for row in rows:
        if row["amount"] >= 0 or row["merchant"] not in sub_map:
            continue
        subscription = sub_map[row["merchant"]]
        regular_amount = subscription["regular_amount"]
        current_amount = _amount(row["amount"])
        if current_amount == regular_amount:
            continue

        difference = round(current_amount - regular_amount, 2)
        percentage = None
        if regular_amount:
            percentage = round(difference / regular_amount * 100, 1)
        regular_note = subscription.get("regular_note", "")
        note_changed = bool(regular_note and row.get("note", "").strip() and regular_note != row["note"].strip())
        if note_changed:
            severity = "Medium"
            confidence = "Medium"
        elif percentage is not None and percentage >= 25:
            severity = "High"
            confidence = "High"
        else:
            severity = "Medium"
            confidence = "Medium"

        change_text = "increase" if difference > 0 else "decrease"
        percent_text = " (%.1f%%)" % percentage if percentage is not None else ""
        note_text = ""
        if note_changed:
            note_text = " The note changed from '%s' to '%s', which may indicate a plan change." % (
                regular_note, row.get("note", "").strip()
            )

        anomalies.append({
            "type": "Amount change",
            "merchant": row["merchant"],
            "amount": current_amount,
            "date": row["date"],
            "severity": severity,
            "confidence": confidence,
            "regular_amount": regular_amount,
            "difference": difference,
            "percentage": percentage,
            "evidence": (
                "Regular charge is CNY %s; this charge is CNY %s, an %s of CNY %.2f%s.%s"
                % (
                    format_money(regular_amount), format_money(current_amount),
                    change_text, abs(difference), percent_text, note_text,
                )
            ),
            "suggested_action": (
                "Check whether a plan, contract or add-on changed. If the change is "
                "unexpected, ask the merchant for a breakdown before paying again."
            ),
        })

    # 3) A single large charge from an explicitly unrecognised source.
    merchant_counts = Counter(
        row["merchant"] for row in rows if row["amount"] < 0
    )
    for row in rows:
        if row["amount"] >= 0:
            continue
        if merchant_counts[row["merchant"]] != 1:
            continue
        if row["merchant"] in sub_map:
            continue
        if _amount(row["amount"]) < large_threshold or not _is_unrecognised(row):
            continue
        anomalies.append({
            "type": "Unknown large charge",
            "merchant": row["merchant"],
            "amount": _amount(row["amount"]),
            "date": row["date"],
            "severity": "Medium",
            "confidence": "Low",
            "evidence": (
                "This source appears once and its name, category or note is labelled "
                "as unknown / other. A large one-off charge can be legitimate, so it "
                "is a prompt for verification rather than a fraud finding."
            ),
            "suggested_action": (
                "Confirm whether you recognise the merchant. If not, contact your "
                "card issuer using the number on the card; never act on contact "
                "details supplied by an unexpected charge."
            ),
        })

    return sorted(
        anomalies,
        key=lambda item: (-SEVERITY_ORDER.get(item["severity"], 0), item["date"], item["merchant"]),
    )


def summarise(rows: List[dict], subs: List[dict], anomalies: List[dict], issues: Optional[List[dict]] = None) -> dict:
    expenses = [row for row in rows if row["amount"] < 0]
    income = [row for row in rows if row["amount"] > 0]
    dates = sorted(row["date"] for row in rows)
    return {
        "transactions": len(rows),
        "expense_transactions": len(expenses),
        "income_transactions": len(income),
        "total_spend": round(sum(_amount(row["amount"]) for row in expenses), 2),
        "total_income": round(sum(row["amount"] for row in income), 2),
        "date_from": dates[0],
        "date_to": dates[-1],
        "subscription_merchants": len(subs),
        "subscription_actual_total": round(sum(item["actual_total"] for item in subs), 2),
        "subscription_regular_total": round(sum(item["regular_total"] for item in subs), 2),
        "review_items": len(anomalies),
        "high_priority": sum(1 for item in anomalies if item["severity"] == "High"),
        "medium_priority": sum(1 for item in anomalies if item["severity"] == "Medium"),
        "low_priority": sum(1 for item in anomalies if item["severity"] == "Low"),
        "data_issues": len(issues or []),
    }


def generate_report(
    rows: List[dict],
    subs: List[dict],
    anomalies: List[dict],
    issues: Optional[List[dict]] = None,
) -> str:
    """Create a plain-language report that never hides its uncertainty."""
    summary = summarise(rows, subs, anomalies, issues)
    lines = []
    rule = "=" * 74
    lines.append(rule)
    lines.append("BILLGUARD - BILL REVIEW REPORT")
    lines.append(rule)
    lines.append(
        "Transactions: %d | Period: %s to %s"
        % (summary["transactions"], summary["date_from"], summary["date_to"])
    )
    lines.append("Total spending: CNY %s" % format_money(summary["total_spend"]))
    if summary["total_income"]:
        lines.append("Total income: CNY %s" % format_money(summary["total_income"]))
    lines.append(
        "Subscription merchants: %d | Subscription-related charges: CNY %s"
        % (summary["subscription_merchants"], format_money(summary["subscription_actual_total"]))
    )
    lines.append(
        "Regular-price portion: CNY %s"
        % format_money(summary["subscription_regular_total"])
    )
    lines.append(
        "Items for review: %d (High %d, Medium %d, Low %d)"
        % (
            summary["review_items"], summary["high_priority"],
            summary["medium_priority"], summary["low_priority"],
        )
    )
    if summary["data_issues"]:
        lines.append(
            "Data quality: %d row(s) skipped; see the issues section."
            % summary["data_issues"]
        )
    lines.append("")

    lines.append("SUBSCRIPTION / RECURRING CANDIDATES")
    if not subs:
        lines.append("  None detected in this statement.")
    for index, item in enumerate(subs, start=1):
        lines.append(
            "  %d. %s | regular CNY %s x %d | observed CNY %s | confidence %s (%s)"
            % (
                index, item["merchant"], format_money(item["regular_amount"]),
                item["regular_count"], format_money(item["actual_total"]),
                item["confidence"], item["basis"],
            )
        )
        if item.get("other_amounts"):
            details = ", ".join(
                "%s CNY %s" % (entry["date"], format_money(entry["amount"]))
                for entry in item["other_amounts"]
            )
            lines.append("     Different amounts observed: %s" % details)

    lines.append("")
    lines.append("ITEMS FOR HUMAN REVIEW")
    if not anomalies:
        lines.append("  No rule-based items were detected. This is not proof that every charge is correct.")
    for index, item in enumerate(anomalies, start=1):
        lines.append(
            "  %d. [%s] %s - %s - CNY %s - %s"
            % (
                index, item["severity"], item["type"], item["merchant"],
                format_money(item["amount"]), item["date"],
            )
        )
        lines.append("     Evidence: %s" % item["evidence"])
        lines.append("     Next step: %s" % item["suggested_action"])

    if issues:
        lines.append("")
        lines.append("DATA QUALITY ISSUES")
        for issue in issues:
            lines.append("  - Row %s: %s" % (issue["row"], issue["message"]))

    lines.append("")
    lines.append(
        "How to read this report: BillGuard surfaces candidates for review. "
        "A rule match is not proof of fraud. The user decides whether to "
        "confirm, cancel, dispute or ignore a charge."
    )
    lines.append("Generated by BillGuard v%s." % VERSION)
    lines.append(rule)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Optional explanation layer (local Ollama, no cloud dependency)
# ---------------------------------------------------------------------------

class LLM:
    """Small wrapper around a local Ollama chat endpoint."""

    def __init__(
        self,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: int = 45,
        verbose: bool = False,
    ):
        self.model = model or os.getenv("BILLGUARD_OLLAMA_MODEL", "hermes3:8b")
        self.base_url = (base_url or os.getenv("BILLGUARD_OLLAMA_URL", "http://localhost:11434")).rstrip("/")
        self.timeout = timeout
        self.verbose = verbose
        self.last_error: Optional[str] = None

    def probe(self, timeout: float = 1.5) -> bool:
        """Return True only when the configured model is visible to Ollama."""
        try:
            with urllib.request.urlopen(self.base_url + "/api/tags", timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            names = {item.get("name", "") for item in payload.get("models", [])}
            return self.model in names or (self.model + ":latest") in names
        except Exception:
            return False

    def chat(self, prompt: str, system: Optional[str] = None) -> Optional[str]:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {"model": self.model, "messages": messages, "stream": False}
        request = urllib.request.Request(
            self.base_url + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
                self.last_error = None
                return result.get("message", {}).get("content", "")
        except Exception as exc:  # network, timeout, bad JSON, model missing
            self.last_error = str(exc)
            if self.verbose:
                print("[info] Local LLM unavailable (%s); using rule-based explanation." % exc, file=sys.stderr)
            return None


# ---------------------------------------------------------------------------
# Agent: orchestrate perception, action and explanation
# ---------------------------------------------------------------------------

class SubscriptionGuardAgent:
    """
    BillGuard's orchestrator.

    The agent never mutates an account and never sends instructions to a bank.
    Its tools are read-only functions. The optional LLM is not allowed to
    create findings; it receives the verified report and can only explain it.
    """

    def __init__(self, llm: Optional[LLM] = None, use_llm: bool = True):
        self.llm = llm
        self.use_llm = use_llm
        self.last_trace: List[dict] = []

    def analyze(self, source) -> dict:
        trace = []
        rows, issues = parse_transactions(source)
        trace.append({
            "step": 1,
            "tool": "parse_transactions",
            "summary": "%d rows validated; %d row(s) skipped." % (len(rows), len(issues)),
        })

        subs = detect_subscriptions(rows)
        trace.append({
            "step": 2,
            "tool": "detect_subscriptions",
            "summary": "%d subscription merchant(s) identified." % len(subs),
        })

        anomalies = detect_anomalies(rows, subs)
        trace.append({
            "step": 3,
            "tool": "detect_anomalies",
            "summary": "%d item(s) flagged for human review." % len(anomalies),
        })

        report = generate_report(rows, subs, anomalies, issues)
        trace.append({
            "step": 4,
            "tool": "generate_report",
            "summary": "Evidence report generated.",
        })

        summary = summarise(rows, subs, anomalies, issues)
        self.last_trace = trace
        return {
            "rows": rows,
            "issues": issues,
            "subscriptions": subs,
            "anomalies": anomalies,
            "summary": summary,
            "report": report,
            "trace": trace,
        }

    def answer(self, question: str, analysis: dict) -> str:
        """Answer with the LLM when available, otherwise with routed rules."""
        question = (question or "").strip()
        if not question:
            return "Ask me about subscriptions, duplicate charges, amount changes or a merchant."

        if self.use_llm and self.llm:
            system = (
                "You are BillGuard, a careful personal-finance assistant. Use only the "
                "verified report and structured results supplied below. Do not claim to "
                "have accessed the user's bank, do not accuse a merchant of fraud, and "
                "do not invent a transaction. If the evidence does not answer the "
                "question, say so. Keep the answer under 120 words and distinguish "
                "facts from items that need review."
            )
            prompt = (
                "User question: %s\n\n"
                "Verified report:\n%s\n\n"
                "Structured subscriptions:\n%s\n\n"
                "Structured review items:\n%s\n\n"
                "Answer the question." % (
                    question, analysis["report"],
                    json.dumps(analysis["subscriptions"], ensure_ascii=False, indent=2),
                    json.dumps(analysis["anomalies"], ensure_ascii=False, indent=2),
                )
            )
            answer = self.llm.chat(prompt, system=system)
            if answer:
                return answer.strip()

        return self._rule_based_answer(question, analysis)

    def _rule_based_answer(self, question: str, analysis: dict) -> str:
        query = question.lower()
        rows = analysis["rows"]
        subs = analysis["subscriptions"]
        anomalies = analysis["anomalies"]
        summary = analysis["summary"]

        # A named merchant takes priority because it is the most specific intent.
        for subscription in subs:
            merchant = subscription["merchant"]
            if merchant.lower() in query:
                merchant_rows = [
                    row for row in rows
                    if row["merchant"].lower() == merchant.lower() and row["amount"] < 0
                ]
                related = [item for item in anomalies if item["merchant"].lower() == merchant.lower()]
                answer = (
                    "%s: %d charge(s), CNY %s in total. The regular amount is CNY %s. "
                    "Confidence: %s (%s)."
                    % (
                        merchant, len(merchant_rows), format_money(sum(_amount(r["amount"]) for r in merchant_rows)),
                        format_money(subscription["regular_amount"]),
                        subscription["confidence"], subscription["basis"],
                    )
                )
                if related:
                    answer += " Review item(s): " + "; ".join(
                        "%s on %s (CNY %s)" % (item["type"], item["date"], format_money(item["amount"]))
                        for item in related
                    ) + "."
                else:
                    answer += " No rule-based review item was attached to this merchant."
                return answer

        if any(token in query for token in ("subscription", "subscribe", "member", "会员", "订阅")):
            if not subs:
                return "No subscription candidates were detected in this statement."
            names = ", ".join(item["merchant"] for item in subs)
            return (
                "%d subscription merchant(s) were identified: %s. "
                "Their observed charges total CNY %s (regular-price portion CNY %s). "
                "This is a candidate list, not a cancellation instruction."
                % (
                    len(subs), names, format_money(summary["subscription_actual_total"]),
                    format_money(summary["subscription_regular_total"]),
                )
            )

        if any(token in query for token in ("duplicate", "twice", "double", "重复", "两次")):
            duplicates = [item for item in anomalies if item["type"] == "Duplicate charge"]
            if not duplicates:
                return "No same-day, same-merchant, same-amount duplicate was found."
            return "Possible duplicate charge(s): " + "; ".join(
                "%s on %s for CNY %s" % (item["merchant"], item["date"], format_money(item["amount"]))
                for item in duplicates
            ) + "."

        if any(token in query for token in ("price", "amount change", "increase", "changed", "涨价", "金额")):
            changes = [item for item in anomalies if item["type"] == "Amount change"]
            if not changes:
                return "No subscription amount change was found."
            return "Amount change(s): " + "; ".join(
                "%s on %s: CNY %s vs regular CNY %s"
                % (item["merchant"], item["date"], format_money(item["amount"]), format_money(item["regular_amount"]))
                for item in changes
            ) + "."

        if any(token in query for token in ("unknown", "large", "unrecognised", "unrecognized", "未知", "大额")):
            large = [item for item in anomalies if item["type"] == "Unknown large charge"]
            if not large:
                return "No explicitly unknown large charge was found. That does not prove every charge is correct."
            return "Unknown large charge(s): " + "; ".join(
                "%s on %s for CNY %s" % (item["merchant"], item["date"], format_money(item["amount"]))
                for item in large
            ) + ". Please verify them with the card issuer if you do not recognise them."

        if any(token in query for token in ("total", "spend", "how much", "支出", "总")):
            return (
                "This statement contains %d transactions. Total spending is CNY %s; "
                "%d subscription merchant(s) account for CNY %s in observed charges."
                % (
                    summary["transactions"], format_money(summary["total_spend"]),
                    summary["subscription_merchants"], format_money(summary["subscription_actual_total"]),
                )
            )

        if anomalies:
            return (
                "I found %d item(s) for review: %s. The report above contains the evidence "
                "and next step for each one."
                % (
                    len(anomalies),
                    "; ".join(
                        "%s (%s, CNY %s)" % (item["type"], item["merchant"], format_money(item["amount"]))
                        for item in anomalies
                    ),
                )
            )
        return (
            "Total spending is CNY %s. I found %d subscription merchant(s) and no "
            "rule-based review items."
            % (format_money(summary["total_spend"]), summary["subscription_merchants"])
        )

    def run(self, csv_path, user_query: Optional[str] = None, verbose: bool = True) -> dict:
        analysis = self.analyze(csv_path)
        if verbose:
            print(analysis["report"])
        if user_query:
            answer = self.answer(user_query, analysis)
            if verbose:
                print("\nANSWER")
                print("-" * 74)
                print(answer)
            analysis["answer"] = answer
        return analysis


# ---------------------------------------------------------------------------
# Formatting helpers and CLI
# ---------------------------------------------------------------------------

def format_money(value: float) -> str:
    return "{:,.2f}".format(abs(float(value)))


def _json_ready(value):
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_ready(item) for item in value]
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="BillGuard: read-only subscription and abnormal-charge review agent."
    )
    parser.add_argument(
        "csv_path", nargs="?", default="sample_bills.csv",
        help="Path to a CSV statement (default: sample_bills.csv).",
    )
    parser.add_argument(
        "question", nargs="*", help="Optional natural-language question.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Print the structured analysis as JSON.",
    )
    parser.add_argument(
        "--no-llm", action="store_true", help="Disable the optional local LLM.",
    )
    args = parser.parse_args(argv)
    query = " ".join(args.question).strip() or None

    agent = SubscriptionGuardAgent(llm=LLM(verbose=not args.json), use_llm=not args.no_llm)
    try:
        analysis = agent.analyze(args.csv_path)
    except BillDataError as exc:
        print("BillGuard could not read this statement: %s" % exc, file=sys.stderr)
        return 2

    if args.json:
        payload = {
            "summary": analysis["summary"],
            "subscriptions": analysis["subscriptions"],
            "anomalies": analysis["anomalies"],
            "issues": analysis["issues"],
            "report": analysis["report"],
        }
        if query:
            payload["answer"] = agent.answer(query, analysis)
        print(json.dumps(_json_ready(payload), ensure_ascii=False, indent=2))
        return 0

    print(analysis["report"])
    if query:
        print("\nANSWER")
        print("-" * 74)
        print(agent.answer(query, analysis))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
