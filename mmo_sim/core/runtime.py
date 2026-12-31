#!/usr/bin/env python3
"""
mmo_sim/core/runtime.py — gemeinsame Runtime, von TUI UND headless Lab benutzt
(PLAN.md §3 Antwort 8: "beide bauen core/runtime.py; Paritaetstest liefert
denselben Offline-Dialog einmal per geskripteten Terminaleingaben, einmal
per Persona-Fake").

P2-Fertigstellung (I1, REVIEW-P2.md §I1): `run_full_section` ist jetzt eine
ECHTE Mehrfach-Turn-Schleife statt Anker->Gast-Import(e)->EIN Debrief-Turn.
Nach JEDEM GM-Turn wird SOFORT der Abschluss-Marker geprueft (A2-Invariante,
PLAN-CRITIC.md BLOCKER: kein zusaetzlicher Decision-Call vor der
Marker-Pruefung). Jede frische SL-Antwort fliesst ueber `store.persona_view`
in den Kontext der naechsten Entscheidung zurueck. Vor JEDEM Modellrequest
liest das Admission-Gate (`core/admission.py`, A1-BLOCKER) den persistierten
Lab-Stop-/Budget-Zustand FRISCH von der Platte — unabhaengig von einer zur
Konstruktionszeit injizierten LabRunner-Instanz.

Domaenenwissen (v7-Ernte-Extraktion, Marker-String) kommt ueber Callbacks/
Objekte von aussen (`harvest_extractor`, `marker`) — dieser Kern kennt sie
nicht (A1-Konsistenz)."""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Callable

from . import _section_completion_recovery, request_ledger, save_correction, store
from ..adapters.base import ParticipantDecision, ProviderQuotaPausedError
from .admission import read_admission_block, reservation_for_request, reservation_for_wire_text
from .completion_marker import completion_marker_matches
from .controller import TableController, TurnRecord
from .events import EventLog
from .persona_state import PersonaStateStore
from .store import HarvestValidator, TableSizePolicy

HarvestExtractor = Callable[[str, dict[str, str]], dict[str, dict]]
"""(debrief_text, chrononaut_id_to_persona) -> {persona_key: save_block}."""

DEFAULT_MAX_TURNS = 20
"""Strukturelle Sicherheitsgrenze UNABHAENGIG vom Lab-Budget (I1/A2): auch
ohne aktiven Lab-Lauf (kein `lab.status.json`) darf eine Szene ohne
Abschluss-Marker nicht endlos weiterlaufen. Ueberschreibbar per
`run_full_section(..., max_turns=...)` — z.B. fuer gezielt kurze Tests."""


@dataclass
class SectionOutcome:
    completion: store.CompletionResult
    harvested: dict = field(default_factory=dict)
    debrief_text: str = ""
    # REC-1-Nachzug (RECOVERY_REVIEW R1, ZR-PR3317-NACHZUG 2026-11-23):
    # additiv, Default `False` -- unveraendert fuer jeden bestehenden
    # Aufrufer/Test, der dieses Feld nicht setzt. Wird NUR von
    # `blocked_outcome()` auf `True` gesetzt, wenn der zugrunde liegende
    # `_GateBlocked` tatsaechlich ein `_RecoveryPause` ist (ungeklaerter/
    # bereits beantworteter offener Requestdatensatz derselben Identitaet,
    # kein gewoehnlicher Admission-/Budget-Stop). `lobby_flow.
    # play_bound_table` liest dieses Feld, um GENAU diesen Fall als
    # `LobbyOutcomeKind.STOPPED` (statt `OPEN_WITH_REASON`) durchzureichen
    # -- der bereits bestehende `catchup.py`-Aussenschleifen-Stop auf
    # `STOPPED` (Zeile ~260-263) greift dadurch, OHNE `catchup.py` selbst
    # anzufassen: ein blindes Weiterversuchen ohne bewusste Recovery-
    # Entscheidung wuerde denselben ungeklaerten Orphan nur wiederholt
    # anfragen, kein Fortschritt.
    recovery_pause: bool = False


