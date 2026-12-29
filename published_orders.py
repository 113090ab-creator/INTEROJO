"""The public dashboard reads a fixed, reduced projection of the local report."""

import gzip
import json
from pathlib import Path

from rework_targets import match_targets

PUBLIC_PATH = "published/c_orders.json.gz"
PUBLIC_FILE = Path(__file__).resolve().parent / PUBLIC_PATH
REPORT_FIELDS = ("asof", "collected", "orders_at", "monthly", "details", "external", "customers", "stock")
TARGET_FIELDS = ("이니셜", "품목코드", "목록 납기", "LOT", "결과", "APS 납기", "표시코드")


def build_public_report(report, entries):
    # No order identifiers, raw APS data, lookup tables, filenames, or source paths.
    data = {field: report[field] for field in REPORT_FIELDS}
    selected, checks = match_targets(entries, report["aliases"])
    data["target_rows"] = [i for i, row in enumerate(data["details"]) if tuple(row[:5]) in selected]
    data["checks"] = [{col: row.get(col, "") for col in TARGET_FIELDS} for row in checks]
    validate_report(data)
    return data


def validate_report(data):
    if not data["asof"] or not data["orders_at"] or not data["details"] or not data["monthly"]:
        raise ValueError("게시할 집계가 비어 있습니다.")
    if len(data["details"]) != len(data["external"]) or any(len(row) != 10 for row in data["details"]):
        raise ValueError("품목과 사출 내역이 일치하지 않습니다.")
    total = data["monthly"][-1]
    if total[0] != "전체" or any(
        sum(row[i] for row in data["details"]) != total[j] for i, j in ((8, 5), (9, 9))
    ):
        raise ValueError("월별 합계가 품목별 부족수량과 일치하지 않습니다.")


def encode_report(data):
    validate_report(data)
    return gzip.compress(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(), mtime=0)


def load_public_report(path=PUBLIC_FILE):
    with gzip.open(path, "rt", encoding="utf-8") as source:
        data = json.load(source)
    validate_report(data)
    return data
