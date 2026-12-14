#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Automated checks for the BillGuard review agent."""

import io
import tempfile
import unittest
from pathlib import Path

import subscription_agent as bg

SAMPLE = Path(__file__).resolve().parents[1] / "sample_bills.csv"


class BillGuardTests(unittest.TestCase):
    def setUp(self):
        self.agent = bg.SubscriptionGuardAgent(use_llm=False)

    def test_sample_summary_and_candidates(self):
        rows, issues = bg.parse_transactions(SAMPLE)
        subs = bg.detect_subscriptions(rows)
        anomalies = bg.detect_anomalies(rows, subs)
        summary = bg.summarise(rows, subs, anomalies, issues)
        self.assertEqual(len(rows), 24)
        self.assertEqual(issues, [])
        self.assertEqual(summary["total_spend"], 1387.50)
        self.assertEqual(summary["subscription_merchants"], 6)
        self.assertEqual(summary["subscription_actual_total"], 583.00)
        self.assertEqual(summary["subscription_regular_total"], 455.00)
        self.assertEqual(summary["review_items"], 3)

    def test_report_contains_evidence_and_human_in_the_loop_language(self):
        analysis = self.agent.analyze(SAMPLE)
        report = analysis["report"]
        self.assertIn("Duplicate charge", report)
        self.assertIn("Amount change", report)
        self.assertIn("not proof of fraud", report)
        self.assertNotIn("CNY -", report)

    def test_missing_required_column_is_a_hard_error(self):
        statement = "Date,Amount\n2026-11-01,-25\n"
        with self.assertRaises(bg.BillDataError) as context:
            bg.parse_transactions(io.StringIO(statement))
        self.assertIn("Missing required column", str(context.exception))

    def test_invalid_row_is_skipped_with_an_issue(self):
        statement = (
            "Date,Amount,Merchant\n"
            "2026-11-01,-25,Netflix\n"
            "not-a-date,-10,iCloud\n"
            "2026-11-02,-30,Music\n"
        )
        rows, issues = bg.parse_transactions(io.StringIO(statement))
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["row"], 3)

    def test_no_valid_rows_raises(self):
        statement = "Date,Amount,Merchant\nnot-a-date,-25,Netflix\n"
        with self.assertRaises(bg.BillDataError):
            bg.parse_transactions(io.StringIO(statement))

    def test_chinese_headers_and_expense_direction(self):
        statement = (
            "日期,金额,方向,商户,分类,备注\n"
            "2026-11-01,25.00,支出,Netflix,影音会员,自动续费\n"
            "2026-11-02,25.00,支出,Netflix,影音会员,自动续费\n"
        )
        rows, _ = bg.parse_transactions(io.StringIO(statement))
        self.assertEqual([row["amount"] for row in rows], [-25.0, -25.0])
        self.assertEqual(rows[0]["merchant"], "Netflix")

    def test_keyword_only_subscription_has_low_confidence(self):
        rows = [{
            "date": "2026-11-06", "amount": -30.0, "direction": "expense",
            "merchant": "Tencent Video", "category": "Streaming",
            "note": "Monthly membership",
        }]
        subs = bg.detect_subscriptions(rows)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["confidence"], "Low")
        self.assertEqual(subs[0]["basis"], "keyword")

    def test_duplicate_charge_is_flagged(self):
        rows = [
            {"date": "2026-11-04", "amount": -25.0, "direction": "expense", "merchant": "Netflix", "category": "Streaming", "note": "Monthly subscription"},
            {"date": "2026-11-04", "amount": -25.0, "direction": "expense", "merchant": "Netflix", "category": "Streaming", "note": "Monthly subscription"},
        ]
        subs = bg.detect_subscriptions(rows)
        anomalies = bg.detect_anomalies(rows, subs)
        duplicate = [item for item in anomalies if item["type"] == "Duplicate charge"]
        self.assertEqual(len(duplicate), 1)
        self.assertEqual(duplicate[0]["potential_extra"], 25.0)
        self.assertEqual(duplicate[0]["severity"], "High")

    def test_amount_change_uses_note_change_as_context(self):
        rows = [
            {"date": "2026-11-04", "amount": -68.0, "direction": "expense", "merchant": "iCloud", "category": "Cloud storage", "note": "50GB monthly fee"},
            {"date": "2026-11-13", "amount": -68.0, "direction": "expense", "merchant": "iCloud", "category": "Cloud storage", "note": "50GB monthly fee"},
            {"date": "2026-11-20", "amount": -128.0, "direction": "expense", "merchant": "iCloud", "category": "Cloud storage", "note": "2TB monthly fee"},
        ]
        subs = bg.detect_subscriptions(rows)
        anomalies = bg.detect_anomalies(rows, subs)
        change = [item for item in anomalies if item["type"] == "Amount change"][0]
        self.assertEqual(change["severity"], "Medium")
        self.assertIn("plan change", change["evidence"])

    def test_unknown_large_charge_requires_unrecognised_label(self):
        rows = [
            {"date": "2026-11-10", "amount": -320.0, "direction": "expense", "merchant": "Unknown Merchant", "category": "Other", "note": "Large charge"},
            {"date": "2026-11-14", "amount": -199.0, "direction": "expense", "merchant": "Steam", "category": "Games", "note": "One-time purchase"},
        ]
        subs = bg.detect_subscriptions(rows)
        anomalies = bg.detect_anomalies(rows, subs)
        unknown = [item for item in anomalies if item["type"] == "Unknown large charge"]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0]["merchant"], "Unknown Merchant")
        self.assertEqual(unknown[0]["confidence"], "Low")

    def test_rule_based_duplicate_question(self):
        analysis = self.agent.analyze(SAMPLE)
        answer = self.agent.answer("Show me duplicate charges.", analysis)
        self.assertIn("Netflix", answer)
        self.assertIn("2026-11-04", answer)

    def test_rule_based_merchant_question(self):
        analysis = self.agent.analyze(SAMPLE)
        answer = self.agent.answer("Why was iCloud charged more?", analysis)
        self.assertIn("iCloud", answer)
        self.assertIn("Amount change", answer)

    def test_rule_based_subscription_question(self):
        analysis = self.agent.analyze(SAMPLE)
        answer = self.agent.answer("Which subscriptions do I have?", analysis)
        self.assertIn("6 subscription merchant", answer)

    def test_rule_based_total_question(self):
        analysis = self.agent.analyze(SAMPLE)
        answer = self.agent.answer("What is the total spend?", analysis)
        self.assertIn("1,387.50", answer)

    def test_unsupported_file_extension_is_rejected(self):
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as handle:
            handle.write(b"not a spreadsheet")
            path = Path(handle.name)
        try:
            with self.assertRaises(bg.BillDataError) as context:
                bg.parse_transactions(path)
            self.assertIn("CSV files only", str(context.exception))
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
