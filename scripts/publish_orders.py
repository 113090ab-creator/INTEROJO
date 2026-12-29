"""Build the C-site public report locally. Only --publish updates GitHub."""

import argparse
import base64
import gzip
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from order_progress import archive_directory, read_report
from published_orders import PUBLIC_FILE, PUBLIC_PATH, build_public_report, encode_report
from rework_targets import STORE, load_targets


def make_report():
    root = archive_directory()
    if root is None or not STORE.is_file():
        raise ValueError("로컬 수집 자료 또는 재작업 목록이 없습니다.")
    return build_public_report(read_report(root), load_targets())


def publish(github, data):
    path = "contents/" + PUBLIC_PATH
    current = github.request(path + "?ref=main")
    previous = json.loads(gzip.decompress(base64.b64decode(current["content"])))
    if previous == data:
        return "unchanged"
    if (data["asof"], data["collected"]) < (previous["asof"], previous["collected"]):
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
    args = parser.parse_args()
    log_dir = ROOT / "outputs" / "snapshot_scheduler"
    log_dir.mkdir(exist_ok=True, parents=True)
    logging.basicConfig(filename=log_dir / "orders.log", level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        data = make_report()
        if args.publish:
            from dispatch_snapshot_refresh import GitHub, github_token
            status = publish(GitHub(github_token()), data)
        else:
            PUBLIC_FILE.parent.mkdir(exist_ok=True)
            tmp = PUBLIC_FILE.with_suffix(".tmp")
            tmp.write_bytes(encode_report(data))
            tmp.replace(PUBLIC_FILE)
            status = "local"
        message = f"{status} APS={data['asof']} rows={len(data['details'])} lots={len(data['checks'])}"
        logging.info(message)
        if sys.stdout:
            print(message)
        return 0
    except Exception as exc:
        logging.error("Order publication failed: %s", type(exc).__name__)
        if sys.stderr:
            print("Order publication failed:", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
