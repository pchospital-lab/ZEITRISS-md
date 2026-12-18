#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_path_rework_r6_20261219.py -- REWORK r6
(Nachzug-Pruefung PR #3329, Review 01_REVIEW.md 19.12.2026): verankert die
drei bestaetigten Review-Befunde als echte Repo-native `unittest`-Faelle,
im Stil von `test_group_section_path_rework_r5_20261218.py` -- vorher
existierten die schaerfsten Szenarien NUR extern in `offline/probe.py`
(nicht Teil des Repos, keine CI-Regressionsabsicherung).

(1) FORGE nach dem Halt (`save_correction._next_round_no`): ein
unbrauchbarer Rundenwert (fehlend, Boolean, Bruchzahl, null) im Zaehler
durfte bisher NICHT durch `int(candidate.get("round", 0))` still auf einen
falschen Wert normalisiert werden -- `CounterReadUnresolvedError` haelt
jetzt kontrolliert, der Zaehler bleibt bytegleich, ein spaeterer Aufruf
(simuliert ueber einen ECHTEN zweiten Betriebssystemprozess, `frischer
Interpreter`) liest denselben unveraenderten Bestand erfolgreich weiter.
`has_unfinished_group_round(..., exhausted=False)` deckt zusaetzlich
das Fenster ab, in dem der Marker bereits geloescht, das Korrekturbudget
aber NOCH NICHT erschoepft ist (Entry-Gate `core/runtime.py`) -- EXPLIZIT
NUR den nicht erschoepften Fall; ein bereits erschoepfter Datensatz
(regulaerer Kompat-/Best-effort-Weg) bleibt davon unberuehrt.

(2) SIBYLLE vor Skip UND vor Freigabe (`store._completion_guard_is_
consistent`/`store.finalize_section_after_reflection`): `2.0 == 2` schloss
einen Typdrift in der Live-Referenz bislang NICHT aus; ein Guard, der auf
eine Kopie an einem ANDEREN Pfad zeigt (korrekter Hash, falscher Ort),
bestand die Pruefung ebenfalls faelschlich; `finalize_section_after_
reflection` prueft diesen vollen Vertrag seit diesem Nachzug ein zweites
Mal (additiv/optional `persona_state_store`, bestehende Aufrufer bytegleich)
unmittelbar vor der ersten Freigabe; eine waehrend der Reflexion auf eine
andere `section_id` umgebundene Plandatei sowie eine unvollstaendige
historische Final-Mitgliederliste wurden bislang NICHT erkannt.

(3) Doppelbestand vor Auswahl und Versand (`save_correction._load_open_
round`/`store._load_pending_valid_block`/`store.resolve_gm_session_history_
dir`): existieren fuer dieselbe Identitaet GLEICHZEITIG ein bounded- UND
ein legacy-natuerlicher Pfad, waehlten die Lesefunktionen bislang still den
bounded-Treffer -- jetzt haelt `AmbiguousLegacyStateError` kontrolliert,
BEVOR Auswahl, Versand oder Veroeffentlichung stattfinden; ein LEERER
bounded-Digest-Ordner neben einer einzigen echten legacy-Historie darf
diese nicht verdecken (GM-Adapter-Vorlage, jetzt auch in TUI/Recovery).

Pure `unittest.TestCase`, reale Produktionsfunktionen (`core.save_
correction`/`core.store`/`core.recovery_ops`), kein Modellaufruf.
Synthetische Identitaeten -- `leader_pk`/`guest_pk`/`chrono-leader`/
`chrono-guest` sind dieselben rein synthetischen Platzhalter wie in
`_section_completion_resume_fixtures.py`; laengengleiche Buchstabenketten
(`"Q"*210` usw.) sind reine Grenzfall-Platzhalter wie in r5, keine echten
IDs."""
from __future__ import annotations

import json
import os
import subprocess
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

# Mehrere ANDERE Testdateien in diesem Verzeichnis (alphabetisch VOR
# dieser Datei importiert, z.B. `test_g05_error_redaction_and_guards.py`)
# setzen `os.environ["HOME"]` bereits beim MODUL-IMPORT auf ein eigenes
# temporaeres Verzeichnis, OHNE es je wiederherzustellen (eigene
# Isolationstechnik jener Dateien, nicht Sache dieser Datei -- durch
# `unittest.TestLoader.discover`s Import-Reihenfolge laeuft das bereits
# VOR dem Import dieses Moduls). Ein Snapshot von `os.environ` zum
# Importzeitpunkt dieses Moduls waere deshalb SELBST schon kontaminiert.
# Ein echter Subprozess (s. unten, Korrekturziel 1) wuerde ein bereits
# kontaminiertes `HOME` erben und `site.getusersitepackages()` daraus
# ableiten -- `jsonschema` (nur im ECHTEN User-Home installiert) waere
# dann unauffindbar. `pwd.getpwuid` liest das echte Home-Verzeichnis
# direkt aus der Betriebssystem-Benutzerdatenbank, UNABHAENGIG von jeder
# `os.environ`-Mutation durch andere Testdateien.
import pwd
_REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir
_SUBPROCESS_ENV = dict(os.environ, HOME=_REAL_HOME)

import mmo_sim.core.recovery_ops as recovery_ops  # noqa: E402
import mmo_sim.core.save_correction as save_correction  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissHarvestValidator  # noqa: E402

from _section_completion_resume_fixtures import (  # noqa: E402
    build_two_member_table, make_env, save_block,
)


# ══════════ (1) FORGE: Rundenzaehler-Validierung + Prozesswechsel ══════════


class TestNextRoundNoRejectsUnusableRoundValue(unittest.TestCase):
    """`save_correction._next_round_no` (01_REVIEW.md Korrekturziel 1,
    L2252-2283): ein bestehender Zaehler mit unbrauchbarem `round`-Feld
    (fehlend/Boolean/Bruchzahl/null) darf NIE still auf 0/False/einen
    gekuerzten Wert normalisiert werden -- `CounterReadUnresolvedError`
    haelt kontrolliert, der Zaehler bleibt bytegleich."""

    def _write_counter(self, run_dir: Path, table_id: str, section_id: str, payload: dict) -> Path:
        p = save_correction._round_counter_path_for_write(run_dir, table_id, section_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload), encoding="utf-8")
        return p

    def test_valid_positive_int_round_still_increments_normally(self):
        """Gegenprobe: ein echter positiver `int` bleibt unveraendert
        funktionsfaehig -- der Fix darf den Normalfall nicht anfassen."""
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            self._write_counter(run_dir, "t-r6-ctr", "sec-r6-ctr", {
                "table_id": "t-r6-ctr", "section_id": "sec-r6-ctr", "round": 1,
            })
            n = save_correction._next_round_no(run_dir, "t-r6-ctr", "sec-r6-ctr")
            self.assertEqual(n, 2)

    def test_missing_round_field_holds_without_touching_bytes(self):
        for payload, label in (
            ({"table_id": "t-r6-ctr", "section_id": "sec-r6-ctr"}, "fehlend"),
            ({"table_id": "t-r6-ctr", "section_id": "sec-r6-ctr", "round": True}, "boolesch"),
            ({"table_id": "t-r6-ctr", "section_id": "sec-r6-ctr", "round": 1.9}, "Bruchzahl"),
            ({"table_id": "t-r6-ctr", "section_id": "sec-r6-ctr", "round": None}, "null"),
            ({"table_id": "t-r6-ctr", "section_id": "sec-r6-ctr", "round": 0}, "nicht positiv"),
        ):
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as d:
                    run_dir = Path(d)
                    p = self._write_counter(run_dir, "t-r6-ctr", "sec-r6-ctr", payload)
                    before = p.read_bytes()
                    with self.assertRaises(save_correction.CounterReadUnresolvedError):
                        save_correction._next_round_no(run_dir, "t-r6-ctr", "sec-r6-ctr")
                    self.assertEqual(p.read_bytes(), before, f"Zaehler ({label}) wurde trotz Hold veraendert.")


class TestNextRoundNoResumableAcrossRealProcessRestart(unittest.TestCase):
    """01_REVIEW.md Korrekturziel 1: nach einem kontrollierten Halt (hier
    simuliert ueber einen tatsaechlichen zweiten, FRISCHEN Python-Prozess,
    nicht ueber in-Prozess-Zustand) muss `_next_round_no` den unveraenderten
    Zaehlerbestand weiterhin korrekt lesen und fortschreiben koennen --
    kein Datenverlust, keine falsche Ersatzrunde."""

    def test_second_process_resumes_from_unchanged_counter_after_first_process_held(self):
        script = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
sys.path.insert(0, sys.argv[4])
import mmo_sim.core.save_correction as sc

run_dir = Path(sys.argv[1])
phase = sys.argv[2]
table_id, section_id = "t-r6-procwechsel", "sec-r6-procwechsel"

if phase == "first":
    n1 = sc._next_round_no(run_dir, table_id, section_id)
    assert n1 == 1, n1
    ctr_path = sc._round_counter_path_for_read(run_dir, table_id, section_id)
    before = ctr_path.read_bytes()

    class SimulatedReadFault(Exception):
        pass

    original_read_text = Path.read_text

    def faulty_read_text(self, *a, **kw):
        if self == ctr_path:
            raise OSError(5, "synthetic read fault")
        return original_read_text(self, *a, **kw)

    Path.read_text = faulty_read_text
    try:
        try:
            sc._next_round_no(run_dir, table_id, section_id)
        except sc.CounterReadUnresolvedError:
            pass
        else:
            raise AssertionError("CounterReadUnresolvedError erwartet, keine geworfen.")
    finally:
        Path.read_text = original_read_text
    assert ctr_path.read_bytes() == before, "Zaehler wurde trotz Hold veraendert."
    print(json.dumps({"ok": True}))
else:
    n2 = sc._next_round_no(run_dir, table_id, section_id)
    print(json.dumps({"ok": True, "round": n2}))
"""
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            script_path = run_dir / "driver.py"
            script_path.write_text(script, encoding="utf-8")

            first = subprocess.run(
                [sys.executable, str(script_path), str(run_dir), "first", str(_HERE), str(_REPO_ROOT)],
                capture_output=True, text=True, timeout=30, env=_SUBPROCESS_ENV,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertTrue(json.loads(first.stdout)["ok"])

            second = subprocess.run(
                [sys.executable, str(script_path), str(run_dir), "restored", str(_HERE), str(_REPO_ROOT)],
                capture_output=True, text=True, timeout=30, env=_SUBPROCESS_ENV,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            payload = json.loads(second.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(
                payload["round"], 2,
                "ein frischer Prozess muss den unveraenderten Zaehler (round=1) korrekt "
                "weiterlesen und round=2 liefern -- kein Reset, kein Datenverlust.",
            )


class TestHasUnfinishedGroupRoundRequireExhausted(unittest.TestCase):
    """`save_correction.has_unfinished_group_round` (01_REVIEW.md
    Korrekturziel 1, Entry-Gate `core/runtime.py`): `exhausted=False`
    (additiv) deckt das Fenster ab, in dem der `.open.json`-Marker bereits
    geloescht, das Korrekturbudget aber NOCH NICHT erschoepft ist -- der
    Default (`True`) bleibt fuer bestehende Aufrufer bytegleich. Ein
    bereits ERSCHOEPFTER Datensatz (regulaerer Kompat-/Best-effort-Weg,
    s. Gegenprobe unten) darf von `exhausted=False` NICHT zusaetzlich
    erfasst werden -- das war eine echte Breitenregression in r4 (s.
    `test_savecompat_g7_real_subprocess_compat_load.py`), bevor der
    Parameter von einem simplen Bool auf das Tristate-`exhausted`
    umgestellt wurde."""

    def test_non_exhausted_pending_record_is_only_visible_with_exhausted_false(self):
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            table_id, section_id, char_id = "t-r6-unfinished", "sec-r6-unfinished", "CHR-R6-FORGE"
            repair_key = save_correction.save_correction_domain.group_repair_key(table_id, section_id, char_id)
            record = save_correction.load_or_init_record(
                run_dir, repair_key, persona_key="forge_pk", char_id=char_id,
                operation_key=save_correction.ROLE_GROUP, table_id=table_id, section_id=section_id,
            )
            record["attempts_used"] = 1
            record["state"] = save_correction.STATE_CORRECTION_PENDING
            save_correction._write_record(run_dir, repair_key, record)
            self.assertFalse(
                save_correction.attempts_exhausted(record),
                "Testaufbau: der Datensatz darf NICHT bereits erschoepft sein.",
            )

            self.assertFalse(
                save_correction.has_unfinished_group_round(run_dir, table_id, section_id),
                "Default (exhausted=True) muss bytegleich bleiben -- ein NICHT "
                "erschoepfter Datensatz ist weiterhin unsichtbar.",
            )
            self.assertTrue(
                save_correction.has_unfinished_group_round(
                    run_dir, table_id, section_id, exhausted=False,
                ),
                "exhausted=False muss GENAU dieses Fenster (Marker weg, Budget "
                "nicht erschoepft) als offen erkennen.",
            )

            record["attempts_used"] = save_correction.MAX_ADDITIONAL_REQUESTS
            save_correction._write_record(run_dir, repair_key, record)
            self.assertTrue(save_correction.attempts_exhausted(record))
            self.assertFalse(
                save_correction.has_unfinished_group_round(
                    run_dir, table_id, section_id, exhausted=False,
                ),
                "exhausted=False darf einen BEREITS ERSCHOEPFTEN Datensatz NICHT zusaetzlich "
                "erfassen -- sonst wuerde der reguläre Kompat-/Best-effort-Weg (der nach "
                "erfolgreicher Reparatur bewusst normal weiterspielt) dauerhaft gesperrt "
                "(reale Breitenregression in r4, s. Klassendocstring).",
            )
            self.assertTrue(
                save_correction.has_unfinished_group_round(run_dir, table_id, section_id),
                "Default (exhausted=True) muss den jetzt erschoepften Datensatz weiterhin "
                "erkennen -- unveraendertes bestehendes Verhalten.",
            )


# ══════════ (2) SIBYLLE: Typdrift, Pfadtreue, Plan-/Final-Identitaet ═══════


class TestCompletionGuardTypeAndPathChecks(unittest.TestCase):
    """`store._completion_guard_is_consistent` (01_REVIEW.md Korrekturziel
    2): `2.0 == 2` durfte den Sequenzvergleich bislang bestehen; ein Guard,
    der mit korrektem Hash auf eine Kopie an einem ANDEREN Pfad zeigt,
    bestand ebenfalls faelschlich -- beide Luecken sind ueber `store.
    complete_section`s echten Resume-Weg geprueft (derselbe Aufrufer wie
    in Produktion)."""

    def _complete_two_member_table(self, table_id: str, section_id: str):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = make_env(Path(d.name))
        lobby, table, ps_store = build_two_member_table(env, table_id=table_id)
        validator = ZeitrissHarvestValidator()
        first = store.complete_section(
            lobby, table, section_id,
            {"leader_pk": save_block("chrono-leader"), "guest_pk": save_block("chrono-guest")},
            env.states_dir, "2026-12-19", validator, ps_store,
        )
        self.assertTrue(first.success, first.reason)
        return env, lobby, table, ps_store, validator

    def test_float_seq_in_live_ref_no_longer_passes_via_2_0_equals_2(self):
        env, lobby, table, ps_store, validator = self._complete_two_member_table(
            "t-r6-floatseq", "sec-r6-floatseq",
        )
        state = ps_store.load_state("guest_pk", states_dir=env.states_dir)
        self.assertEqual(state["current_save_version"]["seq"], 1)
        state["current_save_version"]["seq"] = 1.0
        ps_store.save_state("guest_pk", state, states_dir=env.states_dir)

        guard_path = store._completion_guard_path_for_read(env.run_dir, table.chrononaut_ids["guest_pk"], "sec-r6-floatseq")
        guard_bytes_before = guard_path.read_bytes()

        second = store.complete_section(
            lobby, table, "sec-r6-floatseq", {}, env.states_dir, "2026-12-19", validator, ps_store,
        )
        self.assertFalse(
            second.success,
            "ein auf eine Bruchzahl (2.0 statt 2) gedrifteter Sequenzwert darf die "
            "Identitaetspruefung NICHT ueber Pythons `2.0 == 2` bestehen.",
        )
        self.assertNotIn("guest_pk", second.members_completed)
        self.assertEqual(guard_path.read_bytes(), guard_bytes_before, "kein Ueberschreiben des Guards.")

    def test_guard_pointing_to_copy_at_different_path_is_rejected(self):
        env, lobby, table, ps_store, validator = self._complete_two_member_table(
            "t-r6-wrongpath", "sec-r6-wrongpath",
        )
        guard_path = store._completion_guard_path_for_read(env.run_dir, table.chrononaut_ids["guest_pk"], "sec-r6-wrongpath")
        guard_data = json.loads(guard_path.read_text(encoding="utf-8"))
        version_path = env.run_dir / guard_data["save_path"]
        real_bytes = version_path.read_bytes()

        backup_dir = env.run_dir / "backup"
        backup_dir.mkdir()
        backup_path = backup_dir / version_path.name
        backup_path.write_bytes(real_bytes)
        # Kanonischer Pfad bekommt einen ANDEREN (falschen) Inhalt; die
        # Kopie an backup/ traegt weiterhin den echten, zum Guard-Hash
        # passenden Inhalt.
        version_path.write_bytes(b'{"tampered": true}')
        guard_data["save_path"] = str(backup_path.relative_to(env.run_dir))
        guard_path.write_text(json.dumps(guard_data), encoding="utf-8")

        second = store.complete_section(
            lobby, table, "sec-r6-wrongpath", {}, env.states_dir, "2026-12-19", validator, ps_store,
        )
        self.assertFalse(
            second.success,
            "ein Guard, der (mit korrektem Hash) auf eine Kopie an einem ANDEREN als dem "
            "kanonischen Pfad zeigt, darf NICHT als Beleg fuer den aktiven Stand durchgehen.",
        )
        self.assertNotIn("guest_pk", second.members_completed)
        self.assertEqual(version_path.read_bytes(), b'{"tampered": true}', "kein automatisches Reparieren.")
        self.assertEqual(backup_path.read_bytes(), real_bytes, "kein Anfassen der Kopie.")


class TestFinalizeSectionAfterReflectionSecondGuardCheck(unittest.TestCase):
    """`store.finalize_section_after_reflection` (01_REVIEW.md
    Korrekturziel 2, \"nochmals vor der ersten Freigabe\"): additive,
    optionale `persona_state_store`/`states_dir` -- bestehende Aufrufer
    OHNE diese Argumente bleiben bytegleich (Gegenprobe unten), der echte
    Produktionsaufrufer (`core/runtime.py`) uebergibt sie und bekommt den
    vollen Vertrag ein zweites Mal geprueft."""

    def _build_and_complete(self, table_id: str, section_id: str):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = make_env(Path(d.name))
        lobby, table, ps_store = build_two_member_table(env, table_id=table_id)
        validator = ZeitrissHarvestValidator()
        result = store.complete_section(
            lobby, table, section_id,
            {"leader_pk": save_block("chrono-leader"), "guest_pk": save_block("chrono-guest")},
            env.states_dir, "2026-12-19", validator, ps_store,
        )
        self.assertTrue(result.success, result.reason)
        return env, lobby, table, ps_store

    def test_without_persona_state_store_old_callers_stay_byte_identical(self):
        env, lobby, table, ps_store = self._build_and_complete("t-r6-fin-compat", "sec-r6-fin-compat")
        state = ps_store.load_state("guest_pk", states_dir=env.states_dir)
        state["current_save_version"]["seq"] = 1.0
        ps_store.save_state("guest_pk", state, states_dir=env.states_dir)

        final = store.finalize_section_after_reflection(lobby, table, "sec-r6-fin-compat")
        self.assertTrue(
            final.success,
            "bestehende Aufrufer OHNE persona_state_store/states_dir muessen bytegleich "
            "bleiben (kein neues Pflichtargument, kein Breaking-Change).",
        )

    def test_with_persona_state_store_live_drift_holds_before_release(self):
        env, lobby, table, ps_store = self._build_and_complete("t-r6-fin-strict", "sec-r6-fin-strict")
        state = ps_store.load_state("guest_pk", states_dir=env.states_dir)
        state["current_save_version"]["seq"] = 1.0
        ps_store.save_state("guest_pk", state, states_dir=env.states_dir)

        final = store.finalize_section_after_reflection(
            lobby, table, "sec-r6-fin-strict",
            persona_state_store=ps_store, states_dir=env.states_dir,
        )
        self.assertFalse(
            final.success,
            "mit persona_state_store/states_dir muss der volle Vertrag ein zweites Mal "
            "greifen -- eine gedriftete Live-Ref darf die Freigabe nicht mehr erreichen.",
        )
        self.assertTrue(lobby.is_locked(table.chrononaut_ids["guest_pk"]), "kein Lockverlust bei Ablehnung.")
        self.assertTrue(lobby.is_locked(table.chrononaut_ids["leader_pk"]), "kein Lockverlust bei Ablehnung.")
        self.assertFalse(store._completion_final_path_for_read(env.run_dir, "sec-r6-fin-strict").exists())

    def test_plan_rebound_to_different_section_during_reflection_holds(self):
        env, lobby, table, ps_store = self._build_and_complete("t-r6-fin-section", "sec-r6-fin-section")
        plan_path = store._completion_plan_path_for_read(env.run_dir, "sec-r6-fin-section")
        plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
        plan_data["section_id"] = "sec-r6-fin-andere"
        plan_path.write_text(json.dumps(plan_data), encoding="utf-8")

        final = store.finalize_section_after_reflection(lobby, table, "sec-r6-fin-section")
        self.assertFalse(
            final.success,
            "ein waehrend der Reflexion auf eine ANDERE section_id umgebundener Plan darf "
            "die Freigabe fuer die urspruengliche section_id nicht mehr erreichen.",
        )
        self.assertTrue(lobby.is_locked(table.chrononaut_ids["guest_pk"]))

    def test_legacy_plan_without_section_id_field_still_succeeds(self):
        """Gegenprobe: ein Altplan OHNE eigenes `section_id`-Feld (vor
        diesem Feld geschrieben) bleibt unveraendert zulaessig -- NUR ein
        explizit ANDERER Wert ist ein Widerspruch, kein fehlendes Feld."""
        env, lobby, table, ps_store = self._build_and_complete("t-r6-fin-legacy", "sec-r6-fin-legacy")
        plan_path = store._completion_plan_path_for_read(env.run_dir, "sec-r6-fin-legacy")
        plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
        del plan_data["section_id"]
        plan_path.write_text(json.dumps(plan_data), encoding="utf-8")

        final = store.finalize_section_after_reflection(lobby, table, "sec-r6-fin-legacy")
        self.assertTrue(final.success, final.reason)


class TestCompleteSectionFinalMembersMustMatch(unittest.TestCase):
    """`store.complete_section`s Final-Idempotenzpruefung (01_REVIEW.md
    Korrekturziel 2, completion_final_partial): eine NICHT-leere, aber zu
    den aktuellen Tischmitgliedern NICHT passende Mitgliederliste ist
    GENAUSO wenig ein Beleg fuer einen echten Abschluss wie eine leere."""

    def test_final_with_partial_members_does_not_report_false_success(self):
        with tempfile.TemporaryDirectory() as d:
            env = make_env(Path(d))
            lobby, table, ps_store = build_two_member_table(env, table_id="t-r6-finalpartial")
            validator = ZeitrissHarvestValidator()
            final_path = store._completion_final_path(env.run_dir, "sec-r6-finalpartial")
            final_path.parent.mkdir(parents=True, exist_ok=True)
            final_path.write_text(json.dumps({
                "table_id": "t-r6-finalpartial", "section_id": "sec-r6-finalpartial",
                "members": ["leader_pk"],
            }), encoding="utf-8")

            result = store.complete_section(
                lobby, table, "sec-r6-finalpartial", {}, env.states_dir, "2026-12-19", validator, ps_store,
            )
            self.assertFalse(
                result.success,
                "eine Final-Datei mit nur EINEM von zwei Mitgliedern darf keinen Erfolg melden.",
            )
            self.assertEqual(result.members_completed, [])
            self.assertTrue(lobby.is_locked(table.chrononaut_ids["leader_pk"]))
            self.assertTrue(lobby.is_locked(table.chrononaut_ids["guest_pk"]))


# ══════════ (3) Doppelbestand vor Auswahl und Versand ══════════════════════


class TestOpenRoundMarkerAmbiguityHolds(unittest.TestCase):
    """`save_correction._load_open_round`/`has_open_group_round`
    (01_REVIEW.md Korrekturziel 3, marker_twins): existieren fuer dieselbe
    Identitaet GLEICHZEITIG ein bounded- UND ein legacy-natuerlicher
    `.open.json`-Marker, darf NICHT still der bounded-Treffer gewaehlt
    werden -- `AmbiguousLegacyStateError` haelt kontrolliert, BEVOR eine
    Auswahl/ein Versand stattfinden kann."""

    def test_both_physical_markers_present_raises_instead_of_silent_pick(self):
        table_id, section_id = "Q" * 210, "sec-r6-twins"
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            bounded_path = save_correction._open_round_path_for_write(run_dir, table_id, section_id)
            bounded_path.parent.mkdir(parents=True, exist_ok=True)
            bounded_path.write_text(json.dumps({
                "table_id": table_id, "section_id": section_id, "round": 2, "members": [],
                "expected_prev_ref_by_member": {}, "require_hq": False,
            }), encoding="utf-8")
            legacy_name = save_correction.store.legacy_natural_filename(
                natural_stem=f"{table_id}__{section_id}", suffix=".open.json",
            )
            self.assertNotEqual(legacy_name, bounded_path.name)
            self.assertLessEqual(len(legacy_name.encode("utf-8")), 255)
            legacy_path = bounded_path.with_name(legacy_name)
            legacy_path.write_text(json.dumps({
                "table_id": table_id, "section_id": section_id, "round": 1, "members": [],
                "expected_prev_ref_by_member": {}, "require_hq": False,
            }), encoding="utf-8")
            bounded_bytes_before = bounded_path.read_bytes()
            legacy_bytes_before = legacy_path.read_bytes()

            with self.assertRaises(store.AmbiguousLegacyStateError):
                save_correction._load_open_round(run_dir, table_id, section_id)
            self.assertTrue(
                save_correction.has_open_group_round(run_dir, table_id, section_id),
                "ein widerspruechlicher Doppelbestand ist KEIN 'kein Marker' -- der normale "
                "Spielweg muss weiterhin gesperrt bleiben.",
            )
            self.assertEqual(bounded_path.read_bytes(), bounded_bytes_before, "kein Anfassen des bounded-Markers.")
            self.assertEqual(legacy_path.read_bytes(), legacy_bytes_before, "kein Anfassen des legacy-Markers.")


class TestPendingValidCacheAmbiguityHoldsInCompleteSection(unittest.TestCase):
    """`store._load_pending_valid_block` ueber den echten Aufrufer `store.
    complete_section` (01_REVIEW.md Korrekturziel 3, cache_twins): zwei
    physisch verschiedene Cache-Dateien fuer dieselbe Identitaet duerfen
    NICHT durch eine stillschweigende Digest-Praeferenz aufgeloest werden
    -- kontrollierter Halt VOR jeder Auswahl/Planbindung/Veroeffentlichung."""

    def test_ambiguous_cache_holds_complete_section_without_touching_either_file(self):
        table_id = "R" * 210
        section_id = "sec-r6-cachetwins"
        with tempfile.TemporaryDirectory() as d:
            env = make_env(Path(d))
            lobby, table, ps_store = build_two_member_table(env, table_id=table_id)
            validator = ZeitrissHarvestValidator()
            char_id = table.chrononaut_ids["guest_pk"]

            store._store_pending_valid_block(
                env.run_dir, table_id, section_id, char_id,
                dict(save_block("chrono-guest"), save_id="bounded-fassung"),
            )
            bounded_path = store._pending_valid_cache_path_for_write(env.run_dir, table_id, section_id, char_id)
            legacy_name = store.legacy_natural_filename(
                natural_stem=f"{table_id}__{section_id}__{char_id}", suffix=".json",
            )
            self.assertNotEqual(legacy_name, bounded_path.name)
            legacy_path = bounded_path.with_name(legacy_name)
            legacy_path.write_text(json.dumps({
                "table_id": table_id, "section_id": section_id, "char_id": char_id,
                "block": dict(save_block("chrono-guest"), save_id="legacy-fassung"),
            }), encoding="utf-8")
            bounded_bytes_before = bounded_path.read_bytes()
            legacy_bytes_before = legacy_path.read_bytes()

            result = store.complete_section(
                lobby, table, section_id, {"leader_pk": save_block("chrono-leader")},
                env.states_dir, "2026-12-19", validator, ps_store,
            )
            self.assertFalse(
                result.success,
                "ein widerspruechlicher Cache-Doppelbestand darf NICHT durch eine "
                "stillschweigende Digest-Praeferenz aufgeloest werden.",
            )
            self.assertEqual(result.members_completed, [])
            self.assertEqual(bounded_path.read_bytes(), bounded_bytes_before, "kein Anfassen des bounded-Caches.")
            self.assertEqual(legacy_path.read_bytes(), legacy_bytes_before, "kein Anfassen des legacy-Caches.")
            self.assertTrue(lobby.is_locked(table.chrononaut_ids["guest_pk"]), "kein Lockverlust.")


class TestGmSessionHistoryDirSharedDecision(unittest.TestCase):
    """`store.resolve_gm_session_history_dir` (01_REVIEW.md Korrekturziel
    3, history_discard_gate): dieselbe Historienentscheidung wie der
    bereits korrekte GM-Adapter (`adapters.gm_owui`, s. r5 Fall (c)) wird
    jetzt auch von `recovery_ops._discard_recovery_new_section_work_
    present` genutzt -- ein leerer bounded-Digest-Ordner neben einer
    einzigen echten legacy-Historie darf diese nicht verdecken."""

    def test_empty_bounded_digest_dir_does_not_hide_real_legacy_history(self):
        table_id = "S" * 210
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            legacy_dir = run_dir / "gm_sessions" / table_id
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "sl_history.jsonl").write_text('{"turn": 1}\n', encoding="utf-8")
            bounded_dir = run_dir / "gm_sessions" / store.bounded_filename(
                kind="gm_session_dir", identity=(table_id,), natural_stem=table_id, suffix="",
            )
            bounded_dir.mkdir(parents=True)

            resolved = store.resolve_gm_session_history_dir(run_dir, table_id)
            self.assertEqual(resolved, legacy_dir)

            table = store.Table(table_id, "me", ["me"], {"me": "CHR-R6-X"}, run_dir)
            table.status = "active"
            self.assertTrue(
                recovery_ops._discard_recovery_new_section_work_present(run_dir, table),
                "die echte (legacy) Historie muss als vorhandene Abschnittsarbeit erkannt "
                "werden -- kein Verwerfen auf 'beweisbar unbenutzt'.",
            )

    def test_both_candidates_with_real_history_raise_ambiguous(self):
        table_id = "T" * 210
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            legacy_dir = run_dir / "gm_sessions" / table_id
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "sl_history.jsonl").write_text('{"turn": 1}\n', encoding="utf-8")
            bounded_dir = run_dir / "gm_sessions" / store.bounded_filename(
                kind="gm_session_dir", identity=(table_id,), natural_stem=table_id, suffix="",
            )
            bounded_dir.mkdir(parents=True)
            (bounded_dir / "sl_history.jsonl").write_text('{"turn": 2}\n', encoding="utf-8")

            with self.assertRaises(store.AmbiguousLegacyStateError):
                store.resolve_gm_session_history_dir(run_dir, table_id)

            table = store.Table(table_id, "me", ["me"], {"me": "CHR-R6-Y"}, run_dir)
            table.status = "active"
            self.assertTrue(
                recovery_ops._discard_recovery_new_section_work_present(run_dir, table),
                "ein widerspruechlicher Doppelbestand ist GENAUSO 'Arbeit liegt vor' wie "
                "eine gefundene Historie -- kein stilles Discard-Go.",
            )


if __name__ == "__main__":
    unittest.main()
