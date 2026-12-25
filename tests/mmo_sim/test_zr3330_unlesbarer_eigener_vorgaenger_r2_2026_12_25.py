#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_unlesbarer_eigener_vorgaenger_r2_2026_12_25.py
— ZEITRISS #3330 Vorgaenger-Fix, r2 (gezielte Regression zum zweiten,
eng begrenzten Bruch).

Belegtes Problem (00_AUFTRAG.md r2 "Ein belegtes Problem"): ist der eigene,
BEREITS BEKANNTE persoenliche Vorgaenger im Moment des Speicherns nur
voruebergehend UNLESBAR, lieferte `core.store.load_current_save` dafuer
genau dasselbe `None` wie fuer einen echten Erstzustand (keine
Unterscheidung). Ein ausdruecklich GESETZTER `parent_save_id` wurde dann
nicht mehr geprueft und ein FREMDER Vorgaenger faelschlich als gueltiger
Anschluss uebernommen (beide Save-Pfade: direkt und Gastnachlieferung).

Dieser Test sichert die kleinste Korrektur ab: die vier `validate_lineage`-
Uebergaben disambiguieren ein `None` jetzt per
`core.store.load_current_save_or_raise`/`CurrentSaveUnavailableError`:

  - echte Absenz (noch nie veroeffentlicht) -> weiterhin `None`,
    `own_state_reliable=True` -> Erstzustand, Verweis erlaubt (unveraendert);
  - bekannter, gerade unlesbarer Stand -> `CurrentSaveUnavailableError`,
    `own_state_reliable=False` -> ein ausdruecklicher `parent_save_id` wird
    NICHT uebernommen (kein Abschluss auf unsicherer Grundlage).