class _GateBlocked(Exception):
    """F3 (K6/K8, WEGKARTE §6 A1): internes Signal, dass das Admission-Gate
    an einem der drei Pruefpunkte (vor Persona-Request, zwischen Persona-
    Request und GM-Request, vor Publish/Reflexion) blockiert hat. Wird
    ausschliesslich innerhalb von `run_full_section` gefangen."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class _RecoveryPause(_GateBlocked):
    """REC-1-Nachzug (RECOVERY_REVIEW R1 "Kleinster vollstaendiger
    Nachzug"): getypte Subklasse von `_GateBlocked` fuer GENAU "unbekannter
    Ausgang / bereits beantwortet" -- ein offener Requestdatensatz
    (`request_ledger.find_open_orphan`) ohne (oder mit nicht mehr
    `reserved`) `recovery_of`, ODER ein bereits beantworteter Datensatz ohne
    rekonstruierbaren Text (`find_answered_without_text`). Weil sie
    `_GateBlocked` erbt, fangen ALLE bestehenden `except _GateBlocked`-
    Stellen (z.B. `run_full_section`s aeussere Schleife, `_collect_
    reflections`) sie automatisch als kontrollierte, fortsetzbare Pause --
    `isinstance(e, _RecoveryPause)` bleibt fuer `blocked_outcome()` zusaetzlich
    unterscheidbar von einem gewoehnlichen Admission-/Budget-`_GateBlocked`
    (s. `SectionOutcome.recovery_pause`)."""


def _embed_json_block(text: str, payload: dict) -> str:
    """F1 (K6/K7): bettet einen Payload (v7-Save ODER konsolidierte
    Tischnachrichten) als sichtbaren, mit `domain.zeitriss.saves.
    extract_all_saves`-kompatiblen Fenced-Block in den an den GM-Transport
    gehenden Wire-Text ein -- 'wie es der alte P1-Section-Aufrufer tat'
    (WEGKARTE §2 F1). Bleibt domaenenneutral (kennt kein 'v7', serialisiert
    nur ein beliebiges JSON-Objekt)."""
    return f"{text}\n\n```json\n{json.dumps(payload, ensure_ascii=False)}\n```"


def save_command_entry_matches(entry: dict, leader: str, completion_fallback) -> bool:
    """OPTION2-CMD: modulweite, direkt testbare Fassung der kommando-
    gestuetzten Crash-Recovery-Pruefung (B1/M1 aus CRITIC-REPORT-CMD.md). Die
    Closure `_entry_matches` in `run_full_section` delegiert hierher, damit
    Live-Pfad, Recovery-Pfad UND Tests DIESELBE Logik treffen (kein
    Spiegel-Drift -- genau der Drift, der B1/M1 erst durchrutschen liess).

    - `completion_fallback is None` -> False (Default, Alt-Verhalten).
    - B1: NUR ein Eintrag vom LEADER (`origin_persona_key == leader`) kann ein
      kommando-gestuetzter Abschluss sein. Gast-Import-Turns laufen ueber den
      Leader-SL-Kanal (`origin_persona_key` traegt die echte Urheberschaft),
      duerfen aber NIE als Leader-`!save` gelten -- sonst Import-sicher-
      Invariante im R12-AUTORECOVERY-Fenster verletzt. Dieselbe Leader-only-
      Regel wie die Live-Haertung in `act()`.
    - M1: den ROHEN, nicht eingebetteten Input (`origin_raw_input`) lesen, NICHT
      den um ein Save-JSON ergaenzten `leader_message` -- sonst exakter
      `!save`-Match-Fehlschlag bei einem Leader-Anker-/Importturn (false
      negative). Fallback auf `leader_message` nur fuer alt-formatige Eintraege
      ohne das additive Feld."""
    if completion_fallback is None:
        return False
    if entry.get("origin_persona_key") != leader:
        return False
    raw_input = entry.get("origin_raw_input")
    if raw_input is None:
        raw_input = entry.get("leader_message", "")
    return completion_fallback(entry.get("content", ""), raw_input)


_DECISION_LEDGER_MARKER = "__participant_decision_v1__"
"""REC-1-Nachzug (RECOVERY_REVIEW R2): Marker-Schluessel im serialisierten
`result_text`, damit `_decision_from_ledger_text` einen eigenen Rekonstruk-
tionsbeleg sicher von irgendeinem anderen, nicht JSON-kompatiblen Alttext
(z.B. GM-Klartext ueber `submit()`) unterscheiden kann -- ein Treffer ohne
diesen Marker gilt NICHT als rekonstruierbare Decision (ehrliche Pause statt
erfundener Rekonstruktion)."""


def _decision_to_ledger_text(decision: ParticipantDecision) -> str:
    """REC-1-Nachzug (RECOVERY_REVIEW R2 "erhaltene Personaantwort wirklich
    wiederverwenden"): serialisiert GENAU die Felder, die ein frischer
    Runtime-Eintritt braucht, um dieselbe `ParticipantDecision` eindeutig
    nachzubauen (`text`/`save_payload`/`origin_source`/`decision` -- NICHT
    `meta`, das nur fluechtige Aufruferdaten wie `usage` traegt, die bereits
    separat ueber `finish_received(usage=...)` verbucht werden)."""
    return json.dumps({
        _DECISION_LEDGER_MARKER: True,
        "text": decision.text,
        "save_payload": decision.save_payload,
        "origin_source": decision.origin_source,
        "decision": decision.decision,
    }, ensure_ascii=False, sort_keys=True)


def _decision_from_ledger_text(result_text: str | None) -> ParticipantDecision | None:
    """Gegenstueck zu `_decision_to_ledger_text`. Liefert `None` (keine
    erfundene Rekonstruktion), wenn `result_text` fehlt, kein JSON ist, oder
    nicht den eigenen Marker traegt (z.B. ein Altrecord/fremder Text) -- der
    Aufrufer haelt dann ehrlich offen (`_RecoveryPause`), statt eine
    strukturierte Entscheidung aus blossem Fliesstext zu erraten."""
    if not result_text:
        return None
    try:
        payload = json.loads(result_text)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not payload.get(_DECISION_LEDGER_MARKER) or "text" not in payload:
        return None
    return ParticipantDecision(
        text=payload.get("text") or "",
        save_payload=payload.get("save_payload"),
        origin_source=payload.get("origin_source") or "",
        decision=payload.get("decision"),
    )


class SectionRuntime:
    """Ein Abschnittslauf ueber einem Tisch. Gemeinsam von `ui/tui.py`
    (Mensch-Eingabe) und `lab/runner.py` (Persona-only) verwendet — beide
    NUR ueber `core/app_service.run_play_session` (I1/A4: Introspektions-
    /Spy-Test beweist den gemeinsamen Call-Pfad)."""

    def __init__(
        self,
        lobby: store.Lobby,
        table: store.Table,
        gm_transport,
        marker: str,
        harvest_validator: HarvestValidator,
        persona_state_store: PersonaStateStore,
        harvest_extractor: HarvestExtractor,
        event_log: EventLog | None = None,
        status_fn: Callable[[str], None] | None = None,
        completion_fallback: Callable[[str, str | None], bool] | None = None,
        harvest_conflict_detector: Callable[[str, dict[str, str]], list[str]] | None = None,
        explicit_completion_attempt: Callable[[str | None], bool] | None = None,
        save_guard_rejection_detector: Callable[[str], bool] | None = None,
    ):
        self.lobby = lobby
        self.table = table
        self.gm_transport = gm_transport
        self.marker = marker
        self.harvest_validator = harvest_validator
        self.persona_state_store = persona_state_store
        self.harvest_extractor = harvest_extractor
        self.event_log = event_log
        # OPTION2-CMD (FIX-SPEC-OPTION2-CMD.md): injizierbares Zusatz-
        # Praedikat `(gm_text, leader_input) -> bool` fuer einen
        # Abschnittsabschluss OHNE den Top-Level-Marker -- Default `None`
        # ergibt exakt das bisherige Marker-only-Verhalten (kein Alt-Test/
        # Aufrufer betroffen). Die Runtime kennt den Inhalt des Praedikats
        # nicht (A1-Konsistenz, wie `marker`/`harvest_extractor` bereits
        # injiziert werden) -- ZEITRISS baut es ueber `domain.zeitriss.
        # policy.build_save_command_completion_fallback` und reicht es ueber
        # `core.app_service.run_play_session` durch.
        self.completion_fallback = completion_fallback
        # G1_RAW_SAVE_CONFLICT (02-AUFTRAG.md §1, 01-SAVE-CODE-REVIEW.md §G1):
        # injizierbarer Rohkonflikt-Detektor `(gm_text, cid_to_pk) -> list[str]`
        # (Konfliktmeldungen; leer = kein Konflikt). Default `None` -> No-op =
        # exakt bisheriges Verhalten. Die Runtime bleibt domaenen-neutral (wie
        # `marker`/`harvest_extractor`/`completion_fallback`): sie kennt nur,
        # OB der ROHE GM-Text widerspruechliche, jeweils gueltige Bloecke
        # DERSELBEN Figur enthaelt -- NICHT die v7-Regel dahinter. ZEITRISS baut
        # ihn ueber `domain.zeitriss.policy.build_harvest_conflict_detector`
        # (Reuse von `save_validation.extract_checked_single`/
        # `find_duplicate_save_ids`) und reicht ihn durch `app_service.
        # run_play_session`. Greift VOR `complete_section`, solange fuer den
        # Abschnitt noch KEIN `__plan.json` gepinnt ist (ein gepinnter Plan =
        # committete Entscheidung, Resume-Zweig bleibt unangetastet).
        self.harvest_conflict_detector = harvest_conflict_detector
        # FIX2 (02-AUFTRAG.md §1 "Duo-!save-Schleife beheben", 01-LIVE-
        # BEFUNDE.md §3): injizierbares Praedikat `(leader_input) -> bool`
        # fuer "dies war ein EXPLIZITES, eigenstaendiges Leader-Save-
        # Kommando" -- UNABHAENGIG davon, ob `completion_fallback` fuer
        # DIESE Antwort bereits `True` lieferte. Default `None` -> No-op =
        # exakt bisheriges Verhalten (kein Alt-Aufrufer betroffen). Die
        # Runtime bleibt domaenen-neutral (wie `completion_fallback`
        # bereits) -- ZEITRISS baut es aus `domain.zeitriss.policy.
        # is_save_command` und reicht es ueber `core.app_service.
        # run_play_session` durch. Zweck: ein `!save`, auf das die SL OHNE
        # neuen bindbaren Export antwortet ("bereits gespeichert"), darf
        # NICHT als gewoehnlicher Spielzug durchgehen und unbegrenzt
        # weitere Runden ausloesen (belegt: Duo-Tisch, Turns 17/18/21/22)
        # -- stattdessen loest es GENAU DENSELBEN begrenzten Abschluss-/
        # Korrekturversuch wie ein echter Marker-Treffer aus (`finalize()`
        # -> `store.complete_section` + dessen bereits bestehender
        # begrenzter W48-Nachforderpfad). Kein neuer Mechanismus, keine
        # Substring-Erkennung (die Praedikat-Implementierung selbst bleibt
        # bei `is_save_command`s strikter Exakt-/Trim-/Casefold-Pruefung).
        self.explicit_completion_attempt = explicit_completion_attempt
        # P3 (R4-Rundenabschluss): injizierbares Praedikat `(gm_text) ->
        # bool` -- "die GM-/SL-Antwort DIESES Turns ist eine ausdrueckliche
        # SaveGuard-/HQ-Verweigerung". Default `None` -> No-op = exakt
        # bisheriges Verhalten (kein Alt-Aufrufer betroffen). Die Runtime
        # bleibt domaenen-neutral (wie `completion_fallback`/`explicit_
        # completion_attempt`) -- ZEITRISS baut es aus `domain.zeitriss.
        # policy.is_saveguard_rejection` und reicht es ueber `core.
        # app_service.run_play_session` durch. Zweck: `explicit_completion_
        # attempt` alleine sieht nur den Leader-Input (`!save`), NICHT die
        # GM-Antwort -- ein exaktes `!save`, das die SL/SaveGuard
        # ausdruecklich ABLEHNT (keine HQ-Erlaubnis), darf trotzdem NICHT
        # als Abschlussversuch gelten (s. `completion_hit`).
        self.save_guard_rejection_detector = save_guard_rejection_detector
        # W51 (01_RESTAUFTRAG.md §3, SCOPE.json semantic_constraints.ui
        # "pending save/correction status and controls"): additiv, OPTIONAL
        # (Default `None` -> No-op) -- `lab/runner.py` (headless) konstruiert
        # ohne `status_fn` und bleibt dadurch unveraendert stumm; NUR
        # `ui/tui.py` reicht `self._print` durch (s. `app_service.
        # run_play_session`). Kein neuer EventLog-Eintragstyp (events.py
        # bleibt IMMUTABLE, s. Kommentar bei `pursue_group_save_correction`
        # unten) -- reiner Text-Statuskanal, getrennt vom strukturierten Log.
        self._status_fn = status_fn or (lambda _s: None)
        # A8 (WEGKARTE §6, groesstes Restrisiko): Resume-Phasenpersistenz.
        # `table` kann bereits einen persistierten `sl_log` mitbringen (ein
        # frischer Prozess laedt den Tisch ueber `store.create_table_from_
        # offer_log`s Resume-Zweig neu) -- Turn-Idx und "wer hat schon
        # geankert/importiert" werden dann aus dem echten Log rekonstruiert,
        # statt bei jeder neuen `SectionRuntime`-Instanz auf 0/None
        # zurueckzufallen (I1: "Resume legt Tisch/Phase/Turn/Chat nicht
        # wieder auf", Test 09/11). Best-effort: ein `sl_log`-Eintrag mit
        # `origin_persona_key == pk` heisst "pk hat bereits mindestens einen
        # Turn beigetragen (Anker bzw. Import)".
        self._turn_idx = len(table.sl_log)
        origins = {e.get("origin_persona_key") for e in table.sl_log}
        self._leader_anchored = table.leader in origins
        self._guests_imported = {m for m in table.members if m != table.leader and m in origins}
        self._consolidated_message_count = len(table.table_messages)
        self._current_section_id: str | None = None
        # R12-AUTORECOVERY: wird in `run_full_section` auf den dort
        # uebergebenen `states_dir` gesetzt -- `submit()` braucht ihn, um
        # VOR jedem SL-Versand den additiven `current_save_version`-
        # Schnappschuss zu erheben (s. `store.current_save_ref_snapshot`).
        self._states_dir = None

    def _emit(self, event_type: str, ts: str, actor: str | None = None, payload: dict | None = None) -> None:
        if self.event_log is not None:
            self.event_log.append(event_type, ts, actor=actor, payload=payload)

    def _group_correction_status_emit(self, kind: str, payload: dict) -> None:
        """W51: uebersetzt die bereits bestehenden `save_correction.
        pursue_group_save_correction`-`emit`-Benachrichtigungen (bisher an
        keinen Aufrufer durchgereicht) in die vom Terminal ehrlich
        erwartete Statuszeile -- ueber `self._status_fn` (No-op ohne `ui/
        tui.py`). `save_correction_hold` traegt hier KEIN `attempt_no`
        (Gruppenpfad haelt den Zaehler pro Mitglied, nicht pro Runde) --
        reiner Text, keine neue Zustandslogik."""
        if kind == "save_correction_attempt":
            members = ", ".join(payload.get("members", []))
            self._status_fn(
                f"SL korrigiert Format (Gruppenabschluss, Runde {payload.get('round')}) "
                f"fuer: {members} ..."
            )
        elif kind == "save_correction_hold":
            pk = payload.get("persona_key")
            suffix = f" ({pk})" if pk else ""
            # G03/SC15/SC17 (W54-Fix): NIE der rohe `payload['reason']`
            # (kann `str(exc)` einer Fremdantwort/Transportausnahme sein,
            # s. `core.save_correction.send_correction_turn`) -- NUR die
            # feste, oeffentliche Kategorie. Der volle Rohgrund bleibt im
            # geschuetzten Korrekturdatensatz erhalten (`mark_hold`'s
            # `last_reason`-Feld).
            self._status_fn(
                f"Speicherkorrektur HOLD{suffix}: {save_correction.public_hold_reason(payload.get('reason'))}."
            )

    def _route_for(self, driver: object) -> str | None:
        """Q03 (PLAN-CRITIC F5/Auflage): die tatsaechliche Zielroute dieser
        konkreten Anfrage, falls der Treiber eine traegt (z.B.
        `PersonaApiConfig.base_url`) -- reine Namens-/Attributpruefung
        (duck typing, admission.py bleibt providerfrei), `None` fuer
        Treiber ohne Netzwerkroute (Hybrid-CLI, Human)."""
        cfg = getattr(driver, "config", None)
        return getattr(cfg, "base_url", None) if cfg is not None else None

    def _admitted_decision(
        self, role: str, controller: TableController, pk: str, ctx: dict,
        *, section_id: str | None = None,
    ):
        """I2-Nachzug (WEGKARTE §"EIN schlanker persistenter Requestauftrag",
        MAIN-ENTSCHEIDUNG A1-Ergaenzungen, Auflagen 1/5/6/7): EIN gemeinsamer
        Requestweg fuer JEDE Persona-Entscheidung (Einladung/Absprache/
        Spielzug/Reflexion, s. `act()`/`poll_guests_and_consolidate()`/
        `_collect_reflections()`) -- reserviert+committet VOR dem
        `controller.collect_decision(...)`-Aufruf (Case 05: ein verlorener
        Request darf Verbrauch/Verpflichtung nicht auf 0 zuruecksetzen) und
        persistiert einen Requestdatensatz (`core.request_ledger`). Wirft
        `_GateBlocked`, wenn das Admission-Gate NICHT freigibt -- der
        Aufrufer faengt das wie bisher.

        Menschliche Treiber (`_HumanDriver`, `is_human_driver`-Marker,
        `ui/tui.py`) verursachen laut Vertrag KEINE Modellkosten (A1/R06)
        und werden VOR jedem Reservierungs-/Ledger-Schritt erkannt -- fuer
        sie bleibt nur der reine Stop-/Pause-Gate-Check (Budget-neutral)
        erhalten, exakt wie vor diesem Umbau."""
        driver = controller.drivers.get(pk)
        is_human = getattr(driver, "is_human_driver", False)
        if is_human:
            # ZR-LOCAL-TOKENHOST-L1-Fix: der Docstring oben sagt bereits
            # "Budget-neutral" fuer menschliche Treiber zu -- `dollar_billed
            # =True` widersprach dem bisher (nur unbeobachtet, weil `max_usd`
            # in der Praxis fast nie exakt 0 war): mit `reserved_usd=None`
            # UND `dollar_billed=True` blockierte `read_admission_block` den
            # menschlichen Leader-Turn trotzdem bei `usd_spent>=max_usd==0`
            # (lokales Profil, max_usd=0) -- ein Mensch verursacht laut
            # Vertrag NIE Modellkosten, also auch nie eine Dollar-Gate-Pruefung.
            reserved_usd, output_bound_known, route, dollar_billed = None, True, None, False
        else:
            reserved_usd, output_bound_known = reservation_for_request(driver, ctx)
            route = self._route_for(driver)
            # G2b (Headless-/Lab-Lobbydurchstich, Bau-GO 2026-09-27): PRO
            # TREIBER ermittelt (`getattr(..., 'is_dollar_billed', True)`,
            # Default `True` erhaelt das Verhalten fuer JEDEN bestehenden
            # Treiber ohne diesen Marker unveraendert) -- s. `core.admission.
            # read_admission_block`-Docstring fuer die volle Begruendung.
            dollar_billed = getattr(driver, "is_dollar_billed", True)
        self._check_gate(
            reserved_usd, output_bound_known=output_bound_known, route=route,
            dollar_billed=dollar_billed,
        )
        request_id = None
        if not is_human:
            cfg = getattr(driver, "config", None)
            # G2 (MAIN-KORREKTUR I2-Reservierungsabschluss 2026-09-24):
            # Operationsidentitaet zusaetzlich ueber Turn/Teilnehmer --
            # derselbe `pk` kann in DERSELBEN Sektion mehrere Rollen
            # (persona_decision/guest_poll/reflection) durchlaufen, `role`
            # traegt bereits die Phasenunterscheidung.
            identity_section_id = section_id if section_id is not None else self._current_section_id
            identity_kwargs = dict(
                table_id=self.table.table_id, section_id=identity_section_id,
                role=role, turn_idx=self._turn_idx, participant=pk,
            )
            content = json.dumps(ctx, ensure_ascii=False, sort_keys=True, default=str)
            output_limit_tokens = getattr(cfg, "max_tokens", None)
            # R2 (RECOVERY_REVIEW R2 "erfolgreiche Personaantwort geht beim
            # frischen Eintritt weiterhin verloren"): dieser Weg persistiert
            # `result_text` jetzt (s. Erfolgspfad unten) -- ein `find_durable_
            # result`-Treffer ist deshalb eine ECHTE, eindeutig rekonstruier-
            # bare frueher empfangene Antwort fuer GENAU diese Identitaet.
            # GENAU EINMAL `settle_received` (idempotent), dann die Decision
            # aus den persistierten Feldern rekonstruieren und als TurnRecord
            # zurueckgeben -- KEIN zweiter Modellaufruf. Bleibt der Datensatz
            # nach `settle_received` nicht `accounted` (Kosten-/Latenzbuchung
            # noch offen) ODER laesst sich `result_text` nicht eindeutig
            # rekonstruieren (kein eigener Marker, s. `_decision_from_ledger_
            # text`), bleibt es bei der ehrlichen typisierten Pause -- die
            # bloße Anwesenheit von Text erzeugt KEINE erfundene Decision.
            durable = request_ledger.find_durable_result(self.lobby.run_dir, **identity_kwargs)
            if durable is not None:
                if durable.get("state") == "received":
                    durable = request_ledger.settle_received(self.lobby.run_dir, durable)
                if durable.get("state") != "accounted":
                    raise _RecoveryPause(
                        f"bereits empfangene Entscheidung ({role}/{pk}) mit noch ungeklaerter "
                        "Wirkung (settle_received bleibt 'received') -- kontrolliert offen, kein "
                        "erneuter Modellaufruf."
                    )
                reused_decision = _decision_from_ledger_text(durable.get("result_text"))
                if reused_decision is None:
                    raise _RecoveryPause(
                        f"bereits abgerechnete Entscheidung ({role}/{pk}) ohne verwendbare "
                        "Decision-Rekonstruktion -- kein erneuter Modellaufruf fuer dieselbe Identitaet."
                    )
                return TurnRecord(persona_key=pk, decision=reused_decision)
            lost = request_ledger.find_answered_without_text(self.lobby.run_dir, **identity_kwargs)
            if lost is not None:
                raise _RecoveryPause(
                    f"bereits beantwortete Entscheidung ({role}/{pk}) ohne rekonstruierbaren "
                    "Decision-Text -- kein erneuter Modellaufruf fuer dieselbe Identitaet."
                )
            # REC-1/REC-2: ein Record fuer GENAU diese Identitaet, der noch
            # in state in (reserved, sent) steht, erreicht sonst unten
            # `begin()`s eigene Dedup-Pruefung, die dafuer
            # `OpenReservationExistsError` UNBEHANDELT wirft (S1-Befund, der
            # gemeldete turn-45-Persona-Fall). Ein Treffer MIT `recovery_of`
            # UND `state=="reserved"` ist GENAU der von `authorize_bound_
            # retry` autorisierte, noch nicht versendete Folgeversuch --
            # wird jetzt via `commit_authorized_retry` auf SEINER bestehenden
            # `request_id` konsumiert (SELBE Reservierungsparameter wie der
            # heutige `begin()`-Aufruf unten). Jeder ANDERE offene Orphan
            # (kein `recovery_of`, ODER bereits wieder `state="sent"`) bleibt
            # ein kontrollierter Stop; `begin()`s eigene Pruefung bleibt als
            # letzte Verteidigungslinie unveraendert bestehen.
            open_orphan = request_ledger.find_open_orphan(self.lobby.run_dir, **identity_kwargs)
            if open_orphan is not None and (
                not open_orphan.get("recovery_of") or open_orphan.get("state") != "reserved"
            ):
                raise _RecoveryPause(
                    f"ein frueherer Versandversuch ({role}/{pk}) fuer dieselbe Operation ist "
                    "noch offen, Ausgang unbekannt -- kein erneuter Modellaufruf ohne bewusste "
                    "Recovery-Entscheidung."
                )
            if open_orphan is not None:
                request_id = open_orphan["id"]
                # R5 (PR #3317-Nachzug r3, RECOVERY_REVIEW.md §1): `commit_
                # authorized_retry` laeuft VOR dem Transport-try unten --
                # eine dort erkannte Run-Bindungsdrift wirft die eigene
                # `request_ledger.StaleDispositionError` (eine `RuntimeError`,
                # KEIN `_GateBlocked`), die sonst roh bis in die TUI
                # durchliefe (kein passender Catch dort). Als `_RecoveryPause`
                # re-raisen -- deren `_GateBlocked`-Basisklasse wird vom
                # bestehenden `run_full_section`-Catch gefangen und ergibt
                # `recovery_pause=True`, GENAU wie der `open_orphan`-Stop
                # oben. Keine Bindungspruefung gelockert, kein neuer Grant,
                # kein erneuter Versand (Ausnahme wirft VOR jedem Transport).
                try:
                    request_ledger.commit_authorized_retry(
                        self.lobby.run_dir, request_id, content=content, reserved_usd=reserved_usd,
                        route=route, output_limit_tokens=output_limit_tokens, dollar_billed=dollar_billed,
                    )
                except request_ledger.StaleDispositionError as exc:
                    raise _RecoveryPause(
                        f"Run-Bindungsdrift beim Retry-Commit ({role}/{pk}) -- kein erneuter "
                        f"Modellaufruf ohne bewusste Recovery-Entscheidung: {exc}"
                    ) from exc
            else:
                request_id = request_ledger.begin(
                    self.lobby.run_dir, role=role, content=content,
                    reserved_usd=reserved_usd, route=route, output_limit_tokens=output_limit_tokens,
                    table_id=self.table.table_id, section_id=identity_section_id,
                    turn_idx=self._turn_idx, participant=pk, dollar_billed=dollar_billed,
                )
        t0 = time.monotonic()
        try:
            record = controller.collect_decision(pk, ctx)
        except Exception as exc:
            if request_id is not None:
                # B2-Nachzug (General-PR-Nachzug 2026-12-17, Werk B2): ein
                # benannter Fehler (persona_api/owui) traegt die tatsaechlich
                # empfangene Usage optional als `.usage`-Attribut (gesetzt
                # fuer den Content-Klassifikationsfehlerpfad, s.
                # `adapters/persona_api.py`/`internal/qa/harness/owui_
                # client.py`) -- reicht sie unveraendert an `finish_error`
                # weiter, damit bekannte Nutzung auch im abgeschlossenen
                # Fehlerdatensatz erhalten bleibt, statt verloren zu gehen.
                # Bestehende Ausnahmen ohne dieses Attribut verhalten sich
                # unveraendert (Default `None`).
                exc_usage = getattr(exc, "usage", None)
                request_ledger.finish_error(
                    self.lobby.run_dir, request_id, error=exc, seconds=time.monotonic() - t0,
                    usage=exc_usage,
                )
            raise
        if request_id is not None:
            usage = (record.decision.meta or {}).get("usage")
            # R2 (RECOVERY_REVIEW R2): die tatsaechlich empfangene Decision
            # dauerhaft binden (s. `_decision_to_ledger_text`), damit ein
            # spaeterer frischer Eintritt fuer DIESELBE Identitaet oben
            # (`find_durable_result`) sie wiederverwenden kann statt dauerhaft
            # zu pausieren.
            result_text = _decision_to_ledger_text(record.decision)
            request_ledger.finish_received(
                self.lobby.run_dir, request_id, usage=usage, seconds=time.monotonic() - t0,
                result_text=result_text,
            )
        return record

    def _check_gate(
        self, reserved_usd: float | None = None, *,
        output_bound_known: bool = True, route: str | None = None, dollar_billed: bool = True,
    ) -> None:
        """F3 (K6/K8, WEGKARTE §6 A1): liest den Admission-Block FRISCH von
        der Platte. A1-Klarstellung (Plan-Critic BLOCKER, bindend): dies ist
        AUSSCHLIESSLICH die bestehende Lab-Stop-/Budget-Semantik von
        `read_admission_block` (ohne `lab.status.json` -> `(False, None)`,
        unveraendert) -- KEIN separates Live-Go-Gate fuer echte
        Provideraufrufe (eigener, hier nicht beruehrter Vertrag, 03 §6).

        W2/I2-Ergaenzung (F..., Test 04/05): `reserved_usd`, wenn vom
        Aufrufer mitgegeben (s. `act()`s anfragebezogene Reservierung ueber
        `reservation_for_request`, Input+Output), ersetzt die
        Pauschalreservierung fuer DIESEN Gate-Check -- Default `None` bleibt
        fuer alle Aufrufer ohne bekannte Treiberkonfiguration/Kontext
        unveraendert. `output_bound_known`/`route` reichen die Q07-/Q03-
        Zusatzpruefungen an `read_admission_block` durch (Default bleibt
        unveraendert fuer Aufrufer ohne diese Information)."""
        blocked, reason = read_admission_block(
            self.lobby.run_dir, reserved_usd=reserved_usd,
            output_bound_known=output_bound_known, route=route, dollar_billed=dollar_billed,
            table_id=self.table.table_id,
        )
        if blocked:
            raise _GateBlocked(reason)

    def _collect_reflections(
        self, controller: TableController, section_id: str, ts: str,
        contexts_by_persona: dict, states_dir,
    ) -> tuple[bool, str | None, bool]:
        """Rueckgabe `(ok, pause_reason, recovery_pause)`: `pause_reason` ist
        NUR gesetzt, wenn ein getypter Admission-Stop (`_GateBlocked`) die
        Runde beendet hat -- der Aufrufer (`finalize`) nutzt das, um diesen
        Fall von der allgemeinen "mindestens eine Pflichtreflexion fehlgeschlagen"-
        Meldung zu unterscheiden (P1, R4-Rundenabschluss: eine bestaetigte
        Kontingent-/Admission-Pause darf NICHT im generischen Fehlerpfad
        kollabieren). Eine `ProviderQuotaPausedError` wird HIER NICHT
        gefangen/archiviert-und-weiter, sondern nach dem Archiveintrag
        erneut geworfen (`raise`) -- sie durchlaeuft `finalize()`/
        `run_full_section()` ungefangen bis zum selben `except
        ProviderQuotaPausedError`-Pausenpfad, den ein gewoehnlicher Spielzug
        bereits erreicht (`ui/tui.py`), statt als `pending_recovery` zu
        verschwinden. Beide Pausentypen beenden die Runde SOFORT (kein
        weiteres Mitglied wird mehr angefragt); bereits empfangene/
        committete Reflexionen bleiben unangetastet.

        R1 (RECOVERY_REVIEW R1 "normale Reflexionspause erreicht den
        Recoveryweg nicht durchgaengig"): `recovery_pause` ist NUR `True`,
        wenn der `_GateBlocked`, der die Runde beendet hat, tatsaechlich ein
        `_RecoveryPause` war (ungeklaerter/bereits beantworteter offener
        Requestdatensatz via `_admitted_decision`, KEIN gewoehnlicher
        Admission-/Budget-Stop) -- `finalize()` setzt `SectionOutcome.
        recovery_pause` entsprechend, statt es (wie vorher) implizit bei
        `False` zu belassen. Der dritte Gate-Check unten (`self._check_gate`
        NACH der letzten Reflexion) kann `recovery_pause` NIE auf `True`
        setzen -- `_check_gate` wirft ausschliesslich den gewoehnlichen
        `_GateBlocked`, nie `_RecoveryPause` (reiner Budget-/Admission-Check,
        kein Ledger-Lookup).

        Plan §1 Punkt 6: 'bei explizitem gueltigem Abschluss: private
        (Persona-)Reflexion bzw. freiwillige menschliche Notiz' — KEIN
        optionales Reportfeature (Plan §4: 'fehlende persoenliche
        Reflexionen sind aber KEINE optionale Reportauswertung'). Geht NICHT
        ueber `gm_transport` (privat, nie an die SL gesendet), wird lokal
        unter `reflections.jsonl` im `run_dir` abgelegt.

        F6/A4 (WEGKARTE §6, PLAN-CRITIC-DURCHSTICH.md WICHTIG): Mensch vs.
        KI wird ueber `ParticipantDecision.origin_source` unterschieden
        (Konvention im gesamten Bausatz: `"human:..."`-Praefix fuer
        menschliche Treiber, s. `ui/tui.py:_HumanDriver`). Fuer Menschen
        bleibt die Reflexion FREIWILLIG (Ablehnung/leere Notiz/Ausstieg
        blockiert nichts). Fuer KI-Personas ist der Reflexionsturn
        VORGESEHEN (Pflicht) -- ein Fehler oder eine leere Antwort wird NICHT
        stillschweigend uebergangen, sondern als `status=pending_recovery`-
        Eintrag im Archiv abgelegt (offener Zustand/Recovery statt
        Verschlucken). Der Reflexionskontext traegt zusaetzlich den eigenen
        Systemkontext (`own_context`) UND die aktuelle oeffentliche
        Tischsicht (`table_view`) -- vorher bekam die Reflexion nur einen
        Sentinel-Text, weder eigenen State noch Verlauf (Test 12).

        D4/A1 (K9, WEGKARTE §6, Test 09): das Admission-Gate gilt jetzt auch
        JE Reflexion -- ein Stop, der WAEHREND einer frueheren Reflexion
        desselben Abschlusses gesetzt wird, verhindert die NAECHSTE (kein
        separates Request-Gate nur fuer Spiel-/GM-Turns). D5/A3 (WEGKARTE §6
        BLOCKER, Test 10): Rueckgabewert `True` nur, wenn ALLE KI-Pflicht-
        reflexionen erfolgreich waren (Menschen bleiben freiwillig, zaehlen
        nie als Fehlschlag) -- der Aufrufer (`finalize`) darf den Abschnitt
        NUR bei `True` final schliessen (Lock-Release/`__final`/`closed`).

        End-Critic-Nacharbeit (WICHTIG, WEGKARTE §6): ein Retry nach
        partiellem Reflexionsfehler (Admission-Gate/Fehler/leere Antwort fuer
        EIN Mitglied haelt `finalize` offen, s. o.) darf Mitglieder, die in
        einem FRUEHEREN Aufruf bereits erfolgreich reflektiert haben, nicht
        erneut anfragen (unnoetiger Request, doppelter `pending_reflections`-
        Eintrag). Vor dem eigentlichen Turn wird darum `reflections.jsonl`
        auf einen bereits vorhandenen `kind=ai_required_reflection`-Eintrag
        fuer `(pk, section_id)` geprueft."""
        # FIX1-Korrolar (01-CODE-REVIEW.md §1, test_h05_stop_lifecycle_
        # 2026_09_29.py:test_p5_hard_interrupt_resume): FIX1 macht diesen
        # Resume-Zweig ueber den normalen Lobby-/Catchup-/`lab resume`-Pfad
        # jetzt ERREICHBAR, wo er vorher (Dispatchluecke) nie ankam -- ein
        # vorheriger Lauf kann hier mitten in EINER Mitglieds-Reflexion hart
        # unterbrochen worden sein (`request_ledger`-Datensatz `state=sent`,
        # Antwort unbekannt/offen). `request_ledger.begin()`s eigene
        # Identitaetspruefung (`OpenReservationExistsError`) haelt zwar GENAU
        # DIESES eine Mitglied sicher an -- OHNE diese zusaetzliche Schranke
        # wuerde die Schleife unten trotzdem ungerührt zum NAECHSTEN
        # Mitglied weiterlaufen und fuer DIESES einen echten NEUEN Request
        # ausloesen, obwohl der Abschnitt als Ganzes noch eine ungeklaerte
        # offene Anfrage hat (kein Teil-Vertrauen, konservativ reserviert --
        # derselbe Grundsatz wie die bestehende R12-AUTORECOVERY-Pruefung
        # fuer `role=gm_turn`). Reiner Lesecheck, kein neuer Zustand: findet
        # `open_requests()` IRGENDEINEN nicht-`accounted` Datensatz fuer
        # GENAU (table_id, section_id, role='reflection'), haelt die GESAMTE
        # Reflexionsrunde kontrolliert offen, OHNE auch nur EIN Mitglied neu
        # zu befragen -- der naechste Aufruf (nach Aufloesung der
        # Mehrdeutigkeit) sieht denselben Zustand erneut.
        open_now = request_ledger.open_requests(self.lobby.run_dir)
        # REC-1 (RECOVERY_REVIEW R1 §2): ein autorisierter Folger (`recovery_
        # of` UND noch `state=="reserved"`) ist GENAU der von `authorize_
        # bound_retry` freigegebene, noch nicht versendete Retry fuer EIN
        # Mitglied -- er darf die GESAMTE Runde nicht mehr blockieren, sonst
        # erreicht `_admitted_decision`s Orphan-Dreischritt (oben) ihn nie,
        # um ihn zu konsumieren. `dispose_open_orphan` schreibt den
        # ORIGINALrecord NICHT um (bleibt `state="sent"`, bytegleich) -- der
        # bleibt deshalb OHNE diese zweite Ausnahme als eigener `open_
        # requests()`-Eintrag weiterhin ein Blocker, selbst NACH der
        # Autorisierung. Beide (der Folger UND das `recovery_of`-Original,
        # das er ersetzt) sind deshalb ausgenommen -- jeder ANDERE offene
        # fremde Request (kein `recovery_of`, kein als Original ersetzter
        # Datensatz) bleibt ein Blocker wie zuvor.
        # R5 (PR #3317-Nachzug r2, RECOVERY_REVIEW.md R5/§2 "denselben
        # vorhandenen vollstaendigen Bindungsentscheid vor jeder Grant-
        # Ausnahme und am Verbrauch anwenden"): die reserved- UND die
        # accounted-Ausnahme pruefen jetzt GENAU dieselbe fuenffache Bindung
        # wie `commit_authorized_retry` (`request_ledger.disposition_binding_
        # intact`, rein lesend) -- nicht mehr nur truthy `recovery_of`/`state`
        # bzw. allein `original_identity`. Run-/Dateihash-/Identitaetsdrift
        # eines sonst gebundenen Folgers hebt die Ausnahme damit auf; der
        # Blocker bleibt und wird unten zum kontrollierten Recovery-Ausgang.
        def _compute_exempt(records):
            exempt: set = set()
            for r in records:
                if not (r.get("recovery_of") and r.get("state") == "reserved"):
                    continue
                orig_id = r.get("recovery_of")
                disp = request_ledger.load_recovery_disposition(self.lobby.run_dir, orig_id)
                orig_rec = request_ledger.load_request(self.lobby.run_dir, orig_id)
                if request_ledger.disposition_binding_intact(self.lobby.run_dir, r, orig_rec, disp):
                    exempt.add(r.get("id"))
                    exempt.add(orig_id)
            # R3: sobald der autorisierte Folger `accounted` ist, verschwindet
            # er aus `open_now` -- sein bytegleiches `sent`-Original wuerde
            # sonst faelschlich wieder Blocker. Es wird nur dann ausgenommen,
            # wenn die VOLLE Bindung (R5) zu seinem accounteten Folger intakt
            # ist (nicht mehr identity-only).
            for existing in records:
                if existing.get("recovery_of") or existing.get("id") in exempt:
                    continue
                disp = request_ledger.load_recovery_disposition(self.lobby.run_dir, existing.get("id"))
                if disp is None:
                    continue
                granted_request_id = disp.get("granted_request_id")
                if not granted_request_id:
                    continue
                granted_record = request_ledger.load_request(self.lobby.run_dir, granted_request_id)
                if (
                    granted_record is not None
                    and granted_record.get("state") == "accounted"
                    and request_ledger.disposition_binding_intact(
                        self.lobby.run_dir, granted_record, existing, disp,
                    )
                ):
                    exempt.add(existing.get("id"))
            return exempt

        def _blocking(records, exempt):
            return [
                existing for existing in records
                if existing.get("role") == "reflection"
                and existing.get("table_id") == self.table.table_id
                and existing.get("section_id") == section_id
                and existing.get("id") not in exempt
            ]

        exempt_ids = _compute_exempt(open_now)
        blocking = _blocking(open_now, exempt_ids)
        if blocking:
            # R1/R3 (RECOVERY_REVIEW.md §1 "received-Folger zuerst kostenfrei
            # settlebar machen"): ein VOLL gebundener `received`-Folger, dessen
            # abschliessender `accounted`-Markerwrite unterbrochen wurde, wird
            # ZUERST ueber den vorhandenen idempotenten `settle_received`
            # (keine Modellcalls, keine neue Reservierung) abgeschlossen --
            # danach raeumt die accounted-Ausnahme sein Original aus der
            # Sperre. KEINE pauschale Ausnahme fuer received: nur bei intakter
            # Fuenffach-Bindung UND bekannter Originaldauer settlet `settle_
            # received` tatsaechlich nach `accounted`; fehlt die Dauer, bleibt
            # der Record ehrlich bei `received` (kontrolliert offen, keine
            # Schaetzung) und faellt unten in den Recovery-Ausgang.
            settled_any = False
            for rec in blocking:
                if rec.get("state") != "received" or not rec.get("recovery_of"):
                    continue
                orig_id = rec.get("recovery_of")
                disp = request_ledger.load_recovery_disposition(self.lobby.run_dir, orig_id)
                orig_rec = request_ledger.load_request(self.lobby.run_dir, orig_id)
                if not request_ledger.disposition_binding_intact(self.lobby.run_dir, rec, orig_rec, disp):
                    continue
                settled = request_ledger.settle_received(self.lobby.run_dir, rec)
                if settled.get("state") == "accounted":
                    settled_any = True
            if settled_any:
                open_now = request_ledger.open_requests(self.lobby.run_dir)
                exempt_ids = _compute_exempt(open_now)
                blocking = _blocking(open_now, exempt_ids)
        if blocking:
            # R1 (RECOVERY_REVIEW.md §1 "die fruehe Unknown-Sperre als
            # Recoveryausgang weiterreichen"): ein echter offener Reflection-
            # Unknown -- oder ein received-Folger mit unbekannter Dauer bzw.
            # aufgehobener Bindung (Drift) -- traegt jetzt das Recovery-Signal
            # (dritter Wert True) statt stillem `(False, None, False)`.
            # `finalize`/TUI erreichen damit das bestehende Recovery-Menue,
            # statt den Fall zu verschlucken. Solange so blockiert: KEINE
            # abhaengigen neuen Modellcalls/Finalisierung (ok=False).
            return False, None, True
        ok = True
        pause_reason: str | None = None
        recovery_pause = False
        path = self.lobby.run_dir / "reflections.jsonl"
        already_reflected: set[str] = set()
        # A4/R08-Restintegrationsfix (WEGKARTE §7 A4, REVIEW-P2R.md R-D):
        # zusaetzlich zum bereits COMMITTETEN Dedup (`already_reflected`,
        # `kind=ai_required_reflection`) wird ein "empfangen, aber lokal
        # noch nicht committed"-Ledger gefuehrt (`kind=ai_reflection_
        # received`). Ein Retry nach einem Statewrite-Fehler prueft DIESES
        # Ledger VOR jedem erneuten Modellaufruf und verwendet die bereits
        # erhaltene Antwort direkt fuer den State-Write-Retry -- kein
        # zweiter Persona-Request, keine zweite Rundenzaehlung (Test 08:
        # `retry_persona_requests == 0`, `final_reflection == erste
        # Antwort`). received != published bleibt dadurch strukturell
        # getrennt (zwei verschiedene `kind`-Werte im selben Archiv).
        received_by_pk: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if entry.get("section_id") != section_id:
                    continue
                if entry.get("kind") == "ai_required_reflection":
                    already_reflected.add(entry.get("persona_key"))
                elif entry.get("kind") == "ai_reflection_received":
                    received_by_pk[entry.get("persona_key")] = entry
        for pk in self.table.members:
            if pk in already_reflected:
                continue
            pending_received = received_by_pk.get(pk)
            if pending_received is not None:
                # A4: bereits erhaltene Rohantwort wiederverwenden -- KEIN
                # erneuter Gate-Check/Modellaufruf fuer diesen Turn.
                origin_source = pending_received.get("origin_source") or ""
                is_human = origin_source.startswith("human:")
                text = (pending_received.get("text") or "").strip()
            else:
                base_ctx = contexts_by_persona.get(pk, {})
                ctx = {
                    "system": "PRIVATE_REFLECTION_SENTINEL",
                    "user": (
                        "Private Reflexion (optional fuer Menschen, vorgesehener "
                        "Pflicht-Reflexionsturn fuer KI-Personas -- wird NICHT an "
                        "die SL gesendet): Was nimmst du aus diesem Abschnitt mit?"
                    ),
                    "own_context": base_ctx.get("system", ""),
                    "table_view": store.persona_view(self.table, pk),
                }
                try:
                    # I2-Nachzug: derselbe reservierte+persistierte
                    # Requestweg wie jede andere Rolle (Auflage 6), s.
                    # `_admitted_decision`.
                    record = self._admitted_decision("reflection", controller, pk, ctx, section_id=section_id)
                except _GateBlocked as e:
                    # P1 (R4-Rundenabschluss): getypter Admission-Stop --
                    # erhalten statt im generischen Pfad zu kollabieren, UND
                    # die Runde SOFORT beenden (kein weiteres Mitglied mehr
                    # anfragen). `pause_reason` gesetzt signalisiert dem
                    # Aufrufer (`finalize`), die spezifische Meldung statt
                    # der allgemeinen Reflexionsfehler-Meldung zu zeigen.
                    # R1: `recovery_pause` haelt zusaetzlich fest, OB dieser
                    # `_GateBlocked` tatsaechlich ein `_RecoveryPause` war --
                    # `finalize()` braucht das fuer `SectionOutcome.
                    # recovery_pause` (s. Docstring oben).
                    ok = False
                    pause_reason = e.reason
                    recovery_pause = isinstance(e, _RecoveryPause)
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({
                            "persona_key": pk, "section_id": section_id, "ts": ts,
                            "status": "pending_recovery",
                            "error": f"Admission-Gate blockiert: {e.reason}",
                        }, ensure_ascii=False) + "\n")
                    break
                except ProviderQuotaPausedError as exc:
                    # P1 (R4-Rundenabschluss): eine getypte Kontingent-/
                    # Budgetpause darf NICHT im generischen `except
                    # Exception` als bloßes `pending_recovery` enden (das
                    # naechste Mitglied wuerde trotzdem angefragt). Den
                    # Archivbeleg schreiben, DANN erneut werfen -- die
                    # Exception durchlaeuft `finalize()`/`run_full_section()`
                    # ungefangen (dort wird nur `_GateBlocked` gefangen) bis
                    # zum selben `except ProviderQuotaPausedError`-Pausenpfad,
                    # den ein gewoehnlicher Spielzug bereits erreicht
                    # (`ui/tui.py`). Schon empfangene/committete Reflexionen
                    # bleiben im Archiv/State bestehen (oben bereits
                    # geschrieben), kein weiteres Mitglied wird angefragt.
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({
                            "persona_key": pk, "section_id": section_id, "ts": ts,
                            "status": "pending_recovery",
                            "error": f"Kontingent-/Budgetpause erkannt: {exc}",
                        }, ensure_ascii=False) + "\n")
                    raise
                except request_ledger.StaleDispositionError as exc:
                    # R5 (PR #3317-Nachzug r2, RECOVERY_REVIEW.md §2 "Drift
                    # ueber den vorhandenen Recovery-Rueckweg statt als
                    # Transportfehler/ungefangene Ausnahme fuehren"):
                    # `_admitted_decision` ruft `commit_authorized_retry` VOR
                    # seinem Transport-try auf -- eine dort erkannte
                    # Grant-/Bindungsdrift darf NICHT im generischen
                    # `except Exception ... continue` landen (das verloere das
                    # Recovery-Signal und fragte das naechste Mitglied an).
                    # Getypt wie ein `_RecoveryPause`: Runde SOFORT beenden,
                    # `recovery_pause=True` fuer `SectionOutcome.recovery_pause`,
                    # KEINE Buchung/Finalisierung. Die offene Operation bleibt
                    # unaufgeloest (keine Loeschung), bis Flo entscheidet.
                    ok = False
                    pause_reason = str(exc)
                    recovery_pause = True
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({
                            "persona_key": pk, "section_id": section_id, "ts": ts,
                            "status": "pending_recovery",
                            "error": f"Grant-/Bindungsdrift vor Versand abgelehnt: {exc}",
                        }, ensure_ascii=False) + "\n")
                    break
                except Exception as exc:
                    ok = False
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({
                            "persona_key": pk, "section_id": section_id, "ts": ts,
                            "status": "pending_recovery", "error": str(exc),
                        }, ensure_ascii=False) + "\n")
                    continue
                origin_source = record.decision.origin_source or ""
                is_human = origin_source.startswith("human:")
                text = (record.decision.text or "").strip()
                if not is_human and text:
                    # A4: Rohbeleg SOFORT persistieren -- VOR dem lokalen
                    # Statewrite-Versuch, der als naechstes scheitern kann.
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({
                            "persona_key": pk, "section_id": section_id, "ts": ts, "text": text,
                            "origin_source": origin_source, "kind": "ai_reflection_received",
                        }, ensure_ascii=False) + "\n")
            if not text:
                if is_human:
                    continue  # freiwillige Notiz nicht abgegeben -- kein Fehler.
                ok = False
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "persona_key": pk, "section_id": section_id, "ts": ts,
                        "status": "pending_recovery",
                        "error": "KI-Pflichtreflexion leer zurueckgegeben.",
                    }, ensure_ascii=False) + "\n")
                continue
            if is_human:
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "persona_key": pk, "section_id": section_id, "ts": ts, "text": text,
                        "origin_source": origin_source, "kind": "human_note",
                    }, ensure_ascii=False) + "\n")
                continue
            # A2/D5 (WEGKARTE §8, Plan-Critic A2, Test 08): Archiv-Eintrag
            # `kind=ai_required_reflection` (der `already_reflected`-Dedup
            # oben ihn als Erledigungsnachweis liest) wird ERST NACH
            # erfolgreichem Pflicht-Statewrite geschrieben -- Archiv !=
            # Statecommit. Ein Statewrite-Fehler (Schema-Ablehnung, OSError,
            # ...) setzt `ok=False` und schreibt stattdessen einen
            # `pending_recovery`-Eintrag; er wird NICHT stillschweigend
            # verschluckt (kein Catch-all-`pass` mehr).
            try:
                state = self.persona_state_store.load_state(pk, states_dir=states_dir)
            except FileNotFoundError as exc:
                ok = False
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "persona_key": pk, "section_id": section_id, "ts": ts,
                        "status": "pending_recovery",
                        "error": f"Persona-State fuer Pflichtreflexion nicht gefunden: {exc}",
                    }, ensure_ascii=False) + "\n")
                continue
            pending_list = state.setdefault("pending_reflections", [])
            # W3-Fix (F..., Test 06 review_p2w_boundaries.py): idempotent
            # im PUBLIZIERTEN State selbst dedupliziert -- ein Retry nach
            # einem Statewrite, der ERFOLGREICH war, bevor der (getrennte)
            # `ai_required_reflection`-Archivbeleg unten geschrieben werden
            # konnte (z.B. Prozessabbruch dazwischen), laedt beim naechsten
            # Aufruf denselben bereits committeten State erneut -- ohne
            # diesen Check wuerde derselbe Commitauftrag (section_id, hier
            # sogar dieselbe Received-Antwort) ein ZWEITES Mal angehaengt.
            # Dedup-Schluessel ist `section_id` (ein Commitauftrag = eine
            # Pflichtreflexion je Abschnitt und Persona), nicht der Text --
            # Wiederholung desselben Commitauftrags wird zum No-op fuer den
            # State-Write, der State bleibt aber gueltig/aktuell
            # (`last_reflection` wird unten immer gesetzt).
            already_in_state = any(
                isinstance(e, dict) and e.get("section_id") == section_id for e in pending_list
            )
            if not already_in_state:
                pending_list.append({"section_id": section_id, "text": text, "ts": ts})
            state["last_reflection"] = text
            try:
                self.persona_state_store.save_state(pk, state, states_dir=states_dir)
            except Exception as exc:
                ok = False
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "persona_key": pk, "section_id": section_id, "ts": ts,
                        "status": "pending_recovery",
                        "error": f"Pflicht-Statewrite fehlgeschlagen: {exc}",
                    }, ensure_ascii=False) + "\n")
                continue
            # F6: KI-Reflexion fliesst in den gueltigen State-Verbund UND
            # (ueber `last_reflection`/`pending_reflections`) in den
            # NAECHSTEN Persona-Input ein -- Archivbeleg erst jetzt, nach
            # gesichertem Commit.
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "persona_key": pk, "section_id": section_id, "ts": ts, "text": text,
                    "origin_source": origin_source, "kind": "ai_required_reflection",
                }, ensure_ascii=False) + "\n")
        # A3/D5 (WEGKARTE §8, Plan-Critic A3, Test 09): expliziter DRITTER
        # Gate-Check NACH der letzten (erfolgreichen) Reflexionsantwort,
        # VOR der Rueckgabe an `finalize()` -- ein Stop, der WAEHREND der
        # einzigen/letzten Reflexion gesetzt wird (kein weiterer
        # Schleifendurchlauf mehr faellig), darf `finalize_section_after_
        # reflection` trotzdem nicht mehr erreichen. Die bereits erhaltene
        # Antwort bleibt im Archiv erhalten (oben bereits geschrieben);
        # nur die endgueltige Finalisierung wird verhindert. P1 (R4-
        # Rundenabschluss): wenn die Schleife oben bereits wegen eines
        # Admission-Stops abgebrochen ist (`pause_reason` bereits gesetzt),
        # ist dieser Check redundant (das Gate ist bereits bekannt
        # blockiert) -- NICHT erneut pruefen, kein doppelter Archivbeleg.
        if pause_reason is None:
            try:
                self._check_gate(dollar_billed=getattr(self.gm_transport, "is_dollar_billed", True))
            except _GateBlocked as e:
                ok = False
                pause_reason = e.reason
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "persona_key": None, "section_id": section_id, "ts": ts,
                        "status": "pending_recovery",
                        "error": f"Admission-Gate blockiert nach letzter Reflexion: {e.reason}",
                    }, ensure_ascii=False) + "\n")
        return ok, pause_reason, recovery_pause

    def submit(
        self, controller: TableController, actor_persona_key: str, text: str, ts: str,
        origin_persona_key: str | None = None, origin_source: str | None = None,
        save_payload: dict | None = None, reserved_usd: float | None = None,
        origin_raw_input: str | None = None,
    ) -> dict:
        """Fuehrt EINEN Turn aus. `actor_persona_key` muss der Leader sein
        (durchgereicht an `store.submit_to_sl`, das die Leader-only-Pruefung
        haelt — keine Duplizierung der Regel hier).

        I2-Nachzug (Auflage 1/F2/F3, Test 06): `reserved_usd` -- vom
        Aufrufer AUS DEM TATSAECHLICH zu sendenden `text` berechnet (s.
        `admission.reservation_for_wire_text`, `act()`) -- wird VOR dem
        GM-Request persistiert+committet (`core.request_ledger.begin`,
        Case 05: kein Verbuchen erst NACH der Antwort mehr). Der GM-Turn ist
        damit derselbe Requestweg wie jede andere Rolle."""
        # E2 (Auflage 2, MAIN-ENTSCHEIDUNG): derselbe duck-typed Limit-/
        # Routenlesevorgang wie in `act()` -- `submit()` persistiert den
        # Requestdatensatz UND fuehrt den tatsaechlichen Transport-Call aus,
        # beide muessen dieselbe Grenze/Route kennen.
        gm_output_limit = getattr(self.gm_transport, "output_limit_tokens", None)
        gm_route = getattr(self.gm_transport, "base_url", None)
        # ZR-LOCAL-TOKENHOST-L1: derselbe duck-typed Marker wie bei Persona-
        # Treibern (`_admitted_decision`, `getattr(..., 'is_dollar_billed',
        # True)`) -- Default True erhaelt das Verhalten fuer jeden GM-
        # Transport ohne diesen Marker unveraendert. Vorher wurde hier IMMER
        # `dollar_billed=True` angenommen (Parameter fehlte ganz).
        gm_dollar_billed = getattr(self.gm_transport, "is_dollar_billed", True)
        identity_kwargs = dict(
            table_id=self.table.table_id, section_id=self._current_section_id, role="gm_turn",
            # G2 (MAIN-KORREKTUR I2-Reservierungsabschluss 2026-09-24):
            # `self._turn_idx` erhoeht sich erst NACH einem erfolgreichen
            # Abschluss dieser Methode (s.u.) -- ein lokaler Retry DERSELBEN
            # nicht abgeschlossenen Operation (neuer Prozess vor jedem
            # SL-Versand) sieht deshalb dieselbe Identitaet wie der
            # gescheiterte Versuch. `origin_persona_key or actor_persona_key`
            # ist derselbe Teilnehmerbezug wie im `sl_turn`-Event unten.
            turn_idx=self._turn_idx,
            participant=origin_persona_key if origin_persona_key is not None else actor_persona_key,
        )
        # REC-1 (RECOVERY_REVIEW R1 §2, submit:665-763): anders als
        # `_admitted_decision` persistiert dieser Weg unten (`finish_
        # received(..., result_text=result.get("content"))`) tatsaechlich
        # einen Text -- ein `find_durable_result`-Treffer hier bedeutet
        # also eine FRUEHER bereits vollstaendig abgerechnete Operation
        # fuer GENAU diese Identitaet. Ihre Wiederverwendung wuerde die
        # eigentlichen Transport-Seiteneffekte (`store.submit_to_sl`:
        # `sl_log`-Write, Tischnachricht) ohne neuen Versand nachbilden
        # muessen -- das liegt in `store.py` (ausserhalb der fuer diesen
        # Nachzug erlaubten Dateien) und wird hier NICHT nachgebaut/
        # erfunden. Konservativ: typisierte Pause statt Doppelversand ODER
        # erfundener Seiteneffekt-Rekonstruktion; dasselbe fuer einen
        # bereits beantworteten Datensatz ohne Text (`find_answered_
        # without_text`, hier praktisch nie, da `result_text` bei Erfolg
        # immer gesetzt wird -- additiv fuer Symmetrie).
        if request_ledger.find_durable_result(self.lobby.run_dir, **identity_kwargs) is not None:
            raise _RecoveryPause(
                f"bereits abgerechneter GM-Turn (gm_turn/{identity_kwargs['participant']}) ohne "
                "nachbaubare Transport-Seiteneffekte -- kein erneuter Versand fuer dieselbe Identitaet."
            )
        if request_ledger.find_answered_without_text(self.lobby.run_dir, **identity_kwargs) is not None:
            raise _RecoveryPause(
                f"bereits beantworteter GM-Turn (gm_turn/{identity_kwargs['participant']}) ohne "
                "rekonstruierbaren Text -- kein erneuter Versand fuer dieselbe Identitaet."
            )
        # REC-1/REC-2: derselbe Orphan-Dreischritt wie `_admitted_decision`
        # -- ein autorisierter Folger (`recovery_of` UND `state=="reserved"`)
        # wird ueber seine bestehende `request_id` konsumiert, statt unten
        # `begin()`s `OpenReservationExistsError` auszuloesen (R1, submit
        # ruft bisher direkt `begin` vor dem Transport-`try`). Jeder andere
        # offene Orphan bleibt eine kontrollierte Pause.
        open_orphan = request_ledger.find_open_orphan(self.lobby.run_dir, **identity_kwargs)
        if open_orphan is not None and (
            not open_orphan.get("recovery_of") or open_orphan.get("state") != "reserved"
        ):
            raise _RecoveryPause(
                f"ein frueherer Versandversuch (gm_turn/{identity_kwargs['participant']}) fuer "
                "dieselbe Operation ist noch offen, Ausgang unbekannt -- kein erneuter Versand "
                "ohne bewusste Recovery-Entscheidung."
            )
        if open_orphan is not None:
            request_id = open_orphan["id"]
            # R5 (PR #3317-Nachzug r3, RECOVERY_REVIEW.md §1): derselbe
            # StaleDispositionError-zu-_RecoveryPause-Uebersetzer wie
            # `_admitted_decision` -- `commit_authorized_retry` laeuft hier
            # ebenfalls VOR dem Transport-try, eine Run-Bindungsdrift darf
            # also auch im GM-Pfad nicht roh bis in die TUI durchlaufen.
            try:
                request_ledger.commit_authorized_retry(
                    self.lobby.run_dir, request_id, content=text, reserved_usd=reserved_usd,
                    route=gm_route, output_limit_tokens=gm_output_limit, dollar_billed=gm_dollar_billed,
                )
            except request_ledger.StaleDispositionError as exc:
                raise _RecoveryPause(
                    f"Run-Bindungsdrift beim Retry-Commit (gm_turn/{identity_kwargs['participant']}) "
                    f"-- kein erneuter Versand ohne bewusste Recovery-Entscheidung: {exc}"
                ) from exc
        else:
            request_id = request_ledger.begin(
                self.lobby.run_dir, content=text, reserved_usd=reserved_usd,
                route=gm_route, output_limit_tokens=gm_output_limit,
                dollar_billed=gm_dollar_billed, **identity_kwargs,
            )
        # R12-AUTORECOVERY: der additive Generations-Schnappschuss wird HIER
        # erhoben -- VOR dem Versand, BEVOR irgendjemand weiss, ob DIESE
        # Antwort den Abschluss-Marker tragen wird -- und unten in GENAU
        # demselben `submit_to_sl`-Write durabel gebunden wie die Antwort
        # selbst (s. dort). `self._states_dir` ist `None`, solange
        # `run_full_section` ihn noch nicht gesetzt hat (sollte in der
        # Praxis nie vorkommen, da `submit()` nur aus `run_full_section`
        # heraus aufgerufen wird) -- dann bleibt der Schnappschuss `None`
        # (kein Auto-Recovery-Kandidat fuer diesen Turn, kein Fehler).
        expected_prev_ref_by_member = (
            store.current_save_ref_snapshot(self.table, self.persona_state_store, self._states_dir)
            if self._states_dir is not None else None
        )
        t0 = time.monotonic()
        try:
            result = store.submit_to_sl(
                self.table, actor_persona_key, self.gm_transport, self._turn_idx, text,
                origin_persona_key=origin_persona_key, origin_source=origin_source,
                save_payload=save_payload, output_limit_tokens=gm_output_limit,
                section_id=self._current_section_id,
                expected_prev_ref_by_member=expected_prev_ref_by_member,
                # AR3 (01_ORIGINALREQUEST_VERTRAG.md Teil B): dieselbe bereits
                # VOR dem Transport gebundene `request_id` wird additiv in
                # GENAU diesem sl_log-Write mitgegeben -- kein zweiter
                # Checkpoint-Write NACH der Antwortpersistenz (s. store.py).
                gm_request_id=request_id,
                # OPTION2-CMD: der rohe Origin-Input dieses Turns (vor jedem
                # Embedding) durabel mitschreiben -- die kommando-gestuetzte
                # Crash-Recovery (`_entry_matches`) matcht darauf exakt wie
                # der Live-Pfad.
                origin_raw_input=origin_raw_input,
            )
        except Exception as exc:
            # B2-Nachzug (General-PR-Nachzug 2026-12-17, Rework-Runde 1):
            # derselbe symmetrische Vertrag wie `_admitted_decision` oben --
            # dies ist der echte GM/OWUI-Pfad (`store.submit_to_sl` ->
            # `gm_transport.turn` -> `OWUIChat.say`, s. `internal/qa/
            # harness/owui_client.py`), dessen benannter Content-
            # Klassifikationsfehler die tatsaechlich empfangene Usage
            # optional als `.usage`-Attribut traegt. Bestehende Ausnahmen
            # ohne dieses Attribut verhalten sich unveraendert (Default
            # `None`).
            exc_usage = getattr(exc, "usage", None)
            request_ledger.finish_error(
                self.lobby.run_dir, request_id, error=exc, seconds=time.monotonic() - t0,
                usage=exc_usage,
            )
            raise
        # A9/D4 (WEGKARTE §8, Plan-Critic A9): echte/synthetische USD aus
        # `result["usage"]` (GM-Transport-Vertrag) fliesst als Audit-Beleg in
        # den Requestdatensatz ein -- `turns_used`/`usd_spent` wurden bereits
        # in `begin()` committet (kein Doppel-Anrechnen, Auflage 6).
        #
        # R12-AUTORECOVERY/AR2 (01_ABSCHLUSSVERTRAG.md Teil A): `result_text`
        # nutzt den dafuer bereits VORHANDENEN `finish_received`-Parameter --
        # `request_ledger.py` bleibt dadurch UNVERAENDERT. Der tatsaechlich
        # empfangene GM-Antworttext wird damit IM SELBEN ersten Ledger-Write
        # (Uebergang nach `state=received`, s. `finish_received`-Docstring)
        # durabel an GENAU diese Requestidentitaet (Tisch/Section/Turn/
        # Teilnehmer) gebunden -- `_request_binding_error` unten (Auto-
        # Recovery-Pruefung) liest diesen Beleg ueber das bereits bestehende
        # `request_ledger.find_durable_result` zurueck und vergleicht ihn mit
        # dem im `sl_log` persistierten `content`, um eine veraenderte/
        # fremde/fehlende/nicht abgeschlossene Original-Antwort zu erkennen
        # (AR04/AR05/AR11, kein Vertrauen auf ein blosses Marker-Match).
        request_ledger.finish_received(
            self.lobby.run_dir, request_id, usage=result.get("usage"), seconds=time.monotonic() - t0,
            result_text=result.get("content"),
        )
        self._emit("sl_turn", ts, actor=actor_persona_key, payload={
            "turn_idx": self._turn_idx,
            "origin_source": origin_source,
            "origin_persona_key": origin_persona_key if origin_persona_key is not None else actor_persona_key,
            "table_id": self.table.table_id,
            "section_id": self._current_section_id,
            "chat_id": result.get("chat_id"),
            "save_payload_present": save_payload is not None,
            # A13 (WEGKARTE §8, 02 §9/01 §M4): unveraenderter SL-Antworttext
            # als Rohbeleg fuer die lokale Berichtsauswertung (Ausruestung/
            # Boss/Kampf/Drift-Provenienz, s. reports/report.py) -- derselbe
            # Text, der bereits im Tisch-`sl_log` steht, wird zusaetzlich im
            # Eventlog referenzierbar (kein zweiter Datenpfad, kein Modell-
            # urteil hier).
            "content": result.get("content", ""),
        })
        self._turn_idx += 1
        return result

    def run_full_section(
        self, controller: TableController, section_id: str,
        contexts_by_persona: dict[str, dict], states_dir, today: str, ts: str,
        max_turns: int | None = None,
    ) -> SectionOutcome:
        """Voller Ablauf: Leader-Anker -> Gaeste einzeln (Import) -> WEITERE
        echte Spiel-/Abspracheturns (Leader-getragen, da nur der Leader an
        die SL sendet) -> Marker-Pruefung NACH JEDEM Turn -> Ernte ->
        `complete_section` -> Rueckkehr in Lobby.

        `contexts_by_persona` liefert je Mitglied den STARTKONTEXT; jeder
        weitere Turn erhaelt zusaetzlich die aktuell erlaubte Tischsicht
        (`store.persona_view`, inkl. der zuletzt empfangenen SL-Antwort) —
        das schliesst I1s "SL-Reply nicht rueckgefuehrt"-Befund.

        Szene ohne Abschluss-Marker = laufendes Spiel: die Schleife laeuft
        weiter bis Marker, Admission-Block oder `max_turns` (Default
        `DEFAULT_MAX_TURNS`, strukturelle Sicherheitsgrenze, I1/A2).

        `today` OHNE Default (A5): der Aufrufer MUSS das reale Tagesdatum
        angeben.

        F3 (K6/K8, WEGKARTE §6 A1): das Admission-Gate wird jetzt an DREI
        Punkten frisch von der Platte geprueft -- (1) vor jedem Persona-
        Request, (2) ZWISCHEN Persona-Request und GM-Request (ein Stop, der
        WAEHREND der Persona-Entscheidung gesetzt wird, verhindert den
        GM-Request derselben Runde, Test 05), (3) NACH dem GM-Request, VOR
        Marker-Pruefung/Publish/Reflexion (ein Stop, der WAEHREND des
        GM-Turns selbst gesetzt wird, verhindert Abschluss/Reflexion fuer
        diese Antwort -- der Rohbeleg im `sl_log` bleibt erhalten, Test 06).
        Alle drei Pruefpunkte werfen `_GateBlocked`, hier zentral gefangen.

        F2 (K5, WEGKARTE §6 A3): ab der ZWEITEN Runde der laufenden
        Spiel-/Abspracheturns (nicht der allerersten, die dem Import direkt
        folgt) werden Gaeste vor dem naechsten Leader-Turn ueber denselben
        `ParticipantDriver`-Vertrag befragt (`_poll_guests_and_consolidate`);
        ihre Antworten gehen ueber `store.post_table_message` in den Tisch
        UND werden -- konsolidiert durch den Leader -- in den naechsten an
        die SL gesendeten Wire-Text eingebettet (Leader-only-Konsolidierung,
        kein Re-Poll-Stub)."""
        max_turns = DEFAULT_MAX_TURNS if max_turns is None else max_turns
        leader = self.table.leader
        self._current_section_id = section_id
        # R12-AUTORECOVERY: `submit()` braucht `states_dir`, um VOR jedem
        # SL-Versand den additiven Generations-Schnappschuss zu erheben (s.
        # dort) -- derselbe `states_dir`, den dieser Aufruf bereits fuer
        # Ernte/Reflexion erhaelt, kein zweiter Parameter/Vertrag.
        self._states_dir = states_dir
        debrief_text = ""
        turns_taken = 0
        # OPTION2-CMD (FIX-SPEC-OPTION2-CMD.md §3): der ROHE, vom Leader
        # getippte Text dieses Turns (z.B. "!save") -- NICHT der an die SL
        # gesendete `wire_text` (der bei Anker-/Importturns den eingebetteten
        # v7-Save traegt). Wird in `act()` VOR dem Embedding gesetzt, bevor
        # `completion_hit`/`entry_matches` ihn lesen.
        last_leader_input: str | None = None

        def blocked_outcome(reason: str | None, *, recovery_pause: bool = False) -> SectionOutcome:
            completion = store.CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=f"Admission-Gate blockiert: {reason}",
            )
            self._emit("play_paused", ts, payload={"section_id": section_id, "reason": reason})
            return SectionOutcome(
                completion=completion, harvested={}, debrief_text=debrief_text,
                recovery_pause=recovery_pause,
            )

        def finalize(
            text: str, resume_section_id: str | None = None,
            prev_ref_override: dict[str, dict | None] | None = None,
            *, pre_send: bool = False, pre_send_active_leader_authority: bool = False,
        ) -> SectionOutcome:
            # ZR-R8-STRUKTURTEST-TERMINAL-RAG-20261120-R1 Rework (Order §2,
            # 03 §4): `pre_send=True` markiert einen Aufruf aus `act()`s
            # NEUEM PRE-SEND-Pfad (ein bereits VOR diesem Turn in `sl_log`
            # liegender, eigener Export des Leaders wird uebernommen, OHNE
            # dass fuer den aktuellen `!save`-Turn je ein GM-Call entstand --
            # s. `act()`). Wirkt NUR auf den `missing`-Zweig unten: eine
            # PRE-SEND-Uebernahme, deren Kandidat NICHT alle aktuellen
            # Mitglieder bindet (fehlender/fremder Gast), darf KEINE
            # versteckte bezahlte Nachforderung ausloesen (Order §2 Fall 2,
            # "ohne versteckte bezahlte Nachforderung") -- sie haelt
            # kontrolliert mit dem bestehenden `missing`-Grund (unten, "if
            # not harvest_completion.success"), GENAUSO wie ein Rohkonflikt
            # bereits vorher haelt. Ein VOLLSTAENDIG gebundener Kandidat
            # (Fall 1) ist von dieser Unterdrueckung nicht betroffen, weil
            # er `harvest_completion.missing` erst gar nicht erreicht. Der
            # normale Marker-/Save-Kommando-Weg (`pre_send=False`, Default)
            # bleibt bytegleich -- er nutzt weiterhin den bestehenden
            # `pursue_group_save_correction`-Nachforderpfad.
            #
            # ZR-R8-CHARGEN-GRUPPENABSCHLUSS-20261122 Ziel C: `pre_send_
            # active_leader_authority=True` (additiv, Default `False` --
            # JEDER bestehende Aufrufer bleibt bytegleich) wird AUSSCHLIESSLICH
            # von `act()`s PRE-SEND-Pfad gesetzt, wenn der LAUFENDE Leader-Turn
            # selbst ein geprueftes `!save`/`!speichern`-Kommando ist (s. dort).
            # Das ist die "aktive Eintrittsregel": ein blosser Cachefund/Scan/
            # Gastwunsch/fremde Antwort setzt dieses Flag NIE. Es oeffnet NICHT
            # den obigen `not pre_send`-Zweig (der bleibt unveraendert zu),
            # sondern erlaubt GENAU unten, NACH dem unveraenderten requestlosen
            # Best-effort-Versuch, einen Rueckgriff auf den bestehenden
            # begrenzten `pursue_group_save_correction`-Weg fuer NOCH fehlende
            # Mitglieder (s. unten).
            sid = resume_section_id if resume_section_id is not None else section_id
            cid_to_pk = self.table.chrononaut_id_to_persona()
            harvested = self.harvest_extractor(text, cid_to_pk) if text else {}
            # Reihenfolge-Pflicht (meta/masterprompt_v6.md §"Reihenfolge-Pflicht
            # (Save-nach-Level-Up)", §"`!save` ausserhalb des HQ"): eine
            # kanonische Protokoll-Verweigerung IN DIESER Antwort
            # (`save_guard_rejection_detector`, s. `domain.zeitriss.policy.
            # is_saveguard_rejection` -- deckt sowohl die SaveGuard- als auch
            # die Level-Up-ausstehend-Meldung ab) hat Vorrang vor jedem
            # anderen Signal derselben Antwort -- auch vor einem gleichzeitig
            # vorhandenen Abschlussmarker oder formal gueltigen Save-Bloecken.
            # Dieser Haken deckt BEIDE Aufrufarten von `finalize` ab: den
            # normalen marker-/kommandogetriebenen Pfad UND den PRE-SEND-Pfad
            # (`act()` uebergibt dort denselben Originaltext, der die
            # Verweigerung bereits trug). Kein GM-Call, kein Plan-Pin, keine
            # Nachforderung, keine Uebernahme -- der Abschnitt bleibt
            # unveraendert offen.
            if (
                text and self.save_guard_rejection_detector is not None
                and self.save_guard_rejection_detector(text)
            ):
                reason = (
                    "Ausdrueckliche Protokoll-Verweigerung in dieser Antwort (SaveGuard- oder "
                    "Level-Up-ausstehend-Meldung) -- hat Vorrang vor jedem Abschlussmarker/-block "
                    "derselben Antwort, kein Abschluss, keine automatische Nachforderung."
                )
                self._emit("section_completion_rejected", ts, payload={"section_id": sid, "reason": reason})
                held = store.CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[], reason=reason,
                )
                return SectionOutcome(completion=held, harvested=harvested, debrief_text=text)
            # G1_RAW_SAVE_CONFLICT (02-AUFTRAG.md §1): der Erstharvest oben
            # dedupliziert nach 'erster gewinnt' (`harvest_from_debrief`) --
            # zwei jeweils gueltige, aber ABWEICHENDE Bloecke DERSELBEN Figur
            # wuerden damit still auf den ersten reduziert und (bei sonst
            # vollstaendiger Gruppe) als erfolgreicher Abschnitt veroeffentlicht,
            # BEVOR die strengere Rohkonfliktpruefung der Korrekturschleife je
            # erreicht wird. Darum den ROHEN GM-Text VOR `complete_section`
            # (Plan-Pinnung/Veroeffentlichung) auf solche Konflikte pruefen --
            # aber NUR beim erstmaligen Abschluss (noch KEIN `__plan.json`
            # gepinnt; derselbe `open_completion_order_for_table(...) is None`-
            # Gate wie die W48-Korrektur unten). Ein bereits gepinnter Plan ist
            # eine committete Entscheidung (Resume/Recovery-Zweig) und wird NICHT
            # erneut blockiert. Konflikt => HALTEN: kein Gewinner, kein Pin, kein
            # Lock-Release, kein seq-Fortschritt -- der Abschnitt bleibt offen/
            # wiederaufnehmbar, bis die SL sauber neu ausgibt. Identische
            # Wiederholungen sind KEIN Konflikt (s. `extract_checked_single`).
            if (
                text and self.harvest_conflict_detector is not None
                and store.open_completion_order_for_table(self.lobby.run_dir, self.table.table_id) is None
            ):
                conflicts = self.harvest_conflict_detector(text, cid_to_pk)
                if conflicts:
                    reason = "Save-Rohkonflikt (Erstharvest, kein stilles 'erster gewinnt'): " + "; ".join(conflicts)
                    self._emit("section_completion_rejected", ts, payload={"section_id": sid, "reason": reason})
                    held = store.CompletionResult(
                        success=False, already_completed=False, written=False,
                        members_completed=[], missing=[], reason=reason,
                    )
                    return SectionOutcome(completion=held, harvested=harvested, debrief_text=text)
            # ZR3330 (00_AUFTRAG.md, direkter Pfad): dieselbe optionale
            # (duck-typed) `validate_lineage`-Pruefung wie `core.save_
            # correction.pursue_group_save_correction`/`core.store._validate_
            # harvest` (s. dort) -- NUR am ERSTEN Annahmepunkt, parallel zum
            # Rohkonflikt-Detektor oben: ein technisch vollstaendiger Block
            # mit ausdruecklich FREMDEM `parent_save_id` (zeigt auf die
            # save_id EINES ANDEREN Mitglieds) darf NIE ueber `store.
            # complete_section` zum gueltigen Anschluss werden -- auch dann
            # nicht, wenn er zusammen mit sonst gueltigen Bloecken anderer
            # Mitglieder in DERSELBEN Antwort eintrifft (Auftrag: "Bei einem
            # Konflikt keine Veroeffentlichung... fuer beide"). Haelt die
            # GESAMTE Runde kontrolliert, BEVOR `store.complete_section`
            # ueberhaupt aufgerufen wird -- kein Pin/Publish, keine
            # automatische Nachforderung ueber die `missing`-Korrekturschleife
            # (die wuerde fuer einen bereits VOLLSTAENDIG gebundenen, nur
            # fremd-geparenteten Block nie erreicht, s. `core.save_
            # correction`s Nachlieferpfad fuer den analogen fehlenden-Block-
            # Fall). `self.harvest_validator` ohne diese optionale Methode
            # (z.B. ein neutraler Dummy-Bausatz, A27) bleibt unveraendert
            # wirkungslos uebersprungen -- dieser Kern kennt "parent_save_id"/
            # "save_id" selbst nicht, er reicht nur rohe Dicts durch.
            lineage_check = getattr(self.harvest_validator, "validate_lineage", None)
            if (
                harvested and lineage_check is not None
                and store.open_completion_order_for_table(self.lobby.run_dir, self.table.table_id) is None
            ):
                foreign = []
                for pk, blk in harvested.items():
                    own_current_block = store.load_current_save(
                        self.lobby.run_dir, pk, self.persona_state_store, states_dir,
                    )
                    own_state_reliable = True
                    if own_current_block is None:
                        # ZR3330-Vorgaenger r2: None heisst Absenz ODER
                        # Lesefehler. Nur hier disambiguieren -- ein bekannter,
                        # gerade unlesbarer Stand (`CurrentSaveUnavailableError`)
                        # ist KEIN Erstzustand und darf einen fremden Verweis
                        # nicht durchlassen (lokal behandelt, keine SL-Rueckfrage).
                        try:
                            own_current_block = store.load_current_save_or_raise(
                                self.lobby.run_dir, pk, self.persona_state_store, states_dir,
                            )
                        except store.CurrentSaveUnavailableError:
                            own_state_reliable = False
                    if not lineage_check(blk, own_current_block, own_state_reliable=own_state_reliable):
                        foreign.append(pk)
                if foreign:
                    reason = (
                        "Fremder/abweichender persoenlicher Vorgaenger erkannt (parent_save_id "
                        "verweist nicht auf den eigenen aktuellen Stand): " + ", ".join(sorted(foreign))
                    )
                    self._emit("section_completion_rejected", ts, payload={"section_id": sid, "reason": reason})
                    held = store.CompletionResult(
                        success=False, already_completed=False, written=False,
                        members_completed=[], missing=[], reason=reason,
                    )
                    return SectionOutcome(completion=held, harvested=harvested, debrief_text=text)
            # A3/D5 (PLAN-CRITIC-ABSCHLUSS.md BLOCKER, WEGKARTE §6, Test
            # 10): `complete_section` erledigt jetzt NUR NOCH PHASE 1
            # (Saves/States ernten, idempotent gepinnt) -- der endgueltige
            # Abschluss (Lock-Release/`__final`/`closed`, PHASE 2) erfolgt
            # ERST NACH erfolgreicher Pflicht-KI-Reflexion. Eine
            # fehlgeschlagene Pflicht-Reflexion haelt den Abschnitt
            # offen/wiederaufnehmbar -- die bereits geerntete Save-/
            # State-Ernte bleibt dabei gueltig (kein Doppelspiel bei einem
            # spaeteren Retry, A08 unveraendert). Bei `resume_section_id`
            # (A1/D5, Test 07) ist bereits ein `__plan.json` gepinnt --
            # `complete_section` nimmt dann den idempotenten Resume-Zweig
            # und ignoriert `harvested` (leer, da kein neuer GM-Turn noetig).
            # R12-AUTORECOVERY: `prev_ref_override` wird NUR vom neuen
            # Auto-Recovery-Aufruf unten (durabel VOR dem Marker-Treffer
            # gebundener Schnappschuss) gesetzt -- der normale `marker_hit`-
            # Pfad uebergibt weiterhin `None` (unveraendertes Verhalten,
            # `complete_section` liest dann wie bisher frisch).
            harvest_completion = store.complete_section(
                self.lobby, self.table, sid, harvested, states_dir, today,
                self.harvest_validator, self.persona_state_store,
                prev_ref_override=prev_ref_override,
            )
            # W48 (01_AUFTRAG_SAVEGATE.md §B): fehlende/ungueltige Personal-
            # Saves werden -- NUR solange fuer `sid` noch KEIN Abschluss-
            # Auftrag gepinnt ist (ein bereits gepinnter Plan ist eine
            # COMMITTETE Entscheidung, Resume-Faelle werden NICHT
            # angefasst) -- gezielt bei der SL ueber denselben Leader-/
            # Tisch-Kanal nachgefordert (max. 3 zusaetzliche Ausgaben je
            # Figur, admission-/ledger-gebunden, s. core.save_correction).
            if (
                not harvest_completion.success and harvest_completion.missing
                and not pre_send
                and store.open_completion_order_for_table(self.lobby.run_dir, self.table.table_id) is None
            ):
                # Kein eigener EventLog-Eintrag hier: `events.KNOWN_EVENT_TYPES`
                # ist IMMUTABLE (nicht in SCOPE.json allowed_existing_exact) --
                # Sichtbarkeit fuer HOLD-Faelle laeuft stattdessen ueber die
                # bestehende, bereits unten emittierte `section_completion_
                # rejected` (`reason` traegt dann den HOLD-Grund der
                # Korrekturschleife, s. `core.save_correction`). Der
                # Korrekturdatensatz je Figur (`run_dir/save_corrections/`)
                # bleibt die vollstaendige, nachpruefbare Spur.
                #
                # `not pre_send` (ZR-R8-...-R1 Rework, Order §2 Fall 2): eine
                # PRE-SEND-Uebernahme (s. `act()`) mit fehlendem/fremdem Gast
                # ist ein UNGEEIGNETER Kandidat -- sie haelt unten mit dem
                # bestehenden `missing`-Grund, OHNE den teuren Korrekturweg
                # (der NEUE GM-/Correction-Calls ausloesen wuerde) je zu
                # erreichen. Der normale Marker-/Save-Kommando-Weg bleibt
                # unveraendert (`pre_send=False`).
                harvested, harvest_completion = save_correction.pursue_group_save_correction(
                    lobby=self.lobby, table=self.table, section_id=sid, harvested=harvested,
                    harvest_completion=harvest_completion, states_dir=states_dir, today=today,
                    harvest_validator=self.harvest_validator, persona_state_store=self.persona_state_store,
                    gm_transport=self.gm_transport, cid_to_pk=cid_to_pk,
                    harvest_extractor=self.harvest_extractor,
                    emit=self._group_correction_status_emit, prev_ref_override=prev_ref_override,
                    save_guard_rejection_detector=self.save_guard_rejection_detector,
                )
            elif (
                not harvest_completion.success and harvest_completion.missing
                and pre_send
                and store.open_completion_order_for_table(self.lobby.run_dir, self.table.table_id) is None
            ):
                # ZR-R8-M12 (Save-Correction-Reachability-Fix, 2026-11-21):
                # `pre_send` schliesst ausdruecklich NUR den teuren,
                # GM-Call-ausloesenden Nachforderpfad oben aus (s. dessen
                # Kommentar/`finalize`-Docstring: schuetzt vor einer
                # versteckten bezahlten Nachforderung bei fehlendem/fremdem
                # Gast). PRE-SEND verlangt dabei weiterhin HQ fuer JEDEN
                # Kandidaten (unveraendert, s. `act()`) -- "!save ausserhalb
                # HQ" ist keine zutreffende Beschreibung dieses Zweigs. Ein
                # eigener, bereits VOLLSTAENDIG gebundener PRE-SEND-Kandidat,
                # dessen Restfehler den bereits bestehenden, request-losen
                # Best-effort-Strukturvertrag erfuellt (mindestens EIN
                # `maxItems`/`minItems`-Treffer, KEINE Bindungsfehler -- s.
                # `save_correction.has_residual_structural_cap_overflow`;
                # `any(...)`, NICHT "ausschliesslich diese Fehlerklasse" --
                # ein zusaetzlicher, davon unabhaengiger Strukturfehler
                # schliesst diesen Pfad NICHT automatisch aus), darf GENAU
                # DIESEN bereits bestehenden Vertrag weiterhin erreichen (0
                # neue GM-/Correction-Calls) -- das ist eine ZUSAETZLICHE
                # Eintrittsregel (Nullversuch/kein Vorab-Record noetig), kein
                # blosses Erreichbarmachen bereits bestehender
                # Voraussetzungen. Scheitert auch nur EIN `missing`-Mitglied
                # an dieser engen Pruefung, bleibt `harvested`/
                # `harvest_completion` bytegleich unveraendert -- der
                # bestehende `missing`-HOLD unten greift dann unveraendert
                # (keine Guard-Aufweichung). `prev_ref_override` (ZR-R8-
                # PR3314-Nachzug F1, 2026-11-21) wird additiv durchgereicht,
                # damit der durabel gebundene ORIGINAL-Snapshot -- NICHT der
                # beim Abschluss frisch gelesene Current -- auch auf diesem
                # Best-effort-Weg die Generationserwartung bindet.
                harvested, harvest_completion = save_correction.pursue_pre_send_structural_best_effort(
                    lobby=self.lobby, table=self.table, section_id=sid, harvested=harvested,
                    harvest_completion=harvest_completion, states_dir=states_dir, today=today,
                    harvest_validator=self.harvest_validator, persona_state_store=self.persona_state_store,
                    emit=self._group_correction_status_emit, prev_ref_override=prev_ref_override,
                )
                # ZR-R8-CHARGEN-GRUPPENABSCHLUSS-20261122 Ziel C (01_FIXAUFTRAG.md
                # §C "Verlangter kleinster Uebergang", GROUP-CODE-REVIEW.md §4
                # "Aktive Autoritaet unterscheiden"): der requestlose Best-effort-
                # Schritt oben bleibt UNVERAENDERT (er loest NIE einen GM-Call aus
                # und bleibt damit die bestehende M12-Garantie fuer rein
                # strukturelle Cap-Ueberlaeufe im EIGENEN bereits gezeigten
                # Kandidaten). `and not pre_send` oben wird NICHT pauschal
                # entfernt/umgangen -- diese Flagge ist eine ZUSAETZLICHE, eng
                # gefasste Bedingung: NUR wenn der aktuelle Leader-Turn selbst ein
                # literales, soeben GEPRUEFTES Save-Kommando ist UND `act()` dafuer
                # bereits einen vollstaendig originalgebundenen eigenen Export
                # gefunden hat (`pre_send_active_leader_authority`, s. `act()`
                # unten -- die EINZIGE Stelle, die dieses Flag je setzt), darf der
                # bestehende, bereits fuer den Normalpfad genutzte, pro-Figur
                # begrenzte `pursue_group_save_correction`-Weg fuer die nach dem
                # Best-effort-Schritt NOCH `missing` verbleibenden Mitglieder
                # erreicht werden. Ein blosser Cachefund/Scan/Gastwunsch/fremde
                # Antwort setzt dieses Flag NIE -- diese Faelle bleiben unter der
                # unveraenderten `and not pre_send`-Bedingung oben requestlos. Der
                # bestehende Corrector traegt seine eigenen Drift-/Bindungs-/
                # Identitaets-/Budget-Haertungen unveraendert (keine neue Pruefung
                # hier noetig); `prev_ref_override` wird additiv durchgereicht,
                # damit der ORIGINAL-Snapshot auch auf diesem neuen Uebergang
                # erhalten bleibt (F1).
                if (
                    not harvest_completion.success and harvest_completion.missing
                    and pre_send_active_leader_authority
                    and store.open_completion_order_for_table(self.lobby.run_dir, self.table.table_id) is None
                ):
                    # F2-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122,
                    # GROUP-REVIEW.md F2): `require_hq=True` NUR auf diesem
                    # aktiven PRE-SEND-Uebergang (s. Docstring dort) -- der
                    # normale `not pre_send`-Nachforderweg oben (Z.~967)
                    # bleibt unveraendert ohne diese Regel. Schliesst die
                    # Luecke, dass ein beim HQ-Erstcheck (`_candidate_hq_
                    # hold_reason`, der NUR vorhandene Bloecke prueft) noch
                    # fehlender Gast ueber genau diesen Weg erreichbar wird,
                    # ohne seinen spaeter gelieferten Block je gegen die
                    # HQ-Zulaessigkeit zu pruefen.
                    harvested, harvest_completion = save_correction.pursue_group_save_correction(
                        lobby=self.lobby, table=self.table, section_id=sid, harvested=harvested,
                        harvest_completion=harvest_completion, states_dir=states_dir, today=today,
                        harvest_validator=self.harvest_validator, persona_state_store=self.persona_state_store,
                        gm_transport=self.gm_transport, cid_to_pk=cid_to_pk,
                        harvest_extractor=self.harvest_extractor,
                        emit=self._group_correction_status_emit, prev_ref_override=prev_ref_override,
                        require_hq=True,
                        save_guard_rejection_detector=self.save_guard_rejection_detector,
                    )
            if not harvest_completion.success:
                self._emit("section_completion_rejected", ts, payload={"section_id": sid, "reason": harvest_completion.reason})
                return SectionOutcome(completion=harvest_completion, harvested=harvested, debrief_text=text)

            store.return_to_lobby(self.lobby, self.table)
            reflections_ok, reflections_pause_reason, reflections_recovery_pause = self._collect_reflections(
                controller, sid, ts, contexts_by_persona, states_dir,
            )
            if reflections_ok:
                completion = store.finalize_section_after_reflection(
                    self.lobby, self.table, sid,
                    persona_state_store=self.persona_state_store, states_dir=states_dir,
                )
                # NACHZUG r2 (F1): `section_completed` folgte bisher
                # UNBEDINGT auf diesen Aufruf, selbst wenn PHASE 2 kontrolliert
                # ablehnt (`completion.success=False`, s. `finalize_section_
                # after_reflection`s neue Plan-/Guard-Konsistenzpruefungen) --
                # ein abgelehnter Abschnitt darf NIE als abgeschlossen gemeldet
                # werden. Bei Ablehnung feuert stattdessen dasselbe `section_
                # completion_rejected`-Ereignis wie an jeder anderen Stelle
                # dieser Funktion.
                if completion.success:
                    self._emit("section_completed", ts, payload={"section_id": sid, "members": completion.members_completed})
                else:
                    self._emit("section_completion_rejected", ts, payload={"section_id": sid, "reason": completion.reason})
            else:
                # P1 (R4-Rundenabschluss): ein getypter Admission-Stop
                # waehrend der Pflichtreflexion bekommt eine EIGENE, vom
                # Stopgrund getragene Meldung -- er kollabiert NICHT in die
                # allgemeine "mindestens eine Pflichtreflexion
                # fehlgeschlagen"-Meldung (die weiterhin fuer leere
                # Antworten/Statewrite-Fehler gilt).
                if reflections_pause_reason is not None:
                    reason = (
                        f"Admission-Gate blockiert: {reflections_pause_reason} — Saves/States wurden "
                        "geerntet, Abschnitt bleibt offen/wiederaufnehmbar (kein endgueltiger Abschluss, "
                        "kein Lock-Release, kein Doppelspiel bei Recovery)."
                    )
                else:
                    reason = (
                        "Saves/States wurden geerntet, aber mindestens eine Pflicht-KI-Reflexion "
                        "ist fehlgeschlagen — Abschnitt bleibt offen/wiederaufnehmbar (kein "
                        "endgueltiger Abschluss, kein Lock-Release, kein Doppelspiel bei Recovery)."
                    )
                completion = store.CompletionResult(
                    success=False, already_completed=False, written=harvest_completion.written,
                    members_completed=harvest_completion.members_completed, missing=[],
                    reason=reason,
                )
                self._emit("section_completion_rejected", ts, payload={"section_id": sid, "reason": completion.reason})
            # R1 (RECOVERY_REVIEW R1 "finalize baut SectionOutcome mit
            # Default recovery_pause=False"): `reflections_recovery_pause`
            # ist NUR True, wenn `_collect_reflections` tatsaechlich an
            # einem `_RecoveryPause` (nicht gewoehnlichem Budget-/Admission-
            # Stop) haengen blieb -- `reflections_ok=True` laesst es
            # unveraendert bei seinem Default `False`.
            return SectionOutcome(
                completion=completion, harvested=harvested, debrief_text=text,
                recovery_pause=reflections_recovery_pause,
            )

        def _harvest_own_export(entry: dict) -> bool:
            """ZR-R8-STRUKTURTEST-TERMINAL-RAG-20261120-R1 Stage 3 (03 §4):
            dieselbe Autoritaet wie `ui/tui.py`s Pending-Gate (`_HumanDriver.
            decide`s `_leader_unsaved_bindable_save_shown`-Schleife) -- EIN
            `harvest_extractor`-Treffer gegen die EIGENE Figur des Leaders,
            der vom tatsaechlich persistierten Current ABWEICHT (noch nicht
            uebernommen). Ein unlesbarer/unresolvbarer Current gilt hier
            -- ANDERS als die reine TUI-Warnanzeige, die bei Unsicherheit
            lieber zu frueh warnt -- als NICHT gefunden: dieser Pfad
            UEBERNIMMT wirklich (ueber `finalize`), ein unsicherer Current
            darf dafuer keine Grundlage sein (keine versteckte Eskalation,
            03 §4 letzter Punkt)."""
            cid_to_pk = self.table.chrononaut_id_to_persona()
            own_cid_to_pk = {cid: pk for cid, pk in cid_to_pk.items() if pk == leader}
            if not own_cid_to_pk:
                return False
            hit = self.harvest_extractor(entry.get("content") or "", own_cid_to_pk).get(leader)
            if hit is None:
                return False
            try:
                current_save = store.load_current_save_or_raise(
                    self.lobby.run_dir, leader, self.persona_state_store, self._states_dir,
                )
            except store.CurrentSaveUnavailableError:
                return False
            return current_save is None or current_save != hit

        def _member_shows_own_progress(entry: dict) -> bool:
            """Order §1 Nachzug (2026-11-21, 03_FIXAUFTRAG.md §4 Restpunkt
            1), Rueckschnitt 2026-11-21 (Flo-Entscheidung A, nach
            unabhaengigem Critic + am Code nachgeprueftem Ablauf): ein
            ZWISCHENSTAND dieses Rework hatte zusaetzlich jeden block-freien,
            request-gebundenen Nicht-Leader-Eintrag invalidiert ("echte
            Folgen ohne Save"). Diese pauschale Invalidierung ist ENTFERNT.

            Korrigierte Order-Praemisse (General-Nachpruefung): der einzige
            direkte Gast-`sl_log`-Eintrag ist sein EINMALIGER Import-/Anker-
            Turn (`run_full_section` "Gaeste einzeln (Import)", `_guests_
            imported`); jeder spaetere Gastbeitrag laeuft ueber
            Tischabsprache (`poll_guests_and_consolidate` -> `table_messages`)
            und wird erst durch eine TATSAECHLICHE Leaderentscheidung zum
            SL-Spielzug. Ein "echter gespielter Gast-Turn mit Folgen, aber
            ohne Save" kann als block-freier Gast-`sl_log`-Eintrag im realen
            Control-Flow also gar nicht entstehen -- der block-freie Zweig
            traf stattdessen den regulaeren Import-Handshake und invalidierte
            einen gueltigen Leader-Kandidaten faelschlich (Fehlfire ->
            zusaetzlicher GM-/Korrekturcall bei `!save`, s.
            `test_m12_pre_send_adopts_hq_candidate_after_blockless_guest_
            import_zero_gm_calls`). Echter SPAETERER Spielverlauf wird vom
            bestehenden Leader-Guard in `_section_completion_recovery.
            find_pending_leader_export` erfasst (realer Nicht-Save-Leader-
            `origin_raw_input` nach dem Kandidaten), NICHT hier.

            Es bleibt der enge Guard: dieselbe Autoritaet/Pruefung wie
            `_harvest_own_export`, nur auf das Mitglied bezogen, dem `entry`
            zugeschrieben ist (`origin_persona_key`) -- invalidiert NUR, wenn
            `entry` fuer SEIN EIGENES Mitglied einen bindbaren, vom
            persistierten Current ABWEICHENDEN Save traegt (echter neuer
            Gast-Save). Ein blosser Recap/Echo eines unveraenderten (ggf.
            fremden) Currents liefert `False` (kein Scheinbeleg, s.
            `test_zr_spiel_s1_fixd_save_integrity_gate_2026_11_11.py:
            test_a2_unadopted_own_block_survives_later_recap_of_old_current`:
            der recapte Block gehoert nicht `entry`s Mitglied -> `hit is
            None` -> `False`). Ein unlesbarer/unresolvbarer Current gilt --
            wie bei `_harvest_own_export` -- als NICHT gefunden (Unsicherheit
            ist kein Beweis fuer echten Fortschritt, keine stille
            Invalidierung)."""
            pk = entry.get("origin_persona_key")
            if pk is None:
                return False
            cid_to_pk = self.table.chrononaut_id_to_persona()
            own_cid_to_pk = {cid: owner for cid, owner in cid_to_pk.items() if owner == pk}
            if not own_cid_to_pk:
                return False
            hit = self.harvest_extractor(entry.get("content") or "", own_cid_to_pk).get(pk)
            if hit is None:
                return False
            try:
                current_save = store.load_current_save_or_raise(
                    self.lobby.run_dir, pk, self.persona_state_store, self._states_dir,
                )
            except store.CurrentSaveUnavailableError:
                return False
            return current_save is None or current_save != hit

        def _candidate_hq_hold_reason(entry: dict) -> str | None:
            """Order §2 (2026-11-21, 03_FIXAUFTRAG.md §4 Restpunkt 2),
            Rework 2026-11-21 (Generalisierung auf ALLE tatsaechlich
            uebernommenen Saves): die VORHERIGE Fassung prueft NUR den
            LEADER (`own_cid_to_pk` hart auf `leader` verdrahtet) --
            `finalize` erntet aber ueber das VOLLE `cid_to_pk` (`runtime.py:
            871-874`) UND `store.complete_section` ergaenzt fehlende
            Mitglieder additiv aus dem J4-ROOTFIX-Seitencache (`store.py:
            2218-2223`, `_load_pending_valid_block`) -- ein Gast-Save in
            Chronopolis/Mission, direkt im Gruppenexport ODER aus dem
            J4-Cache ergaenzt, wurde dadurch unbemerkt als HQ-Abschluss
            mitgepinnt (belegt: `test_m12_pre_send_mixed_group_holds_on_
            guest_non_hq_in_group_export`/`..._via_j4_cache`, VOR diesem Fix
            `written=True` trotz Nicht-HQ-Gast).

            Prueft jetzt GENAU die Menge, die `complete_section`
            tatsaechlich pinnen wuerde -- VOR dem Gate, rein lesend: fuer
            JEDES `pk in self.table.members` zuerst `harvest_extractor
            (entry['content'], cid_to_pk).get(pk)` (volles `cid_to_pk`,
            deckt Fall (a) "direkt im Gruppenexport" ab), sonst EXAKT
            denselben J4-Supplement-Pfad wie `store.py:2221` spiegeln
            (`store._load_pending_valid_block`, deckt Fall (b) "nur im
            Cache" ab) -- kein neuer Mechanismus, derselbe Helfer.

            `continuity.last_seen.mode` bleibt der kanonische, bereits in
            BEIDEN v7-Schemas verankerte HQ-Marker (`systems/gameflow/
            saveGame.v7.schema.json` UND `saveGame.v7.export.schema.json`,
            Enum `["hq", "briefing", "core", "rift", "arena", "chronopolis",
            "debrief"]`, im Export-Schema Pflichtfeld) -- NICHT `location`
            (freier Text, s. `tests/mmo_sim/_full_v7_fixture.py`, dort
            zufaellig `"fixture"`; ein echter HQ-Stand darf z.B.
            `location == "ITI-HQ, Pre-City-Hub"` tragen, s.
            `test_m12_pre_send_mixed_group_adopts_full_hq_group_zero_gm_
            calls`). Ein Mitglied OHNE jeden uebernommenen Save (weder
            content noch Cache) ist NICHT Sache dieses Gates -- das meldet
            `complete_section` unveraendert als `missing` (bestehender
            Fall-2-HOLD, s. `test_m12_pre_send_mixed_group_holds_without_
            hidden_correction_call`); dieses Gate HOLDet NUR auf einen
            VORHANDENEN, aber Nicht-HQ-Save. Ein (noch) fehlendes
            `mode`-Feld gilt bewusst NICHT als HQ (dieselbe Vorsicht wie
            ueberall in diesem Modul: fehlende Bindung/Information ist kein
            Beweis FUER Zulaessigkeit).

            Liefert `None` (= weiter uebernehmen), wenn ALLE so ermittelten
            Saves nachweislich HQ-Staende sind; sonst einen
            menschenlesbaren, mitglied-benennenden HOLD-Grund fuer den
            ERSTEN gefundenen Nicht-HQ-Fall."""
            full_cid_to_pk = self.table.chrononaut_id_to_persona()
            harvested = self.harvest_extractor(entry.get("content") or "", full_cid_to_pk)
            for pk in self.table.members:
                hit = harvested.get(pk)
                if hit is None:
                    # NACHZUG r5 (01_REVIEW.md "twins_save"): ein
                    # widerspruechlicher Doppelbestand im Pending-Valid-
                    # Cache (`AmbiguousLegacyStateError`, bounded UND
                    # legacy-natuerlicher Pfad existieren gleichzeitig) darf
                    # an dieser vorgezogenen Lesestelle NICHT roh durch-
                    # schlagen -- derselbe kontrollierte, mitglied-benannte
                    # Halt wie der bestehende Cache-Lesecatch in
                    # `complete_section`. Keine Auswahl/Veroeffentlichung/
                    # Planbindung/Nachforderung, beide widerspruechlichen
                    # Belege bleiben unangetastet.
                    try:
                        hit = store._load_pending_valid_block(
                            self.lobby.run_dir, self.table.table_id, section_id,
                            self.table.chrononaut_ids[pk],
                        )
                    except store.AmbiguousLegacyStateError:
                        return (
                            f"Mitglied {pk!r}: widerspruechlicher Doppelbestand im Pending-Valid-"
                            "Cache -- kontrollierter Halt, keine Auswahl/Veroeffentlichung auf "
                            "widerspruechlicher Grundlage."
                        )
                if hit is None:
                    # Kein content-/Cache-Beleg fuer dieses Mitglied -- Sache
                    # von `complete_section`s `missing`-Zweig, nicht dieses Gates.
                    continue
                # Robust gegen malformed/teil-gebundene Bloecke (Order §2-Nachzug
                # 2026-11-21): `continuity` bzw. `continuity.last_seen` koennen
                # fehlen, `null` oder vom falschen Containertyp sein. Der frueher
                # verkettete `.get()`-Zugriff warf dann `AttributeError`
                # (`.get("last_seen", {})` liefert bei explizitem `null` NICHT den
                # Default, sondern `None`) statt eines kontrollierten HOLD. Vor dem
                # Attributzugriff den Typ pruefen; bei ungueltiger Struktur einen
                # mitglied-benannten HOLD liefern (fehlende/ungueltige Struktur ist
                # KEIN HQ-Beweis -- dieselbe Vorsicht wie beim fehlenden `mode`).
                # Save NICHT reparieren/normalisieren, KEIN pauschales except.
                continuity = hit.get("continuity")
                last_seen = continuity.get("last_seen") if isinstance(continuity, dict) else None
                if not isinstance(last_seen, dict):
                    return (
                        f"Mitglied {pk!r}: uebernommener Stand hat keine gueltige "
                        "continuity.last_seen-Struktur (fehlt, null oder falscher Typ) -- "
                        "kein nachweisbarer HQ-Stand, Speicherabschluss haelt, bis am HQ "
                        "gespeichert wird."
                    )
                mode = last_seen.get("mode")
                if mode != "hq":
                    return (
                        f"Mitglied {pk!r}: vollstaendig gueltiger Stand liegt vor, ist aber kein "
                        f"HQ-Stand (continuity.last_seen.mode={mode!r}) -- Speicherabschluss haelt, "
                        "bis am HQ gespeichert wird."
                    )
            return None

        def marker_hit(text: str) -> bool:
            return completion_marker_matches(text, self.marker, self.table.table_id, section_id)

        def completion_hit(text: str) -> bool:
            """OPTION2-CMD: OR-Semantik -- der Marker-Pfad bleibt
            gleichwertig, das injizierte Fallback-Praedikat (Default `None`,
            s. `__init__`) ist eine ZUSAETZLICHE, nie eine ersetzende
            Bedingung. `last_leader_input` ist der ROHE Leader-Text dieses
            Turns (von `act()` VOR dem Embedding gesetzt).

            FIX2 (02-AUFTRAG.md §1, 01-LIVE-BEFUNDE.md §3): ZUSAETZLICH
            (dritte OR-Bedingung) gilt ein expliziter, eigenstaendiger
            Leader-Save-Befehl (`explicit_completion_attempt`, Default
            `None` -> No-op) bereits als "Abschlussversuch faellig" --
            UNABHAENGIG davon, ob `completion_fallback` fuer GENAU DIESE
            Antwort schon einen bindbaren Export erkannt hat. Ohne diese
            dritte Bedingung blieb ein `!save`, auf das die SL OHNE neuen
            Export antwortete ("bereits gespeichert"), bisher ein
            gewoehnlicher, folgenloser Spielzug -- die Schleife lief
            unbegrenzt mit weiteren normalen Runden weiter (belegt: Duo-
            Tisch, Turns 17/18/21/22). `finalize()` (der Aufrufer dieser
            Funktion) traegt bereits die vollstaendige begrenzte Ernte-/
            Korrekturpruefung (`store.complete_section` + dessen W48-
            Nachforderpfad) -- ein hier ausgeloester Versuch OHNE
            bindbaren Save fuehrt dort zu einer BEGRENZTEN Nachforderung
            oder einem kontrollierten HOLD, NIE zu einem synthetischen
            Erfolg und NIE zu einer weiteren unbegrenzten normalen Runde.

            P3 (R4-Rundenabschluss): die dritte Bedingung sah bisher NUR
            den Leader-Input, NICHT die GM-Antwort -- ein exaktes `!save`,
            das die SL/SaveGuard ausdruecklich ABLEHNT (keine HQ-Erlaubnis),
            wurde dadurch trotzdem als Abschlussversuch gewertet (faelschlich
            finalisiert bzw. in exporterzwingende Korrekturanfragen
            gewechselt). `save_guard_rejection_detector` (Default `None` ->
            No-op, unveraendertes Verhalten) macht diese dritte Bedingung
            jetzt zusaetzlich antwortbewusst: eine ausdrueckliche SaveGuard-
            Verweigerung UNTERDRUECKT NUR diesen dritten Zweig -- der
            positive Fall "zulaessige Speicherung, aber fehlender Export/
            'bereits gespeichert'" (KEINE SaveGuard-Ablehnung im Text)
            bleibt unveraendert ueber dieselbe Bedingung abgedeckt.

            ZR-R8-STRUKTURTEST-TERMINAL-RAG-20261120-R1 Rework (Order §2,
            03 §4): die vormalige REAKTIVE vierte Bedingung (ein Fund NACH
            einer bereits versandten SaveGuard-Verweigerung DIESES Turns)
            ist entfernt -- dieselbe Suche laeuft jetzt PRE-SEND in `act()`,
            VOR jedem GM-Call fuer ein `!save` (s. dort). Diese Funktion
            sieht fuer den `!save`-Fall deshalb nur noch die dritte
            Bedingung (unveraendert P3); ein `!save`, fuer das `act()`
            bereits VOR dem Call einen Kandidaten fand, erreicht
            `completion_hit` fuer DIESEN Turn ueberhaupt nicht mehr (die
            Uebernahme ist zu diesem Zeitpunkt schon ueber `finalize(...,
            pre_send=True)` erfolgt, `act()` kehrt direkt mit dem Ergebnis
            zurueck)."""
            if marker_hit(text):
                return True
            if self.completion_fallback is not None and self.completion_fallback(text, last_leader_input):
                return True
            if (
                self.explicit_completion_attempt is not None
                and self.explicit_completion_attempt(last_leader_input)
                and not (
                    self.save_guard_rejection_detector is not None
                    and self.save_guard_rejection_detector(text)
                )
            ):
                return True
            return False

        def act(pk: str, base_context: dict, attach_import_save: bool = False) -> SectionOutcome | None:
            nonlocal debrief_text, turns_taken, last_leader_input
            ctx = dict(base_context)
            ctx["table_view"] = store.persona_view(self.table, pk)
            if pk == leader:
                # D2/K6 (WEGKARTE §6 A4, Test 11): der Leader bekommt eine
                # noch nicht konsolidierte private Tischabsprache VOR seiner
                # Entscheidung SICHTBAR gemacht (s. `ui/tui.py:_HumanDriver.
                # decide`) -- die Runtime haengt sie aber NICHT MEHR
                # automatisch an die vom Leader frei gewaehlte Antwort an
                # (das war der BLOCKER: 'Gastvorschlag ungefragt an
                # freigegebenen Leadertext angehaengt').
                pending_messages = self.table.table_messages[self._consolidated_message_count:]
                if pending_messages:
                    ctx["pending_table_messages"] = pending_messages
            # I2-Nachzug (Case 05, Auflage 6): reserviert+committet+
            # persistiert VOR dem Persona-Request (`_admitted_decision`,
            # anfragebezogen aus Input UND Output wie zuvor -- Treiber ohne
            # erkennbare Obergrenze/Human-Driver behandelt fair, s.
            # `reservation_for_request`s `output_bound_known`). Der
            # KONKRETE, bereits fertig gebaute `ctx` (inkl. table_view/
            # pending_table_messages) wird verwendet -- dieselbe Textmenge,
            # die tatsaechlich zum Empfaenger geht.
            record = self._admitted_decision("persona_decision", controller, pk, ctx)
            self._check_gate(dollar_billed=getattr(self.gm_transport, "is_dollar_billed", True))  # F3: zwischen Persona-Request und GM-Request.
            if pk == leader:
                # OPTION2-CMD (FIX-SPEC-OPTION2-CMD.md §3): der ROHE getippte
                # Text VOR jedem Embedding festhalten -- `wire_text` kann bei
                # Anker-/Importturns gleich darunter einen eingebetteten
                # v7-Save-Block anhaengen, der NICHT Teil des Leader-Inputs
                # selbst ist.
                last_leader_input = record.decision.text
                # ZR-R8-STRUKTURTEST-TERMINAL-RAG-20261120-R1 Rework (Flos
                # Order §2, 03_FIXAUFTRAG.md §4, Kernbug H1): PRE-SEND --
                # GENAU hier, VOR dem Bau von `wire_text`/der Reservierung/
                # dem Versand an den GM-Transport unten (`self.submit`),
                # ist der reale Dispatch-Punkt fuer den Leader-Turn (derselbe
                # Punkt, den `ui/tui.py`s Pending-Gate am Ende seiner
                # `_read_action_line`-Schleife verlaesst, sobald `!save`
                # literal eingegeben wurde -- s. 03 §7 tui.py Z.10495-10539).
                # Ersetzt die VORHERIGE, rein REAKTIVE Pruefung (die erst
                # NACH einem bereits versandten, von der SL abgewiesenen
                # `!save`-Call in `completion_hit`/`finalize` nachschaute,
                # s. vorherige Fassung dieser Datei) -- 03 §4 fordert
                # ausdruecklich "bevor ein weiterer GM-Saveaufruf entsteht",
                # nicht nur "ohne DRITTEN Call". Funktioniert dadurch auch
                # nach Neustart (`1) Fortsetzen`) und mit bereits
                # vorhandener Reject-Historie, weil `find_pending_leader_
                # export` den gesamten persistierten `sl_log` dieser Section
                # durchsucht -- unabhaengig von einem laufenden Prozess.
                #
                # Drei getrennte Ergebnisse (Order §2, woertlich):
                # 1. (entry, None) -- geeigneter, voll gebundener Kandidat:
                #    Uebernahme ueber den VORHANDENEN `finalize`-Weg, OHNE
                #    jemals `self.submit()` fuer DIESEN Turn zu erreichen
                #    (0 GM-/Correction-Calls). `pre_send=True` sorgt
                #    zusaetzlich dafuer, dass ein DABEI trotzdem fehlender/
                #    fremder Gast NICHT in eine automatische Nachforderung
                #    laeuft, sondern zu Fall 2 wird (s. `finalize`).
                # 2. (None, hold_reason) -- ein gefundener, aber unzureichend
                #    gebundener/veralteter Export: echter HOLD MIT Grund,
                #    OHNE jeden GM-Call. `self._status_fn` + die ueber
                #    `SectionOutcome.completion.reason` zum echten Caller
                #    durchgereichte Begruendung (s. `ui/tui.py` Z.11012,
                #    bestehender "Abschnitt nicht abgeschlossen (<reason>)"-
                #    Druckpfad) -- nicht mehr wie im ersten Fix in
                #    `completion_hit` STUMM verworfen.
                # 3. (None, None) -- kein Kandidat (noch kein bindbarer
                #    Export gezeigt): regulaerer Weg bleibt unberuehrt, das
                #    `!save` geht normal weiter zum GM (z.B. fuer einen
                #    FRISCHEN Export -- der bestehende Fix-D-Test bleibt
                #    darueber unveraendert abgedeckt).
                if (
                    self.explicit_completion_attempt is not None
                    and self.explicit_completion_attempt(last_leader_input)
                ):
                    pending_candidate, pending_hold_reason = (
                        _section_completion_recovery.find_pending_leader_export(
                            self.table.sl_log, section_id, leader, _harvest_own_export,
                            self.explicit_completion_attempt, request_binding_error=_request_binding_error,
                            later_member_shows_own_progress=_member_shows_own_progress,
                        )
                    )
                    if pending_hold_reason is not None:
                        self._status_fn(f"Speicherabschluss HOLD: {pending_hold_reason}")
                        self._emit(
                            "section_completion_rejected", ts,
                            payload={"section_id": section_id, "reason": pending_hold_reason},
                        )
                        return SectionOutcome(
                            completion=store.CompletionResult(
                                success=False, already_completed=False, written=False,
                                members_completed=[], missing=[], reason=pending_hold_reason,
                            ),
                            harvested={}, debrief_text="",
                        )
                    if pending_candidate is not None:
                        # Order §2 (2026-11-21): positive HQ-Zulaessigkeits-
                        # pruefung NUR fuer diesen PRE-SEND-Uebernahmepfad --
                        # VOR `finalize(..., pre_send=True)`, also VOR jedem
                        # Write/GM-Call. Ein vollstaendig gueltiger, aber
                        # Nicht-HQ-Kandidat haelt mit Grund (kein Write,
                        # kein neuer Call), GENAU wie der bestehende
                        # `pending_hold_reason`-Zweig oben.
                        hq_hold_reason = _candidate_hq_hold_reason(pending_candidate)
                        if hq_hold_reason is not None:
                            self._status_fn(f"Speicherabschluss HOLD: {hq_hold_reason}")
                            self._emit(
                                "section_completion_rejected", ts,
                                payload={"section_id": section_id, "reason": hq_hold_reason},
                            )
                            return SectionOutcome(
                                completion=store.CompletionResult(
                                    success=False, already_completed=False, written=False,
                                    members_completed=[], missing=[], reason=hq_hold_reason,
                                ),
                                harvested={}, debrief_text="",
                            )
                        return finalize(
                            pending_candidate["content"],
                            prev_ref_override=pending_candidate.get("expected_prev_ref_by_member"),
                            pre_send=True,
                            # Ziel C: GENAU hier, und NUR hier, ist der Leader-
                            # Turn selbst gerade als geprueftes `!save`-Kommando
                            # erkannt worden (`explicit_completion_attempt`
                            # oben) UND ein vollstaendig originalgebundener
                            # eigener Export gefunden -- die aktive Autorität.
                            pre_send_active_leader_authority=True,
                        )
            else:
                # OPTION2-CMD Haertung: ein Nicht-Leader-Turn (Gast-Import/
                # -Poll) ist NIE ein Leader-Save-Kommando. `last_leader_input`
                # hier zuruecksetzen, damit ein frueher gesendetes (ggf. per
                # SaveGuard verweigertes) Leader-`!save` nicht als stale
                # Zustand haengen bleibt und ein unmittelbar folgender
                # Gast-Importturn, dessen GM-Antwort einen bindbaren v7-Block
                # echot, faelschlich den Abschnitt schliesst. Invariante: das
                # Save-Kommando-Fallback greift ausschliesslich fuer den
                # Leader-Turn, in dem der Leader TATSAECHLICH `!save` sandte.
                last_leader_input = None
            wire_text = record.decision.text
            save_payload = record.decision.save_payload
            if save_payload is None and attach_import_save:
                # D3/A7 (K7, WEGKARTE §6): deterministische Save-Bindung
                # durch die Runtime -- ein echter Provider (API/CLI) liefert
                # NIE von sich aus einen `save_payload` (nur `_HumanDriver`
                # tut das); der eigene v7-Save des Teilnehmers wird bei
                # dessen Anker-/Importturn trotzdem real an den Wire
                # gebunden, aus dem vom Aufrufer uebergebenen Kontext
                # (`import_save_payload`), NICHT vom Modell erzeugt/
                # abgeschrieben.
                save_payload = base_context.get("import_save_payload")
            if save_payload is not None:
                wire_text = _embed_json_block(wire_text, save_payload)
            # I2 (Case 06, Auflage 1/F2/F3): GM-Reservierung AUS DEM
            # TATSAECHLICH zu sendenden `wire_text` (inkl. Save-/Hhistory-
            # Huelle) -- NICHT der starren Pauschale -- unmittelbar VOR dem
            # GM-Versand geprueft. Ein grosser konsolidierter Wire-Text darf
            # das Gesamtbudget nicht unterlaufen (Test 06).
            # E1-E3 (Auflagen 1-3, MAIN-ENTSCHEIDUNG I2-Nachzug GM-Weg): eine
            # tatsaechlich am GM-Transport konfigurierte Ausgabegrenze/Route
            # (duck-typed, analog `_route_for` fuer Persona-Treiber) ersetzt
            # die stillschweigende `output_bound_known=True`-Annahme -- ein
            # GM-Transport OHNE erkennbares Limit gilt jetzt wie ein
            # Hybrid-Treiber ohne Tokenparameter (Q07-Prinzip: unter hartem
            # `max_usd` wird die fehlende Grenze NICHT als 0/sicher behandelt).
            gm_output_limit = getattr(self.gm_transport, "output_limit_tokens", None)
            gm_route = getattr(self.gm_transport, "base_url", None)
            # ZR-LOCAL-TOKENHOST-L1: derselbe Marker wie in `submit()` --
            # dieser Gate-Check VOR dem Versand muss denselben Abrechnungs-
            # bezug sehen wie der direkt danach gebuchte Ledgereintrag, sonst
            # koennte ein lokaler GM-Transport (max_usd=0) hier an einem
            # Cloud-Default haengenbleiben, der nie zutraf.
            gm_dollar_billed = getattr(self.gm_transport, "is_dollar_billed", True)
            # COST-1-Fix (ZR-UPDATE-RESUME-REPARATUR 2026-11-23, 05 §B1):
            # `wire_text` allein ist NICHT der tatsaechlich gesendete Body --
            # `owui_client.py:say` sendet bei JEDEM Turn die GESAMTE bisher
            # angesammelte Konversation (`OWUIChat.history`) erneut; eine
            # konfigurierte KB loest zusaetzliches, dem Client unsichtbares
            # serverseitiges RAG aus. Beide duck-typed Groessenattribute
            # (analog `base_url`/`output_limit_tokens` oben) sind additiv/
            # optional (Default 0/False bei jedem Transport ohne diese
            # Attribute) -- kein Verhaltenswechsel fuer einen Double/Fake
            # ohne diese Properties.
            gm_history_chars = getattr(self.gm_transport, "wire_history_chars", 0)
            gm_kb_configured = getattr(self.gm_transport, "kb_configured", False)
            gm_reserved = reservation_for_wire_text(
                wire_text, output_limit_tokens=gm_output_limit,
                additional_wire_chars=gm_history_chars, kb_configured=gm_kb_configured,
            )
            self._check_gate(  # F3/Q06/Q07/Q03: GM-Body-Reservierung vor Versand.
                gm_reserved, output_bound_known=(gm_output_limit is not None), route=gm_route,
                dollar_billed=gm_dollar_billed,
            )
            result = self.submit(
                controller, leader, wire_text, ts,
                origin_persona_key=pk, origin_source=record.decision.origin_source,
                save_payload=save_payload, reserved_usd=gm_reserved,
                # OPTION2-CMD: der ROHE getippte Turn-Input (vor dem Embedding
                # in `wire_text`) -- wird durabel im sl_log abgelegt, damit die
                # Crash-Recovery exakt wie der Live-Pfad auf `!save` matcht.
                origin_raw_input=record.decision.text,
            )
            if pk == leader:
                self._consolidated_message_count = len(self.table.table_messages)
            turns_taken += 1
            debrief_text = result["content"]
            return None

        def poll_guests_and_consolidate() -> None:
            """F2 (K5, WEGKARTE §6 A3): Gaeste werden ueber denselben
            `ParticipantDriver`-Vertrag befragt wie beim Import -- ihre
            Antwort geht als private Tischnachricht (`post_table_message`)
            in den Tisch, NICHT direkt an die SL (nur der Leader sendet,
            `act()` konsolidiert vor dem naechsten Leader-Turn)."""
            for pk in [m for m in self.table.members if m != leader]:
                base_ctx = contexts_by_persona.get(pk, {})
                ctx = dict(base_ctx)
                ctx["table_view"] = store.persona_view(self.table, pk)
                # I2-Nachzug: derselbe reservierte+persistierte Requestweg
                # wie jede andere Rolle (Auflage 6), s. `_admitted_decision`.
                record = self._admitted_decision("guest_poll", controller, pk, ctx)
                self._check_gate(dollar_billed=getattr(self.gm_transport, "is_dollar_billed", True))
                text = (record.decision.text or "").strip()
                if text:
                    store.post_table_message(self.table, pk, text)

        # A1/D5 (WEGKARTE §8, Plan-Critic A1, Test 07): existiert fuer diesen
        # Tisch bereits ein offener Abschluss-Auftrag (`__plan.json` ohne
        # `__final.json` -- z.B. weil ein frueherer Prozess nach dem
        # GM-Abschlussturn, aber vor erfolgreicher Pflicht-Reflexion
        # abgebrochen ist), ist das KEIN normaler Spielzug mehr. Nur der
        # fehlende Abschlussschritt (idempotente Ernte + Reflexion +
        # Finalisierung) wird fortgesetzt -- OHNE GM-Replay/neuen
        # Spielzug (kein `TablePendingError` aus `store.submit_to_sl`).
        open_section_id = store.open_completion_order_for_table(self.lobby.run_dir, self.table.table_id)
        if open_section_id is not None:
            return finalize("", resume_section_id=open_section_id)

        # FIX1 (R4-Rundenabschluss, 01-PRODUCT-REVIEW.md "Ein verbliebener
        # Produktblocker: offene Korrektur vor dem naechsten Spielzug
        # dispatchen"): solange die Ernte unvollstaendig ist, pinnt
        # `store.complete_section` (s.o.) KEIN `__plan.json` -- der obige
        # Check sieht eine bereits NEU eroeffnete, aber noch nicht
        # vollstaendig verarbeitete Gruppenkorrekturrunde (`save_correction.
        # _group_rounds/<tisch>__<section>.open.json`) deshalb NICHT. Die
        # R12-AUTORECOVERY-Suche unten sieht nur den JUENGSTEN sl_log-
        # Eintrag und findet die Runde nach weiteren normalen Folgeturns
        # NIE wieder (belegter Duo-B-Fall: 33 normale Folgeturns nach der
        # durch eine Admission-/Wall-Clock-Pause unterbrochenen Korrektur).
        # Dieser bereits identitaets-/mitgliedergebundene Korrekturzustand
        # ist deshalb GENAUSO wenig ein normaler Spielzug wie ein gepinnter
        # Plan -- derselbe bereits bestehende, idempotente Resume-Zweig
        # (`finalize` -> `store.complete_section` -> dessen W48-
        # Nachforderpfad `save_correction.pursue_group_save_correction`)
        # wird hier VOR jedem weiteren Anker-/Import-/Spielzug erneut
        # erreicht -- kein `finalize("")` nur WEIL die Datei existiert:
        # `pursue_group_save_correction` prueft Marker-/Mitglieder-
        # Identitaet, Slot-Shape und Admissionsfenster unveraendert VOR
        # jedem Transport, bereits gueltig geerntete Mitglieder bleiben
        # dabei unangetastet (R12-W75/W76, s. dort).
        if save_correction.has_open_group_round(self.lobby.run_dir, self.table.table_id, section_id):
            return finalize("", resume_section_id=section_id)

        # NACHZUG r4 (01_REVIEW.md "FORGE nach dem Halt wieder in den
        # Abschluss fuehren"): der obige Markercheck sieht NUR eine Runde,
        # deren `.open.json`-Marker noch steht. Zwischen "vorherige Runde
        # durabel verarbeitet, Marker geloescht" und "naechste Rundennummer
        # ermittelt, neuer Marker geschrieben" liegt ein enges Fenster -- ein
        # dort unresolvbarer Zaehler (`CounterReadUnresolvedError`, s.
        # `save_correction._next_round_no`) haelt `pursue_group_save_
        # correction` kontrolliert, OHNE dass fuer DIESES Fenster irgendein
        # Marker mehr existiert. Ohne eigenen Nachweis wuerde ein Wiederein-
        # stieg in einem FRISCHEN Prozess (Neustart nach genau diesem Halt)
        # dieses Fenster NICHT erkennen und stattdessen einen unnoetigen,
        # falschen GM-/Story-Zug ausloesen, obwohl die eigentlich noch
        # ausstehende Korrektur (Mitgliedsrecord bleibt offen, Budget nicht
        # erschoepft) weiterhin durabel ansteht. `exhausted=False` erweitert
        # `has_unfinished_group_round` GENAU um dieses Fenster -- EXPLIZIT
        # nur den NICHT erschoepften Fall (ein bereits erschoepfter
        # Datensatz bleibt bewusst unberuehrt, s. Docstring dort: GENAU der
        # Kompat-/Best-effort-Weg der `test_savecompat_*`-Faelle darf nach
        # einer erfolgreichen Reparatur weiterhin ganz normal weiterspielen,
        # keine dauerhafte Sperre). Der bereits bestehende idempotente
        # `finalize -> complete_section -> pursue`-Weg greift danach erneut
        # und liest den -- inzwischen ggf. wieder lesbaren -- Zaehler
        # erneut, STATT ihn zu ignorieren.
        if save_correction.has_unfinished_group_round(
            self.lobby.run_dir, self.table.table_id, section_id, exhausted=False,
        ):
            return finalize("", resume_section_id=section_id)

        # Stage J, Lauf 3 (ZR-R8-LIVESYNC-PALIMPSEST-20261119-R1, Entry-
        # Recovery-Fix 20261120): drittes Entry-Gate, VOR jedem Anker-/
        # Import-/Spielzug -- ein terminaler, an die AKTUELLEN Tischmitglieder
        # gebundener Entry-HOLD mit adoptierbarem Kandidaten (s.
        # `save_correction.has_resumable_group_hold`) wird hier ueber denselben
        # idempotenten `finalize -> complete_section -> pursue`-Adopt-Vertrag
        # abgeschlossen, BEVOR ein frischer Einstieg (`ongoing_round == 0`,
        # also VOR dem Z.1420-Gate unten, das erst ab der zweiten
        # Schleifenrunde greift) einen unnoetigen GM-/Story-Zug ausloest.
        # Modellfrei: der HOLD-Member wird im else-Zweig von `pursue`
        # unveraendert immer geskippt (kein `begin_attempt`/Send). Member-
        # Bindung (`group_member_repair_keys`) verhindert, dass ein fremder
        # (nicht mehr am Tisch sitzender) Record dieses Gate ausloest.
        if save_correction.has_resumable_group_hold(
            self.lobby.run_dir, self.table.table_id, section_id,
            member_repair_keys=save_correction.group_member_repair_keys(self.table, section_id),
        ):
            return finalize("", resume_section_id=section_id)

        # R12-AUTORECOVERY (01_AUFTRAG_AUTORECOVERY.md, CASES AR02/AR03):
        # KEIN offener Abschluss-Auftrag (s.o.) heisst noch NICHT "kein
        # Abschluss faellig" -- das engste Crash-/Pause-Fenster liegt GENAU
        # dazwischen: die SL-Antwort ist bereits durabel im sl_log (inkl.
        # additivem Generations-Schnappschuss, s. `store.submit_to_sl`),
        # aber weder Marker-Pruefung noch Plan-Pinnung haben je stattgefunden
        # (Prozessabbruch ODER Admission-Gate-Pause direkt nach dem
        # GM-Request, noch VOR der naechsten Zeile im Normalpfad unten).
        # Ohne diesen Schritt wuerde die folgende Anker-/Import-/Turn-
        # Schleife JETZT einen NEUEN, unnoetigen GM-/Persona-Turn erzeugen,
        # obwohl die gueltige Antwort bereits vorliegt (Doppelspiel). Die
        # Suche selbst ist reines Lesen (kein privater Recoveryadapter, kein
        # manuelles `complete_section`-Seeding) -- `_section_completion_
        # recovery.find_recoverable_entry` liefert nur dann einen Treffer,
        # wenn die exakte, bereits bestehende `completion_marker_matches`-
        # Grammatik auf GENAU den `content` dieses Tisches/dieser Section
        # zutrifft UND ein frueh gebundener Generations-Schnappschuss
        # vorliegt -- sonst `None` (kontrollierter Stopp, AR05/AR06/AR11).
        def _request_binding_error(entry: dict) -> str | None:
            """AR3 (01_ORIGINALREQUEST_VERTRAG.md Teile A/B/C/D): POSITIVE
            Kopplung der gefundenen SL-Antwort an die konkrete ursprüngliche
            GM-Operation -- NICHT mehr über den zuletzt passenden Treffer
            von `find_durable_result` (das war AR2-F03: eine zweite, gleich
            lautende Antwort konnte einen fehlenden/fehlerhaften Original-
            record stillschweigend ersetzen), sondern über die VOR dem
            Transport reservierte `request_id` (`core/runtime.py:
            SectionRuntime.submit`), additiv im SELBEN sl_log-Write wie die
            Antwort selbst gebunden (`entry['gm_request_id']`, s. `store.
            submit_to_sl`). `request_ledger.load_request` ist ein bereits
            bestehender, unveraenderter oeffentlicher Leser (`request_ledger.py`
            bleibt komplett unangetastet).

            Teil B: fehlt die ID (Legacy-Eintrag aus der Zeit vor diesem
            additiven Feld, oder ein Aufrufer ohne R12-AUTORECOVERY-Bindung)
            -- unzureichend gebunden, HOLD, keine Migration/kein Ersatz durch
            eine andere (z.B. zuletzt reservierte) Antwort fuer dieselbe
            Identitaet. Ein zweiter, gleich lautender Record mit ANDERER ID
            (legitimer alter Fehlversuch/Duplikat) beeinflusst diese exakte
            ID-Bindung nicht -- kein pauschales Retry-Verbot.

            Teil D: ein bekannter Lese-/Einordnungsfehler des konkret
            gebundenen Requestdatensatzes (`request_ledger.
            IndeterminateRequestRecordError` -- z.B. fehlender
            `content_sha256`-Pflichtschluessel) wird eng abgefangen und als
            verstaendlicher HOLD zurueckgegeben, NICHT als ungefangener
            Traceback im Normaleinstieg und NICHT als catch-all fuer jeden
            Programmfehler.

            Danach GENAU die Original-Requestoperation pruefen: Identitaet
            (Rolle/Tisch/Section/Turn/Teilnehmer) MUSS zur `entry` passen
            (eine fremde `origin_persona_key`-Zuordnung o.ae. findet sonst
            trotzdem eine exakt gebundene ID -- die Identitaet muss UNABHAENGIG
            davon nochmal stimmen); kein terminaler `error`; Teil C: NUR
            `state == 'accounted'` traegt automatische Ernte -- `sent`
            (AR03-Vor-Ledger-Fenster) UND `received` (Kosten-/Latenzbuchung
            noch offen, `find_durable_result`s eigener Docstring fordert vor
            Weiterverwendung eine gesonderte Abschlussbehandlung, die dieser
            enge Auto-Recoveryauftrag NICHT leistet) HOLDen gleichermassen,
            ohne neue Buchung/Settlement/Refund. Teil A: der tatsaechlich
            gesendete Originalinput (`entry['leader_message']`, NIEMALS
            `entry['content']` -- das ist die SL-Antwort, kein Input) wird
            exakt als UTF-8 gehasht/gezaehlt und gegen `content_sha256`/
            `content_chars` DIESES Requestdatensatzes verglichen -- kein
            `strip()`, keine Normalisierung; eine echte leere Eingabe ist
            dabei ein normaler, positiver Vergleichsfall (kein Truthiness-
            Check). Zuletzt bleibt die bereits bestehende Antwortdrift-
            Pruefung (`result_text` vs. `entry['content']`) erhalten."""
            request_id = entry.get("gm_request_id")
            if request_id is None:
                return (
                    "Kein durabel gebundener Original-Requestbeleg (fehlende "
                    "'gm_request_id' -- Legacy-Eintrag aus der Zeit vor der additiven "
                    "Original-ID-Bindung oder Aufrufer ohne R12-AUTORECOVERY-Vertrag) -- "
                    "unzureichende Bindung, kontrollierter HOLD, keine Migration."
                )
            try:
                record = request_ledger.load_request(self.lobby.run_dir, request_id)
            except request_ledger.IndeterminateRequestRecordError as exc:
                return (
                    f"Der an diese Antwort gebundene Original-Requestdatensatz "
                    f"({request_id!r}) ist vorhanden, aber nicht eindeutig einordenbar "
                    f"({exc}) -- kontrollierter HOLD statt Behandlung als abwesend/"
                    "abgeschlossen oder ungefangener Fehler."
                )
            if record is None:
                return (
                    f"Der an diese Antwort gebundene Original-Requestdatensatz "
                    f"({request_id!r}) existiert nicht (mehr) -- kontrollierter HOLD, "
                    "kein Ersatz durch einen anderen, lediglich inhaltsgleichen Treffer."
                )
            expected_identity = (
                self.table.table_id, section_id, "gm_turn",
                entry.get("turn_idx"), entry.get("origin_persona_key"),
            )
            actual_identity = (
                record.get("table_id"), record.get("section_id"), record.get("role"),
                record.get("turn_idx"), record.get("participant"),
            )
            if actual_identity != expected_identity:
                return (
                    f"Original-Requestbeleg ({request_id!r}) gebunden, aber Rollen-/Tisch-/"
                    f"Section-/Turn-/Teilnehmerbezug stimmt nicht mit dieser Antwort "
                    f"ueberein (erwartet {expected_identity!r}, gefunden {actual_identity!r}) "
                    "-- kontrollierter HOLD."
                )
            if record.get("error") is not None:
                return (
                    f"Original-Requestbeleg ({request_id!r}) trug einen terminalen Fehler "
                    f"({record['error']!r}) trotz gebundener Antwort -- kontrollierter HOLD, "
                    "kein Vertrauen auf einen anderen, lediglich gleich lautenden Record."
                )
            if record.get("state") != "accounted":
                return (
                    f"Original-Requestbeleg ({request_id!r}) ist noch nicht vollstaendig "
                    f"verbucht (state={record.get('state')!r}, nicht 'accounted') -- "
                    "'empfangen' allein (sent/received) traegt in diesem engen "
                    "Auto-Recoveryauftrag keine automatische Ernte/Reflexion/Finalisierung; "
                    "kontrollierter HOLD, kein neues Settlement/Refund."
                )
            if record.get("result_text") != entry.get("content"):
                return (
                    "Der im sl_log persistierte Antworttext weicht vom durabel im "
                    "Requestledger gebundenen Original-Ergebnis ab (Antwortdrift nach "
                    "der Pause) -- kontrollierter HOLD, kein Vertrauen auf den "
                    "veraenderten Inhalt."
                )
            leader_message = entry.get("leader_message") or ""
            exact_hash = hashlib.sha256(leader_message.encode("utf-8")).hexdigest()
            if record.get("content_sha256") != exact_hash:
                return (
                    f"Original-Requestbeleg ({request_id!r}): der gebundene "
                    "'content_sha256' stimmt nicht mit dem exakten UTF-8-Hash des "
                    "tatsaechlich gesendeten 'leader_message' ueberein -- kontrollierter "
                    "HOLD vor jeder Zustandsaenderung (falscher Hash oder veraenderter "
                    "Wire-Text)."
                )
            if record.get("content_chars") != len(leader_message):
                return (
                    f"Original-Requestbeleg ({request_id!r}): die gebundene "
                    "'content_chars'-Zeichenlaenge stimmt nicht mit der tatsaechlichen "
                    "Laenge des gesendeten 'leader_message' ueberein -- kontrollierter "
                    "HOLD vor jeder Zustandsaenderung."
                )
            return None

        def _entry_matches(entry: dict) -> bool:
            """OPTION2-CMD (FIX-SPEC-OPTION2-CMD.md §3 + CRITIC-REPORT-CMD.md
            B1/M1): kommando-gestuetzte Crash-Recovery -- ein per `!save`
            abgeschlossener, aber unterbrochener Abschnitt wird GENAUSO
            wiederaufgenommen wie ein per Marker abgeschlossener. Delegiert an
            die modulweite, direkt getestete `save_command_entry_matches`
            (Leader-only-Gate + roher `origin_raw_input`) -- so treffen
            Live-Pfad, Recovery-Pfad und Tests DIESELBE Logik (kein
            Spiegel-Drift)."""
            return save_command_entry_matches(entry, self.table.leader, self.completion_fallback)

        def _legacy_entry_is_correction_side_channel(entry: dict) -> bool:
            """ZR3330-Save-Haertung: unterscheidet einen echten vor-R12-
            Legacy-Eintrag von einem per `save_correction.send_correction_
            turn` geschriebenen Korrektur-Seitenkanal-Eintrag -- beide
            tragen weder `section_id` noch `origin_raw_input`, s. `core.
            _section_completion_recovery.find_recoverable_entry`s injizierter
            Parameter gleichen Namens. Erster Filter: existiert fuer GENAU
            diese `section_id` bereits eine terminal gehaltene Korrekturakte
            (`save_correction.has_terminal_group_hold_record`)?

            ZR3330-Save-Haertung (`retry.unbound_after_hold`): dieser Tisch+Abschnitt-Filter allein
            bindet NICHT den konkreten Eintrag -- er ersetzt lediglich den
            Beleg fuer Tisch+Abschnitt, nicht den Beleg fuer GENAU DIESEN
            Eintrag. Ein voellig fremder, unabhaengig (z.B. direkt per
            `core.store.submit_to_sl`, OHNE `save_correction.send_
            correction_turn`) eingefuegter markertragender Eintrag ohne
            jede eigene Korrekturbindung wuerde sonst als der Seitenkanal-
            Eintrag EINER laengst (fuer eine ANDERE Generation/einen
            ANDEREN Versuch) gehaltenen Akte durchgehen, sobald irgendeine
            terminale Akte fuer diese Section existiert -- unabhaengig vom
            tatsaechlichen Inhalt dieses konkreten Eintrags.

            ZR3330-Save-Haertung: muss positiv an Person, Abschnitt und
            Vorgaengergeneration binden (`attack_s2_turnidx_
            enum`/`attack_s2_turnidx_directly_observable`/`attack_s2_
            person_borrow`/`attack_s2_person_borrow_e2e`). Die vorherige
            Fassung band an `bound_record.turn_idx == entry.
            turn_idx` UND `bound_record.result_text == entry.content` --
            BEIDE Werte sind spielerbeobachtbar, KEIN Geheimnis: `turn_idx`
            ist `len(table.sl_log)` zum Konstruktionszeitpunkt (`core.
            runtime.py:288`), zusaetzlich im Klartext NEBEN `content` im
            SELBEN sl_log-Eintrag ueber `store.persona_view` (jedes
            Mitglied) ausgegeben -- 21 Kandidaten reichten, kein Raten noetig
            (direkt ablesbar). Der Docstring behauptete faelschlich "die
            interne, nie angezeigte turn_idx-Generation" -- das ist auf
            Codeebene falsch, hier endgueltig richtiggestellt: `turn_idx`
            wird unten WEITERHIN gelesen, aber NUR noch als Teil der
            Request-IDENTITAET (gehoert der aufgeloeste Ledger-Record
            ueberhaupt zu DIESER Operation?), NIE als alleiniger
            Authentizitaetsanker.

            Zusaetzlich akzeptierte die Schleife JEDES aktuelle Mitglied mit
            einer EIGENEN terminalen HOLD-Akte als gleichwertigen Entsperr-
            Nachweis fuer die GESAMTE Section (`attack_s2_person_borrow`):
            Mitglied Bs eigene, voellig unabhaengig gehaltene Akte entsperrte
            Mitglied As kontrolliert gehaltenen Abschnitt, sobald IRGENDEIN
            Fremdeintrag zufaellig Bs (turn_idx, content)-Paar traf -- der
            Fremdeintrag selbst wurde nie gegen die Identitaet DES Mitglieds
            geprueft, dessen Record gerade passte.

            Die jetzige Bindung ruht auf vertrauenswuerdigem Serverzustand
            statt auf vom Fremdeintrag frei mitgebrachten, beobachtbaren
            Feldern (Vorbild: `save_correction._verify_legacy_provenance`,
            dieselbe Durable-Erfolgs-/Identitaetspruefung, hier NICHT per
            Parallel-Sonderlogik nachgebaut, sondern aus denselben bereits
            bestehenden Bausteinen zusammengesetzt):

              1. Ueber ALLE AKTUELL am Tisch sitzenden Mitglieder (`save_
                 correction.group_member_repair_keys` -- bindet Person,
                 ein fremder/abgegangener `char_id` zaehlt nicht) werden
                 NUR die mit einer terminalen HOLD-Akte (`STATE_HOLD`)
                 betrachtet.
              2. Fuer JEDE dieser Akten MUSS `last_request_id` auf einen
                 Ledger-Record aufloesen, der (a) DURABEL ERFOLGREICH ist
                 (`state in ("received", "accounted")` UND `error is None`
                 UND `result_text is not None` -- DIESELBE Erfolgsprobe wie
                 `request_ledger.find_durable_result`/`_verify_legacy_
                 provenance`s R12-W76-Zusatz; ein `finish_error`-Record
                 bucht `state="accounted"` TROTZ gesetztem `error` --
                 `state` allein, wie zuvor, reicht NICHT), (b) zu GENAU
                 dieser Operation gehoert (`table_id`/`section_id`/`role ==
                 save_correction.ROLE_GROUP`/`participant == table.leader`
                 -- der Leader ist beim Gruppenpfad IMMER der technische
                 Absender, s. `save_correction.pursue_group_save_
                 correction`s `send_correction_turn(..., participant=table.
                 leader, ...)`; die tatsaechlich BETROFFENE Figur bleibt
                 ueber den jeweiligen `repair_key`/`char_id` DIESER Akte
                 gebunden, NICHT ueber das Ledger-`participant`-Feld, das
                 fuer eine ganze Korrekturrunde geteilt wird). Eine Akte,
                 deren `last_request_id` fehlt/nicht aufloest/nicht zu
                 dieser Operation gehoert/nicht durabel erfolgreich ist,
                 macht die GESAMTE Zuordnung sofort unaufloesbar -- `False`
                 (zweimal ungebundenes Tor muss bei unaufloesbarer
                 Zuordnung halten). Eine fremde, selbst ungeprueft
                 ignorierte Akte darf NIE stillschweigend uebergangen werden,
                 nur weil eine ANDERE, aktuell gehaltene Akte zufaellig
                 passt.
              3. ALLE so aufgeloesten Akten MUESSEN auf EXAKT DENSELBEN
                 `last_request_id` zeigen (widerspruchsfrei -- derselbe
                 Ledger-Record traegt EINEN `turn_idx`/`result_text`, jede
                 Akte derselben Korrekturrunde teilt ihn sich bereits
                 legitim, s. `pursue_group_save_correction`: EIN `send_
                 correction_turn`-Aufruf pro Runde, `record_correction_
                 received` fuer ALLE Kandidaten dieser Runde mit demselben
                 `request_id`). Zeigen aktuell gehaltene Akten auf
                 VERSCHIEDENE Requests (z.B. Mitglied A aus einer eigenen,
                 frueheren Runde, Mitglied B aus einer voellig unabhaengigen
                 spaeteren Runde), ist die Zuordnung unaufloesbar/
                 widerspruechlich -- `False`, GENAU der Mitglied-Leihe-Fall.
              4. Erst DANN wird `turn_idx`/`result_text` dieses EINEN
                 Ledger-Records gegen `entry`s `turn_idx`/`content`
                 geprueft (Request-Identitaet, s.o.) -- UND zusaetzlich
                 `content_sha256`/`content_chars` gegen den exakten UTF-8-
                 Hash/die Laenge von `entry.get("leader_message")`
                 (derselbe Server-generierte, in `request_ledger.begin`
                 VOR dem Versand gebundene Anker wie in `_request_binding_
                 error` oben -- zusaetzliche Bindungsdimension, kein
                 Ersatz fuer Schritt 1-3).

            Keine neuen persistierten Felder -- `last_request_id`, `repair_
            key`/`char_id`, `turn_idx`/`result_text`/`content_sha256`/
            `content_chars`/`error`/`role`/`participant` existieren bereits
            alle durabel."""
            if entry.get("origin_raw_input") is not None:
                return False
            if not save_correction.has_terminal_group_hold_record(
                self.lobby.run_dir, self.table.table_id, section_id,
            ):
                return False
            content = entry.get("content")
            if not isinstance(content, str) or not content:
                return False
            entry_turn_idx = entry.get("turn_idx")
            entry_leader_message = entry.get("leader_message") or ""
            entry_leader_message_hash = hashlib.sha256(entry_leader_message.encode("utf-8")).hexdigest()
            held_bound_records: list[tuple[str, dict]] = []
            for repair_key in save_correction.group_member_repair_keys(self.table, section_id):
                held_record = save_correction.load_record(self.lobby.run_dir, repair_key)
                if held_record is None or held_record.get("state") != save_correction.STATE_HOLD:
                    continue
                bound_request_id = held_record.get("last_request_id")
                if not isinstance(bound_request_id, str) or not bound_request_id:
                    return False
                bound_record = request_ledger.load_request(self.lobby.run_dir, bound_request_id)
                if (
                    bound_record is None
                    or bound_record.get("table_id") != self.table.table_id
                    or bound_record.get("section_id") != section_id
                    or bound_record.get("role") != save_correction.ROLE_GROUP
                    or bound_record.get("participant") != self.table.leader
                    or bound_record.get("state") not in ("received", "accounted")
                    or bound_record.get("error") is not None
                    or bound_record.get("result_text") is None
                ):
                    return False
                held_bound_records.append((bound_request_id, bound_record))
            bound_request_ids = {rid for rid, _ in held_bound_records}
            if len(bound_request_ids) != 1:
                return False
            # ZR3330-Save-Haertung (`second_unbound`/`different_request`/`different_
            # origin`/`different_generation`/`bound_other_origin`/`bound_
            # other_generation`): fuer GENAU EIN aktuell gehaltenes Mitglied
            # bindet Inhalts-/Hash-Gleichheit ALLEIN nicht -- ein fremder
            # Zweiteintrag mit identischem Text/Hash, aber FEHLENDER/FALSCHER
            # `gm_request_id` darf dann NIE als derselbe bereits bekannte
            # Korrektur-Seitenkanal-Eintrag durchgehen (sonst uebernimmt die
            # Wiederaufnahme BLIND einen fremden/ungebundenen Log-Eintrag,
            # ohne jede zweite, unabhaengige Bestaetigung). Die ID ist dabei
            # ZUSAETZLICHER Zuordnungsschluessel, kein Ersatz -- selbst bei
            # exakt passender ID bleibt ein Widerspruch bei Absender
            # (`origin_persona_key`, beim Gruppenpfad IMMER der Leader) oder
            # urspruenglicher Generationserwartung (`expected_prev_ref_by_
            # member`, von `send_correction_turn` nie gesetzt) ein Fund.
            # Sobald ZWEI ODER MEHR tatsaechlich gehaltene Mitglieder
            # UNABHAENGIG voneinander (je ueber den eigenen, durabel
            # persistierten `repair_key`) auf GENAU DIESELBE, bereits oben
            # geprueft erfolgreiche Anfrage zeigen, ist die urspruengliche
            # Zuordnung bereits durch diese gegenseitige Bestaetigung
            # eindeutig rekonstruierbar ("Fuer echte
            # Altstaende ohne ID explizit belegen, wann die urspruengliche
            # Zuordnung eindeutig rekonstruierbar ist") -- eine ECHTE,
            # widerspruchsfreie gemeinsame Korrekturrunde (Regressionstest
            # `test_shared_group_round_with_two_consistently_held_members_
            # is_still_recognized_as_side_channel`) darf dadurch NICHT
            # zusaetzlich an das eigene `gm_request_id`-Feld GENAU DIESES
            # Log-Eintrags gebunden werden.
            # ZR3330-Save-Haertung (`r5_to_target_solo`/`target_to_target_
            # two_dup`): `require_entry_level_binding = len(held_bound_
            # records) < 2` bindet die Strenge an die blosse ANZAHL
            # gehaltener Akten -- die Zahl der gehaltenen Akten allein
            # unterscheidet diese Faelle nicht. Bei GENAU EINER gehaltenen
            # Akte (Solo-Tisch) war das
            # zu STRENG fuer einen ECHTEN Altstand OHNE jede ID (die
            # Akte selbst traegt zufaellig `held=1`, obwohl `entry` der
            # EINZIGE jemals geschriebene Beleg ist -- `r5_to_target_
            # solo`). Bei ZWEI gehaltenen Akten (Gruppentisch) war das
            # zu LAX fuer einen ID-losen ZUSATZeintrag, wenn das ORIGINAL
            # bereits GEBUNDEN im Log steht (`target_to_target_two_dup`).
            #
            # Der eigentliche Schluessel (binde an das
            # KONKRETE Ereignis): existiert IRGENDWO SONST im Log (nicht
            # `entry` selbst, das als JUENGSTER Eintrag gepflegt wird, s.
            # `_section_completion_recovery.find_recoverable_entry`) bereits
            # ein Eintrag, der `gm_request_id == bound_request_id` traegt --
            # ein bereits GEBUNDENES Original? Dann ist `entry` entweder
            # GENAU dieses Original selbst (dann greift die exakte
            # Gleichheitspruefung unten ohnehin direkt) ODER ein SPAETERER,
            # zusaetzlicher Log-Eintrag NEBEN einem bereits gebundenen
            # Original -- und ein solcher Zusatzeintrag darf NIEMALS ueber
            # eine lose Akzeptanz (ID fehlt/None) durchgehen, unabhaengig
            # von der Mitgliederzahl. Existiert dagegen KEIN anderer
            # Log-Eintrag mit dieser ID (echter Altstand, dessen gesamter
            # Log nie eine ID gebunden hat), ist `entry` der einzige
            # jemals geschriebene Beleg fuer diese Anfrage -- ein fehlendes
            # `gm_request_id` (None) ist dann KEIN Widerspruch, sondern
            # genau die erwartete Form eines echten, vor der ID-Bindung
            # liegenden Altstands (fuer echte Altstaende
            # ohne ID ... wann die urspruengliche Zuordnung eindeutig
            # rekonstruierbar ist). Eine WIDERSPRECHENDE Fremd-ID (weder
            # `None` noch `bound_request_id`) bleibt in BEIDEN Faellen ein
            # Fund -- diese Lockerung betrifft ausschliesslich den
            # fehlenden (`None`) Fall.
            for bound_request_id, bound_record in held_bound_records:
                if not (
                    bound_record.get("turn_idx") == entry_turn_idx
                    and bound_record.get("result_text") == content
                    and bound_record.get("content_sha256") == entry_leader_message_hash
                    and bound_record.get("content_chars") == len(entry_leader_message)
                ):
                    continue
                # Absender- und Generations-Zuordnung sind UNABHAENGIG von der
                # Mitgliederzahl verpflichtend: ein Zweiteintrag mit fremder
                # Urheberschaft (`origin_persona_key` != Leader) oder einer von
                # `send_correction_turn` nie gesetzten Generationserwartung
                # (`expected_prev_ref_by_member` != None) ist IMMER ein Fund und
                # darf nie BLIND als bekannter Seitenkanal-Eintrag uebernommen
                # werden -- auch nicht bei zwei gegenseitig bestaetigenden
                # Mitgliedern.
                if not (
                    entry.get("origin_persona_key") == self.table.leader
                    and entry.get("expected_prev_ref_by_member") is None
                ):
                    continue
                original_already_bound_elsewhere = any(
                    other is not entry and other.get("gm_request_id") == bound_request_id
                    for other in self.table.sl_log
                )
                if original_already_bound_elsewhere:
                    if entry.get("gm_request_id") != bound_request_id:
                        continue
                else:
                    if entry.get("gm_request_id") not in (None, bound_request_id):
                        continue
                    # ZR3330-Save-Haertung (`r5_solo_dup`/`r5_two_dup`): bis
                    # hierher ist bekannt, dass KEIN Log-Eintrag irgendwo im
                    # Log bereits literal an `bound_request_id` gebunden ist
                    # (sonst griffe der `if`-Zweig oben) -- ein fehlendes
                    # `gm_request_id` wurde daraus bisher auf GENAU EIN
                    # Ereignis geschlossen. Eine gemeinsame Anfrage kann aber
                    # mehrere Akten haben: die interne Schnittstelle kann
                    # NEBEN dem echten Original eine ZWEITE, ebenfalls ID-lose
                    # Logposition mit identischer Anfrage/Antwort/Turnnummer
                    # ergaenzen, OHNE Akte oder Ledger direkt zu aendern.
                    # Zwei identische ID-lose Logpositionen sind dennoch ZWEI
                    # Vorkommen -- fuer die VOLLSTAENDIGE bestehende
                    # Belegkette wird deshalb gezaehlt, wie viele Eintraege im
                    # Log ueberhaupt als "dasselbe Ereignis" infrage kommen
                    # (gleiche Turnnummer/Inhalt/Leader-Botschaft, `gm_
                    # request_id` kompatibel mit `None`/`bound_request_id`).
                    # Nur bei GENAU EINEM solchen Kandidaten ist die
                    # urspruengliche Zuordnung eindeutig rekonstruierbar --
                    # bei Mehrdeutigkeit haelt dieser Fund, OHNE echte
                    # Altbestaende (solo/two, bei denen wirklich nur EIN
                    # Logeintrag je existiert) zu beeintraechtigen.
                    idless_candidates = [
                        other for other in self.table.sl_log
                        if other.get("gm_request_id") in (None, bound_request_id)
                        and other.get("turn_idx") == entry_turn_idx
                        and other.get("content") == content
                        and (other.get("leader_message") or "") == entry_leader_message
                    ]
                    if len(idless_candidates) != 1:
                        continue
                return True
            return False

        recoverable, hold_reason = _section_completion_recovery.find_recoverable_entry(
            self.table.sl_log, section_id, self.table.table_id, self.marker,
            completion_marker_matches, request_binding_error=_request_binding_error,
            entry_matches=_entry_matches,
            legacy_entry_is_correction_side_channel=_legacy_entry_is_correction_side_channel,
        )
        # ZR3330 Fix A (00_AUFTRAG.md A, 01_PRUEFUNG.md A): ein gefundener
        # Recovery-Kandidat, dessen `content` eine kanonische Protokoll-
        # Verweigerung traegt (derselbe injizierte `save_guard_rejection_
        # detector`, s. `finalize`s identisches Vorrang-Gate oben), darf NIE
        # als wiederaufnehmbarer Abschluss gelten -- unabhaengig davon, ob er
        # zusaetzlich einen Abschlussmarker oder einen bindbaren Save-Export
        # traegt (GENAU der Bruch: beim Neuladen wuerde `find_recoverable_
        # entry` diesen Eintrag sonst erneut als Kandidaten liefern und
        # `finalize` unten OHNE jeden neuen Turn/Eingabe aufrufen -- die
        # Runde haengt dauerhaft in der Ablehnung fest, 0 Eingaben/0 SL-
        # Aufrufe). Als `(None, None)` behandelt faellt der Aufruf exakt in
        # den normalen Spielweg darunter durch (Leader-Anker bereits gesetzt
        # -> direkt in die Turn-Schleife, akzeptiert frische Eingaben/ein
        # neues gueltiges `!save`). Kein Log-Eingriff, kein Rueckgriff auf
        # aeltere Abschluesse, keine Uebernahme der abgelehnten Antwort --
        # ein ECHTER (nicht abgelehnter) Recovery-Kandidat bleibt davon
        # unberuehrt und wird weiterhin unveraendert geerntet.
        if (
            recoverable is not None and self.save_guard_rejection_detector is not None
            and self.save_guard_rejection_detector(recoverable.get("content") or "")
        ):
            recoverable = None
        # ZR3330 (00_AUFTRAG.md, direkter Pfad): GENAU dasselbe Muster wie
        # Fix A direkt oberhalb (`save_guard_rejection_detector`) -- ohne
        # diesen Haken wuerde ein beim ERSTEN Versuch bereits ueber
        # `finalize`s `validate_lineage`-Gate (s. dort) kontrolliert
        # angehaltener, aber weiterhin im sl_log gebundener Kandidat bei
        # JEDEM Neuladen erneut als "recoverable" gefunden und erneut an
        # `finalize` gereicht -- derselbe fremde Block wuerde identisch
        # wieder angehalten, aber NIE 0 Eingaben/0 SL-Aufrufe fuer eine
        # echte neue Spieleingabe freigeben (dieselbe Dauerschleifen-Gefahr
        # wie bei Fix A). Als `(None, None)` behandelt faellt der Aufruf in
        # den normalen Spielweg darunter durch -- die Turn-Schleife
        # akzeptiert dann frische Eingaben/ein neues gueltiges `!save`.
        if recoverable is not None:
            lineage_check = getattr(self.harvest_validator, "validate_lineage", None)
            if lineage_check is not None:
                _recoverable_cid_to_pk = self.table.chrononaut_id_to_persona()
                _recoverable_harvested = self.harvest_extractor(
                    recoverable.get("content") or "", _recoverable_cid_to_pk,
                )
                for _pk, _blk in _recoverable_harvested.items():
                    _own_current = store.load_current_save(
                        self.lobby.run_dir, _pk, self.persona_state_store, states_dir,
                    )
                    _own_state_reliable = True
                    if _own_current is None:
                        # ZR3330-Vorgaenger r2: s. finalize-Stelle oben --
                        # bekannter, gerade unlesbarer Stand bleibt kein
                        # Erstzustand, der fremde Block darf nicht recoverable
                        # bleiben.
                        try:
                            _own_current = store.load_current_save_or_raise(
                                self.lobby.run_dir, _pk, self.persona_state_store, states_dir,
                            )
                        except store.CurrentSaveUnavailableError:
                            _own_state_reliable = False
                    if not lineage_check(_blk, _own_current, own_state_reliable=_own_state_reliable):
                        recoverable = None
                        break
        if recoverable is not None:
            # ZR3330-Save-Haertung: GENAU dasselbe Muster wie der `validate_lineage`-
            # Block direkt oberhalb -- ein durabel gebundener, marker-
            # tragender Kandidat, dessen Inhalt eine fuer DIESE Section
            # bereits terminal gehaltene Korrektur (`structural_cap_
            # overflow_silent_trace_loss`/`unjustified_semantic_drift`)
            # UNVERAENDERT wiederholt, darf NICHT bei JEDEM Neuladen erneut
            # als "recoverable" an `finalize` gereicht werden -- sonst haengt
            # die Runde dauerhaft in derselben Ablehnung fest (0 neue
            # Eingaben/0 SL-Aufrufe fuer einen echten neuen Versuch, selbst
            # wenn der naechste `!save` einen tatsaechlich sauberen Entwurf
            # traegt -- der kaeme nie zum Zug). Als `(None, None)`-aequivalent
            # (recoverable=None) faellt der Aufruf in den normalen Spielweg
            # durch, die Turn-Schleife akzeptiert dann frische Eingaben.
            recurrence_check = getattr(self.harvest_validator, "validate_not_recurring_rejected_hold", None)
            if recurrence_check is not None:
                _recoverable_cid_to_pk = self.table.chrononaut_id_to_persona()
                _recoverable_harvested = self.harvest_extractor(
                    recoverable.get("content") or "", _recoverable_cid_to_pk,
                )
                for _pk, _blk in _recoverable_harvested.items():
                    _char_id = self.table.chrononaut_ids.get(_pk)
                    if _char_id is None:
                        continue
                    if not recurrence_check(
                        _blk, run_dir=self.lobby.run_dir, table_id=self.table.table_id,
                        section_id=section_id, char_id=_char_id,
                    ):
                        recoverable = None
                        break
        if hold_reason is not None:
            self._status_fn(f"Speicherabschluss HOLD: {hold_reason}")
            self._emit("section_completion_rejected", ts, payload={"section_id": section_id, "reason": hold_reason})
            completion = store.CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[], reason=hold_reason,
            )
            return SectionOutcome(completion=completion, harvested={}, debrief_text="")
        if recoverable is not None:
            self._status_fn("Speicherabschluss wird fortgesetzt (bereits empfangene Antwort) ...")
            try:
                # F3: dieselbe Schranke wie der Normalpfad ("vor Publish/
                # Reflexion") -- ein aktiver STOP/Budget-Block verhindert die
                # automatische Ernte genauso wie einen neuen Turn (AR04); bei
                # sauberer Pause und spaeter frischer Autorisierung greift
                # dieser Zweig dann beim naechsten Aufruf erneut.
                self._check_gate(dollar_billed=getattr(self.gm_transport, "is_dollar_billed", True))
            except _GateBlocked as e:
                return blocked_outcome(e.reason, recovery_pause=isinstance(e, _RecoveryPause))
            return finalize(
                recoverable["content"], resume_section_id=section_id,
                prev_ref_override=recoverable.get("expected_prev_ref_by_member"),
            )

        try:
            # Leader-Anker -- nur, wenn dieser Tisch (Resume, A8) noch keinen
            # Anker-Turn hat.
            if not self._leader_anchored:
                pre_send_outcome = act(leader, contexts_by_persona[leader], attach_import_save=True)
                if pre_send_outcome is not None:
                    return pre_send_outcome
                self._check_gate(dollar_billed=getattr(self.gm_transport, "is_dollar_billed", True))  # F3: vor Publish/Reflexion.
                if completion_hit(debrief_text):
                    return finalize(debrief_text)

            # Gaeste einzeln (Import) -- nur die, die noch nicht importiert haben.
            for pk in [m for m in self.table.members if m != leader]:
                if pk in self._guests_imported:
                    continue
                act(pk, contexts_by_persona[pk], attach_import_save=True)
                self._check_gate(dollar_billed=getattr(self.gm_transport, "is_dollar_billed", True))  # F3: vor Publish/Reflexion.
                if completion_hit(debrief_text):
                    return finalize(debrief_text)

            # Weitere echte Spiel-/Abspracheturns, bis Marker/Admission-Block/max_turns.
            debrief_ctx = contexts_by_persona.get(f"{leader}__debrief", contexts_by_persona[leader])
            ongoing_round = 0
            while turns_taken < max_turns:
                # FIX2 (R4-Duo-Anschluss, 02-FRESH-MAIN-AUFTRAG.md "Reparatur 2:
                # unerledigte Abschlussarbeit dauerhaft erkennen"): Nach dem
                # ERSTEN, nicht abschliessenden Zug dieser Schleife (ongoing_
                # round > 0) NICHT in wiederholte reine Story-/Persona-Zuege
                # weiterlaufen, wenn fuer diese Section eine ERSCHOEPFTE,
                # unerledigte Gruppenkorrektur vorliegt (Marker via
                # `_clear_open_round` geloescht, Mitglieds-Datensaetze aber
                # `validating`/`attempts_used=MAX`, kein Plan/Final). Der erste
                # Zug (sowie Anker/Import/ein etwaiger Compat-/Resume-Ladeweg
                # oben) hatte seine Chance, den Abschnitt regulaer bzw. ueber die
                # Recovery abzuschliessen -- tat er das nicht, ist jeder weitere
                # Zug nur Erzaehlung: GENAU der belegte Duo-B-Defekt (14
                # unnoetige GM-Zuege nach zwei erfolglosen Korrekturen), den der
                # markerbasierte Check oben nach der Budgeterschoepfung nicht
                # mehr sieht. Statt weiterzuerzaehlen den idempotenten,
                # fortsetzbaren Abschluss-/Recoveryzweig fuehren (bei weiterhin
                # ungueltigem/erschoepftem Stand ein ehrliches HOLD ohne weiteren
                # GM-Story-Transport). BEWUSST erst ab dem zweiten Durchlauf,
                # damit der legitime erste Abschluss-/Compat-/Folgespielzug
                # (z.B. `test_savecompat_*`) NICHT vorzeitig geblockt wird.
                #
                # Stage J (ZR-R8-LIVESYNC-PALIMPSEST-20261119-R1, Re-Entry-Fix
                # 20261120, s. `run/ledger.md` Stage J Nachtrag "PRAEZISE
                # URSACHE"): `has_unfinished_group_round` sieht NUR die drei
                # OFFENEN Zwischenzustaende (`_OPEN_GROUP_CORRECTION_STATES`)
                # -- ein TERMINALER Entry-HOLD-Record mit einem jetzt
                # adoptierbaren `best_candidate_block` (s. `save_correction.
                # has_resumable_group_hold`) wurde dadurch NIE erneut in
                # `pursue_group_save_correction` getragen, obwohl der
                # bestehende Adopt-Vertrag (`resume_hold_via_structural_
                # best_effort`/`resume_hold_via_transport_error_best_effort`)
                # ihn adoptieren wuerde. `has_resumable_group_hold` ist rein
                # lesend (kein Mutation) -- ein unerfuellbarer terminaler
                # HOLD bleibt weiterhin gesperrt (liefert `False`, kein
                # Re-Entry).
                if ongoing_round > 0 and (
                    save_correction.has_unfinished_group_round(
                        self.lobby.run_dir, self.table.table_id, section_id
                    )
                    or save_correction.has_resumable_group_hold(
                        self.lobby.run_dir, self.table.table_id, section_id,
                        member_repair_keys=save_correction.group_member_repair_keys(self.table, section_id),
                    )
                ):
                    return finalize("", resume_section_id=section_id)
                if ongoing_round > 0:
                    poll_guests_and_consolidate()
                pre_send_outcome = act(leader, debrief_ctx)
                if pre_send_outcome is not None:
                    return pre_send_outcome
                self._check_gate(dollar_billed=getattr(self.gm_transport, "is_dollar_billed", True))  # F3: vor Publish/Reflexion.
                if completion_hit(debrief_text):
                    return finalize(debrief_text)
                ongoing_round += 1
        except _GateBlocked as e:
            # REC-1-Nachzug (RECOVERY_REVIEW R1): verifiziert -- dieser
            # bereits bestehende Catch fuer JEDEN `_GateBlocked` faengt
            # automatisch auch `_RecoveryPause` (Subklasse, s. dort), weil
            # `act()`/`poll_guests_and_consolidate()` (beide rufen
            # `_admitted_decision`/`submit` innerhalb DIESES `try` auf, s.
            # Z.1814/1880/1881) jede Pause ausschliesslich ueber diese
            # Exception signalisieren. `blocked_outcome` liefert eine
            # normale `SectionOutcome` zurueck (`success=False`, bereits
            # geerntete Saves/States/`debrief_text` bleiben erhalten, kein
            # Statewrite wird zurueckgenommen) -- kontrollierte Pause,
            # fortsetzbar beim naechsten Aufruf, KEIN harter Abbruch.
            return blocked_outcome(e.reason, recovery_pause=isinstance(e, _RecoveryPause))

        completion = store.CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                f"max_turns ({max_turns}) erreicht ohne Abschluss-Marker — Szene bleibt "
                f"offen (kein Fixture-Abbruch, laeuft ggf. in einer Folgesitzung weiter)."
            ),
        )
        self._emit("section_completion_rejected", ts, payload={"section_id": section_id, "reason": completion.reason})
        return SectionOutcome(completion=completion, harvested={}, debrief_text=debrief_text)
