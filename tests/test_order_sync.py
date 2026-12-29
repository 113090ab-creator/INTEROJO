import base64
from dataclasses import dataclass
import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from order_progress import CollectionPending, collection_state, latest_order_sources
from published_orders import encode_report, latest_report, PUBLIC_PATH
from scripts import publish_orders as pub


@dataclass
class Snapshot:
    collected: str


def report():
    return dict(asof="2026-12-29T14:00:00+09:00", collected="2026-12-29T15:35:00+09:00",
                orders_at="2026-12-29T15:30:00+09:00", external=[{}], checks=[], target_rows=[],
                details=[["2027-01-18", "고객", "TEST", "X1", "제품", 100, "95%", "94%", 5, 6]],
                monthly=[["전체", 100, 5, "95%", 0, 5, 6, "94%", 0, 6]],
                customers={"전체": []}, stock={"전체": []})


class SyncTests(unittest.TestCase):
    def test_completed_jobs_only(self):
        with tempfile.TemporaryDirectory() as root_name:
            root = Path(root_name)
            (root / "db").mkdir()
            db = sqlite3.connect(root / "db/business.sqlite3")
            try:
                db.executescript("""
                    CREATE TABLE runs(id, finished_at, status);
                    CREATE TABLE job_results(id, run_id, job, status, at);
                    CREATE TABLE snapshots(id, job);
                    CREATE TABLE snapshot_observations(snapshot_id, observed_at);
                    INSERT INTO runs VALUES (1, NULL, 'running');
                """)
                for i, job in enumerate(("aps-plan", "order-status-detail", "prod-request-domestic")):
                    db.execute("INSERT INTO snapshots VALUES (?,?)", (i, job))
                    db.execute("INSERT INTO snapshot_observations VALUES (?, '12:00')", (i,))
                    db.execute("INSERT INTO job_results VALUES (?,1,?,'passed','12:01')", (i, job))
                db.commit()
                with self.assertRaises(CollectionPending):
                    collection_state(root)
                db.execute("UPDATE runs SET finished_at='12:02',status='passed'")
                db.commit()
                self.assertEqual(collection_state(root)["aps-plan"], [0, "12:00"])
                db.execute("UPDATE job_results SET status='failed' WHERE job='order-status-detail'")
                db.commit()
                with self.assertRaises(CollectionPending):
                    collection_state(root)
            finally:
                db.close()

    def test_sales_only_update_preserves_aps_and_reference_time(self):
        state = {"order-status-detail": [1, "16:00"], "prod-request-domestic": [2, "15:30"]}
        def read(s):
            return {k: s.collected for k in [*state, "product-names"]}
        snapshot = Snapshot("15:35")
        result = latest_order_sources(snapshot, state, read)
        self.assertEqual(result["order-status-detail"], "16:00")
        self.assertEqual(result["product-names"], "15:35")
        self.assertEqual(snapshot.collected, "15:35")

    def test_public_refresh_keeps_last_success(self):
        local = report()
        updated = dict(local, orders_at="2026-12-29T16:00:00+09:00")
        self.assertIs(latest_report(None, local, updated), updated)
        self.assertIs(latest_report(updated, local, None), updated)
        self.assertIs(latest_report(updated, local, local), updated)

    def test_open_view_reloads_newer_orders_without_resetting_search(self):
        old = report()
        new = dict(old, orders_at="2026-12-29T16:00:00+09:00")
        with (patch("order_progress_view.load_public_report", return_value=old),
              patch("order_progress_view.remote_report", return_value=new)):
            t = AppTest.from_string("""
from order_progress_view import render_orders
render_orders(None, lambda frame, sheet_name: b"test", auto_refresh=True)
""")
            t.session_state["published_order_view"] = old
            t.session_state["order_query"] = "X1"
            t.run()
        self.assertFalse(t.exception)
        self.assertEqual(t.session_state["published_order_view"], new)
        self.assertEqual(t.session_state["order_query"], "X1")
        self.assertTrue(any("APS 수집 이후" in x.value for x in t.caption))

    def test_changed_aps_or_orders_only_writes_the_projected_file(self):
        old = report()
        for key in ("orders_at", "collected"):
            new = dict(old, **{key: "2026-12-29T16:00:00+09:00"})
            github = Mock()
            github.request.return_value = dict(sha="v1", content=base64.b64encode(encode_report(old)))
            self.assertEqual(pub.publish(github, old), "unchanged")
            self.assertEqual(github.request.call_count, 1)
            self.assertEqual(pub.publish(github, new), "published")
            args, kwargs = github.request.call_args
            self.assertEqual(args[0], "contents/" + PUBLIC_PATH)
            self.assertEqual(kwargs["method"], "PUT")
            self.assertEqual(args[1]["sha"], "v1")
            self.assertEqual(json.loads(gzip.decompress(base64.b64decode(args[1]["content"]))), new)
            github.request.return_value = dict(sha="v2", content=base64.b64encode(encode_report(new)))
            with self.assertRaises(ValueError):
                pub.publish(github, old)

    def test_retries_after_failure_and_skips_only_verified_inputs(self):
        data = report()
        state = {"order-status-detail": [1, data["orders_at"]], "aps-plan": [2, data["collected"]]}
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(pub, "source_version", return_value=state) as version,
              patch.object(pub, "make_report", return_value=data),
              patch.object(pub, "github_client"),
              patch.object(pub, "publish", side_effect=[RuntimeError(), "published"]) as publish):
            path = Path(folder) / "checkpoint.json"
            with self.assertRaises(RuntimeError):
                pub.sync(True, path)
            self.assertFalse(path.exists())
            self.assertIn("published", pub.sync(True, path))
            self.assertEqual(pub.sync(True, path), "current")
            version.side_effect = [dict(state, targets="v2"), dict(state, targets="v3")]
            with self.assertRaises(CollectionPending):
                pub.sync(True, path)
            self.assertEqual(publish.call_count, 2)
