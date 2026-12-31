#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r9_2026_12_30.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer die unter §1/§2a, §3 und §4
beschriebenen Korrekturen. Je Ursache
eine positive Kontrolle, eine negative Kontrolle und eine zusaetzliche,
eigenstaendig hergeleitete Variante:

  §1/§2a domain/zeitriss/save_correction.py: fuer die Verwendung als
     FREMDER blosser Hook einer dritten, idless Zeile ist die Menge ALLER
     kanonischen Originaltexte (`original_canonical_texts`) massgeblich,
     nicht nur die bereits tatsaechlich VERGEBENEN (`claimed_canonical_
     texts`) -- zwei strukturell verschiedene, auf dieselbe kanonische
     Zeichenkette kollidierende entfallene Zeilen bleiben trotzdem eine
     geschuetzte Identitaetsmarke.
  §3 core/store.py + core/persona_state.py: Containerform (`members`,
     `round_history`, `rounds_played`) wird VOR jeder Iteration/Schreib-
     zugriff geprueft; der Persona-Zielpfad wird VOR dem ersten Write auf
     einen Typkonflikt geprueft (dieselbe Pfadableitung wie der Writer);
     ein zentrales typgerechtes JSON-Vergleichsverfahren behandelt
     boolesche Werte NICHT als Zahlen (`True != 1`).
  §4 ui/tui.py: der tatsaechliche Abschlusskontext (Tisch-ID, Abschnitts-
     ID, Mitglieder, gebundene Figuren) wird direkt am echten Aufruf
     durchgereicht, NICHT mehr aus der zu pruefenden Persona-Historie
     selbst abgeleitet -- ein fehlender Kontext eroeffnet KEINEN
     ungebundenen Schreibweg.

Reiner Testcode gegen echte Implementierungen -- keine Modellaufrufe, kein
Netz, keine Produktivdaten, echte Persistenz ausschliesslich im
synthetischen `tempfile`-Testverzeichnis. NICHT-TAUTOLOGISCH: jede
Assertion prueft tatsaechliches Produktverhalten; jeder hier gepruefte
Negativfall (und die zusaetzliche Variante) schlaegt auf dem ungepatchten
zuvor ungepatchten Stand nachweislich fehl. Standalone Assert-Skript (Repo-Konvention:
`python3 -IB test_*.py`), zusaetzlich pytest-kompatibel (Funktionen
beginnen mit `test_`)."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
for _p in (str(_REPO_ROOT), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _full_v7_fixture import full_v7_save  # noqa: E402
from _section_completion_resume_fixtures import (  # noqa: E402
    ExplodingGmTransport, ReflectionOnlyDriver, build_two_member_table, make_env, make_ps_store,
)

from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
from mmo_sim.core import store  # noqa: E402
from mmo_sim.domain.zeitriss import onboarding, policy  # noqa: E402
from mmo_sim.domain.zeitriss import saves as zeitriss_saves  # noqa: E402

import test_j3_entry_recovery_20261120 as j3  # noqa: E402
from test_r5_fix2_shared_screen_card_owner_binding_2026_11_07 import (  # noqa: E402
    TuiSession, _register_private_figure, _scripted_input,
)

_LEADER_CID, _GUEST_CID = "chrono-leader", "chrono-guest"
H, G = "leader_pk", "guest_pk"
_SID = "t-r9-plan-section"
_HV = policy.ZeitrissHarvestValidator()


# ---------------------------------------------------------------------------
# §1/§2a -- kanonische Texte schon VOR der Vergabe schuetzen
# (eigene lokale Fixtures, gleiche Konvention wie test_zr3330_save_haertung_
# vorangegangenen Runden, bewusst eigenstaendig hergeleitet.)
# ---------------------------------------------------------------------------

def _roster_block(cid: str, n: int = 9) -> dict:
    block = full_v7_save(cid, name="Probe")
    block["continuity"]["active_npc_ids"] = ["N0"]
    block["continuity"]["npc_roster"] = [
        dict(id=f"N{i}", name=f"Figur-{i}", callsign=f"C{i}", role="contact", trait="",
             scope="personal", owner_id=cid, bond="neutral",
             status="attached" if i == 0 else "hq", last_seen="hq", offscreen="", hook=f"Spur-{i}")
        for i in range(n)
    ]
    block["logs"]["notes"] = []
    return block


def _trim(block: dict, *extra_notes: str) -> dict:
    import copy
    out = copy.deepcopy(block)
    del out["continuity"]["npc_roster"][6:]
    out["logs"]["notes"].extend(extra_notes)
    return out


def _solo(a: dict, b: dict) -> dict:
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps = j3._build_solo_table(Path(td), "t-r9-solo")
        assert not _HV.validate_block(a, _LEADER_CID)
        completion, calls = _play(env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"],
                                   ["Im HQ.", j3._fenced_json(a) + "\n" + policy.COMPLETION_MARKER, j3._fenced_json(b)])
        current = store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir)
        gp = store._completion_guard_path_for_read(env.run_dir, _LEADER_CID, _SID)
        return dict(
            ok=completion.success, current=current, guard=gp.exists(),
            final=store._completion_final_path(env.run_dir, _SID).exists(), calls=len(calls),
        )


