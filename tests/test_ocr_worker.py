# -*- coding: utf-8 -*-
"""Проверка переиспользования процесса RapidOCR без запуска тяжёлой модели."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import text_extractor  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import TextExtractor  # noqa: E402


STUB_RAPIDOCR = "\n".join([
    "import os",
    "from pathlib import Path",
    "_log = os.environ['PREOP_TEST_WORKER_LOG']",
    "class LangRec:",
    "    CYRILLIC = 'cyrillic'",
    "class ModelType:",
    "    MOBILE = 'mobile'",
    "class OCRVersion:",
    "    PPOCRV5 = 'ppocrv5'",
    "class _Result:",
    "    def __init__(self, text):",
    "        self.txts = [text]",
    "        self.scores = [1.0]",
    "class RapidOCR:",
    "    def __init__(self, params):",
    "        if os.getenv('PREOP_TEST_STDOUT_NOISE') == '1':",
    "            print('noise from model init')",
    "        with open(_log, 'a', encoding='utf-8') as fh:",
    "            fh.write('START\\n')",
    "    def __call__(self, image):",
    "        if os.getenv('PREOP_TEST_STDOUT_NOISE') == '1':",
    "            print('noise from page inference')",
    "        with open(_log, 'a', encoding='utf-8') as fh:",
    "            fh.write('PAGE ' + Path(image).name + '\\n')",
    "        return _Result('Общий анализ крови ' + Path(image).stem)",
    "",
])


class RapidOcrWorkerTests(unittest.TestCase):
    def test_environment_reuses_cache_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "ocr-cache")
            ex = TextExtractor(Settings(storage_dir=tmp, ocr_cache_dir=cache))
            env = ex._rapidocr_environment()
            self.assertEqual(env["HOME"], os.path.join(cache, "rapidocr-home"))
            self.assertTrue(os.path.isdir(env["XDG_CACHE_HOME"]))

    @unittest.skipIf(text_extractor.pymupdf is None, "PyMuPDF не установлен")
    def test_single_worker_process_is_reused_for_all_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub_dir = Path(tmp) / "stub"
            (stub_dir / "rapidocr").mkdir(parents=True)
            (stub_dir / "rapidocr" / "__init__.py").write_text(STUB_RAPIDOCR, encoding="utf-8")
            marker = Path(tmp) / "worker.log"
            env = os.environ.copy()
            env.update({
                "HOME": tmp,
                "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
                "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": str(stub_dir) + os.pathsep + env.get("PYTHONPATH", ""),
                "PREOP_TEST_WORKER_LOG": str(marker),
                "PREOP_TEST_STDOUT_NOISE": "1",
            })

            pdf = text_extractor.pymupdf.open()
            for _ in range(3):
                pdf.new_page()
            ex = TextExtractor(Settings(storage_dir=tmp))
            ex._rapidocr_environment = lambda: env
            ex._rapidocr_worker_command = lambda exe: [
                sys.executable, str(ROOT / "deploy" / "rapidocr-ru"), "--worker"]
            ex._rapidocr_executable = lambda: "fake-rapidocr"
            try:
                results = ex._rapidocr_candidates(pdf, [0, 1, 2])
                second = ex._rapidocr_candidates(pdf, [0, 1])
            finally:
                ex.close()
                pdf.close()

            self.assertEqual(sorted(results), [0, 1, 2])
            self.assertEqual(results[0], "Общий анализ крови page-1")
            self.assertEqual(results[2], "Общий анализ крови page-3")
            self.assertEqual(second, {0: "Общий анализ крови page-1",
                                      1: "Общий анализ крови page-2"})
            lines = marker.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines.count("START"), 1, lines)
            self.assertEqual([line for line in lines if line.startswith("PAGE ")], [
                "PAGE page-1.png", "PAGE page-2.png", "PAGE page-3.png",
                "PAGE page-1.png", "PAGE page-2.png"])
            self.assertEqual(ex.stats["rapidocr_worker_starts"], 1)
            self.assertEqual(ex.stats["rapidocr_worker_pages"], 5)
            self.assertEqual(ex.stats["rapidocr_cli_pages"], 0)

    def test_worker_text_matches_legacy_single_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub_dir = Path(tmp) / "stub"
            (stub_dir / "rapidocr").mkdir(parents=True)
            (stub_dir / "rapidocr" / "__init__.py").write_text(STUB_RAPIDOCR, encoding="utf-8")
            marker = Path(tmp) / "worker.log"
            env = os.environ.copy()
            env.update({
                "HOME": tmp,
                "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
                "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": str(stub_dir) + os.pathsep + env.get("PYTHONPATH", ""),
                "PREOP_TEST_WORKER_LOG": str(marker),
            })
            wrapper = str(ROOT / "deploy" / "rapidocr-ru")
            image = Path(tmp) / "page-7.png"
            image.write_bytes(b"stub")
            legacy = subprocess.run(
                [sys.executable, wrapper, str(image)], env=env,
                capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(legacy.returncode, 0, legacy.stderr)
            legacy_text = "\n".join(
                line.strip() for line in legacy.stdout.splitlines() if line.strip())
            self.assertEqual(legacy_text, "Общий анализ крови page-7")

            ex = TextExtractor(Settings(storage_dir=tmp))
            ex._rapidocr_environment = lambda: env
            ex._rapidocr_executable = lambda: "fake-rapidocr"
            ex._rapidocr_worker_command = lambda exe: [
                sys.executable, wrapper, "--worker"]
            try:
                worker_text = ex._rapidocr_read_page(
                    "fake-rapidocr", str(image), tmp, env)
            finally:
                ex.close()
            self.assertEqual(worker_text, legacy_text)

    def test_legacy_cli_stays_as_fallback(self):
        ex = TextExtractor(Settings(storage_dir=tempfile.mkdtemp()))
        ex._rapidocr_worker_disabled = True
        with mock.patch.object(text_extractor.rapid_reader, "read_page",
                               side_effect=ImportError("no rapidocr")):
            with mock.patch.object(ex, "_rapidocr_text_from_file", return_value="legacy text") as cli:
                try:
                    self.assertEqual(
                        ex._rapidocr_read_page("fake-rapidocr", "page.png", "tmp", {}),
                        "legacy text")
                finally:
                    ex.close()
        cli.assert_called_once()
        self.assertEqual(ex.stats["rapidocr_cli_pages"], 1)

    def test_prune_keeps_rapidocr_model_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / ".ocr-cache"
            model = cache / "rapidocr-home" / "cache" / "model.onnx"
            model.parent.mkdir(parents=True)
            model.write_bytes(b"model weights")
            old_text_cache = cache / "old.json"
            old_text_cache.write_text("{}", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(ROOT / "deploy" / "preop-prune-uploads"),
                 "--storage", tmp],
                capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(model.is_file())
            self.assertFalse(old_text_cache.exists())

    def test_orchestrator_closes_worker_and_returns_timings(self):
        orch = Orchestrator(Settings(storage_dir=tempfile.mkdtemp()))
        closed = []
        orch.extractor.close = lambda: closed.append(True)
        with mock.patch.object(orch, "_process",
                               return_value={"timings": {"extraction_seconds": 0.5}}):
            result = orch.process([])
        self.assertEqual(closed, [True])
        self.assertIn("total_seconds", result["timings"])
        self.assertEqual(result["timings"]["extraction_seconds"], 0.5)
        self.assertIn("rapidocr_seconds", result["timings"])

        with mock.patch.object(orch, "_process", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                orch.process([])
        self.assertEqual(closed, [True, True])


if __name__ == "__main__":
    unittest.main()
