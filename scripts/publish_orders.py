"""Build the C-site public report locally. Only --publish updates GitHub."""

import argparse
import base64
import gzip
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from order_progress import CollectionPending, archive_directory, collection_state, read_report
from published_orders import PUBLIC_FILE, PUBLIC_PATH, build_public_report, encode_report, validate_report
from rework_targets import STORE, load_targets

LOG_DIR = ROOT / "outputs" / "snapshot_scheduler"
STATE = LOG_DIR / "orders-state.json"


def source_version():
    root = archive_directory()
    if root is None or not STORE.is_file():
        raise FileNotFoundError("수집 DB 또는 재작업 목록이 없습니다.")
    return {**collection_state(root), "targets": hashlib.sha256(STORE.read_bytes()).hexdigest()}


def github_client():
    from scripts.dispatch_snapshot_refresh import GitHub, github_token
    return GitHub(github_token())


def sync(automatic=False, state_path=STATE):
    before = source_version()
    if automatic and state_path.exists():
        try:
            saved = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError:
            saved = {}
        if saved.get("source") == before and 0 <= time.time() - saved.get("verified", 0) < 21600:
            return "current"
    data = make_report()
    if (source_version() != before or data["orders_at"] != before["order-status-detail"][1]
            or data["collected"] != before["aps-plan"][1]):
        raise CollectionPending("게시 전 최신 수집본 다시 확인 필요")
    status = publish(github_client(), data)
    # Only a successful write or an exact remote match advances the checkpoint.
    record = dict(source=before, verified=time.time(), status=status, aps=data["asof"],
                  orders=data["orders_at"], rows=len(data["details"]), lots=len(data["checks"]))
    with NamedTemporaryFile(mode="w", dir=state_path.parent, encoding="utf-8", delete=False) as tmp:
        json.dump(record, tmp, ensure_ascii=False, indent=2)
    Path(tmp.name).replace(state_path)
    return f"{status} APS={data['asof']} orders={data['orders_at']} rows={record['rows']} lots={record['lots']}"


def make_report():
    root = archive_directory()
    if root is None or not STORE.is_file():
        raise ValueError("로컬 수집 자료 또는 재작업 목록이 없습니다.")
    return build_public_report(read_report(root), load_targets())


def publish(github, data):
    validate_report(data)
    path = "contents/" + PUBLIC_PATH
    current = github.request(path + "?ref=main")
    previous = json.loads(gzip.decompress(base64.b64decode(current["content"])))
    if previous == data:
        return "unchanged"
    if any(data[key] < previous[key] for key in ("asof", "collected", "orders_at")):
        raise ValueError("수집본이 현재 게시본보다 오래되었습니다.")
    github.request(path, {
        "branch": "main",
        "sha": current["sha"],
        "message": "Update C-site order progress and rework list",
        "content": base64.b64encode(encode_report(data)).decode("ascii"),
    }, method="PUT")
    return "published"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true", help="Update the PUBLIC dashboard snapshot on GitHub main")
    parser.add_argument("--auto", action="store_true", help="Skip verified inputs when running on a schedule")
    args = parser.parse_args()
    if args.auto and not args.publish:
        parser.error("--auto requires --publish")
    LOG_DIR.mkdir(exist_ok=True, parents=True)
    logging.basicConfig(handlers=[RotatingFileHandler(LOG_DIR / "orders.log", maxBytes=500_000,
                                                     backupCount=2, encoding="utf-8")],
                        level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        if args.publish:
            message = sync(args.auto)
        else:
            data = make_report()
            PUBLIC_FILE.parent.mkdir(exist_ok=True)
            tmp = PUBLIC_FILE.with_suffix(".tmp")
            tmp.write_bytes(encode_report(data))
            tmp.replace(PUBLIC_FILE)
            message = f"local APS={data['asof']} rows={len(data['details'])} lots={len(data['checks'])}"
        logging.info(message)
        if sys.stdout:
            print(message)
        return 0
    except CollectionPending as exc:
        logging.warning("Waiting: %s", exc)
        if sys.stderr:
            print(exc, file=sys.stderr)
        return 0 if args.auto else 1
    except Exception as exc:
        logging.error("Order publication failed: %s", type(exc).__name__)
        if sys.stderr:
            print("Order publication failed:", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
