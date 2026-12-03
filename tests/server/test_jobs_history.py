"""T-015/T-019 history ordering, deletion and corrupt-directory safety."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from unittest_api import ApiTestCase
from api_helpers import seed_job


class JobHistoryTests(ApiTestCase):
    def test_empty_and_isomorphic_descending_history(self):
        response = self.client.get("/api/jobs")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"jobs": []})
        for job_id in ("20260101-a", "20260103-c", "20260102-b"):
            seed_job(self.runner.store, job_id, status="succeeded")
        payload = self.client.get("/api/jobs").json()["jobs"]
        self.assertEqual([item["id"] for item in payload], ["20260103-c", "20260102-b", "20260101-a"])
        for item in payload:
            self.assertEqual(item, self.client.get("/api/jobs/{0}".format(item["id"])).json())
            self.assertEqual(
                set(item),
                {"id", "status", "stage", "percent", "failed_unit_count", "error", "artifacts"},
            )
            self.assertEqual(item["failed_unit_count"], 0)

    def test_completed_partial_row_is_isomorphic_and_carries_count(self):
        """T-063：``completed_partial`` 行同样 7 字段，``failed_unit_count`` 同构。"""
        seed_job(self.runner.store, "20260104-partial", status="completed_partial",
                 failed_unit_count=3)
        seed_job(self.runner.store, "20260103-c", status="succeeded")
        payload = self.client.get("/api/jobs").json()["jobs"]
        self.assertEqual([item["id"] for item in payload], ["20260104-partial", "20260103-c"])
        row = payload[0]
        self.assertEqual(row["status"], "completed_partial")
        self.assertEqual(row["failed_unit_count"], 3)
        self.assertEqual(row, self.client.get("/api/jobs/20260104-partial").json())
        self.assertEqual(set(row), {"id", "status", "stage", "percent",
                                    "failed_unit_count", "error", "artifacts"})

    def test_terminal_delete_removes_whole_directory_and_history_row(self):
        for status in ("succeeded", "completed_partial", "failed", "cancelled"):
            with self.subTest(status=status):
                job_id = "terminal-{0}".format(status)
                seed_job(self.runner.store, job_id, status=status, artifacts=True)
                root = self.runner.store.paths(job_id).root
                (root / "work" / "nested").mkdir(parents=True)
                (root / "work" / "nested" / "intermediate.bin").write_bytes(b"must disappear")
                (root / "work" / "cancel.flag").write_text("x", encoding="utf-8")
                response = self.client.delete("/api/jobs/{0}".format(job_id))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {"id": job_id, "deleted": True})
                self.assertFalse(root.exists())
                self.assertNotIn(job_id, [item["id"] for item in self.client.get("/api/jobs").json()["jobs"]])
                with self.assertRaises(Exception):
                    self.runner.status(job_id)

    def test_nonterminal_delete_409_preserves_every_file(self):
        for status in ("queued", "running"):
            with self.subTest(status=status):
                job_id = "active-{0}".format(status)
                seed_job(self.runner.store, job_id, status=status, artifacts=True)
                root = self.runner.store.paths(job_id).root
                before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
                response = self.client.delete("/api/jobs/{0}".format(job_id))
                self.assert_error(response, 409, "job_not_deletable")
                after = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
                self.assertEqual(after, before)

    def test_cancelling_delete_200_removes_whole_directory(self):
        """T-032：无活动执行者的 cancelling 任务删除返回 200，作业目录被清空。"""
        job_id = "active-cancelling"
        seed_job(self.runner.store, job_id, status="cancelling", artifacts=True)
        root = self.runner.store.paths(job_id).root
        (root / "work" / "nested").mkdir(parents=True, exist_ok=True)
        (root / "work" / "nested" / "intermediate.bin").write_bytes(b"must disappear")
        self.assertTrue(root.exists())
        response = self.client.delete("/api/jobs/{0}".format(job_id))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"id": job_id, "deleted": True})
        self.assertFalse(root.exists())
        self.assertNotIn(job_id, [item["id"] for item in self.client.get("/api/jobs").json()["jobs"]])

    def test_missing_delete_404(self):
        self.assert_error(self.client.delete("/api/jobs/job-missing"), 404, "job_not_found")

    def test_corrupt_job_json_is_not_deleted_or_listed(self):
        root = self.runner.store.paths("corrupt-job").ensure().root
        (root / "job.json").write_text("{broken json", encoding="utf-8")
        (root / "work").mkdir(exist_ok=True)
        (root / "work" / "valuable.bin").write_bytes(b"retain")
        response = self.client.delete("/api/jobs/corrupt-job")
        body = self.assert_error(response, 409, "job_not_deletable")
        self.assertTrue(root.is_dir())
        self.assertEqual((root / "work" / "valuable.bin").read_bytes(), b"retain")
        query = self.client.get("/api/jobs/corrupt-job")
        query_body = self.assert_error(query, 500, "job_state_invalid")
        listed_ids = [item["id"] for item in self.client.get("/api/jobs").json()["jobs"]]
        self.assertNotIn("corrupt-job", listed_ids)
        print(json.dumps({"case": "corrupt_job_json", "delete_status": response.status_code,
                          "delete_error": body, "query_status": query.status_code,
                          "query_error": query_body, "list_status": 200, "listed": "corrupt-job" in listed_ids,
                          "directory_preserved": root.is_dir(),
                          "risk": "unreadable state is retained for operator inspection; GET uses existing 500 job_state_invalid contract"}, ensure_ascii=False))

    def test_orphan_directory_without_job_json_is_not_guessed_deleted(self):
        root = self.runner.store.paths("orphan-job").ensure().root
        (root / "input").mkdir(exist_ok=True)
        (root / "input" / "source.mp4").write_bytes(b"orphan upload")
        (root / "work").mkdir(exist_ok=True)
        (root / "work" / "partial.bin").write_bytes(b"partial")
        response = self.client.delete("/api/jobs/orphan-job")
        body = self.assert_error(response, 404, "job_not_found")
        self.assertTrue(root.is_dir())
        self.assertEqual((root / "input" / "source.mp4").read_bytes(), b"orphan upload")
        query = self.client.get("/api/jobs/orphan-job")
        query_body = self.assert_error(query, 404, "job_not_found")
        listed_ids = [item["id"] for item in self.client.get("/api/jobs").json()["jobs"]]
        self.assertNotIn("orphan-job", listed_ids)
        print(json.dumps({"case": "orphan_directory", "delete_status": response.status_code,
                          "delete_error": body, "query_status": query.status_code,
                          "query_error": query_body, "list_status": 200, "listed": "orphan-job" in listed_ids,
                          "directory_preserved": root.is_dir(),
                          "risk": "identity/state cannot be established; manual cleanup required"}, ensure_ascii=False))
