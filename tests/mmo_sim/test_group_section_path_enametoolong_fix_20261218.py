#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_path_enametoolong_fix_20261218.py --
Regressionsmatrix fuer den ZEITRISS-Gruppenstart-`OSError ENAMETOOLONG`-Fix
(Worker-Spec SPEC-impl-pathlen.md, 2026-12-18).

Belegter Defekt (VOR diesem Fix, offline reproduziert -- eine native/live
Reproduktion ist NICHT belegt, das damalige native errno am echten Tisch
ist unbekannt): mehrere
Persistenz-Pfadbauer (`save_correction._record_path`/`_round_counter_path`/
`_open_round_path`, `store._pending_valid_cache_path`, `save_compatibility.
_raw_archive_path`/`_compat_export_dir`/`_compat_load_record_path`,
`recovery_ops._p5_grant_path`) stecken volle fachliche Identitaeten
(table_id/section_id/char_id/repair_key) direkt in EINE Dateinamens-
komponente, nur `.replace('/', '_')`, OHNE Laengenbegrenzung. Bei einem
realen Fuenfertisch (CASE unten, identisch zu `tmp/zeitriss-gruppenstart-
fix-20261218/paket/.../offline/CASE_TABLE.json`) ueberschreiten die
abgeleiteten Namen `NAME_MAX=255` (ext4) -- `Path.exists()` wirft dann
`OSError(ENAMETOOLONG)`, bereits VOR dem ersten GM-Send
(`core/runtime.py:2016`s `has_open_group_round`-Aufruf).

Fix: EIN geteilter, laengensicherer Digest-Helfer (`store.bounded_
filename`) -- kurze Identitaeten bleiben unveraendert auffindbar, lange
bekommen einen deterministischen SHA256-Digest-Namen ueber die ROHEN Felder
inkl. Datensatzart. Volle Identitaeten bleiben im JSON-Payload; bestehende
Provenienz-Pruefungen unangetastet.

Pure `unittest.TestCase`, reale Produktionsfunktionen (kein Rebuild der
Formel), Offline-Doubles (kein Modellaufruf, kein `gm_transport`-Netzwerk).
Jede Testklasse referenziert die Zeile der Regressionsmatrix aus der
Worker-Spec, die sie belegt.

