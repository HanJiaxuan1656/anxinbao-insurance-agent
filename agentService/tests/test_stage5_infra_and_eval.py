"""阶段五基础设施与评测脚本默认产出路径契约测试。"""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import eval_e2e, eval_rag


ROOT = Path(__file__).resolve().parents[2]
SERVICE_ROOT = ROOT / "agentService"


class Stage5InfraAndEvalTests(unittest.TestCase):
    def test_dockerfile_and_dockerignore_decouple_data_and_include_alembic(self):
        dockerfile = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
        dockerignore = (SERVICE_ROOT / ".dockerignore").read_text(encoding="utf-8")
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

        self.assertIn("COPY alembic.ini ./", dockerfile)
        self.assertIn("COPY alembic ./alembic", dockerfile)
        self.assertNotIn("COPY data ./data", dockerfile)
        self.assertIn("data/", dockerignore.splitlines())
        self.assertIn("./agentService/data:/app/data:ro", compose)

    def test_eval_e2e_defaults_collection_to_output_evaluation(self):
        self.assertEqual(eval_e2e.OUTPUT_DIR, ROOT / "output" / "evaluation")
        self.assertEqual(eval_e2e._collection_root(), eval_e2e.OUTPUT_DIR)

        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp)
            with patch.object(eval_e2e, "RESULTS_DIR", custom):
                self.assertEqual(eval_e2e._collection_root(), custom)

    def test_eval_rag_defaults_live_and_offline_outputs_to_output_evaluation(self):
        self.assertEqual(eval_rag.OUTPUT_DIR, ROOT / "output" / "evaluation" / "rag")
        self.assertTrue(eval_rag.ARCHIVE_DIR.exists())

        case = {
            "id": "c-1",
            "category": "clause",
            "product_id": 1,
            "clause_name": "demo.md",
            "evidence": [{"id": "e-1", "text": "等待期90天"}],
        }
        records = [
            {
                "mode": mode,
                "case_id": "c-1",
                "latency_ms": 10.0,
                "retrieved": [
                    {"product_id": 1, "clause_name": "demo.md", "content": "等待期90天"},
                ],
                "error": None,
            }
            for mode in eval_rag.MODES
        ]

        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            archive = fake_root / "docs" / "evaluation" / "results" / "2026-12-02-rag-30-4modes"
            archive.mkdir(parents=True)
            bench = fake_root / "bench.jsonl"
            bench.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")
            (archive / "records.jsonl").write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
                encoding="utf-8",
            )
            baseline_agg = eval_rag.aggregate(records, {"c-1": case})
            (archive / "report.json").write_text(
                json.dumps(baseline_agg, ensure_ascii=False), encoding="utf-8"
            )
            out_dir = fake_root / "output" / "evaluation" / "rag"
            with (
                patch.object(eval_rag, "RESULTS_DIR", archive.parent),
                patch.object(eval_rag, "OUTPUT_DIR", out_dir),
                redirect_stdout(io.StringIO()),
            ):
                rc = eval_rag.run_offline(archive, bench, write_report=False)
                self.assertEqual(rc, 0)
                self.assertFalse((archive / "report.md").exists())
                self.assertTrue((out_dir / f"offline-{archive.name}" / "report.md").is_file())
