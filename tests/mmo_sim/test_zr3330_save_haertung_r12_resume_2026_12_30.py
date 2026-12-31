#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r12_resume_2026_12_30.py --
Rechtefall-Regression fuer den RESUME-Pfad von core/store.py:
`complete_section`/`_resume_and_harvest` nach einem bereits gepinnten
Zweierplan (Mitglieder G, H): ein VOR dem Resume bereits bestehendes,
regulaeres, nicht lesbares oder nicht beschreibbares Ziel des LETZTEN Mitglieds (H) --
entweder dessen Persona-State-Temp-Datei (`<states_dir>/<H>.json.tmp`)
oder dessen Versions-Temp-Datei
(`<run_dir>/current_saves/<H>__versions/.0001.json.tmp`) -- muss den
GANZEN Zweierplan NUR VOR dem allerersten Schreibzugriff halten: keine
ungefangene `PermissionError`, kein Teilschreibvorgang fuer IRGENDEIN
Mitglied (auch nicht fuer den voellig gesunden Mitgast G) -- Snapshot
unveraendert, keine Guards/Final/Direktdateien/neue Version,
`state_changed=[False, False]` fuer beide Mitglieder, das gesperrte Ziel
behaelt bytegleich seinen Inhalt. Dies unterscheidet sich bewusst vom
bestehenden Gast-Rueckschreib-Rechtefall (r12-Gast-Testdatei): dort haelt
nur der betroffene Gast, waehrend der gesunde Mitgast weiterspeichert --
hier, am Resume-Zweierplan selbst, haelt der GANZE Plan atomar.