Lauf: `python3 -m unittest
tests.mmo_sim.test_group_section_path_enametoolong_fix_20261218 -v`"""
from __future__ import annotations

import errno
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

from _full_v7_fixture import full_v7_save  # noqa: E402 (Fixturehelper, FIXTURE_ONLY)

import mmo_sim.core.recovery_ops as recovery_ops  # noqa: E402
import mmo_sim.core.save_compatibility as save_compatibility  # noqa: E402
import mmo_sim.core.save_correction as save_correction  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
from mmo_sim.core.admission import write_test_profile  # noqa: E402
from mmo_sim.core.controller import TableController  # noqa: E402
from mmo_sim.core.events import EventLog  # noqa: E402
from mmo_sim.core.persona_state import PersonaStateStore  # noqa: E402
from mmo_sim.core.runtime import SectionRuntime  # noqa: E402
from mmo_sim.domain.zeitriss import save_correction as save_correction_domain  # noqa: E402
from mmo_sim.domain.zeitriss.policy import (  # noqa: E402
    ZeitrissHarvestValidator, ZeitrissTableSizePolicy,
)
from mmo_sim.domain.zeitriss import saves as zeitriss_saves  # noqa: E402

# ─────────────────────── CASE (identisch zu CASE_TABLE.json) ───────────────
# Reale, belegte Identitaeten des reproduzierten Fuenfertisches -- NICHT
# verkuerzt/neu gewuerfelt (General-Invariante 1). Quelle: `tmp/zeitriss-
# gruppenstart-fix-20261218/paket/GENERAL-ALTAIR-GRUPPENSTART-FIX-20261218-
# r1/offline/CASE_TABLE.json`.
CASE_TABLE_ID = (
    "local-p5911138aad08447b-forge_community_p5911138aad08447b-"
    "oracle_community_p5911138aad08447b-shadow_community_p5911138aad08447b-"
    "vanguard_community_p5911138aad08447b"
)
CASE_LEADER_PK = "p5911138aad08447b"
CASE_MEMBERS = [
    "forge_community_p5911138aad08447b", "oracle_community_p5911138aad08447b",
    "p5911138aad08447b", "shadow_community_p5911138aad08447b",
    "vanguard_community_p5911138aad08447b",
]
CASE_CHRONO_IDS = {
    "forge_community_p5911138aad08447b": "CHR-FORGE-001",
    "oracle_community_p5911138aad08447b": "CHR-VASARHELYI-SIBYLLE",
    "p5911138aad08447b": "CHR-VAAL",
    "shadow_community_p5911138aad08447b": "CHR-DRIFT-01",
    "vanguard_community_p5911138aad08447b": "CHR-MVSS",
}
CASE_SECTION_ID = CASE_TABLE_ID + "-section"
assert len(CASE_TABLE_ID.encode("utf-8")) == 164
assert len(CASE_SECTION_ID.encode("utf-8")) == 172

COMPLETION_MARKER = "SECTION-ABSCHLUSS-BESTAETIGT"
_DUMMY_PERSONA_SCHEMA = (
    '{"type":"object","required":["v","persona_key","rounds_played"],'
    '"properties":{"v":{"const":2}}}'
)


# ───────────────────────── Testhelfer (Harness) ─────────────────────────────


def _build_case_five_member_table():
    """Baut den REALEN Fuenfertisch (CASE-Identitaeten, nicht verkuerzt)
    ueber die echten Produktionsfunktionen (`store.Lobby.join`/`store.
    create_table_from_offer_log`) -- identisches Muster zu `test_w48_save_
    correction_2026_10_07.py:_build_two_member_table`, nur auf 5 Mitglieder
    und die reale lange `table_id` skaliert."""
    root = Path(tempfile.mkdtemp())
    run_dir, states_dir = root / "run", root / "states"
    states_dir.mkdir(parents=True)
    schema_path = root / "schema.json"
    schema_path.write_text(_DUMMY_PERSONA_SCHEMA, encoding="utf-8")
    ps_store = PersonaStateStore(schema_path=schema_path, default_states_dir=None)
    for pk, cid in CASE_CHRONO_IDS.items():
        ps_store.save_state(pk, {
            "v": 2, "persona_key": pk, "rounds_played": 0,
            "plays_char": {"character_id": cid, "name": "Test"},
        }, states_dir=states_dir)
    write_test_profile(run_dir)

    lobby = store.Lobby(run_dir, table_size_policy=ZeitrissTableSizePolicy())
    for pk in CASE_MEMBERS:
        lobby.join(pk)

    offer_log_events = [
        {"type": "offer", "id": "o1", "from": CASE_LEADER_PK,
         "wants": [m for m in CASE_MEMBERS if m != CASE_LEADER_PK]},
    ] + [
        {"type": "consent", "offer_id": "o1", "from": m, "accept": True}
        for m in CASE_MEMBERS if m != CASE_LEADER_PK
    ]
    table, derivation = store.create_table_from_offer_log(
        lobby, CASE_TABLE_ID, offer_log_events=offer_log_events, chrononaut_ids=CASE_CHRONO_IDS,
    )
    assert table is not None, f"Tisch haette entstehen muessen: {derivation}"
    assert table.table_id == CASE_TABLE_ID
    return lobby, table, run_dir, states_dir, ps_store


class _GroupGm:
    """Offline-Double: liefert der Reihe nach vorgegebene Antworten, zaehlt
    Aufrufe -- kein Netzwerk-/Modellaufruf (identisches Muster zu
    `test_w48...`s `_ScriptedGm`/`_GroupGm`)."""

    def __init__(self, scripted):
        self._scripted = list(scripted)
        self.calls: list[tuple[int, str]] = []

    def turn(self, turn_idx, user_text, **kwargs):
        self.calls.append((turn_idx, user_text))
        if not self._scripted:
            raise AssertionError("_GroupGm: unerwarteter zusaetzlicher Transport-Call.")
        return {
            "content": self._scripted.pop(0), "usage": {}, "sources": [], "latency_s": 0.0, "chat_id": "fake",
        }


class _ScriptedDriver:
    def __init__(self, script):
        self._script = list(script)

    def decide(self, context):
        return self._script.pop(0)


def _case_saves() -> dict[str, dict]:
    return {pk: full_v7_save(cid, name=f"P-{cid}") for pk, cid in CASE_CHRONO_IDS.items()}


def _wallet_as_number(char_id: str) -> dict:
    block = full_v7_save(char_id, name="Flo")
    block["economy"] = {"wallets": {char_id: 500}}
    return block


# ═══════════════════ 1/2) bounded_filename -- Pfadvertrag/UTF-8/Kollision ═══


class TestBoundedFilenameHelper(unittest.TestCase):
    """Matrixzeilen: UTF-8+FS-Grenze, gleicher Praefix/anderes Ende,
    verschiedene Tupel/Separator, bestehende kurze Altpfade, Alt-/
    Neuambiguitaet -- direkt am gemeinsamen Helfer `store.bounded_filename`
    (Home-Modul laut Fix-Spec: `store.py`, da `save_correction.py` es
    bereits importiert und `store.py` selbst KEIN `save_correction`
    importiert -- zyklenfrei, per Import oben belegt)."""

    def test_short_identity_returns_natural_name_unchanged(self):
        """Matrixzeile 'Bestehende kurze Altpfade': ein kurzer Name bleibt
        BYTEGLEICH zur alten `.replace('/', '_')`-Formel -- Rueckwaerts-
        kompatibilitaet fuer jede bereits existierende Marker-/Zaehler-/
        Record-/Cache-Datei."""
        name = store.bounded_filename(
            kind="group_round_counter", identity=("tisch-a", "abschnitt-b"),
            natural_stem="tisch-a__abschnitt-b", suffix=".json",
        )
        self.assertEqual(name, "tisch-a__abschnitt-b.json")

    def test_short_identity_with_slash_still_uses_safe_component_replace(self):
        name = store.bounded_filename(
            kind="k", identity=("a/b",), natural_stem="a/b", suffix=".json",
        )
        self.assertEqual(name, "a_b.json")

    def test_long_case_identity_returns_digest_name_within_budget(self):
        """Matrixzeile 'Gesamter Pfadvertrag': die reale CASE-Identitaet
        (>340 Byte natuerlicher Name) bleibt unter dem konservativen
        200-Byte-Budget UND weit unter `NAME_MAX=255` auch nach Abzug des
        bis zu 21 Byte langen Temp-Schreibsuffix von `admission._atomic_
        write_json`."""
        name = store.bounded_filename(
            kind="group_open_round", identity=(CASE_TABLE_ID, CASE_SECTION_ID),
            natural_stem=f"{CASE_TABLE_ID}__{CASE_SECTION_ID}", suffix=".open.json",
        )
        encoded = name.encode("utf-8")
        self.assertLessEqual(len(encoded), 200)
        # + 21 Byte Temp-Suffix (".tmp-" + 7-stellige PID + "-" + 8 Hex):
        self.assertLessEqual(len(encoded) + 21, 255)
        self.assertTrue(name.startswith("group_open_round-"))
        self.assertTrue(name.endswith(".open.json"))

    def test_utf8_multibyte_counted_in_bytes_not_chars(self):
        """Matrixzeile 'UTF-8 + FS-Grenze': ein Mehrbytezeichen (hier "ü",
        2 UTF-8-Byte) darf NICHT als 1 Byte gezaehlt werden -- sonst wird
        eine tatsaechlich zu lange Kette faelschlich als 'natuerlich'
        akzeptiert. 110 Zeichen * 2 Byte = 220 Byte > 200 -> Digest. 90
        Zeichen * 2 Byte = 180 Byte <= 200 -> natuerlich."""
        long_stem = "ü" * 110
        short_stem = "ü" * 90
        long_name = store.bounded_filename(
            kind="k", identity=(long_stem,), natural_stem=long_stem, suffix=".json",
        )
        short_name = store.bounded_filename(
            kind="k", identity=(short_stem,), natural_stem=short_stem, suffix=".json",
        )
        self.assertTrue(long_name.startswith("k-"), "220 Byte (UTF-8) MUSS den Digest-Zweig ausloesen.")
        self.assertEqual(short_name, short_stem + ".json", "180 Byte (UTF-8) bleibt natuerlich.")
        self.assertLessEqual(len(long_name.encode("utf-8")), 200)

    def test_identical_prefix_different_tail_get_different_digests(self):
        """Matrixzeile 'Gleicher Praefix, anderes Ende': zwei lange
        Identitaeten mit identischem 300-Byte-Anfang, aber verschiedenem
        Ende, MUESSEN getrennte (verschiedene) Speicherorte ergeben."""
        prefix = "x" * 300
        name_a = store.bounded_filename(
            kind="k", identity=(prefix + "-AAA",), natural_stem=prefix + "-AAA", suffix=".json",
        )
        name_b = store.bounded_filename(
            kind="k", identity=(prefix + "-BBB",), natural_stem=prefix + "-BBB", suffix=".json",
        )
        self.assertNotEqual(name_a, name_b)

    def test_separator_collision_a_slash_b_vs_a_underscore_b_differ(self):
        """Matrixzeile 'Verschiedene Tupel/Separator': `.replace('/', '_')`
        darf `a/b` und `a_b` NICHT auf denselben Digest kollabieren lassen
        -- der Digest wird ueber die ROHEN Felder (identity), NICHT ueber
        den bereits entschaerften `natural_stem`, berechnet. Beide
        natuerlichen Namen werden hier absichtlich auf >200 Byte gestreckt,
        damit BEIDE den Digest-Zweig nehmen (sonst waere der natuerliche
        kurze Name trivialerweise schon unterscheidbar)."""
        pad = "x" * 250
        raw_a = pad + "/y"
        raw_b = pad + "_y"
        # Beide ergeben NACH _safe_component denselben entschaerften String:
        self.assertEqual(raw_a.replace("/", "_"), raw_b)
        name_a = store.bounded_filename(kind="k", identity=(raw_a,), natural_stem=raw_a, suffix=".json")
        name_b = store.bounded_filename(kind="k", identity=(raw_b,), natural_stem=raw_b, suffix=".json")
        self.assertNotEqual(name_a, name_b, "a/b und a_b muessen trotz identischem entschaerftem Namen trennen.")

    def test_kind_differentiates_identical_identity_tuple(self):
        """Allgemeine Invariante 2 (deterministisch begrenzt, kein
        gemeinsamer Namensraum): zwei Datensatzarten mit GENAU derselben
        `identity` (z.B. `_open_round_path` vs. `_round_counter_path`,
        beide `(table_id, section_id)`) erhalten garantiert verschiedene
        Digest-Namen -- belegt direkt an den beiden realen Buildern."""
        open_round = save_correction._open_round_path("/tmp/irrelevant", CASE_TABLE_ID, CASE_SECTION_ID)
        round_counter = save_correction._round_counter_path("/tmp/irrelevant", CASE_TABLE_ID, CASE_SECTION_ID)
        self.assertNotEqual(open_round.name, round_counter.name)

    def test_long_identity_never_had_a_legacy_natural_path(self):
        """Matrixzeile 'Alt-/Neuambiguitaet' + Invariante 3 (Begruendung):
        die NAIVE alte Formel (`repair_key.replace('/', '_') + '.json'`,
        OHNE Laengenbegrenzung) haette fuer die lange CASE-Identitaet NIE
        geschrieben werden koennen (der `_atomic_write_json`-Tempdatei-
        Write haette sofort `ENAMETOOLONG` geworfen, s. Red-Lauf im
        Report) -- es existiert also strukturell KEIN Alt-lang-Natur-Pfad,
        gegen den die neue Digest-Datei je migrieren/kollidieren muesste.
        Beleg: der naive Name existiert NICHT, NACHDEM ueber den neuen
        Helfer geschrieben wurde -- kein stiller Doppelbestand."""
        with tempfile.TemporaryDirectory() as d:
            repair_key = save_correction_domain.group_repair_key(
                CASE_TABLE_ID, CASE_SECTION_ID, "CHR-VAAL",
            )
            save_correction.load_or_init_record(
                d, repair_key, persona_key="p5911138aad08447b", char_id="CHR-VAAL",
                operation_key=save_correction_domain.ROLE_GROUP,
                table_id=CASE_TABLE_ID, section_id=CASE_SECTION_ID,
            )
            naive_path = Path(d) / "save_corrections" / f"{repair_key.replace('/', '_')}.json"
            try:
                naive_exists = naive_path.exists()
            except OSError as exc:
                # Der naive Name selbst ist so lang, dass schon die reine
                # Existenzpruefung `ENAMETOOLONG` wirft -- das ist der
                # STAERKSTE moegliche Beleg, dass dieser Pfad NIE als reale
                # Datei entstanden sein kann (nicht einmal `stat()` erreicht
                # ihn), also erst recht kein stiller Doppelbestand.
                self.assertEqual(exc.errno, errno.ENAMETOOLONG)
                naive_exists = False
            self.assertFalse(naive_exists, "ein naiver Alt-lang-Pfad darf NIE entstanden sein.")
            digest_path = save_correction._record_path(d, repair_key)
            self.assertTrue(digest_path.exists())
            self.assertNotEqual(digest_path, naive_path)


# ═══════════ 3) Alle betroffenen Pfad-Familien -- Schreiben/Lesen/Loeschen ═══


class TestAllPathFamiliesRoundtripWithRealCaseIdentities(unittest.TestCase):
    """Matrixzeile 'Gesamter Pfadvertrag': ALLE von der Fix-Spec benannten
    UND zusaetzlich per Grep gefundenen (reachability-belegten, s. Report)
    Builder funktionieren mit den REALEN langen CASE-Identitaeten ueber
    Schreiben/Lesen/Loeschen -- Temp-Schreibnamen inklusive (`admission.
    _atomic_write_json`, kein Mock)."""

    def test_save_correction_record_path_write_read_delete(self):
        with tempfile.TemporaryDirectory() as d:
            repair_key = save_correction_domain.group_repair_key(
                CASE_TABLE_ID, CASE_SECTION_ID, "CHR-VASARHELYI-SIBYLLE",
            )
            record = save_correction.load_or_init_record(
                d, repair_key, persona_key="oracle_pk", char_id="CHR-VASARHELYI-SIBYLLE",
                operation_key=save_correction_domain.ROLE_GROUP,
                table_id=CASE_TABLE_ID, section_id=CASE_SECTION_ID,
            )
            self.assertEqual(record["repair_key"], repair_key)
            path = save_correction._record_path(d, repair_key)
            self.assertLessEqual(len(path.name.encode("utf-8")) + 21, 255)
            self.assertEqual(save_correction.load_record(d, repair_key)["repair_key"], repair_key)
            path.unlink()
            self.assertIsNone(save_correction.load_record(d, repair_key))

    def test_save_correction_round_counter_and_open_round_write_read_delete(self):
        with tempfile.TemporaryDirectory() as d:
            n1 = save_correction._next_round_no(d, CASE_TABLE_ID, CASE_SECTION_ID)
            n2 = save_correction._next_round_no(d, CASE_TABLE_ID, CASE_SECTION_ID)
            self.assertEqual((n1, n2), (1, 2))
            save_correction._write_open_round(d, CASE_TABLE_ID, CASE_SECTION_ID, n2, [{"persona_key": "p"}])
            self.assertTrue(save_correction.has_open_group_round(d, CASE_TABLE_ID, CASE_SECTION_ID))
            loaded = save_correction._load_open_round(d, CASE_TABLE_ID, CASE_SECTION_ID)
            self.assertEqual(loaded["round"], n2)
            save_correction._clear_open_round(d, CASE_TABLE_ID, CASE_SECTION_ID)
            self.assertFalse(save_correction.has_open_group_round(d, CASE_TABLE_ID, CASE_SECTION_ID))

    def test_store_pending_valid_cache_path_write_read_delete(self):
        with tempfile.TemporaryDirectory() as d:
            block = full_v7_save("CHR-DRIFT-01")
            store._store_pending_valid_block(d, CASE_TABLE_ID, CASE_SECTION_ID, "CHR-DRIFT-01", block)
            path = store._pending_valid_cache_path(d, CASE_TABLE_ID, CASE_SECTION_ID, "CHR-DRIFT-01")
            self.assertLessEqual(len(path.name.encode("utf-8")) + 21, 255)
            got = store._load_pending_valid_block(d, CASE_TABLE_ID, CASE_SECTION_ID, "CHR-DRIFT-01")
            self.assertEqual(got, block)
            store._clear_pending_valid_block(d, CASE_TABLE_ID, CASE_SECTION_ID, "CHR-DRIFT-01")
            self.assertIsNone(store._load_pending_valid_block(d, CASE_TABLE_ID, CASE_SECTION_ID, "CHR-DRIFT-01"))

    def test_save_compatibility_raw_archive_path_write_read(self):
        """Reachability-Beleg (Fix-Spec §3): `archive_raw_response` wird
        vom Gruppenpfad (`save_correction.pursue_group_save_correction`,
        Zeilen ~1929/~3256) MIT dem langen group-`repair_key` aufgerufen --
        ohne Fix waere das der naechste Halt NACH dem ersten Send."""
        with tempfile.TemporaryDirectory() as d:
            repair_key = save_correction_domain.group_repair_key(CASE_TABLE_ID, CASE_SECTION_ID, "CHR-MVSS")
            path = save_compatibility.archive_raw_response(
                d, repair_key=repair_key, char_id="CHR-MVSS", section_id=CASE_SECTION_ID,
                table_id=CASE_TABLE_ID, attempt_no=1, request_id="req-1", raw_text="roh",
            )
            self.assertLessEqual(len(path.name.encode("utf-8")) + 21, 255)
            archive = save_compatibility.read_raw_archive(d, repair_key)
            self.assertEqual(len(archive), 1)
            self.assertEqual(archive[0]["raw_text"], "roh")

    def test_save_compatibility_compat_export_dir_write_read(self):
        """Zusaetzlicher Fund ueber die Fix-Spec-Liste hinaus (per
        Codelesen belegt, s. Report): `_write_compat_export_on_exhaustion`
        (innerhalb `pursue_group_save_correction`) ruft `build_and_write_
        compat_export` -> `_compat_export_dir` GENAUSO mit dem langen
        group-`repair_key` auf."""
        with tempfile.TemporaryDirectory() as d:
            repair_key = save_correction_domain.group_repair_key(CASE_TABLE_ID, CASE_SECTION_ID, "CHR-FORGE-001")
            envelope, path = save_compatibility.build_and_write_compat_export(
                d, repair_key=repair_key, char_id="CHR-FORGE-001", participant_id="forge_pk",
                operation_key=save_correction_domain.ROLE_GROUP, table_id=CASE_TABLE_ID,
                section_id=CASE_SECTION_ID, best_view=full_v7_save("CHR-FORGE-001"), last_valid=None,
                created_ts=0.0,
            )
            self.assertLessEqual(len(path.parent.name.encode("utf-8")) + 21, 255)
            latest = save_compatibility.latest_compat_export(d, repair_key)
            self.assertEqual(latest["repair_key"], repair_key)

    def test_save_compatibility_compat_load_record_path_write_read(self):
        """Reachability-Beleg (Fix-Spec §3): `ui/tui.py`s `attempt_compat_
        load`-Aufrufer liest `repair_key` aus dem zuvor exportierten
        Umschlag zurueck -- bei einem Gruppenabschluss-Export ist das
        derselbe lange group-`repair_key`."""
        with tempfile.TemporaryDirectory() as d:
            repair_key = save_correction_domain.group_repair_key(CASE_TABLE_ID, CASE_SECTION_ID, "CHR-DRIFT-01")
            record = save_compatibility.load_or_init_compat_load_record(d, repair_key)
            self.assertEqual(record["repair_key"], repair_key)
            path = save_compatibility._compat_load_record_path(d, repair_key)
            self.assertLessEqual(len(path.name.encode("utf-8")) + 21, 255)


# ═══════════════ 4) recovery_ops-Reconciliation + zusaetzlicher P5-Fund ═════


class TestRecoveryOpsReconciliation(unittest.TestCase):
    """Reconciliation: `_read_save_correction_record_strict`s hardcodierter
    Literalname MUSS denselben physischen Namen berechnen wie `save_
    correction._record_path`, sonst prueft die G2-Symlink-Pruefung einen
    nicht-existenten Literalpfad statt der echten Zieldatei (s. Fix-Spec
    §4). Zusaetzlich: `_p5_grant_path` (nicht in der urspruenglichen Fix-
    Spec-Liste, aber per Codelesen als reachable belegt, s. Report)."""

    def _run_dir_with_run_id(self, d: Path) -> Path:
        (d / "run_id.json").write_text(json.dumps({"run_id": "r1"}), encoding="utf-8")
        return d

    def test_read_save_correction_record_strict_matches_physical_record_path(self):
        with tempfile.TemporaryDirectory() as td:
            d = self._run_dir_with_run_id(Path(td))
            repair_key = save_correction_domain.group_repair_key(CASE_TABLE_ID, CASE_SECTION_ID, "CHR-VAAL")
            save_correction.load_or_init_record(
                d, repair_key, persona_key=CASE_LEADER_PK, char_id="CHR-VAAL",
                operation_key=save_correction_domain.ROLE_GROUP,
                table_id=CASE_TABLE_ID, section_id=CASE_SECTION_ID,
            )
            strict = recovery_ops._read_save_correction_record_strict(d, repair_key)
            self.assertIsNotNone(strict, "Reconciliation muss denselben physischen Namen treffen.")
            self.assertEqual(strict["repair_key"], repair_key)
            # Beleg, dass der hardcodierte Literalname NICHT mehr der naive
            # `f'{repair_key}.json'` ist, sondern ueber denselben Helfer
            # laeuft wie `_record_path` selbst:
            self.assertEqual(
                save_correction._record_filename(repair_key),
                save_correction._record_path(d, repair_key).name,
            )

    def test_p5_grant_path_bounded_for_group_repair_key(self):
        """`plan_p5`/`apply_p5` pruefen NUR `state`/`last_reason`/
        `attempts_used`, NICHT die Rolle (creation vs. group) -- ein
        Gruppenmitglied-HOLD-Datensatz erreicht `_p5_grant_path` GENAUSO.
        Ohne Fix waere das derselbe ENAMETOOLONG, nur am Operatorpfad."""
        repair_key = save_correction_domain.group_repair_key(CASE_TABLE_ID, CASE_SECTION_ID, "CHR-MVSS")
        path = recovery_ops._p5_grant_path("/tmp/irrelevant-root", repair_key)
        self.assertLessEqual(len(path.name.encode("utf-8")) + 21, 255)
        self.assertTrue(path.name.startswith("p5_grant-"))


# ═════════════════ 5) Reale Fuenferkennung -- echter Produktweg (Row 1) ═════


class TestRealFiveMemberTableEntryPoint(unittest.TestCase):
    """Matrixzeile 'Reale Fuenferkennung': ungefixter Code zeigt
    `ENAMETOOLONG` ueber GENAU den vom Produkt genutzten Einstieg
    (`core.runtime.SectionRuntime.run_full_section` -> `save_correction.
    has_open_group_round` -> `_load_open_round` -> `Path.exists`, identisch
    zu `core/runtime.py:2016`); gefixter Code gelangt ohne OSError weiter.

    Der tatsaechliche ROTE Lauf (vor diesem Patch, `git stash` + dieselbe
    Pruefung) ist im Worker-Report dokumentiert (reproduzierbar, aber HIER
    bewusst NICHT durch einen Git-Stash-Trick innerhalb des Testlaufs
    reproduziert -- das wuerde den Baum waehrend `bash scripts/smoke.sh`
    veraendern). Dieser Test ist der GRUENE Dauerwaechter gegen Regression."""

    def test_has_open_group_round_direct_entry_no_enametoolong(self):
        with tempfile.TemporaryDirectory() as d:
            # Vor jedem Schreibzugriff: GENAU der Aufruf aus
            # `core/runtime.py:2016`, VOR jedem GM-Send.
            self.assertFalse(save_correction.has_open_group_round(d, CASE_TABLE_ID, CASE_SECTION_ID))

    def test_run_full_section_real_five_member_table_reaches_first_gm_call(self):
        """Derselbe Einstieg, aber durch den VOLLEN Produktweg (Lobby ->
        Table -> TableController -> SectionRuntime.run_full_section) --
        kein synthetischer Direktaufruf. Ungefixt wirft DIESER Aufruf
        `OSError(ENAMETOOLONG)` noch VOR dem ersten `driver.decide()`/GM-
        Call (belegt im Report); gefixt erreicht er den ersten GM-Call."""
        lobby, table, run_dir, states_dir, ps_store = _build_case_five_member_table()
        saves = _case_saves()
        non_leader = [m for m in table.members if m != table.leader]
        blocks = "\n".join(f"```json\n{json.dumps(saves[pk])}\n```" for pk in table.members)
        debrief_text = f"Abschnitt beendet.\n{blocks}\n{COMPLETION_MARKER}"
        gm_script = (
            ["SL-Antwort-Anker."]
            + [f"SL-Antwort-Gast-{i}." for i in range(len(non_leader))]
            + [debrief_text]
        )
        gm = _GroupGm(gm_script)
        drivers = {
            table.leader: _ScriptedDriver([
                ParticipantDecision(text="Anker.", save_payload=saves[table.leader], origin_source="fake:leader"),
                ParticipantDecision(text="Debrief.", origin_source="fake:leader-debrief"),
                ParticipantDecision(text="Reflexion: ok.", origin_source="fake:leader-reflect"),
            ]),
        }
        for m in non_leader:
            drivers[m] = _ScriptedDriver([
                ParticipantDecision(text="Turn.", save_payload=saves[m], origin_source=f"fake:{m}"),
                ParticipantDecision(text="Reflexion: ok.", origin_source=f"fake:{m}-reflect"),
            ])
        controller = TableController(leader_key=table.leader, drivers=drivers)
        event_log = EventLog(run_dir)
        runtime = SectionRuntime(
            lobby=lobby, table=table, gm_transport=gm, marker=COMPLETION_MARKER,
            harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
            harvest_extractor=zeitriss_saves.harvest_from_debrief, event_log=event_log,
        )
        contexts = {pk: {"user": f"ctx-{pk}"} for pk in table.members}
        outcome = runtime.run_full_section(
            controller, CASE_SECTION_ID, contexts_by_persona=contexts,
            states_dir=states_dir, today="2026-12-18", ts="2026-12-18T12:00:00",
        )
        self.assertGreaterEqual(len(gm.calls), 1, "muss den Eintrittsgate-Block passiert und die SL erreicht haben.")
        self.assertTrue(outcome.completion.success, outcome.completion.reason)


# ═══════════ 6) Wirklicher Saveabschluss -- Current-Save-Publikation (Row 10)


class TestRealGroupSaveCompletionAndPublication(unittest.TestCase):
    """Matrixzeile 'Wirklicher Saveabschluss': regulaerer Gruppenabschluss
    mit allen 5 REALEN CASE-Identitaeten, danach korrekte Current-Save-
    Publikation + Laden -- ueber den vollen Produktweg, keine der
    beteiligten Pfad-Familien wirft."""

    def test_full_group_completion_publishes_and_reloads_all_five_current_saves(self):
        lobby, table, run_dir, states_dir, ps_store = _build_case_five_member_table()
        saves = _case_saves()
        non_leader = [m for m in table.members if m != table.leader]
        blocks = "\n".join(f"```json\n{json.dumps(saves[pk])}\n```" for pk in table.members)
        debrief_text = f"Abschnitt beendet.\n{blocks}\n{COMPLETION_MARKER}"
        gm_script = (
            ["SL-Antwort-Anker."]
            + [f"SL-Antwort-Gast-{i}." for i in range(len(non_leader))]
            + [debrief_text]
        )
        gm = _GroupGm(gm_script)
        drivers = {
            table.leader: _ScriptedDriver([
                ParticipantDecision(text="Anker.", save_payload=saves[table.leader], origin_source="fake:leader"),
                ParticipantDecision(text="Debrief.", origin_source="fake:leader-debrief"),
                ParticipantDecision(text="Reflexion: ok.", origin_source="fake:leader-reflect"),
            ]),
        }
        for m in non_leader:
            drivers[m] = _ScriptedDriver([
                ParticipantDecision(text="Turn.", save_payload=saves[m], origin_source=f"fake:{m}"),
                ParticipantDecision(text="Reflexion: ok.", origin_source=f"fake:{m}-reflect"),
            ])
        controller = TableController(leader_key=table.leader, drivers=drivers)
        event_log = EventLog(run_dir)
        runtime = SectionRuntime(
            lobby=lobby, table=table, gm_transport=gm, marker=COMPLETION_MARKER,
            harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
            harvest_extractor=zeitriss_saves.harvest_from_debrief, event_log=event_log,
        )
        contexts = {pk: {"user": f"ctx-{pk}"} for pk in table.members}
        outcome = runtime.run_full_section(
            controller, CASE_SECTION_ID, contexts_by_persona=contexts,
            states_dir=states_dir, today="2026-12-18", ts="2026-12-18T12:00:00",
        )
        self.assertTrue(outcome.completion.success, outcome.completion.reason)
        self.assertEqual(sorted(outcome.completion.members_completed), sorted(table.members))
        for pk in table.members:
            reloaded = store.load_current_save(run_dir, pk, ps_store, states_dir=states_dir)
            self.assertEqual(reloaded, saves[pk], f"Current-Save fuer {pk} muss wertgleich ladbar sein.")

        # SC14-analoges Teilbeleg (idempotente bestehende Mechanik, von
        # diesem Fix NICHT veraendert): ein wiederholter Finalize-Aufruf
        # fuer denselben Abschnitt bleibt idempotent, auch mit den langen
        # CASE-Identitaeten.
        repeat = store.finalize_section_after_reflection(lobby, table, CASE_SECTION_ID)
        self.assertTrue(repeat.success and repeat.already_completed)


# ═══════════ 7) Offene Runde nach Prozesswechsel + Teilabschluss (Row 8/9) ══


class TestRestartFestAndPartialGroupCompletion(unittest.TestCase):
    """Matrixzeilen 'Offene Runde nach Prozesswechsel' + 'Teilweiser
    Gruppenabschluss' -- direkt an den Produktionsfunktionen, die die
    tatsaechliche Datei-I/O mit den langen Identitaeten durchfuehren
    (identisches Muster zu `test_w48...`s SC08/09/10, die ebenfalls ohne
    volle `SectionRuntime`-Orchestrierung direkt gegen `save_correction`
    testen)."""

    def test_open_round_survives_simulated_process_restart_same_identity(self):
        """'Prozesswechsel' simuliert wie im bestehenden Repo-Testkonvent
        (s. `test_w48...test_sc13...`): KEIN In-Prozess-Cache existiert in
        diesen reinen Platten-Lese-/Schreibfunktionen -- ein erneuter
        Aufruf aus einem frischen Funktionsrahmen ist aequivalent zu einem
        echten Neustart. Runde/Mitglieder/Zaehler bleiben IDENTISCH, KEIN
        zweites `_next_round_no`-Inkrement."""
        with tempfile.TemporaryDirectory() as d:
            round_no = save_correction._next_round_no(d, CASE_TABLE_ID, CASE_SECTION_ID)
            members = [{"persona_key": pk} for pk in CASE_MEMBERS]
            save_correction._write_open_round(
                d, CASE_TABLE_ID, CASE_SECTION_ID, round_no, members,
                expected_prev_ref_by_member={pk: None for pk in CASE_MEMBERS}, require_hq=False,
            )
            # "Neustart": frischer Aufruf derselben reinen Lesefunktionen.
            self.assertTrue(save_correction.has_open_group_round(d, CASE_TABLE_ID, CASE_SECTION_ID))
            resumed = save_correction._load_open_round(d, CASE_TABLE_ID, CASE_SECTION_ID)
            self.assertEqual(resumed["round"], round_no)
            self.assertEqual(resumed["members"], members)
            # Zaehlerdatei bleibt UNVERAENDERT bei genau diesem round_no --
            # kein weiterer `_next_round_no`-Aufruf wurde noetig, um die
            # Runde wiederzufinden.
            counter_path = save_correction._round_counter_path(d, CASE_TABLE_ID, CASE_SECTION_ID)
            counter_data = json.loads(counter_path.read_text(encoding="utf-8"))
            self.assertEqual(counter_data["round"], round_no)

    def test_partial_group_completion_pending_cache_preserved_for_valid_member(self):
        """Ein bereits VALIDER Block (hier: CHR-VAAL) bleibt ueber den
        Pending-Cache erhalten, waehrend ein ANDERES Mitglied (CHR-FORGE-
        001, strukturell ungueltiges Wallet) noch Korrektur braucht --
        `store.complete_section` pinnt den validen Cache-Eintrag, OHNE dass
        dafuer je ein zweiter Request fuer das bereits gueltige Mitglied
        noetig wird. Reale lange CASE-Identitaeten durchgehend."""
        lobby, table, run_dir, states_dir, ps_store = _build_case_five_member_table()
        saves = _case_saves()
        invalid_pk = "forge_community_p5911138aad08447b"
        harvested = dict(saves)
        harvested[invalid_pk] = _wallet_as_number(CASE_CHRONO_IDS[invalid_pk])

        completion = store.complete_section(
            lobby, table, CASE_SECTION_ID, harvested, states_dir, "2026-12-18",
            ZeitrissHarvestValidator(), ps_store,
        )
        self.assertFalse(completion.success)
        self.assertEqual(completion.missing, [invalid_pk])

        # Die vier GUELTIGEN Mitglieder muessen ueber den Pending-Cache
        # (lange `table_id__section_id__char_id`-Identitaet) gepinnt sein --
        # jeder dieser vier Cache-Pfade ist ueber `store.bounded_filename`
        # laengenbegrenzt (s. Report, Name-Laengen-Beleg).
        for pk in table.members:
            if pk == invalid_pk:
                continue
            char_id = CASE_CHRONO_IDS[pk]
            cached = store._load_pending_valid_block(run_dir, CASE_TABLE_ID, CASE_SECTION_ID, char_id)
            self.assertEqual(cached, saves[pk], f"gueltiger Block fuer {char_id} muss gecacht sein.")
            cache_path = store._pending_valid_cache_path(run_dir, CASE_TABLE_ID, CASE_SECTION_ID, char_id)
            self.assertLessEqual(len(cache_path.name.encode("utf-8")) + 21, 255)

        # Ein frischer Prozess mit leerem Harvest fuer das fehlende
        # Mitglied muss den gueltigen Cache-Block OHNE erneute Anfrage
        # wiederverwenden -- NUR das echt fehlende/ungueltige Mitglied
        # bleibt offen.
        resume_harvest = {pk: None for pk in table.members}
        resume_completion = store.complete_section(
            lobby, table, CASE_SECTION_ID, resume_harvest, states_dir, "2026-12-18",
            ZeitrissHarvestValidator(), ps_store,
        )
        self.assertEqual(resume_completion.missing, [invalid_pk], "nur das echt fehlerhafte Mitglied bleibt offen.")


# ═══════════════════ 8) Diagnose/Anzeige -- kein Verschlucken (Row 11) ══════


class TestDiagnosabilityNotSwallowed(unittest.TestCase):
    """Matrixzeile 'Diagnose/Anzeige' + Invariante 6: ein UNVERWANDTER
    Speicherfehler (hier: `EISDIR`, NICHT `ENAMETOOLONG`) auf GENAU dem
    Marker-Pfad, den dieser Fix anfasst, propagiert weiterhin als `OSError`
    mit korrektem `errno` -- der Fix hat KEIN neues Verschlucken/Umdeuten
    als 'Marker nicht vorhanden' eingefuehrt (NICHT zulaessig laut Fix-
    Spec: 'ENAMETOOLONG/unklare Speicherfehler schlucken und den Marker
    als nicht vorhanden behandeln')."""

    def test_unrelated_os_error_on_marker_path_propagates_with_class_and_errno(self):
        with tempfile.TemporaryDirectory() as d:
            marker_path = save_correction._open_round_path(d, CASE_TABLE_ID, CASE_SECTION_ID)
            marker_path.mkdir()  # Verzeichnis statt Datei -> EISDIR beim Lesen, NICHT ENAMETOOLONG.
            with self.assertRaises(OSError) as ctx:
                save_correction.has_open_group_round(d, CASE_TABLE_ID, CASE_SECTION_ID)
            self.assertEqual(ctx.exception.errno, errno.EISDIR)
            self.assertNotEqual(
                ctx.exception.errno, errno.ENAMETOOLONG,
                "dieser Test belegt einen ANDEREN, unverwandten Fehler -- keine Verwechslung mit dem Fix-Ziel.",
            )

    def test_bounded_filename_never_reintroduces_enametoolong_for_adversarial_input(self):
        """Der Digest-Zweig selbst darf fuer KEINE Eingabelaenge erneut
        einen zu langen Namen erzeugen -- die Ausgabelaenge haengt NUR von
        `kind`+Suffix ab (fester 64-Hex-Digest), nicht von der Eingabe."""
        adversarial = "y" * 100_000
        name = store.bounded_filename(
            kind="group_open_round", identity=(adversarial, adversarial),
            natural_stem=f"{adversarial}__{adversarial}", suffix=".open.json",
        )
        self.assertLessEqual(len(name.encode("utf-8")) + 21, 255)


if __name__ == "__main__":
    unittest.main()
