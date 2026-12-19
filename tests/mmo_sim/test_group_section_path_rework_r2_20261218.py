#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_path_rework_r2_20261218.py -- REWORK r2 des
ENAMETOOLONG-Gruppenstart-Fixes (`BRIEF-rework-r2.md`, 2026-12-18). Der
unabhaengige Critic blockierte den r1-Stand mit zwei Befunden:

Befund 1 (Kompat-Fenster `(200, 255]` Byte): `bounded_filename` digestifiziert
ab 201 Byte natuerlichem Namen. VOR diesem Fix konnte ein natuerlicher Name
bis 234 Byte (`_atomic_write_json`-Familien: Tempsuffix-Limit 255-21=234) bzw.
bis 255 Byte (`Table.persist()`, kein Tempsuffix) tatsaechlich erfolgreich
geschrieben worden sein. Ein bereits VOR dem Deploy dieses Fixes in diesem
Fenster liegender Marker/Zaehler/Record/Tisch wuerde vom NEUEN bounded-Namen
verfehlt -- Rundenzaehler-Reset/doppelter Versand/verlorener Tisch (Verletzung
Invarianten 3/5).

Befund 2 (uebersehene Familie `Table._path`, 5 Call-Sites): `tables/<table_id>.
json` (Writer `Table.persist()`, Reader `Table.load`/`create_table_from_offer_
log`/`population_backup._table_status`/`lab/cli.py --resume-only-table`) nutzte
`table_id` OHNE Laengenbound -- `table_id` kann in `core.lobby_flow.py` aus
Member-Namen komponiert werden (gleiche Ueberlaengen-Klasse).

Fix: `mmo_sim/core/_pathnames.py` (neues Leaf-Modul, nur `hashlib`/`json`) traegt
jetzt `bounded_filename`/`legacy_natural_filename`/`resolve_for_read`/
`table_json_name`; `store.py` re-exportiert, `population_backup.py`/`lab/cli.py`
importieren das Leaf-Modul direkt (keine neue `store`-Importkante).

Pure `unittest.TestCase`, reale Produktionsfunktionen, keine Modellaufrufe.

