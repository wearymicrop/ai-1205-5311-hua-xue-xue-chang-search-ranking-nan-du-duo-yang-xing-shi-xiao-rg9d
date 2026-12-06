"""End-to-end integration tests for CLI, HTTP API, and WAL propagation (5311)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ski_resort_rank.cli import SkiRankPipelineRunner
from ski_resort_rank.server import build_http_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = PROJECT_ROOT / "configs/ski_rank_policy.json"
SEED_PATH = PROJECT_ROOT / "sample_data/resort_inventory_seed.json"


class TestEndToEnd5311(unittest.TestCase):
    def _request_json(self, url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = Request(url, data=body, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_full_pipeline_excludes_windhold_and_conserves_tier_quotas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = SkiRankPipelineRunner(Path(tmp) / "ski.db", POLICY_PATH, SEED_PATH)
            out = runner.execute_ranking(
                request_id="E2E-SKI-01",
                pass_intent="LOCAL_DAY",
                skill_tier="BLUE",
                season_month=12,
                top_k=6,
                relevant_resorts=["RES-CHONGLI-TAIWOO", "RES-JILIN-BEIDAHU"],
            )
            slate = out["final_slate"]
            self.assertEqual(slate["status_code"], "OK")
            self.assertTrue(slate["quota_conservation_ok"])
            self.assertEqual(len(slate["items"]), 6)
            rejected_ids = [r["resort_id"] for r in out["rejected_resorts"]]
            self.assertIn("RES-SHANXI-WINDHOLD", rejected_ids)

    def test_wal_propagation_quota_and_lift_updates_reflect_in_final_audit(self) -> None:
        """ + quota & lift version bumps in WAL propagate to final reranked slate & audit."""
        with tempfile.TemporaryDirectory() as tmp:
            runner = SkiRankPipelineRunner(Path(tmp) / "ski.db", POLICY_PATH, SEED_PATH)
            q2 = runner.slot_ledger.publish_policy(
                expected_version=1,
                author="ops_lead",
                tier_shares={"GREEN": 0.50, "BLUE": 0.50, "BLACK": 0.0, "PARK": 0.0},
            )
            l2 = runner.lift_fence.publish_update(
                expected_version=1,
                author="patrol",
                lift_rules=[
                    {
                        "rule_id": "R-AVAL-BEIDAHU",
                        "resort_id": "RES-JILIN-BEIDAHU",
                        "rule_type": "AVALANCHE_CLOSURE",
                        "status": "CLOSED",
                        "reason_code": "UPPER_BOWL_AVALANCHE",
                    }
                ],
            )
            self.assertEqual(q2.version, 2)
            self.assertEqual(l2.version, 2)
            out = runner.execute_ranking(
                request_id="E2E-PROP-02",
                pass_intent="LOCAL_DAY",
                skill_tier="GREEN",
                season_month=1,
                top_k=4,
            )
            self.assertEqual(out["quota_version"], 2)
            self.assertEqual(out["lift_version"], 2)
            self.assertEqual(out["final_slate"]["target_quotas"]["BLACK"], 0)
            rejected_ids = [r["resort_id"] for r in out["rejected_resorts"]]
            self.assertIn("RES-JILIN-BEIDAHU", rejected_ids)

    def test_http_server_healthz_routes_execute_and_409_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = build_http_server("127.0.0.1", 0, Path(tmp) / "ski.db", POLICY_PATH, SEED_PATH)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                st, hz = self._request_json(f"{base}/healthz")
                self.assertEqual(st, 200)
                self.assertEqual(hz["wal_status"].lower(), "wal")

                st, rts = self._request_json(f"{base}/routes")
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(rts["routes"]), 9)

                st, ex = self._request_json(
                    f"{base}/api/v1/rank/execute",
                    "POST",
                    {"request_id": "HTTP-SKI-1", "pass_intent": "NIGHT_PASS", "skill_tier": "GREEN", "night_preference": True, "top_k": 5},
                )
                self.assertEqual(st, 200)
                self.assertEqual(ex["final_slate"]["status_code"], "OK")

                st, conflict = self._request_json(
                    f"{base}/api/v1/quotas/publish",
                    "POST",
                    {"expected_version": 99, "tier_shares": {"GREEN": 0.5, "BLUE": 0.5}},
                )
                self.assertEqual(st, 409)
                self.assertEqual(conflict["error"], "QUOTA_VERSION_CONFLICT")
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=3)

    def test_http_module_endpoints_features_intent_decay_quotas_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = build_http_server("127.0.0.1", 0, Path(tmp) / "ski.db", POLICY_PATH, SEED_PATH)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                s1, fm = self._request_json(f"{base}/api/v1/features/mix", "POST", {"season_month": 12})
                s2, ir = self._request_json(f"{base}/api/v1/rank/intent", "POST", {"pass_intent": "EPIC", "skill_tier": "BLACK"})
                s3, sd = self._request_json(f"{base}/api/v1/snowpack/decay", "POST", {"ambient_temp_c": 4.0, "hours_since_grooming": 10.0})
                s4, qa = self._request_json(f"{base}/api/v1/quotas/active?top_k=7", "GET")
                s5, au = self._request_json(f"{base}/api/v1/audit/entries", "GET")
                self.assertEqual((s1, s2, s3, s4, s5), (200, 200, 200, 200, 200))
                self.assertEqual(fm["status_code"], "OK")
                self.assertEqual(ir["decision_label"], "ACCEPT")
                self.assertLess(sd["melt_decay_factor"], 1.0)
                self.assertEqual(sum(qa["plan"]["quotas_by_tier"].values()), 7)
                self.assertEqual(au["count"], 0)
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=3)

    def test_cli_demo_and_degraded_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli_ski.db"
            env = {"PYTHONPATH": str(PROJECT_ROOT / "src")}
            demo = subprocess.run(
                [sys.executable, "-m", "ski_resort_rank.cli", "--db", str(db_path), "demo"],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            demo_json = json.loads(demo.stdout)
            self.assertEqual(demo_json["case_count"], 3)
            self.assertEqual(demo_json["wal_status"].lower(), "wal")

            deg = subprocess.run(
                [sys.executable, "-m", "ski_resort_rank.cli", "--db", str(db_path), "degraded"],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            deg_json = json.loads(deg.stdout)
            self.assertEqual(deg_json["case_count"], 3)
            statuses = [c["features"]["status_code"] for c in deg_json["cases"]]
            self.assertIn("ALL_OOD_REJECTED", statuses)
            self.assertIn("EMPTY_RESORT_INPUT", statuses)

    def test_cli_publish_quota_conflict_and_audit_dump_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli_pub.db"
            quota_file = Path(tmp) / "quota.json"
            quota_file.write_text(json.dumps({"tier_shares": {"GREEN": 0.4, "BLUE": 0.6}}), encoding="utf-8")
            export_file = Path(tmp) / "audit_export.json"
            env = {"PYTHONPATH": str(PROJECT_ROOT / "src")}

            subprocess.run(
                [sys.executable, "-m", "ski_resort_rank.cli", "--db", str(db_path), "demo"],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            stale = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ski_resort_rank.cli",
                    "--db",
                    str(db_path),
                    "publish-quota",
                    "--input",
                    str(quota_file),
                    "--expected-version",
                    "55",
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(stale.returncode, 2)

            dumped = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ski_resort_rank.cli",
                    "--db",
                    str(db_path),
                    "audit-dump",
                    "--export",
                    str(export_file),
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            dump_json = json.loads(dumped.stdout)
            self.assertGreaterEqual(dump_json["count"], 3)
            self.assertTrue(export_file.is_file())


if __name__ == "__main__":
    unittest.main()