def _play(env, lobby, table, ps, turns, replies):
    from _section_completion_resume_fixtures import ScriptedDriver, ScriptedGmTransport

    driver = ScriptedDriver([
        ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None) for t in turns
    ])
    gm = ScriptedGmTransport(replies)
    controller = j3.TableController(leader_key=H, drivers={H: driver})
    out = j3._run_section(
        lobby, table, ps, gm, controller, _SID, env.states_dir, "2026-12-30T10:00:00", max_turns=len(turns),
    )
    return out.completion, gm.calls


def test_s1_unique_own_canonical_note_still_covers_its_row_despite_unrelated_collision():
    """Positivkontrolle (named_proper-Muster): zwei
    STRUKTURELL VERSCHIEDENE entfallene Zeilen (id='K'+hook='Tor offen' und
    id='K Tor'+hook='offen') kollidieren auf dieselbe kanonische Form 'K
    Tor offen' und bleiben unaufloesbar -- ihre jeweils EIGENEN, bereits
    vor der Korrektur vorhandenen blossen Hook-Texte ('Tor offen'/'offen')
    decken sie trotzdem unabhaengig. Eine DRITTE, id-tragende Zeile (N8,
    hook='K Tor offen') mit ihrer EIGENEN eindeutigen neuen kanonischen
    Notiz 'N8 K Tor offen' muss weiterhin gelingen -- die neue Sperre betrifft
    nur FREMDE blosse Hooks, nicht die eigene PASS-1-Zuordnung."""
    a = _roster_block(_LEADER_CID, n=9)
    rows = a["continuity"]["npc_roster"]
    rows[6].update(id="K", hook="Tor offen")
    rows[7].update(id="K Tor", hook="offen")
    rows[8].update(id="N8", hook="K Tor offen")
    a["logs"]["notes"] = ["Tor offen", "offen"]
    b = _trim(a, "N8 K Tor offen")
    row = _solo(a, b)
    assert row["ok"], f"eine eindeutige eigene kanonische Notiz muss trotz fremder Kollision gelingen: {row}"
    assert row["current"] == b, row
    assert row["guard"] and row["final"], row


def test_s1_idless_row_may_not_use_colliding_canonical_text_as_free_new_hook():
    """Negativkontrolle (`anon_new`-Muster): eine
    DRITTE, id-lose Zeile traegt genau 'K Tor offen' als ihren blossen
    Hook -- derselbe kollidierende kanonische Text wie oben, diesmal als
    NEU hinzugefuegte Notiz im korrigierten Entwurf. Der vorherige Stand verwendete den
    mehrdeutigen kanonischen Text faelschlich als freien Beleg; jetzt sperrt
    ihn ueber `original_canonical_texts`, auch wenn er nie tatsaechlich in
    `claimed_canonical_texts` eingetragen wurde (die Kollision geht direkt
    nach `unresolved`, ohne Eintragung)."""
    a = _roster_block(_LEADER_CID, n=9)
    rows = a["continuity"]["npc_roster"]
    rows[6].update(id="K", hook="Tor offen")
    rows[7].update(id="K Tor", hook="offen")
    rows[8].update(hook="K Tor offen")
    del rows[8]["id"]
    a["logs"]["notes"] = ["Tor offen", "offen"]
    b = _trim(a, "K Tor offen")
    row = _solo(a, b)
    assert not row["ok"], f"r9-Fix: ein mehrdeutiger kollidierender kanonischer Text darf keine fremde idless Zeile decken: {row}"
    assert row["current"] is None, row
    assert not row["guard"] and not row["final"], row


