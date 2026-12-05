#!/usr/bin/env python3
"""
tests/mmo_sim/test_f1_f2_spielanschluss_feinschliff_2026_12_05.py --
ZR-SPIELANSCHLUSS-FEINSCHLIFF-20261205, F1+F2 (Humanplay-Beleg
Rohz.3541/1522-1532/2663-2676 -- synthetische Fixtures hier, kein
Rohspieltext im Repo).

F1 (`_run_table_round`s "kann fortgesetzt werden"-Zweig, `ui/tui.py`):
belegt am echten Produktcode, dass ein GENUINER Pausenfall (kein
gefallener Admission-Entscheid, z.B. ein max_turns-Abbruch) jetzt
ZUSAETZLICH den konkreten naechsten Schritt ("Hauptmenue -> 'Fortsetzen'")
zeigt -- additiv NACH der bestehenden, unveraenderten Statuszeile, OHNE
einen zweiten Provider-/GM-Aufruf (die Produktionsgrenze
`core.app_service.run_play_session` wird hier durch ein synthetisches
Double ersetzt, damit der Test keinen echten Turn/Modellaufruf braucht --
GENAU EIN Aufruf dieser Grenze wird erwartet). Gegenprobe: ein ECHTER,
vorab gewonnener Betreiber-Stop (`decided == "stopped"`) zeigt den neuen
Hinweis WEITERHIN NICHT -- die Zusatzzeile bleibt auf den genuinen
Pausenfall begrenzt (kein Scope-Creep in den endgueltigen Verwurf).

F2 (dieselbe Datei): belegt, dass die "Solo-Fortsetzen"-Aktion der
persoenlichen Abschlusskarte UND der "[7] Laden/Kontext aufbauen"-Eintrag
des Charaktere-Untermenues jetzt sichtbar gegeneinander abgegrenzten Text
tragen (reine Anzeige, kein neuer Dispatch -- beide Reads werden hier mit
sofort rueckkehrender Eingabe ('', '/zurueck') getrieben, kein echter
Folgezug).

Pure Python, nur `assert`, echter Exitcode, 0 echte GM-/Modellaufrufe."""
from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from _full_v7_fixture import full_v7_save  # noqa: E402
from _section_completion_resume_fixtures import make_env  # noqa: E402

import mmo_sim.core.app_service as app_service_module  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
from mmo_sim.core import admission as core_admission  # noqa: E402
from mmo_sim.core import table_admission  # noqa: E402
from mmo_sim.core.runtime import SectionOutcome  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissTableSizePolicy  # noqa: E402
from mmo_sim.ui.tui import TuiSession  # noqa: E402

_CHAR_ID = "chrono-solo"
_PARTICIPANT_ID = "solo_pk"


def _build_solo_table(env, table_id: str):
    lobby = store.Lobby(env.run_dir, table_size_policy=ZeitrissTableSizePolicy())
    lobby.join(_PARTICIPANT_ID)
    table, derivation = store.create_table_from_offer_log(
        lobby, table_id,
        offer_log_events=[{"type": "offer", "id": "o1", "from": _PARTICIPANT_ID, "wants": []}],
        chrononaut_ids={_PARTICIPANT_ID: _CHAR_ID},
    )
    assert table is not None, f"Solo-Tisch haette entstehen muessen: {derivation}"
    return lobby, table


def _fake_open_pause_outcome() -> SectionOutcome:
    """Synthetisches Double der max_turns-Pause (GENAU dieselbe Reason wie
    `core/runtime.py:2292`) -- `missing=[]` haelt `_print_group_save_hold_
    status_lines`/`_offer_group_save_transport_resend_menu` als No-Op
    (kein zusaetzlicher Pfad beruehrt)."""
    completion = store.CompletionResult(
        success=False, already_completed=False, written=False,
        members_completed=[], missing=[],
        reason=(
            "max_turns (20) erreicht ohne Abschluss-Marker — Szene bleibt "
            "offen (kein Fixture-Abbruch, laeuft ggf. in einer Folgesitzung weiter)."
        ),
    )
    return SectionOutcome(completion=completion, harvested={}, debrief_text="Synthetische SL-Antwort ohne Marker.")


def test_f1_genuine_pause_shows_concrete_next_step_for_solo_table():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table = _build_solo_table(env, "t-f1-open")

        printed: list[str] = []
        session = TuiSession(
            onboarding_dir=root / "onboarding", catalog_dir=root / "catalog",
            participant_id=_PARTICIPANT_ID, print_fn=printed.append,
            run_dir=env.run_dir, states_dir=env.states_dir, host_capable=True,
            gm_transport_factory=lambda: object(),
        )

        calls = {"n": 0}

        def _fake_run_play_session(*args, **kwargs):
            calls["n"] += 1
            return _fake_open_pause_outcome()

        original = app_service_module.run_play_session
        app_service_module.run_play_session = _fake_run_play_session
        try:
            session._run_table_round(
                table, lobby, None, leader_id=_PARTICIPANT_ID, leader_persona_id=None,
                leader_driver=None, active_save=full_v7_save(_CHAR_ID, name=_PARTICIPANT_ID),
                guest_specs=[], guided=False, current_focus_pid=None,
                operator_mode=False, operator_table_key=None,
            )
        finally:
            app_service_module.run_play_session = original

        assert calls["n"] == 1, (
            "die Provider-/Modellgrenze (`run_play_session`) haette in diesem genuinen "
            "Pausenfall GENAU EINMAL erreicht werden muessen, kein stiller Retry.", calls,
        )
        out = "\n".join(printed)
        assert "kann fortgesetzt werden" in out, (
            "die bestehende, unveraenderte Statuszeile fehlt -- F1 darf sie nicht ersetzen.", out,
        )
        assert "Naechster Schritt" in out and "'Fortsetzen'" in out, (
            "die neue F1-Zusatzzeile mit dem konkreten naechsten Schritt (Hauptmenue -> "
            "'Fortsetzen') fehlt.", out,
        )