VORHER/NACHHER: auf r1 schlaegt dieser Test fehl (die reine Matrix wirft
`TypeError`, weil `own_state_reliable` dort nicht existiert; die Store-
Integration publiziert faelschlich trotz unlesbarem eigenem Stand). Auf r2
ist er gruen. Reiner Testcode, nur Testfiguren, kein Modellaufruf, kein Netz.
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
for _p in (str(_REPO_ROOT), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _full_v7_fixture import full_v7_save  # noqa: E402
from _section_completion_resume_fixtures import make_env, build_two_member_table  # noqa: E402

from mmo_sim.core import store  # noqa: E402
from mmo_sim.domain.zeitriss import policy, save_validation  # noqa: E402

LEADER, GUEST = "leader_pk", "guest_pk"


def _build_states(ids: dict[str, str]):
    """`before` (eigener veroeffentlichter Vorzustand) und `after` (eigener,
    KORREKT geparenteter Folgestand, parent == before.save_id) je Figur."""
    before, after = {}, {}
    for pk, cid in ids.items():
        first = full_v7_save(
            cid, name="Ida" if pk == LEADER else "Jan", save_id="alt-" + cid,
            wallet=100 if pk == LEADER else 200,
        )
        last = copy.deepcopy(first)
        last.update(save_id="neu-" + cid, parent_save_id=first["save_id"])
        last["characters"][0]["wallet"] += 10
        before[pk], after[pk] = first, last
    return before, after


def _current(env, ps, ids):
    return {pk: store.load_current_save(env.run_dir, pk, ps, states_dir=env.states_dir) for pk in ids}


def _version_file(env, pk):
    paths = sorted((env.run_dir / "current_saves" / (pk + "__versions")).glob("*.json"))
    assert paths, f"keine Versionsdatei fuer {pk}"
    return paths[-1]


class _ReadFault:
    """Verweigert AUSSCHLIESSLICH lesende open()-Aufrufe auf GENAU eine
    Zieldatei (wie die Audit-Hook-Technik in tools/lesefehler.py). Die Datei
    bleibt physisch intakt; nur der Lesezugriff schlaegt fehl, solange
    `target` gesetzt ist."""

    def __init__(self):
        self.target = None
        self.n = 0

    def audit(self, event, args):
        if (
            event == "open" and self.target is not None
            and not isinstance(args[0], int) and Path(args[0]) == self.target
            and (args[2] & os.O_ACCMODE) == os.O_RDONLY
        ):
            self.n += 1
            raise OSError(5, "Synthetischer E/A-Fehler (Test)")


_FAULT = _ReadFault()
sys.addaudithook(_FAULT.audit)


def test_a_pure_matrix_unreadable_vs_absent_distinction():
    """Reine Vergleichslogik ohne Seiteneffekt. Der NEUE `own_state_reliable`-
    Parameter unterscheidet 'kein bekannter Vorgaenger' (Absenz, erlaubt) von
    'bekannter Vorgaenger gerade unlesbar' (expliziter Verweis gesperrt).
    Rueckwaertskompatibel: ohne das Flag unveraendertes Verhalten."""
    validator = policy.ZeitrissHarvestValidator()
    block_no_parent = {"parent_save_id": None}
    block_with_parent = {"parent_save_id": "save-A"}

    # Default (own_state_reliable=True) == bisheriges Verhalten.
    assert save_validation.validate_parent_lineage(block_with_parent, None) == []
    assert validator.validate_lineage(block_with_parent, None) is True

    # Bekannter, unlesbarer eigener Stand + GESETZTER parent -> gesperrt.
    errs = save_validation.validate_parent_lineage(
        block_with_parent, None, own_state_reliable=False
    )
    assert len(errs) == 1 and errs[0].code == "unreadable_own_predecessor", errs
    assert validator.validate_lineage(block_with_parent, None, own_state_reliable=False) is False

    # Ohne Vorgaengeranspruch (parent None) erzwingt auch ein unlesbarer
    # eigener Stand keinen Fehler -- es gibt nichts zu uebernehmen.
    assert save_validation.validate_parent_lineage(
        block_no_parent, None, own_state_reliable=False
    ) == []
    assert validator.validate_lineage(block_no_parent, None, own_state_reliable=False) is True

    # Erstzustand (echte Absenz, own_state_reliable bleibt True) unveraendert:
    # ein gesetzter parent ist erlaubt, weil nichts Eigenes bekannt ist.
    assert save_validation.validate_parent_lineage(
        block_with_parent, None, own_state_reliable=True
    ) == []


def test_b_store_gate_holds_explicit_parent_while_own_unreadable_then_recovers():
    """Store-Integration (Verteidigung in der Tiefe, unabhaengig von
    runtime/save_correction): ist der eigene Versionsstand des Gastes
    waehrend des Abschlusses nur UNLESBAR, darf sein sonst gueltiger,
    ausdruecklich geparenteter Block NICHT publiziert werden -- der Store
    behandelt ihn wie `missing`, kein Plan, keine Rundenerhoehung, Sperren
    bleiben. Nach Wiederlesbarkeit schliesst derselbe Stand regulaer ab.

    Auf r1 ist dieser Test ROT: dort wird der unlesbare eigene Stand als
    Erstzustand (None) missdeutet, der Block publiziert und `current`
    springt auf `after` -- die erste Assertion schlaegt fehl."""
    work = tempfile.TemporaryDirectory(prefix="zr3330-unlesbar-")
    try:
        env = make_env(Path(work.name))
        lobby, table, ps = build_two_member_table(env, table_id="test-unlesbar")
        ids = dict(table.chrononaut_ids)
        before, after = _build_states(ids)
        for pk in ids:
            store.publish_current_save(env.run_dir, pk, before[pk], ps, env.states_dir)
        sid = table.table_id + "-section"
        validator = policy.ZeitrissHarvestValidator()

        guest_version = _version_file(env, GUEST)
        # Beide Bloecke tragen den KORREKTEN eigenen parent -- allein die
        # Unlesbarkeit des Gast-Vorgaengers muss den Abschluss halten.
        harvested = {LEADER: after[LEADER], GUEST: after[GUEST]}

        _FAULT.n = 0
        _FAULT.target = guest_version
        try:
            # load_current_save(GUEST) -> OSError -> None; die Korrektur
            # disambiguiert via load_current_save_or_raise -> OSError ->
            # CurrentSaveUnavailableError -> own_state_reliable=False.
            assert store.load_current_save(env.run_dir, GUEST, ps, states_dir=env.states_dir) is None
            raised = False
            try:
                store.load_current_save_or_raise(env.run_dir, GUEST, ps, states_dir=env.states_dir)
            except store.CurrentSaveUnavailableError:
                raised = True
            assert raised, "unlesbarer bekannter Stand muss CurrentSaveUnavailableError ausloesen"

            result1 = store.complete_section(
                lobby, table, sid, dict(harvested), env.states_dir, "2026-12-25", validator, ps,
            )
        finally:
            _FAULT.target = None

        assert _FAULT.n >= 1, "der synthetische Lesefehler muss tatsaechlich gegriffen haben"
        assert result1.success is False, "bei unlesbarem eigenem Vorgaenger kein Gruppenabschluss"
        assert GUEST in result1.missing, "der unlesbare-Vorgaenger-Block muss als missing gelten"
        assert store.open_completion_order_for_table(env.run_dir, table.table_id) is None, (
            "kein Plan/Pin aus einem Abschluss auf unsicherer Grundlage"
        )
        assert _current(env, ps, ids) == before, (
            "nichts darf publiziert werden, solange der eigene Stand unlesbar ist "
            "(auch nicht der lesbare Leader-Block -- kein Teilerfolg)"
        )
        assert all(lobby.is_locked(cid) == table.table_id for cid in ids.values()), (
            "beide Sperren bleiben -- der Tisch bleibt fortsetzbar"
        )

        # Datei war nie beschaedigt -- nach Wegfall des Lesefehlers normal.
        assert json.loads(guest_version.read_bytes())["save_id"] == before[GUEST]["save_id"]
        result2 = store.complete_section(
            lobby, table, sid, dict(harvested), env.states_dir, "2026-12-25", validator, ps,
        )
        assert result2.success is True, result2.reason
        final = _current(env, ps, ids)
        assert final == after, "nach Wiederlesbarkeit schliesst derselbe eigene Stand regulaer ab"
        for pk in ids:
            assert final[pk]["parent_save_id"] == before[pk]["save_id"]
    finally:
        work.cleanup()


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"OK   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
        except Exception:
            failed += 1
            print(f"ERROR {t.__name__}:")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} Tests bestanden.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