def test_s1_idless_row_may_not_use_colliding_canonical_text_as_free_old_hook():
    """Eigenstaendig hergeleitete weitere Variante (`anon_old`-Muster,
    ANDERER Zweig als oben): dieselbe dritte,
    id-lose Zeile mit Hook 'K Tor offen' -- diesmal ist der Text bereits
    VOR der Korrektur als Altnotiz vorhanden (`remaining_old`-Zweig in PASS
    2), statt als neu hinzugefuegte Notiz (`surplus`-Zweig oben). Beide
    Zweige muessen durch `original_canonical_texts` gleichermassen
    gesperrt werden."""
    a = _roster_block(_LEADER_CID, n=9)
    rows = a["continuity"]["npc_roster"]
    rows[6].update(id="K", hook="Tor offen")
    rows[7].update(id="K Tor", hook="offen")
    rows[8].update(hook="K Tor offen")
    del rows[8]["id"]
    a["logs"]["notes"] = ["Tor offen", "offen", "K Tor offen"]
    b = _trim(a)  # keine neue Notiz noetig -- die Altnotiz ist schon vorhanden
    row = _solo(a, b)
    assert not row["ok"], f"r9-Fix: eine bereits vorhandene Altnotiz mit kollidierender kanonischer Form darf die idless Zeile ebenfalls nicht decken: {row}"
    assert row["current"] is None, row
    assert not row["guard"] and not row["final"], row


# ---------------------------------------------------------------------------
# §3 -- vollstaendige Vorpruefung + zentrale typgerechte JSON-Gleichheit
# ---------------------------------------------------------------------------

def _files_snapshot(d: Path) -> dict[str, bytes]:
    if not d.exists():
        return {}
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def test_s3_clean_two_member_resume_completes_normally():
    """Positivkontrolle: ein regulaerer, unkorrumpierter Zweierabschluss
    muss trotz aller neuen Vorab-Pruefungen weiterhin normal schreiben und
    abschliessen."""
    with tempfile.TemporaryDirectory() as td:
        env = make_env(Path(td))
        lobby, table, ps = build_two_member_table(env, table_id="t-r9-clean")
        j3.write_test_profile(env.run_dir)
        a = full_v7_save(_LEADER_CID, name="Leader")
        b = full_v7_save(_GUEST_CID, name="Guest")
        comp = store.complete_section(lobby, table, _SID, {H: a, G: b}, env.states_dir, "2026-12-30", _HV, ps)
    assert comp.success and comp.written and comp.missing == [], comp


def _members_null_scenario(td: Path) -> dict:
    env = make_env(td)
    lobby, table, ps = build_two_member_table(env, table_id="t-r9-plan")
    j3.write_test_profile(env.run_dir)
    j3.open_window(env.run_dir)
    a = full_v7_save(_LEADER_CID, name="Leader")
    b = full_v7_save(_GUEST_CID, name="Guest")

    class Cut(BaseException):
        pass

    with patch.object(store, "_resume_and_harvest", side_effect=Cut):
        try:
            store.complete_section(lobby, table, _SID, {H: a, G: b}, env.states_dir, "2026-12-30", _HV, ps)
        except Cut:
            pass
        else:
            raise AssertionError("Kein simulierter Plan-Pin-Abbruch")

    plan_path = store._completion_plan_path(env.run_dir, _SID)
    plan = json.loads(plan_path.read_bytes())
    plan["members"] = None
    plan_path.write_text(json.dumps(plan))

    current_saves_dir = env.run_dir / "current_saves"
    before = (
        _files_snapshot(current_saves_dir), _files_snapshot(env.states_dir),
        _files_snapshot(env.run_dir / "completion"),
    )
    lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    table2 = store.Table.load(env.run_dir, table.table_id)
    ps2 = make_ps_store(td / "schema.json")
    ctrl = j3.TableController(leader_key=H, drivers={pk: ReflectionOnlyDriver(reflection_text="abc") for pk in table.members})
    gm = ExplodingGmTransport()
    try:
        outcome = j3._run_section(lobby2, table2, ps2, gm, ctrl, _SID, env.states_dir, "2026-12-30T14:00:00").completion
        result, error = outcome.success, None
    except (AttributeError, TypeError, OSError) as exc:
        result, error = False, type(exc).__name__
    after = (
        _files_snapshot(current_saves_dir), _files_snapshot(env.states_dir),
        _files_snapshot(env.run_dir / "completion"),
    )
    return dict(
        result=result, error=error, gm_calls=gm.calls,
        changed=any(before[i] != after[i] for i in range(3)),
        final=store._completion_final_path(env.run_dir, _SID).exists(),
    )