def test_f1_genuine_stop_does_not_show_continuation_hint():
    """Gegenprobe: ein ECHTER, VOR dem Rundenaufruf gewonnener Betreiber-
    Stop (`decided == "stopped"`, dieselbe Autoritaet wie
    `test_r6_g03_guest_stop_channel_notice_2026_11_07.py`) nimmt den
    `elif`-Zweig OBERHALB von F1s neuer Zeile -- die Zusatzzeile darf hier
    NICHT erscheinen (kein Scope-Creep in den endgueltigen Verwurf)."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        table_key = "mesa-f1-stop"
        lobby, table = _build_solo_table(env, "t-f1-stop")

        table_admission.offer_table(env.run_dir, host_id=_PARTICIPANT_ID, table_key=table_key)
        table_admission.bind_section(
            env.run_dir, table_key=table_key, host_id=_PARTICIPANT_ID, section_id=table.table_id,
        )
        table_admission.request_table_stop(
            env.run_dir, table_key=table_key, operator_id=_PARTICIPANT_ID, table_id=table.table_id,
            reason="F1-Gegenprobe: Stop vor Rundenstart.",
        )
        decision_before = core_admission.read_table_decision(env.run_dir, table.table_id)
        assert decision_before is not None and decision_before.get("decision") == "stopped", decision_before

        printed: list[str] = []
        session = TuiSession(
            onboarding_dir=root / "onboarding", catalog_dir=root / "catalog",
            participant_id=_PARTICIPANT_ID, print_fn=printed.append,
            run_dir=env.run_dir, states_dir=env.states_dir, host_capable=True,
            gm_transport_factory=lambda: object(),
        )

        original = app_service_module.run_play_session
        app_service_module.run_play_session = lambda *a, **kw: _fake_open_pause_outcome()
        try:
            session._run_table_round(
                table, lobby, None, leader_id=_PARTICIPANT_ID, leader_persona_id=None,
                leader_driver=None, active_save=full_v7_save(_CHAR_ID, name=_PARTICIPANT_ID),
                guest_specs=[], guided=False, current_focus_pid=None,
                operator_mode=False, operator_table_key=table_key,
            )
        finally:
            app_service_module.run_play_session = original

        out = "\n".join(printed)
        assert "ENDGUELTIG" in out and "Betreiber-Stop" in out, out
        assert "Naechster Schritt" not in out, (
            "die F1-Zusatzzeile ist auf den genuinen Pausenfall begrenzt -- sie darf im "
            "endgueltigen Verwurf NICHT erscheinen.", out,
        )


def test_f2_solo_fortsetzen_label_distinguishes_from_laden_kontext():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        printed: list[str] = []
        session = TuiSession(
            onboarding_dir=root / "onboarding", catalog_dir=root / "catalog",
            participant_id=_PARTICIPANT_ID, print_fn=printed.append,
            input_fn=lambda prompt="": "",  # leer -> Karte beendet ohne Aktion (kein Dispatch).
            host_capable=True,
        )
        session._print_section_completion_card(session, _PARTICIPANT_ID, saved_now=False)
        out = "\n".join(printed)
        assert "Solo-Fortsetzen" in out, out
        assert "Rueckkehr zu deinem offenen Stand" in out and "kein erneutes Laden" in out, (
            "die F2-Textergaenzung, die 'Solo-Fortsetzen' sichtbar gegen '[7] Laden/Kontext "
            "aufbauen' abgrenzt, fehlt.", out,
        )


def test_f2_laden_kontext_label_names_chat_equivalent():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        printed: list[str] = []
        session = TuiSession(
            onboarding_dir=root / "onboarding", catalog_dir=root / "catalog",
            participant_id=_PARTICIPANT_ID, print_fn=printed.append,
            input_fn=lambda prompt="": "/zurueck",
            host_capable=True,
        )
        session._cmd_menu_charaktere()
        out = "\n".join(printed)
        assert "[7] Laden/Kontext aufbauen" in out, out
        assert "gespeicherten Stand laden" in out and "!laden" in out, (
            "die F2-Textergaenzung an '[7]', die den gespeicherten-Stand-Ladeweg von "
            "'Solo-Fortsetzen' abgrenzt und die Chat-Entsprechung '!laden' nennt, fehlt.", out,
        )


def _run_all() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        try:
            fn()
            print(f"OK   {fn.__name__}")
            passed += 1
        except AssertionError:
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
        except Exception:
            print(f"ERROR {fn.__name__}")
            traceback.print_exc()
    print(f"\n{passed}/{len(fns)} passed")
    return 0 if passed == len(fns) else 1


if __name__ == "__main__":
    raise SystemExit(_run_all())
