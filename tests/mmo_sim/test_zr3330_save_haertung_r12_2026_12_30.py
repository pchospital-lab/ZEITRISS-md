#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r12_2026_12_30.py --
Rechtefall-Regression fuer das private Gast-Rueckschreiben
(ui/tui.py:_writeback_registered_guest_saves): ein vorab bestehender
Lese- oder Schreibkonflikt im EIGENEN privaten Bestand
eines registrierten Gasts darf das Rueckschreiben nur fuer DIESEN Gast
halten -- ein unbeteiligter zweiter Gast muss seine neue Version weiterhin
vollstaendig erhalten, ohne ungefangene Ausnahme. Synthetische Daten
ausschliesslich in eigenen temporaeren Verzeichnissen. Standalone mit
python3 -IB ausfuehrbar, Funktionen zusaetzlich pytest-kompatibel.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
for _p in (str(_REPO_ROOT), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _full_v7_fixture import full_v7_save  # noqa: E402
from _section_completion_resume_fixtures import make_env  # noqa: E402

from mmo_sim.core import store  # noqa: E402
from mmo_sim.core.persona_state import PersonaStateStore  # noqa: E402
from mmo_sim.domain.zeitriss import onboarding  # noqa: E402

import test_j3_entry_recovery_20261120 as j3  # noqa: E402
import test_zr3330_save_haertung_r10_2026_12_30 as r10t  # noqa: E402
import test_zr3330_save_haertung_r11_2026_12_30 as r11t  # noqa: E402
from test_r5_fix2_shared_screen_card_owner_binding_2026_11_07 import (  # noqa: E402
    TuiSession, _register_private_figure, _scripted_input,
)

_HOST, _HOST_CID = r11t._C_HOST, r11t._C_HOST_CID
_G1, _G1_CID = r11t._G1, r11t._G1_CID
_G2, _G2_CID = r11t._G2, r11t._G2_CID
_REAL_PS_SCHEMA = r10t._REAL_PS_SCHEMA
_HV = r10t._HV


class _NoRightsEnforcement(unittest.SkipTest):
    """Der Testnutzer kann die betreffenden Rechte nicht erzwingen."""


def _assert_write_locked(path: Path) -> None:
    if os.access(path, os.W_OK):
        raise _NoRightsEnforcement(
            f"os.access({path!s}, os.W_OK) ist trotz chmod 0o400 True -- "
            "kein belastbarer Rechtefall unter diesem Testnutzer messbar (SKIP, kein Fake-Pass)."
        )


@contextmanager
def _restricted_target(path: Path, mode: int):
    """Der Deskriptor folgt der Tempdatei auch bei einem unerwarteten Rename."""
    if mode == 0o400:
        original = path.stat().st_mode & 0o777
        try:
            path.chmod(mode)
            _assert_write_locked(path)
            yield
        finally:
            if path.exists():
                path.chmod(original)
        return
    if not hasattr(os, "fchmod"):
        raise _NoRightsEnforcement("fchmod fehlt.")
    fd = os.open(path, os.O_RDONLY)
    original = os.fstat(fd).st_mode & 0o777
    try:
        os.fchmod(fd, mode)
        required = os.W_OK | (os.X_OK if path.is_dir() else 0)
        if not os.access(path, required) or os.access(path, os.R_OK):
            raise _NoRightsEnforcement("Kein isolierter Lesekonflikt.")
        try:
            if path.is_dir():
                os.listdir(path)
            else:
                path.read_bytes()
        except PermissionError:
            pass
        else:
            raise _NoRightsEnforcement("Lesesperre ist unwirksam.")
        yield
    finally:
        try:
            os.fchmod(fd, original)
        finally:
            os.close(fd)


def _two_guest_rights_scenario(root: Path, section_id: str, case: str) -> dict:
    """Baut einen Gastgeber + zwei registrierte Gaeste (G1, G2) auf, schliesst
    einen Abschnitt real ab und ruft dann -- GENAU wie der echte Aufrufer
    `_run_table_round` -- `host._writeback_registered_guest_saves(...)` mit
    demselben Kontext-Tupel auf. Vor diesem Aufruf wird G1s
    privater Bestand an genau einer Stelle eingeschraenkt. G2 bleibt gesund.
    """
    env = make_env(root)
    lobby, table, ps = r11t._build_c_table(env, table_id=section_id + "-t")
    for pk, cid in ((_HOST, _HOST_CID), (_G1, _G1_CID), (_G2, _G2_CID)):
        ps.save_state(pk, r10t._valid_persona_state(pk, cid), states_dir=env.states_dir)
    j3.write_test_profile(env.run_dir)

    host = TuiSession(
        root / "host", root / "catalog", _HOST, run_dir=env.run_dir, states_dir=env.states_dir,
        schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
    )
    guest_run = {_G1: root / _G1 / "run", _G2: root / _G2 / "run"}
    guest_states = {_G1: root / _G1 / "states", _G2: root / _G2 / "states"}
    for gid, cid in ((_G1, _G1_CID), (_G2, _G2_CID)):
        gpath = root / gid
        _register_private_figure(gpath / "onboard", gpath / "cat", gid, cid)
        term = TuiSession(
            gpath / "onboard", gpath / "cat", gid, host_capable=False,
            run_dir=guest_run[gid], states_dir=guest_states[gid], schema_path=_REAL_PS_SCHEMA,
            input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
        )
        host.register_guest_terminal(gid, term)

    # G1 hat bereits eine private Version 0001 mit eigenem Persona-Speicher --
    # legt dabei zugleich die Direktdatei an, die im Fall `direct_ro`
    # gesperrt wird.
    g1_ps = PersonaStateStore(schema_path=_REAL_PS_SCHEMA)
    g1_ps.save_state(_G1, r10t._valid_persona_state(_G1, _G1_CID), states_dir=guest_states[_G1])
    seed_block_g1 = full_v7_save(_G1_CID, name="Guest1Seed", level=1)
    store.publish_current_save(guest_run[_G1], _G1, seed_block_g1, g1_ps, guest_states[_G1])

    blocks = {
        _HOST: full_v7_save(_HOST_CID, name="Host"),
        _G1: full_v7_save(_G1_CID, name="Guest1New", level=2),
        _G2: full_v7_save(_G2_CID, name="Guest2New"),
    }
    comp = store.complete_section(lobby, table, section_id, blocks, env.states_dir, "2026-12-30", _HV, ps)
    assert comp.success, comp
    final_out = store.finalize_section_after_reflection(
        lobby, table, section_id, persona_state_store=ps, states_dir=env.states_dir,
    )
    assert final_out.success, final_out
    context = (table.table_id, section_id, tuple(table.members), dict(table.chrononaut_ids))

    # Erst JETZT, unmittelbar vor dem einen zu messenden Aufruf, G1s eigenes
    # Ziel sperren -- die vorangegangenen Schritte (complete_section,
    # finalize_section_after_reflection) schreiben ausschliesslich in den
    # HOST-Lauf (env.run_dir/env.states_dir), nie in G1s privaten
    # `guest_run[_G1]`/`guest_states[_G1]` -- keine Rueckwirkung auf diese
    # Schritte moeglich.
    versions_dir = guest_run[_G1] / "current_saves" / f"{_G1}__versions"
    previous = versions_dir / "0001.json"
    previous_bytes = previous.read_bytes()
    assert json.loads(previous_bytes) == seed_block_g1
    mode = 0o400
    if case == "direct_ro":
        locked_path = guest_run[_G1] / "current_saves" / f"{_G1}.json"
    elif case in ("tmp_ro", "tmp_wo"):
        locked_path = versions_dir / ".0002.json.tmp"
        locked_path.write_bytes(b"old")
        if case == "tmp_wo":
            mode = 0o200
    elif case == "unlisted":
        locked_path = versions_dir
        mode = 0o300
    else:
        raise ValueError(case)

    g1_onboard_before = r11t._files_snapshot(root / _G1 / "onboard")
    g1_cat_before = r11t._files_snapshot(root / _G1 / "cat")
    g1_run_before = r11t._files_snapshot(guest_run[_G1])
    g1_states_before = r11t._files_snapshot(guest_states[_G1])

    error = None
    with _restricted_target(locked_path, mode):
        try:
            host._writeback_registered_guest_saves(final_out.members_completed, context=context)
        except Exception as exc:  # noqa: BLE001 -- misst genau, ob dies (nicht) geschieht
            error = type(exc).__name__

    g1_private_unchanged = (
        g1_onboard_before == r11t._files_snapshot(root / _G1 / "onboard")
        and g1_cat_before == r11t._files_snapshot(root / _G1 / "cat")
        and g1_run_before == r11t._files_snapshot(guest_run[_G1])
        and g1_states_before == r11t._files_snapshot(guest_states[_G1])
    )
    g1_direct_path = guest_run[_G1] / "current_saves" / f"{_G1}.json"
    g1_direct_matches_new = (
        g1_direct_path.exists()
        and json.loads(g1_direct_path.read_text(encoding="utf-8")) == blocks[_G1]
    )
    g2_final = onboarding.peek(root / _G2 / "onboard", _G2).final_save
    g2_final_matches_new = (
        g2_final == blocks[_G2]
        and store.load_current_save(
            guest_run[_G2], _G2, PersonaStateStore(_REAL_PS_SCHEMA), states_dir=guest_states[_G2],
        ) == blocks[_G2]
    )
    return dict(
        error=error,
        previous_unchanged=previous.is_file() and previous.read_bytes() == previous_bytes,
        g1_private_unchanged=g1_private_unchanged,
        g1_direct_matches_new=g1_direct_matches_new,
        g2_final_matches_new=g2_final_matches_new,
    )


def _run_case(case: str) -> dict:
    with tempfile.TemporaryDirectory() as td:
        return _two_guest_rights_scenario(Path(td), "t-r12-rights-" + case, case)


def test_guest_direct_save_locked_holds_only_blocked_guest_not_healthy_sibling():
    """Negativkontrolle: G1s bereits publizierte Direktdatei
    (`current_saves/<G1>.json`) in G1s EIGENEM privaten Lauf ist vor dem
    Rueckschreiben eine reguläre, nicht beschreibbare Datei (chmod 0o400).
    r11 prueft an dieser Stelle nur Pfadtyp/Verzeichnis-Existenz, nie
    `os.access` -- der tatsaechliche Schreibversuch entkommt dort als
    ungefangener `PermissionError` und reisst den voellig gesunden
    Mitgast G2 mit (kein Rueckschreiben fuer G2 in diesem Aufruf)."""
    row = _run_case("direct_ro")
    assert row["error"] is None, (
        f"r12-Fix: ein vorab erkennbares, gesperrtes privates Schreibziel darf nicht als "
        f"ungefangene Ausnahme entkommen und den gesunden Mitgast mitreissen: {row}"
    )
    assert row["g1_private_unchanged"], (
        f"r12-Fix: G1s privater Bestand muss bei einem vorab erkennbaren Rechtekonflikt "
        f"bytegleich bleiben (kein Teilschreibvorgang): {row}"
    )
    assert not row["g1_direct_matches_new"], (
        f"G1s Direktdatei darf bei gesperrtem Ziel NICHT die neue Version tragen: {row}"
    )
    assert row["g2_final_matches_new"], (
        f"r12-Fix: der unbeteiligte, gesunde G2 muss unabhaengig von G1s Rechtekonflikt seine "
        f"neue Version vollstaendig erhalten: {row}"
    )


def test_guest_version_tmp_locked_holds_only_blocked_guest_not_healthy_sibling():
    """Negativkontrolle (Variante): nicht die Direktdatei, sondern G1s
    naechstes benoetigtes Versionsziel (`.0002.json.tmp`) im EIGENEN
    privaten Lauf ist vorab eine reguläre, nicht beschreibbare Datei --
    eine andere Fehlerklasse als der direkte Dateifall oben (hier greift
    `check_current_save_targets`s Versionsziel-Pruefung, nicht die
    Direktdatei-Pruefung), misst aber denselben Fix-Mechanismus
    (`write_target_available` mit echtem `os.access`)."""
    row = _run_case("tmp_ro")
    assert row["error"] is None, (
        f"r12-Fix: ein vorab erkennbares, gesperrtes Versionsziel darf nicht als ungefangene "
        f"Ausnahme entkommen und den gesunden Mitgast mitreissen: {row}"
    )
    assert row["g1_private_unchanged"], (
        f"r12-Fix: G1s privater Bestand muss bei einem vorab erkennbaren Rechtekonflikt am "
        f"Versionsziel bytegleich bleiben (kein Teilschreibvorgang): {row}"
    )
    assert not row["g1_direct_matches_new"], (
        f"G1s Direktdatei darf bei gesperrtem Versionsziel NICHT die neue Version tragen: {row}"
    )
    assert row["g2_final_matches_new"], (
        f"r12-Fix: der unbeteiligte, gesunde G2 muss unabhaengig von G1s Rechtekonflikt seine "
        f"neue Version vollstaendig erhalten: {row}"
    )


def _assert_guest_read_conflict(case: str):
    row = _run_case(case)
    assert row["error"] is None and row["previous_unchanged"], row
    assert row["g1_private_unchanged"] and not row["g1_direct_matches_new"], row
    assert row["g2_final_matches_new"], row


def test_guest_unlistable_versions_preserve_first_version():
    """Ein nicht auflistbares Verzeichnis darf nie als leer gelten."""
    _assert_guest_read_conflict("unlisted")


def test_guest_write_only_version_temp_holds_only_this_guest():
    """Die Version muss auch nach dem Umbenennen noch lesbar sein."""
    _assert_guest_read_conflict("tmp_wo")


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
