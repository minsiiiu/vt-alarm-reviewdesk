import contextlib
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from vt_review.demo import DEMO_POLICY, channel_rows, run
from vt_review.policy import flagged, flatten_ablation, policy_metrics
from vt_review.storage import ReviewRepository, ReviewStorageError


class PolicyTests(unittest.TestCase):
    def test_flip_surfaces_false_negative_without_changing_prediction(self):
        rows = list(channel_rows("a", 1, 0.35, "111", (0.71, 0.38, 0.34)))
        features = flatten_ablation(rows)
        self.assertEqual(features[0]["baseline_pred"], 0)
        self.assertTrue(flagged(features[0], DEMO_POLICY))
        self.assertEqual(policy_metrics(features, DEMO_POLICY)["fn_reviewed"], 1)

    def test_unsupported_channel_ablation_is_flagged(self):
        rows = list(channel_rows("a", 0, 0.20, "101", (None, None, 0.19)))
        event = flatten_ablation(rows)[0]
        self.assertEqual(event["unsupported"], 1)
        self.assertTrue(flagged(event, DEMO_POLICY))

    def test_rejects_duplicate_channel_rows(self):
        rows = list(channel_rows("a", 0, 0.20, "111", (0.21, 0.21, 0.20)))
        with self.assertRaises(ValueError):
            flatten_ablation([*rows, rows[0]])

    def test_demo_reports_unreviewed_false_negative(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            run()
        result = json.loads(output.getvalue())
        self.assertEqual(result["review_candidates"], ["demo-a", "demo-c"])
        self.assertEqual(result["original_false_negatives"], 2)
        self.assertEqual(result["false_negatives_in_review"], 1)
        self.assertEqual(result["history_entries"], 1)


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "review.sqlite3"

    def test_honors_record_scope_and_rejects_reassignment(self):
        db = ReviewRepository(self.db_path)
        db.save("a", "record-a", "검토 중", "판정 보류", "낮음", "")
        with self.assertRaises(ReviewStorageError):
            db.save("a", "record-b", "검토 중", "판정 보류", "낮음", "")
        self.assertIsNone(db.get("a", record="record-b"))
        self.assertEqual(len(db.history("a", record="record-a")), 1)

    def test_preexisting_sidecar_blocks_creation(self):
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                sidecar = self.db_path.with_name(self.db_path.name + suffix)
                sidecar.write_bytes(b"synthetic marker")
                with self.assertRaises(ReviewStorageError):
                    ReviewRepository(self.db_path)
                self.assertFalse(self.db_path.exists())
                self.assertEqual(sidecar.read_bytes(), b"synthetic marker")
                sidecar.unlink()

    def test_refuses_to_modify_unrelated_database(self):
        with contextlib.closing(sqlite3.connect(self.db_path)) as db:
            with db:
                db.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY)")
        before = self.db_path.read_bytes()
        with self.assertRaises(ReviewStorageError):
            ReviewRepository(self.db_path)
        self.assertEqual(self.db_path.read_bytes(), before)

    def test_rejects_feedback_in_data_root(self):
        with patch.dict("os.environ", {"VTAC_DATA_ROOT": str(self.db_path.parent)}):
            with self.assertRaises(ReviewStorageError):
                ReviewRepository(self.db_path)
        self.assertFalse(self.db_path.exists())

    def test_completed_review_needs_an_assessment(self):
        db = ReviewRepository(self.db_path)
        with self.assertRaises(ReviewStorageError):
            db.save("a", "record-a", "검토 완료", "판정 보류", "낮음", "")
        self.assertIsNone(db.get("a"))