Lauf: `python3 -m unittest
tests.mmo_sim.test_group_section_path_rework_r2_20261218 -v`"""
from __future__ import annotations

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import mmo_sim.core._pathnames as pathnames  # noqa: E402
import mmo_sim.core.population_backup as population_backup  # noqa: E402
import mmo_sim.core.recovery_ops as recovery_ops  # noqa: E402
import mmo_sim.core.save_correction as save_correction  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
import mmo_sim.lab.cli as lab_cli  # noqa: E402
from mmo_sim.domain.zeitriss import save_correction as save_correction_domain  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissTableSizePolicy  # noqa: E402

# Synthetische Identitaeten, gezielt in den beiden interessanten Fenstern
# konstruiert (nicht die reale CASE-Identitaet -- die liegt klar >255 Byte
# und testet daher NICHT das Kompat-Fenster selbst, s. BRIEF Kontext-Absatz:
# "Kein Live-Tisch liegt im Fenster (200,255]").
_WINDOW_TABLE_ID = "T" * 100  # natural "<tid>__<sid>" = 202 Byte, + suffix im Fenster
_WINDOW_SECTION_ID = "S" * 100
_WINDOW_REPAIR_KEY = "R" * 205  # natural + ".json" = 210 Byte, im Fenster (200,234]
_ABOVE_255_TABLE_ID = "U" * 300  # weit > 255 -- Legacy-Pfad nie probebar/vorhanden


class TestBefund1CompatWindowLegacyFallback(unittest.TestCase):
    """Befund 1: ein VOR diesem Fix unter dem alten Schema (natuerlicher
    Name, kein Bound) geschriebener Datensatz im Fenster `(200, 234]` bzw.
    `(200, 255]` Byte wird von den LESENDEN Zugriffen weiterhin gefunden --
    kein Rundenzaehler-Reset, kein doppelter Versand, kein 'nicht
    vorhanden'-Fehlurteil."""

    def test_open_round_legacy_marker_in_window_is_found_not_reset(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_name = pathnames.legacy_natural_filename(
                natural_stem=f"{_WINDOW_TABLE_ID}__{_WINDOW_SECTION_ID}", suffix=".open.json",
            )
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            self.assertLessEqual(len(legacy_name.encode("utf-8")), 234)
            group_rounds_dir = Path(d) / "save_corrections" / "_group_rounds"
            group_rounds_dir.mkdir(parents=True)
            legacy_path = group_rounds_dir / legacy_name
            legacy_payload = {
                "table_id": _WINDOW_TABLE_ID, "section_id": _WINDOW_SECTION_ID,
                "round": 7, "members": [{"persona_key": "p1"}],
            }
            legacy_path.write_text(json.dumps(legacy_payload), encoding="utf-8")

            # Der NEUE bounded-Pfad existiert (noch) nicht -- gefixter Code
            # MUSS trotzdem den Legacy-Marker finden, NICHT "kein Marker".
            bounded_path = save_correction._open_round_path(d, _WINDOW_TABLE_ID, _WINDOW_SECTION_ID)
            self.assertFalse(bounded_path.exists())
            self.assertTrue(save_correction.has_open_group_round(d, _WINDOW_TABLE_ID, _WINDOW_SECTION_ID))
            loaded = save_correction._load_open_round(d, _WINDOW_TABLE_ID, _WINDOW_SECTION_ID)
            self.assertEqual(loaded["round"], 7, "Legacy-Runde muss unveraendert gefunden werden, kein Reset.")

    def test_round_counter_legacy_counter_in_window_is_found_not_reset(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_name = pathnames.legacy_natural_filename(
                natural_stem=f"{_WINDOW_TABLE_ID}__{_WINDOW_SECTION_ID}", suffix=".json",
            )
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            self.assertLessEqual(len(legacy_name.encode("utf-8")), 234)
            group_rounds_dir = Path(d) / "save_corrections" / "_group_rounds"
            group_rounds_dir.mkdir(parents=True)
            (group_rounds_dir / legacy_name).write_text(
                json.dumps({"table_id": _WINDOW_TABLE_ID, "section_id": _WINDOW_SECTION_ID, "round": 5}),
                encoding="utf-8",
            )
            n = save_correction._next_round_no(d, _WINDOW_TABLE_ID, _WINDOW_SECTION_ID)
            self.assertEqual(n, 6, "muss den Legacy-Zaehler (5) weiterzaehlen, NICHT bei 1 neu beginnen.")
            # Nach dem ersten Schreiben liegt der Zaehler jetzt auf dem NEUEN
            # bounded-Pfad -- ein Folgeaufruf liest direkt von dort weiter.
            n2 = save_correction._next_round_no(d, _WINDOW_TABLE_ID, _WINDOW_SECTION_ID)
            self.assertEqual(n2, 7)

    def test_record_legacy_record_in_window_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_name = pathnames.legacy_natural_filename(natural_stem=_WINDOW_REPAIR_KEY, suffix=".json")
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            self.assertLessEqual(len(legacy_name.encode("utf-8")), 234)
            records_dir = Path(d) / "save_corrections"
            records_dir.mkdir(parents=True)
            legacy_record = {
                "repair_key": _WINDOW_REPAIR_KEY, "persona_key": "pk", "char_id": "CHR-X",
                "operation_key": save_correction_domain.ROLE_GROUP, "attempts_used": 2, "state": "hold",
            }
            (records_dir / legacy_name).write_text(json.dumps(legacy_record), encoding="utf-8")

            bounded_path = save_correction._record_path(d, _WINDOW_REPAIR_KEY)
            self.assertFalse(bounded_path.exists())
            found = save_correction.load_record(d, _WINDOW_REPAIR_KEY)
            self.assertIsNotNone(found, "Legacy-Record im Fenster muss gefunden werden.")
            self.assertEqual(found["attempts_used"], 2)

    def test_recovery_ops_record_reconciliation_matches_legacy_in_window(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "run_id.json").write_text(json.dumps({"run_id": "r1"}), encoding="utf-8")
            legacy_name = pathnames.legacy_natural_filename(natural_stem=_WINDOW_REPAIR_KEY, suffix=".json")
            records_dir = d / "save_corrections"
            records_dir.mkdir(parents=True)
            legacy_record = {
                "repair_key": _WINDOW_REPAIR_KEY, "persona_key": "pk", "char_id": "CHR-X",
                "operation_key": save_correction_domain.ROLE_GROUP, "attempts_used": 1, "state": "hold",
            }
            (records_dir / legacy_name).write_text(json.dumps(legacy_record), encoding="utf-8")
            strict = recovery_ops._read_save_correction_record_strict(d, _WINDOW_REPAIR_KEY)
            self.assertIsNotNone(strict, "Reconciliation muss den Legacy-Namen im Fenster treffen.")
            self.assertEqual(strict["repair_key"], _WINDOW_REPAIR_KEY)
            self.assertEqual(
                save_correction._record_filename_for_read(d, _WINDOW_REPAIR_KEY),
                save_correction._record_path_for_read(d, _WINDOW_REPAIR_KEY).name,
            )

    def test_p5_record_pre_state_hash_finds_legacy_record_in_window(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_name = pathnames.legacy_natural_filename(natural_stem=_WINDOW_REPAIR_KEY, suffix=".json")
            records_dir = Path(d) / "save_corrections"
            records_dir.mkdir(parents=True)
            (records_dir / legacy_name).write_text(json.dumps({"repair_key": _WINDOW_REPAIR_KEY}), encoding="utf-8")
            digest = recovery_ops._p5_record_pre_state_hash(d, _WINDOW_REPAIR_KEY)
            self.assertEqual(len(digest), 64, "muss einen echten SHA256-Hex-Digest der Legacy-Datei liefern.")

    def test_above_255_bytes_never_resolved_via_legacy_probe(self):
        """Eine Identitaet, deren natuerlicher Name >255 Byte ist, konnte
        unter KEINEM der beiden Alt-Schreibwege (mit/ohne Tempsuffix) je
        erfolgreich geschrieben worden sein -- `resolve_for_read` darf fuer
        sie NIE versuchen, den Legacy-Pfad zu `stat()`en (das wuerde selbst
        erneut `ENAMETOOLONG` werfen), sondern muss direkt den bounded-
        (Digest-)Pfad liefern."""
        with tempfile.TemporaryDirectory() as d:
            p = save_correction._open_round_path_for_read(d, _ABOVE_255_TABLE_ID, _ABOVE_255_TABLE_ID)
            self.assertTrue(p.name.startswith("group_open_round-"))
            self.assertFalse(p.exists())


class TestBefund2TableFamilyIncluded(unittest.TestCase):
    """Befund 2: `Table._path` (5 Call-Sites) ist jetzt in die bounded-
    Benamung einbezogen -- Writer (`Table.persist()`) und alle 4 Reader
    (`Table.load`, `create_table_from_offer_log`s Resume-Kandidatensuche,
    `population_backup._table_status`, `lab/cli.py --resume-only-table`)
    einigen sich auf GENAU denselben physischen Namen."""

    def _lobby_and_run_dir(self):
        root = Path(tempfile.mkdtemp())
        run_dir = root / "run"
        lobby = store.Lobby(run_dir, table_size_policy=ZeitrissTableSizePolicy())
        return lobby, run_dir

    def test_short_table_id_stays_byte_identical_to_old_natural_name(self):
        case_table_id = (
            "local-p5911138aad08447b-forge_community_p5911138aad08447b-"
            "oracle_community_p5911138aad08447b-shadow_community_p5911138aad08447b-"
            "vanguard_community_p5911138aad08447b"
        )
        self.assertEqual(pathnames.table_json_name(case_table_id), f"{case_table_id}.json")

    def test_long_table_id_persist_and_load_roundtrip_via_digest(self):
        lobby, run_dir = self._lobby_and_run_dir()
        long_table_id = "lobby-" + "-".join(f"member_{i:03d}_" + "x" * 40 for i in range(5))
        self.assertGreater(len(long_table_id.encode("utf-8")), 255)
        table = store.Table(
            table_id=long_table_id, leader="member_000_" + "x" * 40, members=[long_table_id],
            chrononaut_ids={}, run_dir=run_dir,
        )
        table.persist()  # darf NICHT ENAMETOOLONG werfen (vorher: direkter write_text-Crash).
        reloaded = store.Table.load(run_dir, long_table_id)
        self.assertEqual(reloaded.table_id, long_table_id)
        digest_path = run_dir / "tables" / pathnames.table_json_name(long_table_id)
        self.assertTrue(digest_path.exists())
        self.assertLessEqual(len(digest_path.name.encode("utf-8")), 200)

    def test_population_backup_table_status_reads_same_digest_file(self):
        lobby, run_dir = self._lobby_and_run_dir()
        long_table_id = "lobby-" + "-".join(f"member_{i:03d}_" + "y" * 40 for i in range(5))
        table = store.Table(
            table_id=long_table_id, leader="member_000_" + "y" * 40, members=[long_table_id],
            chrononaut_ids={}, run_dir=run_dir, status="closed",
        )
        table.persist()
        status = population_backup._table_status(run_dir, long_table_id)
        self.assertEqual(status, "closed")

    def test_resume_only_table_cli_check_finds_long_table_via_digest(self):
        lobby, run_dir = self._lobby_and_run_dir()
        long_table_id = "lobby-" + "-".join(f"member_{i:03d}_" + "z" * 40 for i in range(5))
        table = store.Table(
            table_id=long_table_id, leader="member_000_" + "z" * 40, members=[long_table_id],
            chrononaut_ids={}, run_dir=run_dir,
        )
        table.persist()
        resolved = lab_cli.core_store.resolve_for_read(
            run_dir / "tables", kind="table", identity=(long_table_id,),
            natural_stem=long_table_id, suffix=".json",
        )
        self.assertTrue(resolved.is_file(), "derselbe Check wie `--resume-only-table` muss den Tisch finden.")

    def test_legacy_table_json_in_window_found_by_all_readers(self):
        """Ein VOR diesem Fix von `Table.persist()` (direkter `write_text`,
        KEIN Tempsuffix, Altlimit real 255 Byte) im Fenster `(200, 255]`
        geschriebener Tisch wird von Reader/`population_backup`/
        `lab/cli.py`-Check GEFUNDEN, nicht als fehlend behandelt."""
        lobby, run_dir = self._lobby_and_run_dir()
        window_table_id = "W" * 210
        self.assertGreater(len(window_table_id.encode("utf-8")) + 5, 200)
        self.assertLessEqual(len(window_table_id.encode("utf-8")) + 5, 255)
        tables_dir = run_dir / "tables"
        tables_dir.mkdir(parents=True, exist_ok=True)  # `Lobby.__init__` legt den Ordner ggf. bereits an.
        legacy_name = pathnames.legacy_natural_filename(natural_stem=window_table_id, suffix=".json")
        payload = {
            "table_id": window_table_id, "leader": "l", "members": [window_table_id],
            "chrononaut_ids": {}, "sl_log": [], "table_messages": [], "operator_meta": {}, "status": "active",
        }
        (tables_dir / legacy_name).write_text(json.dumps(payload), encoding="utf-8")

        bounded_path = tables_dir / pathnames.table_json_name(window_table_id)
        self.assertFalse(bounded_path.exists())

        reloaded = store.Table.load(run_dir, window_table_id)
        self.assertEqual(reloaded.table_id, window_table_id)
        self.assertEqual(population_backup._table_status(run_dir, window_table_id), "active")
        resolved = lab_cli.core_store.resolve_for_read(
            tables_dir, kind="table", identity=(window_table_id,), natural_stem=window_table_id, suffix=".json",
        )
        self.assertTrue(resolved.is_file())

    def test_create_table_from_offer_log_resume_detects_existing_long_table(self):
        """Echter Produktweg: ein ZWEITER Aufruf fuer DENSELBEN langen
        `table_id` muss den bereits persistierten (digest-benannten,
        active) Tisch als RESUME erkennen -- NICHT als neue Generation
        `__2` (das waere ein stiller Datenverlust/Doppel-Tisch)."""
        lobby, run_dir = self._lobby_and_run_dir()
        # `n=4` statt `5`: 213 Byte -- ueber der 200-Byte-Digest-Schwelle
        # (Befund-2-Ziel), aber UNTER dem unverwandten, nicht in diesem
        # Auftrag behobenen `admission.read_table_decision`-Limit (s.
        # Report §7 Restrisiko "zusaetzlicher Fund, NICHT behoben") --
        # dieser Test prueft gezielt NUR die 5 Befund-2-Sites, nicht jede
        # andere table_id-basierte Datei im Repo.
        long_table_id = "lobby-" + "-".join(f"member_{i:03d}_" + "q" * 40 for i in range(4))
        members = [f"member_{i:03d}_" + "q" * 40 for i in range(2)]
        for m in members:
            lobby.join(m)
        offer_log_events = [
            {"type": "offer", "id": "o1", "from": members[0], "wants": [members[1]]},
            {"type": "consent", "offer_id": "o1", "from": members[1], "accept": True},
        ]
        table1, derivation1 = store.create_table_from_offer_log(
            lobby, long_table_id, offer_log_events=offer_log_events, chrononaut_ids={m: f"CHR-{i}" for i, m in enumerate(members)},
        )
        self.assertIsNotNone(table1, derivation1)
        self.assertEqual(table1.table_id, long_table_id)

        table2, derivation2 = store.create_table_from_offer_log(
            lobby, long_table_id, offer_log_events=offer_log_events, chrononaut_ids={m: f"CHR-{i}" for i, m in enumerate(members)},
        )
        self.assertIsNotNone(table2, derivation2)
        self.assertEqual(table2.table_id, long_table_id, "RESUME desselben Tisches, KEINE neue Generation '__2'.")


class TestImportEdgeRespected(unittest.TestCase):
    """`population_backup.py` darf `store` nicht (schwer) importieren --
    der Mandats-Check aus dem Brief, zusaetzlich statisch per AST belegt
    (faengt eine kuenftige versehentliche Wiedereinfuehrung der Kante)."""

    def test_population_backup_does_not_import_store_module(self):
        tree = ast.parse(Path(population_backup.__file__).read_text(encoding="utf-8"))
        imported_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name)
        self.assertNotIn("store", imported_modules)
        self.assertNotIn(".store", imported_modules)
        self.assertNotIn("mmo_sim.core.store", imported_modules)

    def test_mandated_import_check_three_modules(self):
        """Identisch zum Brief-Mandat: alle drei Module gemeinsam importierbar."""
        import importlib
        importlib.import_module("mmo_sim.core.store")
        importlib.import_module("mmo_sim.core.population_backup")
        importlib.import_module("mmo_sim.lab.cli")


if __name__ == "__main__":
    unittest.main()
