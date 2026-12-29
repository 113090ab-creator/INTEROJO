"""Read the local C-site order report using the collector's own calculation rules."""

import json
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import subprocess
import sys


def archive_directory() -> Path | None:
    configured = os.environ.get("INTEROJO_ORDER_ARCHIVE")
    home = Path.home()
    root = Path(configured) if configured else home / "Desktop" / home.name / "99. DB"
    if all((root / name).is_file() for name in ("db/business.sqlite3", "monthly_shortage.py", "shortage_metrics.py")):
        return root.resolve()
    return None


def read_report(root: Path) -> dict:
    # Isolate the collector's top-level module names and caches from Streamlit.
    # -B keeps imports read-only in the external archive.
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", __file__, str(root)],
        capture_output=True, encoding="utf-8", timeout=120, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise ValueError("APS 수집본과 수주 원장의 연결 상태를 확인해 주세요.")
    report = json.loads(result.stdout)
    if "error" in report:
        raise ValueError(report["error"])
    return report


def link_operations(rows, items, c_site, normalize):
    """Join once per APS demand, even if a demand is split across multiple lines."""
    def text(row, name):
        return normalize(row.get(name))

    def identity(row):
        return tuple(text(row, field) for field in (
            "demand_id", "so_id", "seq", "demand_item_id", "initial", "due_date"
        ))

    owners = defaultdict(set)
    for item in items:
        owners[item.request, item.due, item.code, item.name].add(item)
    anchors = defaultdict(set)
    production_codes = defaultdict(set)
    for row in rows:
        if text(row, "oper_id") == "80":
            production_codes[identity(row)].add(text(row, "item_id"))
    aliases = set()
    external = defaultdict(Counter)
    for row in rows:
        op = text(row, "oper_id")
        if op not in ("80", "10") or not c_site(row.get("res_site_id")) or not float(row.get("plan_qty") or 0):
            continue
        if op == "80" and text(row, "res_id") != "F002-80":
            continue
        owner_key = (text(row, "so_id"), text(row, "due_date")[:10], text(row, "item_cd"), text(row, "demand_item_name"))
        candidates = owners[owner_key]
        if len(candidates) > 1:
            candidates = {item for item in candidates if item.initial == text(row, "initial")}
        if len(candidates) != 1:
            continue
        item = next(iter(candidates))
        if op == "80":
            anchors[identity(row)].add(item)
        # C-site injection may feed another site's final inspection. The
        # destination P-code must follow the actual demand, not a prefix guess.
        for code in (text(row, "demand_item_id"), *production_codes.get(identity(row), ())):
            if code:
                aliases.add((item.initial, code, item.detail_key))
    for row in rows:
        site = text(row, "res_site_id")
        if text(row, "oper_id") != "10" or not site or c_site(site):
            continue
        key = identity(row)
        targets = anchors.get(key, ())
        if not key[0] or not key[3] or len(targets) != 1:
            continue
        quantity = float(row.get("plan_qty") or 0)
        if not quantity.is_integer() or quantity < 0:
            raise ValueError("타관 사출 필요수량의 단위를 확인해 주세요.")
        if quantity:
            target = next(iter(targets))
            external[target.detail_key][site.split("(")[0].strip()] += int(quantity)
            items[target][1] += int(quantity)
    return sorted(aliases), external


class CollectionPending(ValueError):
    """Do not publish a partially collected set of monthly order files."""


def collection_state(root: Path) -> dict:
    uri = (root / "db/business.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM runs WHERE finished_at IS NULL LIMIT 1").fetchone():
            raise CollectionPending("수집이 진행 중입니다.")
        state = {}
        for job in ("aps-plan", "order-status-detail", "prod-request-domestic"):
            last = db.execute("""
                SELECT j.id, j.status, j.at, r.status FROM job_results j
                JOIN runs r ON r.id=j.run_id
                WHERE j.job=? AND j.status!='skipped' ORDER BY j.id DESC LIMIT 1
            """, (job,)).fetchone()
            observed = db.execute("""
                SELECT MAX(o.observed_at) FROM snapshot_observations o
                JOIN snapshots s ON s.id=o.snapshot_id WHERE s.job=?
            """, (job,)).fetchone()[0]
            if (not last or last[1] != "passed" or last[3] == "interrupted"
                    or not observed or observed > last[2]):
                raise CollectionPending(f"{job} 수집 완료 확인 대기")
            state[job] = [last[0], observed]
        return state


def latest_order_sources(snapshot, state, source_reader):
    # Preserve the actual APS observation time, even on a sales-only refresh.
    sources = source_reader(snapshot)
    cutoff = max(state[job][1] for job in ("order-status-detail", "prod-request-domestic"))
    if cutoff > snapshot.collected:
        recent = source_reader(replace(snapshot, collected=cutoff))
        for job in ("order-status-detail", "prod-request-domestic"):
            sources[job] = recent[job]
    return sources


def collect_report(root: Path) -> dict:
    """Run only in the isolated reader. No live API requests or snapshot writes."""
    sys.path.insert(0, str(root))
    import monthly_shortage as model
    import shortage_metrics as metrics
    from daily_report import c_site, txt

    state = collection_state(root)
    snapshot = model.snapshots()[0]
    if not snapshot.active or snapshot.collected != state["aps-plan"][1]:
        raise CollectionPending("활성 APS 수집본을 확인해 주세요.")
    keys = set()
    items = model.load(snapshot, keys)
    # Use the same verified all-site file as the C-site calculation, never a
    # different collection time or the Backward dashboard's shortage basis.
    operations = metrics.records((None, None, snapshot.path, snapshot.sha, snapshot.count, snapshot.collected))
    aliases, external = link_operations(operations, items, c_site, txt)
    del operations
    monthly = model.by_month(items)
    current_month = snapshot.asof[:7]
    if not any(row[0] == current_month for row in monthly):
        monthly = sorted(monthly[:-1] + [(current_month, 0, 0, 0, 0, 0, 0)]) + monthly[-1:]
    months = [row[0] for row in monthly[:-1]]
    sources = latest_order_sources(snapshot, state, metrics.sources)
    volumes, quantities = metrics.orders(snapshot, sources, keys, set(months), items)
    details = metrics.detail_rows(items, quantities, model.ALL)
    if collection_state(root) != state:
        raise CollectionPending("집계 중 수집 자료가 변경되었습니다.")
    return {
        "asof": snapshot.asof,
        "collected": snapshot.collected,
        "orders_at": max(row[-1] for row in sources["order-status-detail"].values()),
        "monthly": metrics.monthly_rows(monthly, volumes),
        "details": details,
        "aliases": aliases,
        "external": [external.get(tuple(row[:5]), {}) for row in details],
        "customers": {month: metrics.customer_rows(items, volumes, month) for month in [model.ALL, *months]},
        "stock": {month: model.breakdown(items, month, model.STOCK) for month in [model.ALL, *months]},
    }


if __name__ == "__main__":
    try:
        report = collect_report(Path(sys.argv[1]))
    except ValueError as exc:
        report = {"error": str(exc)}
    print(json.dumps(report, ensure_ascii=False))
