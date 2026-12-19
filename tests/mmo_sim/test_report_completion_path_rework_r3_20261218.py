"""REWORK r3 (A13): `reports/report.py._load_completion` liest die
Abschluss-Guard/Plan/Final-Dateien. Nach der Laengenbegrenzung schreibt
`store._completion_*_path` bei langem section_id/chrononaut_id DIGEST-
benannt (bounded_filename, >200 Byte). Der Audit-Leser MUSS denselben
Namen aufloesen -- sonst meldet er einen real aufgezeichneten Abschluss
faelschlich als 'fehlt' (genau der belegte 201-Byte-SIBYLLE-Guard der
realen Fuenferkennung). Diese Tests binden Writer und Leser aneinander,
pruefen das Kompat-Fenster (200, 255] fuer Alt-Dateien und den End-to-End-
Pfad durch `_load_completion`.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from mmo_sim.core import store
from mmo_sim.reports import report as rpt


class ReportCompletionPathReworkR3(unittest.TestCase):
    def _run_dir(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="rpt-r3-"))
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        (d / "completion").mkdir()
        return d

    def test_writer_reader_agree_on_digest_name(self):
        run = self._run_dir()
        tid = "local-p5911138aad08447b-" + "A" * 200
        sid = tid + "-section"
        cid = "CHR-MVSS"
        natural = f"{cid}__{sid}.json"
        # Ueberlanger natuerlicher Name -> Writer waehlt den Digest-Namen.
        self.assertGreater(len(natural.encode("utf-8")), 200)
        wpath = store._completion_guard_path(run, cid, sid)
        self.assertNotEqual(wpath.name, natural)
        wpath.write_text("{}", encoding="utf-8")
        # Der ALTE Leser haette hier (natuerlicher Name) nichts gefunden.
        self.assertFalse((run / "completion" / natural).exists())
        # Der NEUE Leser loest exakt die geschriebene Digest-Datei auf.
        rel = rpt._completion_rel(run, "completion_guard", (cid, sid), f"{cid}__{sid}", ".json")
        self.assertEqual(rel, f"completion/{wpath.name}")

    def test_short_natural_name_unchanged(self):
        run = self._run_dir()
        sid = "sec-short"
        cid = "CHR-X"
        wpath = store._completion_guard_path(run, cid, sid)
        self.assertEqual(wpath.name, f"{cid}__{sid}.json")
        wpath.write_text("{}", encoding="utf-8")
        rel = rpt._completion_rel(run, "completion_guard", (cid, sid), f"{cid}__{sid}", ".json")
        self.assertEqual(rel, f"completion/{cid}__{sid}.json")

    def test_compat_window_legacy_natural_found(self):
        # Ein UNTER dem alten Schema natuerlich benannter Guard im Fenster
        # (200, 255] muss weiter gefunden werden, obwohl der Writer jetzt
        # den Digest-Namen waehlen wuerde -- kein Datenverlust an Altstand.
        run = self._run_dir()
        cid = "CHR-MVSS"
        sid = "x" * 200
        natural = f"{cid}__{sid}.json"
        self.assertGreater(len(natural.encode("utf-8")), 200)
        self.assertLessEqual(len(natural.encode("utf-8")), 255)
        (run / "completion" / natural).write_text("{}", encoding="utf-8")
        rel = rpt._completion_rel(run, "completion_guard", (cid, sid), f"{cid}__{sid}", ".json")
        self.assertEqual(rel, f"completion/{natural}")

    def test_load_completion_finds_digest_named_guard(self):
        run = self._run_dir()
        tid = "local-p5911138aad08447b-" + "B" * 200
        sid = tid + "-section"
        pk = "guest1"
        cid = "CHR-MVSS"
        wpath = store._completion_guard_path(run, cid, sid)
        self.assertNotEqual(wpath.name, f"{cid}__{sid}.json")
        wpath.write_text(
            json.dumps({
                "persona_key": pk, "chrononaut_id": cid, "section_id": sid,
                "table_id": tid, "status": "completed",
            }),
            encoding="utf-8",
        )
        out = rpt._load_completion(run, tid, sid, [pk], {pk: cid}, None, [], [])
        # Der real aufgezeichnete Guard wird gefunden, nicht als 'fehlt' gemeldet.
        self.assertIn(pk, out["guards"])
        self.assertNotIn(
            f"Abschluss-Guard fuer {pk!r} fehlt -- nicht aufgezeichnet.",
            out["partial_reasons"],
        )


if __name__ == "__main__":
    unittest.main()
