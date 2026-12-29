"""The public dashboard reads a fixed, reduced projection of the local report."""

import gzip
import json
import time
import urllib.request
import zlib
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
    if not all(data[k] for k in REPORT_FIELDS):
        raise ValueError("게시할 집계가 비어 있습니다.")
    if len(data["details"]) != len(data["external"]) or any(len(row) != 10 for row in data["details"]):
        raise ValueError("품목과 사출 내역이 일치하지 않습니다.")
    total = data["monthly"][-1]
    if total[0] != "전체" or any(
        sum(row[i] for row in data["details"]) != total[j] for i, j in ((8, 5), (9, 9))
    ):
        raise ValueError("월별 합계가 품목별 부족수량과 일치하지 않습니다.")
    if any(i < 0 or i >= len(data["details"]) for i in data["target_rows"]):
        raise ValueError("재작업 대상 행 번호를 확인해 주세요.")
    if any(set(row) != set(TARGET_FIELDS) for row in data["checks"]):
        raise ValueError("재작업 목록에 지정되지 않은 필드가 있습니다.")
    for month, *_ in data["monthly"]:
        if month not in data["customers"] or month not in data["stock"]:
            raise ValueError("월별 거래처 또는 안전재고 집계가 없습니다.")


def encode_report(data):
    validate_report(data)
    return gzip.compress(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(), mtime=0)


def load_public_report(path=PUBLIC_FILE):
    with gzip.open(path, "rt", encoding="utf-8") as source:
        data = json.load(source)
    validate_report(data)
    return data


def read_remote_report():
    # Public read only. A delayed Cloud checkout should not freeze an open tab.
    url = f"https://raw.githubusercontent.com/113090ab-creator/INTEROJO/main/{PUBLIC_PATH}"
    try:
        with urllib.request.urlopen(f"{url}?v={int(time.time()) // 300}", timeout=5) as response:
            payload = response.read(4_000_000)
        data = json.loads(gzip.decompress(payload))
        validate_report(data)
        return data
    except (OSError, EOFError, zlib.error, ValueError, KeyError, IndexError, TypeError):
        return None


def latest_report(previous, local, remote):
    best = previous or local
    keys = ("asof", "collected", "orders_at")
    for candidate in (local, remote):
        if not candidate or any(candidate[k] < best[k] for k in keys):
            continue
        # The remote copy wins a tie when just the rework list changed.
        if candidate is remote or any(candidate[k] > best[k] for k in keys):
            best = candidate
    return best