Synthetische Daten ausschliesslich in eigenen temporaeren Verzeichnissen.
Standalone mit python3 -IB ausfuehrbar, Funktionen zusaetzlich
pytest-kompatibel."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema.exceptions import ValidationError

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
for _p in (str(_REPO_ROOT), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from mmo_sim.core import store  # noqa: E402
from mmo_sim.core.persona_state import PersonaStateStore  # noqa: E402

import test_zr3330_save_haertung_r7_2026_12_29 as r7t  # noqa: E402

_G, _H = r7t.G, r7t.H
_HV = r7t._HV
j3 = r7t.j3


class _NoRightsEnforcement(unittest.SkipTest):
    """Der Testnutzer kann die betreffenden Rechte nicht erzwingen."""


def _assert_write_locked(path: Path) -> None:
    if os.access(path, os.W_OK):
        raise _NoRightsEnforcement(
            f"os.access({path!s}, os.W_OK) ist trotz chmod 0o400 True -- "
            "kein belastbarer Rechtefall unter diesem Testnutzer messbar (SKIP, kein Fake-Pass)."
        )


class _Interrupted(BaseException):
    """Simulierter Abbruch unmittelbar NACH der Plan-Pinnung, aber VOR jeder
    Mitgliederverarbeitung -- derselbe Mechanismus wie beim realen
    Prozessneustart, den `j3._run_section` weiter unten nachbildet."""


def _snapshot(run_dir: Path, states_dir: Path) -> list:
    return [
        r7t._files_snapshot(run_dir / "current_saves"),
        r7t._files_snapshot(states_dir),
        r7t._files_snapshot(run_dir / "completion"),
        store._read_locks(run_dir),
    ]


def _resume_rights_scenario(root: Path, section_id: str, case: str) -> dict:
    """Baut denselben echten Zweierplan (Mitglieder G, H) wie der
    bestehende §3-Pfadkonflikt-Test (`test_zr3330_save_haertung_r7_2026_12_29.
    _plan_scenario`), bricht ihn aber unmittelbar NACH der Plan-Pinnung ab
    (`patch.object(store, '_resume_and_harvest', side_effect=_Interrupted)`)
    -- der Plan ist danach gepinnt (`round_no == 1` fuer beide Mitglieder),
    aber KEIN Mitglied wurde geschrieben. ERST DANACH wird ein
    Schreibziel von H (dem LETZTEN Mitglied) eingeschraenkt
    und der Resume-Pfad ueber den echten
    `j3._run_section(...)`-Aufrufer (mit neu geladenem Zustand nach dem
    Abbruch) ausgeloest."""
    env = r7t.make_env(root)
    run_dir, states_dir = env.run_dir, env.states_dir
    lobby, table, ps = r7t.build_two_member_table(env, table_id=section_id + "-t")
    j3.write_test_profile(run_dir)
    j3.open_window(run_dir)
    assert list(table.members) == [_G, _H], table.members

    saves = {pk: r7t.full_v7_save(cid, name="Testfigur") for pk, cid in table.chrononaut_ids.items()}
    for pk, cid in table.chrononaut_ids.items():
        assert _HV.validate_block(saves[pk], cid)

    with patch.object(store, "_resume_and_harvest", side_effect=_Interrupted):
        try:
            store.complete_section(lobby, table, section_id, saves, states_dir, "2026-12-30", _HV, ps)
        except _Interrupted:
            pass
        else:
            raise AssertionError(
                "Kein simulierter Plan-Pin-Abbruch -- _resume_and_harvest wurde nicht erreicht."
            )
    plan = json.loads(store._completion_plan_path(run_dir, section_id).read_bytes())
    assert all(v["round_no"] == 1 for v in plan["members"].values()), plan

    if case == "state_tmp":
        locked_path = states_dir / (_H + ".json.tmp")
    elif case in ("version_tmp", "version_wo"):
        versions_dir = run_dir / "current_saves" / (_H + "__versions")
        versions_dir.mkdir(parents=True, exist_ok=True)
        locked_path = versions_dir / ".0001.json.tmp"
    else:
        raise ValueError(case)
    locked_path.write_bytes(b"old")

    guards = [
        store._completion_guard_path_for_read(run_dir, table.chrononaut_ids[pk], section_id)
        for pk in table.members
    ]
    final = store._completion_final_path_for_read(run_dir, section_id)
    assert not final.exists() and not any(g.exists() for g in guards), (guards, final)
    before_state = {pk: (states_dir / (pk + ".json")).read_bytes() for pk in table.members}
    locked_before = locked_path.read_bytes()
    old_snapshot = _snapshot(run_dir, states_dir)

    fresh_ps = PersonaStateStore(schema_path=root / "schema.json")
    lobby2 = store.Lobby(run_dir, table_size_policy=r7t.policy.ZeitrissTableSizePolicy())
    table2 = store.Table.load(run_dir, table.table_id)
    ctrl = j3.TableController(
        leader_key=_H, drivers={pk: r7t.ReflectionOnlyDriver(reflection_text="abc") for pk in table.members},
    )
    gm = r7t.ExplodingGmTransport()
    success = None
    error = None
    original = locked_path.stat().st_mode & 0o777
    try:
        if case == "version_wo":
            locked_path.chmod(0o200)
            if not os.access(locked_path, os.W_OK) or os.access(locked_path, os.R_OK):
                raise _NoRightsEnforcement("Kein isolierter Lesekonflikt.")
            try:
                locked_path.read_bytes()
            except PermissionError:
                pass
            else:
                raise _NoRightsEnforcement("Lesesperre ist unwirksam.")
        else:
            locked_path.chmod(0o400)
            _assert_write_locked(locked_path)
        try:
            outcome = j3._run_section(lobby2, table2, fresh_ps, gm, ctrl, section_id, states_dir, "2026-12-30T14:00:00")
            success = outcome.completion.success
        except (AttributeError, TypeError, OSError, ValueError, ValidationError) as exc:
            error = type(exc).__name__
    finally:
        # Bei einer Teilpublikation wurde der Testpfad bereits umbenannt.
        if locked_path.exists():
            locked_path.chmod(original)
        elif case == "version_wo" and locked_path.with_name("0001.json").is_file():
            locked_path.with_name("0001.json").chmod(original)

    saves_dir = run_dir / "current_saves"
    return dict(
        success=success, error=error, calls=gm.calls,
        same=old_snapshot == _snapshot(run_dir, states_dir),
        guards=[g.is_file() for g in guards], final=final.is_file(),
        direct=[(saves_dir / (pk + ".json")).is_file() for pk in table.members],
        versions=[len(list((saves_dir / (pk + "__versions")).glob("*.json"))) for pk in table.members],
        state_changed=[before_state[pk] != (states_dir / (pk + ".json")).read_bytes() for pk in table.members],
        locked_unchanged=locked_path.is_file() and locked_path.read_bytes() == locked_before == b"old",
    )


def _run_case(case: str) -> dict:
    with tempfile.TemporaryDirectory() as td:
        return _resume_rights_scenario(Path(td), "t-r12-resume-" + case, case)


def test_resume_state_tmp_locked_holds_whole_plan_before_first_write():
    """Negativkontrolle (`state_tmp`): H's eigene,
    temporaere Persona-State-Schreibdatei (`<states_dir>/<H>.json.tmp`) ist
    VOR dem Resume bereits eine regulaere, nicht beschreibbare Datei (chmod
    0o400). r11 prueft diese Position beim Resume nicht vorab -- der
    tatsaechliche Schreibversuch entkommt dort als ungefangener
    `PermissionError`, NACHDEM G bereits geschrieben wurde (Teilschreibvorgang).
    r12-Fix: der GANZE Zweierplan (beide Mitglieder, G eingeschlossen) haelt
    kontrolliert VOR dem allerersten Schreibzugriff."""
    row = _run_case("state_tmp")
    assert row["error"] is None, (
        f"r12-Fix: ein vorab erkennbares, gesperrtes Resume-Schreibziel darf nicht als "
        f"ungefangene Ausnahme entkommen: {row}"
    )
    assert row["same"], f"r12-Fix: kein Teilschreibvorgang irgendwo -- Snapshot muss unveraendert bleiben: {row}"
    assert row["guards"] == [False, False], row
    assert row["final"] is False, row
    assert row["direct"] == [False, False], row
    assert row["versions"] == [0, 0], row
    assert row["state_changed"] == [False, False], (
        f"r12-Fix: KEIN Mitglied (auch nicht der gesunde G) darf einen neuen Persona-State "
        f"erhalten, wenn der Plan insgesamt haelt: {row}"
    )
    assert row["locked_unchanged"], f"das vorab gesperrte Ziel muss bytegleich bleiben: {row}"


def test_resume_version_tmp_locked_holds_whole_plan_before_first_write():
    """Negativkontrolle (Variante, `version_tmp`):
    nicht die State-Temp-Datei, sondern H's benoetigtes Versionsziel
    (`current_saves/<H>__versions/.0001.json.tmp`) ist VOR dem Resume
    bereits regulaer nicht beschreibbar -- eine andere Pruefstelle im Resume-
    Pfad als oben, misst aber denselben Fix-Mechanismus (vollstaendige
    Zielpruefung VOR jedem Schreibzugriff, nicht erst beim tatsaechlichen
    Schreiben)."""
    row = _run_case("version_tmp")
    assert row["error"] is None, (
        f"r12-Fix: ein vorab erkennbares, gesperrtes Versions-Resume-Ziel darf nicht als "
        f"ungefangene Ausnahme entkommen: {row}"
    )
    assert row["same"], f"r12-Fix: kein Teilschreibvorgang irgendwo -- Snapshot muss unveraendert bleiben: {row}"
    assert row["guards"] == [False, False], row
    assert row["final"] is False, row
    assert row["direct"] == [False, False], row
    assert row["versions"] == [0, 0], row
    assert row["state_changed"] == [False, False], (
        f"r12-Fix: KEIN Mitglied (auch nicht der gesunde G) darf einen neuen Persona-State "
        f"erhalten, wenn der Plan insgesamt haelt: {row}"
    )
    assert row["locked_unchanged"], f"das vorab gesperrte Ziel muss bytegleich bleiben: {row}"


def test_resume_write_only_version_temp_holds_whole_plan():
    """Eine unlesbare Version verhindert die Bildung des Abschlussbelegs."""
    row = _run_case("version_wo")
    assert row["error"] is None and row["success"] is False and row["calls"] == 0, row
    assert row["same"] and row["locked_unchanged"], row
    assert row["guards"] == [False, False] and row["final"] is False, row
    assert row["direct"] == [False, False] and row["versions"] == [0, 0], row
    assert row["state_changed"] == [False, False], row


def _run_all() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    skipped = 0
    for fn in fns:
        try:
            fn()
        except unittest.SkipTest as exc:
            skipped += 1
            print(f"SKIP {fn.__name__}: {exc}")
            continue
        passed += 1
        print(f"OK {fn.__name__}")
    print(f"{passed} Tests gruen, {skipped} uebersprungen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