def test_s3_members_container_null_holds_without_partial_write():
    """Negativkontrolle (`members_null`): der
    gesamte Plancontainer `members` ist JSON `null`, statt eines Objekts
    mit einem strukturell ungueltigen EINZELNEN Eintrag -- die Form MUSS
    VOR der ersten Iteration geprueft werden. Auf dem ungepatchten
    zuvor ungepatchten Stand wirft `members_plan.items()` einen ungefangenen
    `AttributeError`."""
    with tempfile.TemporaryDirectory() as td:
        row = _members_null_scenario(Path(td))
    assert row["result"] is False and row["error"] is None, (
        f"r9-Fix: ein null-foermiger 'members'-Container muss kontrolliert halten, kein AttributeError: {row}"
    )
    assert row["gm_calls"] == 0 and not row["final"], row
    assert not row["changed"], "kein Mitglied darf bei einem vorab erkennbaren Plandefekt geschrieben worden sein"


def test_s3_direct_mirror_boolean_level_does_not_satisfy_numeric_one():
    """Eigenstaendig hergeleitete weitere Variante (`cut_mirror_bool_*`,
    hier als direkter Unit-Check auf
    `store._completion_guard_is_consistent` statt ueber den vollen
    Abbruch-/Nachhol-Umweg der gruppe8.py-Reproduktion): nach einem
    vollstaendig REGULAEREN, unkorrumpierten Abschluss wird NUR der
    direkte Spiegel nachtraeglich veraendert -- das numerische Level `1`
    wird zu JSON `true`. Python wertet `True == 1` als wahr; die zentrale
    typgerechte Gleichheit darf das NICHT tun."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = build_two_member_table(env, table_id="t-r9-bool")
        j3.write_test_profile(env.run_dir)
        a = full_v7_save(_LEADER_CID, name="Leader")
        b = full_v7_save(_GUEST_CID, name="Guest")
        comp = store.complete_section(lobby, table, _SID, {H: a, G: b}, env.states_dir, "2026-12-30", _HV, ps)
        assert comp.success, comp
        final_out = store.finalize_section_after_reflection(
            lobby, table, _SID, persona_state_store=ps, states_dir=env.states_dir,
        )
        assert final_out.success, final_out
        guard_path = store._completion_guard_path_for_read(env.run_dir, _GUEST_CID, _SID)
        guard_data = json.loads(guard_path.read_bytes())
        direct_path = env.run_dir / guard_data["current_save_path"]
        doc = json.loads(direct_path.read_bytes())
        assert doc["characters"][0]["lvl"] == 1, doc
        doc["characters"][0]["lvl"] = True
        direct_path.write_text(json.dumps(doc))
        ok = store._completion_guard_is_consistent(
            env.run_dir, guard_path, table_id=table.table_id, section_id=_SID,
            persona_key=G, chrononaut_id=_GUEST_CID,
        )
    assert ok is False, "r9-Fix: ein boolescher Spiegelwert darf kein numerisches Level 1 bestaetigen"


# ---------------------------------------------------------------------------
# §4 -- die aktuelle Runde muss den Gastabschluss bestimmen
# ---------------------------------------------------------------------------

def _ctx_writeback_scenario(td: Path, omit_context: bool) -> dict:
    root = td
    env = make_env(root)
    lobby, table, ps = build_two_member_table(env, table_id="t-r9-ctx")
    j3.write_test_profile(env.run_dir)
    host = TuiSession(
        root / "host", root / "catalog", H, run_dir=env.run_dir, states_dir=env.states_dir,
        schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
    )
    guest_lines: list[str] = []
    guest_path = root / G
    _register_private_figure(guest_path / "onboard", guest_path / "cat", G, _GUEST_CID)
    guest_term = TuiSession(
        guest_path / "onboard", guest_path / "cat", G, host_capable=False,
        input_fn=_scripted_input(["2"]), print_fn=guest_lines.append,
    )
    host.register_guest_terminal(G, guest_term)
    blocks = {H: full_v7_save(_LEADER_CID, name="Host"), G: full_v7_save(_GUEST_CID, name="Guest")}
    comp = store.complete_section(lobby, table, _SID, blocks, env.states_dir, "2026-12-30", _HV, ps)
    assert comp.success, comp
    final_out = store.finalize_section_after_reflection(
        lobby, table, _SID, persona_state_store=ps, states_dir=env.states_dir,
    )
    assert final_out.success, final_out
    if omit_context:
        host._writeback_registered_guest_saves(final_out.members_completed)
    else:
        host._writeback_registered_guest_saves(
            final_out.members_completed,
            context=(table.table_id, _SID, tuple(table.members), dict(table.chrononaut_ids)),
        )
    host._print_section_completion_card(guest_term, G, G in final_out.members_completed)
    joined = "\n".join(guest_lines)
    return dict(
        guest_green="Gueltiger neuer Spielstand gespeichert" in joined,
        guest_says_no_save="kein neuer eigener Save" in joined,
    )


def test_s4_context_bound_guest_writeback_succeeds():
    """Positivkontrolle: mit dem echten, am Aufruf gebundenen Kontext
    uebernimmt der Gast seinen frisch veroeffentlichten Stand weiterhin
    normal in den privaten Bestand."""
    with tempfile.TemporaryDirectory() as td:
        row = _ctx_writeback_scenario(Path(td), omit_context=False)
    assert row["guest_green"] and not row["guest_says_no_save"], row


def test_s4_missing_context_opens_no_unbound_writeback_path():
    """Negativkontrolle ("Ein fehlender Kontext
    darf keinen ungebundenen Schreibweg eroeffnen"): derselbe sonst
    unveraenderte, gesunde Ablauf, aber OHNE das neue `context`-Argument.
    Auf dem zuvor ungepatchten Stand (keine solche Unterscheidung -- jeder
    Aufruf mit diesem exakten Aufrufmuster ist automatisch 'der normale
    Weg') gelingt dieselbe Rueckgabe anstandslos; jetzt verlangt man den
    expliziten Kontext und lehnt ohne ihn kontrolliert ab."""
    with tempfile.TemporaryDirectory() as td:
        row = _ctx_writeback_scenario(Path(td), omit_context=True)
    assert not row["guest_green"], f"r9-Fix: ohne expliziten Abschlusskontext darf NICHT privat uebernommen werden: {row}"
    assert row["guest_says_no_save"], row


def _stale_history_scenario(td: Path) -> dict:
    root = td
    env = make_env(root)
    lobby, table, ps = build_two_member_table(env, table_id="t-r9-stale-eins")
    j3.write_test_profile(env.run_dir)
    host = TuiSession(
        root / "host", root / "catalog", H, run_dir=env.run_dir, states_dir=env.states_dir,
        schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
    )
    guest_lines: list[str] = []
    guest_path = root / G
    _register_private_figure(guest_path / "onboard", guest_path / "cat", G, _GUEST_CID)
    guest_term = TuiSession(
        guest_path / "onboard", guest_path / "cat", G, host_capable=False,
        input_fn=_scripted_input(["2"]), print_fn=guest_lines.append,
    )
    host.register_guest_terminal(G, guest_term)

    # Runde 1: echter, gesunder Abschluss -- liefert ein REALES, in sich
    # konsistentes Rundenpaar (Persona-State + direkter Spiegel) fuer G.
    blocks1 = {H: full_v7_save(_LEADER_CID, name="Host1"), G: full_v7_save(_GUEST_CID, name="Frueher")}
    comp1 = store.complete_section(lobby, table, _SID, blocks1, env.states_dir, "2026-12-30", _HV, ps)
    assert comp1.success, comp1
    final1 = store.finalize_section_after_reflection(
        lobby, table, _SID, persona_state_store=ps, states_dir=env.states_dir,
    )
    assert final1.success, final1
    host._writeback_registered_guest_saves(
        final1.members_completed,
        context=(table.table_id, _SID, tuple(table.members), dict(table.chrononaut_ids)),
    )
    state_path = env.states_dir / f"{G}.json"
    direct_path = env.run_dir / "current_saves" / f"{G}.json"
    old_state_bytes, old_direct_bytes = state_path.read_bytes(), direct_path.read_bytes()

    # Runde 2: echter NEUER Tisch/Abschnitt, NEUES reales Paar fuer G.
    lobby.join(H)
    lobby.join(G)
    table2, derivation = store.create_table_from_offer_log(
        lobby, "t-r9-stale-zwei",
        offer_log_events=[
            {"type": "offer", "id": "o2", "from": H, "wants": [G]},
            {"type": "consent", "offer_id": "o2", "from": G, "accept": True},
        ],
        chrononaut_ids={H: _LEADER_CID, G: _GUEST_CID},
    )
    assert table2 is not None, derivation
    sid2 = table2.table_id + "-section"
    blocks2 = {H: full_v7_save(_LEADER_CID, name="Host2"), G: full_v7_save(_GUEST_CID, name="Probe")}
    comp2 = store.complete_section(lobby, table2, sid2, blocks2, env.states_dir, "2026-12-30", _HV, ps)
    assert comp2.success, comp2
    final2 = store.finalize_section_after_reflection(
        lobby, table2, sid2, persona_state_store=ps, states_dir=env.states_dir,
    )
    assert final2.success, final2

    # Angriff: unmittelbar VOR dem Rueckschreiben fuer Runde 2 werden
    # Persona-State UND direkter Spiegel vorübergehend durch das echte,
    # in sich konsistente Paar aus Runde 1 ersetzt -- der context bleibt
    # der ECHTE von Runde 2 (Tisch/Abschnitt von table2/sid2).
    new_state_bytes, new_direct_bytes = state_path.read_bytes(), direct_path.read_bytes()
    state_path.write_bytes(old_state_bytes)
    direct_path.write_bytes(old_direct_bytes)
    try:
        host._writeback_registered_guest_saves(
            final2.members_completed,
            context=(table2.table_id, sid2, tuple(table2.members), dict(table2.chrononaut_ids)),
        )
    finally:
        state_path.write_bytes(new_state_bytes)
        direct_path.write_bytes(new_direct_bytes)
    host._print_section_completion_card(guest_term, G, G in final2.members_completed)
    joined = "\n".join(guest_lines)
    guest_final = onboarding.peek(guest_path / "onboard", G).final_save
    return dict(
        guest_green="Gueltiger neuer Spielstand gespeichert" in joined,
        name=guest_final["characters"][0]["name"],
    )


def test_s4_stale_own_history_pair_does_not_redirect_identity_check_to_old_section():
    """Eigenstaendig hergeleitete weitere Variante (Kern
    des Falls `old_pair`, hier minimiert auf zwei statt drei Runden):
    unmittelbar VOR dem Rueckschreiben fuer Runde 2 werden Persona-State
    UND direkter Spiegel des Gasts vorübergehend durch sein EIGENES, in
    sich konsistentes Paar aus Runde 1 ersetzt. Auf dem zuvor ungepatchten
    Stand leitet `_confirmed_guest_save_identity` die section_id aus
    GENAU dieser (jetzt ausgetauschten) Historie ab -- Runde 1s eigenes
    Final/Guard/Plan ist unveraendert vorhanden und bestaetigt sich somit
    SELBST, obwohl tatsaechlich Runde 2 abgeschlossen wird. Die Haertung bindet an
    den tatsaechlichen Kontext von Runde 2 -- dessen Guard verlangt die
    Live-Referenz von Runde 2, die der ausgetauschte Zustand nicht
    traegt, also kontrollierter Halt."""
    with tempfile.TemporaryDirectory() as td:
        row = _stale_history_scenario(Path(td))
    assert not row["guest_green"], (
        f"r9-Fix: ein ausgetauschtes, aber in sich konsistentes EIGENES Altpaar darf die Pruefung "
        f"nicht auf seine eigene Runde umlenken: {row}"
    )


def _run_all() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        fn()
        passed += 1
        print(f"OK {fn.__name__}")
    print(f"{passed} Tests gruen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
