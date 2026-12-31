#!/usr/bin/env python3
"""Speicherziele vor der Veröffentlichung prüfen, auch beim Figurenwechsel.

Synthetische Abschnitts- und Importdaten in einer eigenen temporären Ablage.
Die Rechteprüfung benötigt einen Testnutzer ohne erweiterte Leserechte.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE.parents[1]), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_i4_current_readpaths as i4  # noqa: E402
from mmo_sim.core import store  # noqa: E402
from mmo_sim.domain.zeitriss import catalog, saves  # noqa: E402

_PK = "sniper"


def _snapshot(rig):
    """Alle Speicherbestände im Test, ohne die flüchtigen Ablaufprotokolle."""
    roots = (rig.states, rig.cat, rig.onboard, rig.run / "current_saves")
    files = [p for root in roots for p in root.rglob("*") if p.is_file()]
    files.append(rig.run / "run_id.json")
    return {p.relative_to(rig.base): p.read_bytes() for p in files}


@contextmanager
def _deny_read(target: Path):
    # Der Deskriptor folgt der Tempdatei auch bei einem unerwarteten Rename.
    if not hasattr(os, "fchmod"):
        raise unittest.SkipTest("fchmod wird nicht unterstützt.")
    directory = target.is_dir()
    fd = os.open(target, os.O_RDONLY)
    try:
        initial = os.fstat(fd).st_mode & 0o777
        try:
            os.fchmod(fd, 0o300 if directory else 0o200)
            required = os.W_OK | (os.X_OK if directory else 0)
            if not os.access(target, required) or os.access(target, os.R_OK):
                raise unittest.SkipTest("Kein isolierter Lesekonflikt möglich.")
            try:
                if directory:
                    os.listdir(target)
                else:
                    target.read_bytes()
            except PermissionError:
                pass
            else:
                raise unittest.SkipTest("Lesesperre ist unwirksam.")
            yield
        finally:
            os.fchmod(fd, initial)
    finally:
        os.close(fd)


def _assert_active(rig, block):
    cid = saves.block_char_id(block)
    assert catalog.active_chrononaut_id(rig.cat, _PK) == cid
    state = i4._ps().load_state(_PK, states_dir=rig.states)
    assert state["plays_char"]["character_id"] == cid
    assert i4._cur(rig.base) == block
    assert json.loads((rig.run / "current_saves" / f"{_PK}.json").read_bytes()) == block


def _switch(conflict: str | None):
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        rig, previous = i4._setup(base)
        other = i4.t4._sv("tech")
        cid = saves.block_char_id(other)
        rig.ui(inputs=[json.dumps(other), "ENDE", "j", "b"])._cmd_import()
        _assert_active(rig, previous)
        assert catalog.load_figure_save(rig.cat, _PK, cid) == other
        entries = catalog.list_for_participant(rig.cat, _PK)
        old = i4._version_path(base)
        old_bytes = old.read_bytes()
        seq = max(int(p.stem) for p in old.parent.glob("*.json")) + 1
        target = old.parent
        if conflict == "temp":
            target = old.parent / f".{seq:04d}.json.tmp"
            target.write_bytes(b"old")
        before = _snapshot(rig)
        shown = []
        ui = rig.ui(shown=shown)
        with _deny_read(target) if conflict else nullcontext():
            ui._switch_active_figure(cid, entries)
        assert old.read_bytes() == old_bytes
        if conflict:
            assert _snapshot(rig) == before
            _assert_active(rig, previous)
            assert shown and not any("Aktive Figur gewechselt" in line for line in shown)
        else:
            _assert_active(rig, other)
            assert i4._version_path(base) == old.parent / f"{seq:04d}.json"
            assert catalog.load_figure_save(rig.cat, _PK, rig.ids[_PK]) == previous


def test_switch_preserves_all_stores_if_versions_cannot_be_listed():
    _switch("directory")


def test_switch_preserves_all_stores_if_version_temp_is_write_only():
    _switch("temp")


def test_switch_publishes_next_version_when_available():
    _switch(None)


def test_publish_refuses_unlistable_versions_before_direct_write():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        rig, previous = i4._setup(base)
        replacement = dict(previous, save_id="synthetic-next")
        assert replacement != previous
        versions = i4._version_path(base).parent
        before = _snapshot(rig)
        with _deny_read(versions):
            try:
                store.publish_current_save(rig.run, _PK, replacement, rig.ps, rig.states)
            except (ValueError, OSError):
                pass
            else:
                raise AssertionError("Ungesicherte Versionsfolge ohne Fehlermeldung akzeptiert.")
        assert _snapshot(rig) == before
        _assert_active(rig, previous)


def test_import_waits_before_registration_then_retries():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        rig, previous = i4._setup(base)
        other = i4.t4._sv("tech")
        cid = saves.block_char_id(other)
        versions = i4._version_path(base).parent
        before = _snapshot(rig)
        with _deny_read(versions):
            rig.ui(inputs=[json.dumps(other), "ENDE", "j", "w"])._cmd_import()
        assert _snapshot(rig) == before
        _assert_active(rig, previous)
        assert catalog.load_figure_save(rig.cat, _PK, cid) is None
        rig.ui(inputs=[json.dumps(other), "ENDE", "j", "w"])._cmd_import()
        _assert_active(rig, other)


def _first_version_target(base):
    target = base / "run" / "current_saves" / f"{_PK}__versions" / ".0001.json.tmp"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old")
    return target


def test_community_publication_can_retry_after_target_is_available():
    from mmo_sim.domain.zeitriss import community_creation

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target = _first_version_target(base)
        block = i4.t4._sv(_PK)

        def publish():
            return community_creation._publication_reconcile(
                run_dir=base / "run", states_dir=base / "states", onboarding_dir=base / "onboard",
                catalog_dir=base / "catalog", persona_key=_PK, final_save=block, ps_store=i4._ps(),
            )

        with _deny_read(target):
            assert publish().status == "blocked"
        assert target.read_bytes() == b"old"
        assert not catalog.list_for_participant(base / "catalog", _PK)
        assert not (base / "states" / f"{_PK}.json").exists()
        assert publish().status == "completed"
        assert i4._cur(base) == block
        assert publish().status == "already_ready"


def test_compat_target_conflict_preserves_repair_budget_and_retry():
    from _full_v7_fixture import full_v7_save
    from mmo_sim.core import save_compatibility
    from mmo_sim.domain.zeitriss.save_compatibility import build_compat_envelope

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target = _first_version_target(base)
        cid = "CHR-SNIPER-001"
        block = full_v7_save(cid, name="Testfigur")
        envelope = build_compat_envelope(
            envelope_version=1, repair_key="retry", char_id=cid, participant_id=_PK,
            operation_key="group", table_id="test", section_id="test-section",
            raw_responses=[], best_view=block, last_valid=block, created_ts=1.0,
        )

        def load():
            return save_compatibility.attempt_compat_load(
                base / "run", repair_key="retry", char_id=cid, participant_id=_PK,
                states_dir=base / "states", schema_path=i4._SCHEMA, envelope=envelope, repair_fn=None,
            )

        with _deny_read(target):
            first = load()
            assert first.status == "hold" and first.repair_rounds_used == 0
        assert target.read_bytes() == b"old"
        assert not (base / "states" / f"{_PK}.json").exists()
        second = load()
        assert second.status == "adopted" and second.repair_rounds_used == 0
        assert i4._cur(base) == second.block


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Tests ohne Optimierung ausführen.")
    suite = unittest.TestSuite(
        unittest.FunctionTestCase(fn)
        for name, fn in sorted(globals().items()) if name.startswith("test_") and callable(fn)
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
