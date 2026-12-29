import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

import order_progress
import order_progress_view as view
from published_orders import build_public_report, encode_report


REPORT = {
    "asof": "2026-12-29T14:25:28+09:00",
    "orders_at": "2026-12-29T15:37:39+09:00",
    "monthly": [
        [month, 25000, 16271, "34.9%", 0, 16271, 6367, "74.5%", 0, 6367]
        for month in ("2027-01", "전체")
    ],
    "details": [["2027-01-18", "고객사", "AB12", "T1234", "샘플", 25000, "34.9%", "74.5%", 16271, 6367]],
    "customers": {m: [["고객사", 25000, "34.9%", "74.5%", 16271, 6367]] for m in ("전체", "2027-01")},
    "stock": {m: [["안전(국내)", 100, 50]] for m in ("전체", "2027-01")},
}


class OrderProgressTests(unittest.TestCase):
    def test_public_report_is_read_only_and_excludes_source_metadata(self):
        row = REPORT["details"][0]
        report = dict(REPORT, collected=REPORT["asof"], external=[{"A관": 33}],
                      aliases=[("AB12", "P1234", row[:5])], private="excluded")
        data = build_public_report(report, [
            {"이니셜": "AB12", "품목코드": "P1234", "LOT": "LOT01", "파일": "private.xlsx", "시트": "원본"}
        ])
        self.assertEqual(data["target_rows"], [0])
        self.assertNotIn("aliases", data)
        self.assertNotIn("private", data)
        self.assertNotIn("파일", data["checks"][0])
        self.assertNotIn("시트", data["checks"][0])
        self.assertEqual(data["checks"][0]["LOT"], "LOT01")
        with self.assertRaises(ValueError):
            encode_report(dict(data, details=[row[:-1] + [0]]))
        with patch.object(view, "load_public_report", return_value=data):
            test = AppTest.from_string("""
from order_progress_view import render_orders
render_orders(None, lambda frame, sheet_name: b"test")
""").run()
        self.assertFalse(test.exception)
        self.assertFalse(test.get("file_uploader"))
        self.assertIn("재작업 목록 전체 엑셀 다운로드", [b.label for b in test.get("download_button")])
        self.assertEqual(test.dataframe[-1].value.iloc[0]["작업구분"], "재작업대상")

    def test_month_and_case_insensitive_search(self):
        self.assertEqual(view.filter_rows(REPORT, view.DETAIL, "2027-01", " ab12 "), REPORT["details"])
        self.assertEqual(view.filter_rows(REPORT, view.DETAIL, "2026-12", ""), [])
        self.assertEqual(view.filter_rows(REPORT, view.STOCK, "전체", "국내"), REPORT["stock"]["전체"])
        self.assertEqual(view.filter_rows(REPORT, view.CUSTOMERS, "전체", "고객"), REPORT["customers"]["전체"])

    def test_clipboard_keeps_columns_and_protects_spreadsheet_text(self):
        frame = pd.DataFrame({"품목명": ["=A1\tB\nC"], "기준수량": [1234]})
        self.assertEqual(view.clipboard_text(frame), "품목명\t기준수량\n'=A1 B C\t1234")

    def test_local_report_does_not_require_production_api(self):
        with patch.object(view, "load_report", return_value=REPORT), patch.object(view, "load_targets", return_value=[]):
            test = AppTest.from_string("""
from pathlib import Path
from order_progress_view import render_orders
render_orders(Path("."), lambda frame, sheet_name: b"test")
""").run()
        self.assertFalse(test.exception)
        self.assertEqual(test.dataframe[0].value.iloc[0]["기준수량"], 25000)
        self.assertEqual(test.dataframe[0].value.iloc[0]["사출 진도율"], "74.5%")

    def test_missing_archive_is_not_created(self):
        root = Path("missing_order_archive")
        with patch.dict("os.environ", {"INTEROJO_ORDER_ARCHIVE": str(root)}):
            self.assertIsNone(order_progress.archive_directory())
        self.assertFalse(root.exists())

    def test_all_lots_download_available_with_empty_search_result(self):
        entries = [
            {"이니셜": "AB12", "품목코드": "P1234", "LOT": lot, "파일": "대상.xlsx"}
            for lot in ("LOT01", "LOT02")
        ]
        with patch.object(view, "load_report", return_value=REPORT), patch.object(view, "load_targets", return_value=entries):
            test = AppTest.from_string("""
from pathlib import Path
import streamlit as st
from order_progress_view import render_orders
def capture(frame, sheet_name):
    st.session_state[sheet_name] = frame
    return b"test"
render_orders(Path("."), capture)
""")
            test.session_state["order_query"] = "NO_MATCH"
            test.run()
        self.assertFalse(test.exception)
        self.assertEqual(test.session_state["재작업 목록"]["LOT"].tolist(), ["LOT01", "LOT02"])
        self.assertEqual(test.session_state["재작업 목록"]["결과"].tolist(), ["미연결", "미연결"])
        self.assertEqual([b.label for b in test.get("download_button")], ["재작업 목록 전체 엑셀 다운로드"])


if __name__ == "__main__":
    unittest.main()
