#!/usr/bin/env python3
"""
mmo_sim/ui/tui.py — Terminalansicht (M3, 01 §3 M3, 11 §2/§4/§8).

Einfaches, robustes Menue + Eingabeschleife: kein Browser fuers Spielen.
`input_fn`/`print_fn` sind injizierbar — dieselbe Klasse wird sowohl fuer den
echten interaktiven Betrieb (stdin/stdout) als auch fuer geskriptete
Parity-/Bedien-Tests (A16, 04 §5 "Human-/Lab-Paritaet") verwendet.

Deckt aus 11 §2 den geführten Einstieg (Fortsetzen-Karte / neue Figur /
Import / lokale Runde / Einstellungen) UND behandelt Ctrl-C/EOF als
kontrollierte Pause statt Absturz (A11/A16).

P2-Fertigstellung (I3, REVIEW-P2.md §I3):
- `l`/`c`/`s` sind jetzt ECHTE Wege statt "Unbekannte Auswahl" (Test 05).
- `i` liest einen angebotenen DATEIPFAD tatsaechlich von der Platte statt
  ihn als rohen JSON-Text zu parsen (Test 06).
- `e` exportiert zusaetzlich in eine eigenstaendige Datei (Review: "besitzt
  keinen verbundenen Dateiexport").
- `l` (lokale Runde) verwendet — sofern Laufumgebung + SL-Anbindung
  konfiguriert sind — GENAU `core.app_service.run_play_session`, denselben
  Call-Pfad wie `lab/runner.LabRunner.run_section` (I1/A4). Ohne
  konfigurierte Laufumgebung/SL-Anbindung (Offline-Default) gibt `l` eine
  EHRLICHE Statusmeldung aus (kein Stub, der Erfolg vortaeuscht) — das ist
  bewusst KEINE kuenstliche Scope-Reduktion, sondern der reale Zustand ohne
  Live-Setup (03 §7)."""
from __future__ import annotations

import datetime
import errno
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..core import population_backup
from ..core import table_admission
from ..core.creation_service import ReplyResult, run_admitted_creation_dialog
from ..domain.zeitriss import catalog, import_export, onboarding
from ..domain.zeitriss import creation_service as creation_grants
from ..domain.zeitriss import saves as zeitriss_saves
from ..domain.zeitriss.policy import (
    COMPLETION_MARKER,
    ZeitrissHarvestValidator,
    ZeitrissImportValidator,
    ZeitrissTableSizePolicy,
    build_harvest_conflict_detector,
    build_save_command_completion_fallback,
    is_save_command,
    is_saveguard_rejection,
)
from . import rendering
from . import sheet_view


def _tui_early_gate_dollar_billed() -> bool:
    """ZR-LOCAL-TOKENHOST-N1-05 (B1): `dollar_billed`-Signal fuer das
    SCHMALE, routenneutrale Erschaffungs-Vorabgate (laeuft VOR jeder
    GM-Transportkonstruktion -- ein Aufrufer darf `gm_transport_factory`
    bewusst NICHT antasten, solange die Admission nicht frei ist). Liest
    denselben Provider-Resolver (`setup.resolve_model_provider`), den auch
    `mmo_sim/adapters/factories.py:default_gm_transport_factory` fuer die
    tatsaechliche Transportinstanz nutzt, OHNE selbst einen Transport zu
    bauen. 'hold'/Importfehler fallen auf das sichere Altverhalten `True`
    zurueck -- der eigentliche Hold wird beim naechsten echten Transportbau
    sichtbar. Die MASSGEBLICHE, instanzgebundene Pruefung bleibt unveraendert
    unmittelbar vor jedem GM-Versand in `core.creation_service.run_admitted_
    creation_dialog` (`getattr(gm_transport, 'is_dollar_billed', True)`)."""
    try:
        import sys as _sys
        repo_root = Path(__file__).resolve().parents[2]
        scripts_dir = str(repo_root / "scripts")
        if scripts_dir not in _sys.path:
            _sys.path.insert(0, scripts_dir)
        import setup as _setup_module
        provider, _profile, _hold_reason = _setup_module.resolve_model_provider()
    except Exception:
        return True
    return provider != "local"


#: R4-MEHRSPIELER (ZR-N2R-ANSCHLUSS-20261019-R4): kleine, fixe Terminal-
#: Bedienungsnotiz, die JEDEM Persona-Systemkontext vorangestellt wird (s.
#: `TuiSession._own_system_context`). Grund (live belegt): Personas spawnen
#: pro Zug zustandslos und sehen zwar den vollen Abschnitts-`sl_log`, aber die
#: Terminal-Kommando-Konvention ist KEIN Spielleitungs-/Weltwissen -- die SL
#: kann/soll sie nicht lehren. Das einzige App-wirksame Kommando, das der
#: Spieler aktiv absetzen MUSS (und das die SL nur unzuverlaessig/narrativ
#: ancued), ist `!save`/`!speichern` am HQ-Abschnittsende. `!bogen` u.ae. sind
#: reine Ingame-Ansichtsbefehle (kein App-Trigger) und gehoeren bewusst NICHT
#: hierher. Bewusst minimal gehalten -- alles Spielerische lernt die Persona
#: organisch ueber SL + Spielverlauf.
_TERMINAL_COMMAND_NOTE = (
    "[TERMINAL-BEDIENUNG - Client, nicht Spielwelt]\n"
    "Du spielst ueber einen Terminal-Client. Es gibt genau EIN Client-Kommando, das "
    "die Spielleitung NICHT kennt und das der Tisch-Leader aktiv absetzen muss: das "
    "Speicherkommando am HQ-Abschnittsende. Wenn du die Leader-Rolle hast, am HQ bist "
    "und die Spielleitung signalisiert, dass der Abschnitt bzw. die Mission "
    "abgeschlossen ist, dann besteht deine GESAMTE Antwort fuer diesen einen Zug "
    "AUSSCHLIESSLICH aus der Zeichenfolge !save (oder !speichern) als ALLEINIGE "
    "Nachricht - exakt diese eine Zeile, NICHTS davor, NICHTS danach: keine "
    "Begruendung, keine Anfuehrungszeichen, kein Fliesstext, keine Rolle, nur dieses "
    "eine Wort. Das speichert und beendet den Abschnitt. Ausserhalb des HQ ist es "
    "nicht noetig; dort lehnt die Spielleitung es ohnehin korrekt ab."
)


@dataclass
class ResumeCard:
    community_id: str | None
    participant_id: str | None
    chrononaut_id: str | None
    last_valid_save_summary: str | None
    open_section_id: str | None = None
    # G03/P04 (General-Befund 'P04_OPEN_CREATION_NOT_OFFERED'): eine real
    # begonnene, noch nicht abgeschlossene Erschaffung ist ein EIGENER
    # fortsetzbarer Zustand -- getrennt von `open_section_id` (offener
    # SPIELabschnitt) und von einem bereits ABGESCHLOSSENEN Save.
    pending_creation: bool = False
    # G03/UX12: ein bekannter, aber GERADE nicht lesbarer autoritativer
    # Current -- Aufrufer MUESSEN dies als Stop-Grund behandeln, nicht als
    # "kein Stand" (das waere ein stiller Rueckfall auf den evtl. veralteten
    # Onboarding-Stand).
    authority_unresolved: bool = False
    # LOAD-1-Fix (05 §B4/B5, 06 §D4): rein lesend erkannter offener
    # Kompatibilitaetsumschlag (`_find_latest_pending_compat_export`,
    # KEIN `_apply_pending_compat_load`-Aufruf) -- die Karte ZEIGT einen
    # vorhandenen Reparaturbedarf an, LOEST ihn aber nicht mehr selbst aus.
    pending_compat_load: bool = False


@dataclass
class _OpenKiTableCandidate:
    """L2 (BUDGET_FLOW_REVIEW.md R2-BF-4): EIN nummerierbarer Eintrag der
    lesend ermittelten offenen KI-Tisch-/Sectionbindungen (s.
    `TuiSession._open_ki_table_resume_candidates`) -- `member_names` traegt
    verstaendliche Figurennamen (`ResumeCard.last_valid_save_summary`),
    NICHT interne `pk`s; mehrere Mitglieder am selben `open_section_id`
    teilen sich GENAU EINEN Eintrag."""

    open_section_id: str
    chrononaut_id: str
    member_names: list[str]
    member_pks: list[str]


def _boot_has_resume(resume: "ResumeCard | None") -> bool:
    """ZR-VOLLENDUNG-OHNE-LAN-NACHZUG-20261107-R4 (U1): EINE Stelle fuer die
    'gibt es eine bediente Fortsetzen-Karte?'-Entscheidung -- `render_boot_menu`
    (Anzeige) UND `run()` (Nummerndispatch) teilen sie, damit die sichtbare
    Nummernliste und die Nummern->Aktion-Abbildung NIE auseinanderlaufen."""
    return resume is not None and bool(resume.community_id or resume.chrononaut_id)


def boot_menu_entries(has_resume: bool, host_capable: bool) -> list[tuple[str, str]]:
    """ZR-VOLLENDUNG-OHNE-LAN-NACHZUG-20261107-R4 (U1, GENERAL-REVIEW F1):
    DIE geordnete Wahrheitsquelle der sichtbaren Hauptmenue-Eintraege als
    `(choice_key, label)`-Liste in Anzeigereihenfolge. `render_boot_menu`
    nummeriert sie (1..n), `run()` baut exakt dieselbe Liste und bildet eine
    getippte Nummer auf denselben `choice_key` ab, den auch der Wortalias
    benutzt. Dadurch hat JEDE sichtbare Nummer garantiert dieselbe reale,
    rollengerechte Aktion wie ihr Wort/Buchstabe -- kein zweiter Dispatchpfad,
    keine Nummer ohne Handler, keine Nummer/Anzeige-Drift. Reine Anzeige-/
    Reihenfolgenquelle, keine neue Autoritaet."""
    entries: list[tuple[str, str]] = []
    if has_resume:
        entries.append(("fortsetzen", "Fortsetzen"))
    if host_capable:
        entries.append(("spielen", "Spielen (Runde zusammenstellen / Meine KI-Spielgemeinschaft)"))
    else:
        entries.append((
            "spielen",
            "Spielen -- als Gast NICHT verfuegbar (Solo/KI-Verwaltung sind Hostaktionen); "
            "zum Mitspielen die Tisch-Option waehlen",
        ))
    entries.append(("charaktere", "Charaktere (waehlen/erschaffen, importieren, exportieren)"))
    entries.append(("tisch", "Tisch suchen / anfragen (bei einem anderen Host mitspielen)"))
    entries.append(("registrieren", "Neue lokale Person registrieren (eigene Figur, eigene ID)"))
    entries.append(("einstellungen", "Einstellungen"))
    entries.append(("beenden", "Beenden"))
    return entries


def render_boot_menu(
    resume: ResumeCard | None, *, host_capable: bool = True,
    table_status_lines: list[str] | None = None,
    participant_id: str | None = None,
) -> str:
    """11 §2: 'Bei vorhandenen Daten zuerst eine verstaendliche Fortsetzen-
    Karte zeigen ... Darunter alternative Wege.'

    ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2, Gate-Punkt
    "Entry/Boot"): `host_capable` (keyword-only, Default `True` -- JEDER
    bestehende Aufrufer mit nur `resume` bleibt bytegleich) zeigt im
    Gastmodus (`host_capable=False`) EINE zusaetzliche Statuszeile. Reine
    Anzeige, kein Verhalten -- die eigentliche Durchsetzung liegt in
    `TuiSession._require_host`. `table_status_lines` (additiv, Default
    `None` -- JEDER bestehende Aufrufer ohne dieses Keyword bleibt
    bytegleich) zeigt Modus + roster/requests der eigenen Tische (s.
    `TuiSession._own_table_status_lines`, reine Anzeige derselben
    `table_admission`-Records wie 'tisch-status <table_key>').

    ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U1 "Kopf-/Statuszeile
    VOR dem Hauptmenue, auch ohne Resume-Karte"): `participant_id`
    (keyword-only, Default `None` -- JEDER bestehende Aufrufer ohne dieses
    Keyword bleibt bytegleich, da KEINE neue Zeile ohne diesen Wert
    erscheint) zeigt EINE zusaetzliche, immer lesbare Statuszeile
    (Name/ID, Rolle, eigene Figur oder "noch keine Figur", Tisch oder
    "kein Tisch") VOR dem Hauptmenue -- unabhaengig davon, ob `resume`
    `None` ist (eine brandneue Person ohne jeden Stand sieht so trotzdem
    sofort ihre eigene ID/Rolle, nicht nur Schweigen bis zur ersten
    Fortsetzen-Karte). Reine Anzeige aus bereits vorhandenen Werten
    (`resume.chrononaut_id`, `host_capable`, `table_status_lines`) -- kein
    neues Auth-/Discovery-Protokoll, keine neue Autoritaet.

    G01-Fix (ZEITRISS Terminal UX-1 Wiederanlauf, REVIEW.md §G01, UX01/UX03):
    zeigt NUR MEHR die EINE KISS-Zielhierarchie (Fortsetzen/Spielen/
    Charaktere/Einstellungen/Beenden) -- NICHT mehr gleichzeitig den
    vollstaendigen alten Einzelbuchstaben-Hotkeybaum ('Kompatibilitaets-
    Hotkeys'-Block). 02 §A ausdruecklich: 'Alte TUI-Hotkeys ... als
    dokumentierte Kompatibilitaetsaliase erhalten' -- ABER 'rechtfertigen
    keine dauerhaft doppelte Normalansicht'. Die alten Einzelbuchstaben
    (n/i/e/g/l/c/b/s/x, s. `run()`) bleiben strukturell UNVERAENDERT
    dispatchbar (reine Anzeigenaenderung hier, `run()` liest weiterhin
    dieselben Buchstaben) -- sie sind jetzt echte UNSICHTBARE
    Kompatibilitaetsaliase statt einer zweiten sichtbaren Normalansicht.
    `test_ux1_kiss_menu.py:test_old_single_letter_hotkeys_still_work_unchanged`
    belegt das weiterhin funktionierende, nur nicht mehr beworbene 'x'."""
    # R2 (C-M2, UX11, Korrekturzyklus 1): nicht mehr exklusiv an
    # `community_id` gaten -- der weitaus haeufigere Einstiegspfad ([n]
    # Figur erschaffen -> solo spielen) erzeugt NIE eine Community und
    # blieb dadurch von "Fortsetzen" dauerhaft ausgeschlossen, obwohl eine
    # echte Figur-Save vorhanden ist (`_cmd_local_round([])` prueft intern
    # ohnehin die richtige Autoritaet fuer beide Faelle).
    has_resume = _boot_has_resume(resume)
    # R8-Nachzug (01_NACHZUG.md R8-4, PRODUKTFOCUS-LINUX-MINT.md "Spieler
    # oeffnet ZEITRISS bzw. das Terminalspiel"): der Spieler-Boottitel
    # benennt jetzt das Produkt, nicht den internen Entwicklerbegriff
    # "MMO-Sim" (interne Modulpfade/Tests unter diesem Namen bleiben
    # unveraendert).
    lines = ["ZEITRISS — Terminalspiel", ""]
    if participant_id is not None:
        own_chrono = resume.chrononaut_id if resume is not None else None
        if not host_capable:
            rolle = "Gast"
        elif own_chrono:
            rolle = "mitspielender Host"
        else:
            rolle = "figurfreier Betreiber"
        figur = own_chrono or "noch keine Figur"
        tisch = "siehe 'Eigene Tische' unten" if table_status_lines else "kein Tisch"
        lines.append(f"Du: {participant_id} (Rolle: {rolle}) -- Figur: {figur} -- Tisch: {tisch}")
        lines.append("")
    if not host_capable:
        lines.append(
            "Gastmodus: nur eigene Figur verwalten, Tische suchen/anfragen, spielen nach "
            "Annahme (keine Hostaktionen: anbieten/Solo/Persona-Einladung/accept/reject/"
            "remove/start)."
        )
        lines.append("")
    if table_status_lines:
        lines.append("Eigene Tische:")
        lines.extend(table_status_lines)
        lines.append("")
    lines.append("Hauptmenue:")
    # ZR-VOLLENDUNG-OHNE-LAN-NACHZUG-20261107-R4 (U1, GENERAL-REVIEW F1):
    # sichtbare, rollengerechte NUMMERN aus der EINEN geordneten Quelle
    # `boot_menu_entries` -- `run()` bildet exakt dieselbe Reihenfolge auf
    # dieselben `choice_key`s ab (Nummer == Wortalias == reale Aktion). Der
    # Wort-/Buchstabenalias bleibt in Klammern sichtbar (Expertenkomfort,
    # "Textbefehle duerfen zusaetzlich bleiben"), ist aber nicht mehr die
    # einzige Bedienung. Die Fortsetzen-Detailzeile haengt unveraendert am
    # Fortsetzen-Eintrag.
    for idx, (key, label) in enumerate(boot_menu_entries(has_resume, host_capable), start=1):
        lines.append(f"  {idx}) {label}  [{key}]")
        if key == "fortsetzen" and resume is not None:
            stand = resume.last_valid_save_summary or "kein gueltiger Stand"
            offen = f" (Abschnitt {resume.open_section_id} unterbrochen)" if resume.open_section_id else ""
            chrono_display = resume.chrononaut_id if resume.chrononaut_id else "kein eigener Chrononaut"
            # R2-Folgefix: `community_id` kann jetzt (Solo-Figur ohne Community)
            # real `None` sein -- kein literales "None" in der Anzeige (UX22).
            community_display = resume.community_id if resume.community_id else "keine Community"
            lines.append(f"     Fortsetzen: {community_display} · {resume.participant_id} · {chrono_display} — {stand}{offen}")
            # LOAD-1-Fix (05 §B4/B5, 06 §D4): rein lesender Hinweis -- diese
            # Anzeige LOEST die Reparatur nicht aus (das tut erst ein
            # bewusster Spielzug oder der Ladepunkt im Charakter-Untermenue,
            # s. `_resolve_active_save`s `apply_compat_load`-Default). Kein
            # Stacktrace, kein interner Pfad, nur der naechste bedienbare
            # Schritt.
            # BF-5-Fix (BUDGET_FLOW_REVIEW.md BF-4/BF-5): "Export" stand hier
            # bisher faelschlich als Reparaturweg -- `_cmd_export` liest
            # direkt ueber `load_current_save_or_raise` und nutzt
            # `_resolve_active_save` NICHT (s. dort), ist also kein
            # erreichbarer Reparaturweg fuer diesen Hinweis.
            if resume.pending_compat_load:
                lines.append(
                    "     Hinweis: ein gesicherter Kompatibilitaetsstand wartet auf Uebernahme "
                    "(wird erst bei einem bewussten Spielzug oder ueber '[charaktere]' -> Laden/"
                    "Kontext aufbauen geprueft, nicht durch dieses Ansehen)."
                )
    # WP-P2-B: zusaetzlicher, bewusst UNNUMMERIERTER Eintrag (analog '?'/
    # '/stand' unten) -- zeigt den letzten gespeicherten Charakterbogen rein
    # lokal, kein GM-/Backend-Zugriff, verbraucht keine Nummer aus
    # `boot_menu_entries` (die bleibt dadurch fuer JEDEN bestehenden
    # Aufrufer/Test byteidentisch).
    lines.append("  (bogen)  Bogen anzeigen – letzter Speicherstand  [bogen / !bogen]")
    lines.append("  (Nummer waehlen -- oder Wort/Buchstabe in Klammern.")
    lines.append("   '?' oder /hilfe an jeder Eingabe zeigt Kontexthilfe, kein Zugverbrauch)")
    return "\n".join(lines)


def _stop_notice_personal_lines(io: "TuiSession", pid: str) -> list[str]:
    """R7-Nachzug A1 (01_NACHZUG.md A1, GENERAL-REVIEW.md §3, 02_ABNAHME.md
    §A "Persoenlicher Gastkanal"/"Figur/Stand"/"Naechster Schritt"):
    personalisierte Zusatzzeilen NACH der gemeinsamen, fuer JEDEN Empfaenger
    objektiv identischen Kernzeile (dieselbe Zeile fuer Betreiber UND jeden
    betroffenen Gast, s. Aufrufer -- `test_r6_g03_guest_stop_channel_
    notice_2026_11_07.py` bleibt dadurch unveraendert gueltig). NUR hier,
    NICHT in der Kernzeile, wird je Empfaenger unterschieden.

    Nutzt DIESELBE Resume-Autoritaet/Formel wie `_print_section_completion_
    card` (`io._build_resume_card(participant_id=pid)`, KEIN zweiter Save-/
    Rollenlesepfad, KEIN erfundener Stand fuer einen figurfreien Betreiber/
    Zuschauer -- `has_character`/die figurfreie Zeile sind wortgleich zu
    `_print_section_completion_card`s eigener Formel, dieselbe Quelle, kein
    abweichender zweiter Text fuer dieselbe Bedingung). `participant_is_
    host_capable` ist ebenfalls dieselbe bereits bewiesene Formel wie dort."""
    card = io._build_resume_card(participant_id=pid)
    has_character = card is not None and card.chrononaut_id is not None
    if has_character:
        stand_line = (
            "Dein eigener zuletzt gueltiger Spielstand bleibt erhalten "
            f"({card.last_valid_save_summary or card.chrononaut_id})."
        )
    else:
        stand_line = "Keine eigene Figur -- kein persoenlicher Spielstand."
    participant_is_host_capable = pid == io.participant_id and io._host_capable
    if participant_is_host_capable:
        next_step_line = (
            "Naechster moeglicher Schritt: zurueck ins Hauptmenue -- von dort aus ein neues "
            "Angebot/Tisch oder Solo-Fortsetzen (eigener Stand)."
        )
    else:
        next_step_line = (
            "Naechster moeglicher Schritt: Tisch suchen/beitreten (neue zulaessige Anfrage) "
            "oder einfach zum Hauptmenue zurueck."
        )
    return [stand_line, next_step_line]


class EndOfInput(Exception):
    """Signalisiert EOF/Pipeline-Ende — vom Aufrufer als kontrollierte Pause
    zu behandeln (A11/A16: kein Absturz bei Skript-/Pipe-Eingabe).

    N3 (GENERAL-REVIEW.md, "wahrer Stop-/Endstatus"): `reason` ist ein
    schmaler, optionaler Seitenkanal (Default `None` -- JEDER bestehende
    Aufrufer, der `EndOfInput()` ohne Argument wirft/faengt, bleibt
    bytegleich). Nur der bestaetigte endgueltige Verwurf (s.
    `_HumanDriver.decide()`s '/abbrechen'-Zweig, `decided == "stopped"`)
    setzt `reason="confirmed_discard"`, damit der oberste Fangpunkt in
    `run()` ihn ZUTREFFEND von echtem EOF/einer Pause unterscheiden kann,
    statt ihn pauschal als "sicher pausiert" zu melden -- kein neuer
    Reconnect-/Pausekomfort, nur eine ehrlichere Meldung desselben
    bereits gefallenen Entscheids."""

    def __init__(self, reason: str | None = None) -> None:
        super().__init__()
        self.reason = reason


class _ActiveSaveUnresolved(Exception):
    """I4-Nachzug (Vertrag §3 A/B, R1b): interne Signalisierung innerhalb
    `_cmd_local_round`, dass `_resolve_active_save` fuer einen Teilnehmer
    (Leader ODER Gast) einen bekannten, gerade nicht lesbaren Current-Save
    meldet -- der Aufrufer MUSS den Spielstart kontrolliert ablehnen statt
    stillschweigend den alten Onboarding-Stand an die SL zu senden."""


class GuestCapabilityError(Exception):
    """ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2): wird
    von `TuiSession._require_host` geworfen, wenn eine Hostaktion im
    Gastmodus (`host_capable=False`) versucht wird -- dieselbe redigierte,
    ruhige Textform wie `_opaque_boundary_error` (kein Stack-/Pfadleak),
    aber eine KAPAZITAETS-/ROLLENGRENZE, keine Transportstoerung. `run()`
    faengt dies zentral neben `EndOfInput` ab (ALLE Aliase/Hotkeys/
    Dispatch-Eintraege teilen denselben Fangpunkt, kein Zweiteinstieg)."""


class _SetupStepBack(Exception):
    """R4 U1-Teil-B (01_NACHZUG.md U1 Punkt 4 'im tatsaechlichen Aufbau
    Schritt fuer Schritt zurueckkehren, noch nicht bestaetigte Auswahl
    erhalten'): interne Signalisierung INNERHALB des gefuehrten
    Rundenaufbaus (`_cmd_local_round_setup` + die `_local_round_select_*`/
    `_local_round_confirm_figure`/`_local_round_show_summary`-Teilstufen),
    dass die aktuelle Teilstufe per `/zurueck` verlassen wurde. Davon
    UNTERSCHIEDEN: `/abbrechen`/`/pause`/EOF beenden weiterhin den
    GESAMTEN Aufbau (Rueckgabe `None`/`False` wie bisher, s. jeweilige
    Steuerzeilenbehandlung); eine ungueltige Eingabe bleibt im Schritt und
    fragt erneut (kein Abbruch, keine Ausnahme). Nur von den Teilstufen
    dieser gefuehrten Einrichtung geworfen/gefangen -- kein genereller
    Kontrollfluss anderswo in dieser Datei."""


def _human_fresh_attempt_key(participant_id: str) -> str:
    """r2-Nacharbeit (02_NACHARBEITSAUFTRAG.md §1): Schluessel fuer
    `onboarding.bind_attempt`, EINER pro Mensch -- bindet die Generation
    seiner bewusst neuen Zusatzerschaffungen, GETRENNT von der eigentlichen
    `onboarding__<participant_id>.json`-Datei der ERSTEN/normalen
    Erschaffung (die bleibt unveraendert, s. `_cmd_new_or_switch_
    character`)."""
    return f"human-fresh-create::{participant_id}"


def _human_fresh_onboarding_key(participant_id: str, generation: int) -> str:
    """r2-Nacharbeit: eigene, von der menschlichen Hauptkennung GETRENNTE
    Onboarding-/Requestledger-Buchhaltungskennung fuer EINEN bewusst neuen
    Zusatzerschaffungsversuch -- analog zu `domain.zeitriss.community_
    creation._additional_onboarding_key` auf der Persona-Seite. NUR fuer
    Onboarding-Scratch/Requestledger-Buchung -- Katalog/Current/Persona-
    State bleiben IMMER an der realen `participant_id`-Identitaet
    gebunden."""
    return f"{participant_id}__fresh_gen{generation}"


def _fresh_start_invite_attempt_key(participant_id: str, persona_key: str) -> str:
    """r2-Nacharbeit (02_NACHARBEITSAUFTRAG.md §2): Schluessel fuer
    `onboarding.bind_attempt`, EINER pro (einladender Mensch, eingeladene
    Persona)-Paarung -- bindet die Generation EINER Frischstart-
    Einladungsgelegenheit GETRENNT vom best-effort `invitation_decisions.
    jsonl`-Auditlog (`lobby_service.append_offer_log_record`, `OSError`
    dort bewusst verschluckt) und von `catalog.list_for_participant`s
    Kataloganzahl."""
    return f"fresh-start-invite::{participant_id}::{persona_key}"


def _table_guest_offer_path(run_dir: str | Path, table_key: str, guest_id: str) -> Path:
    """R3-Nachzug (F1 §1, 02_NACHZUG.md §A, independent-r2-review.md F1):
    schmaler, domain-freier Sidecar NEBEN `table_admission.py` (dieses
    Modul selbst bleibt per Vertrag ZEITRISS-feldnamenfrei, s. dessen
    Moduldocstring) -- transportiert GENAU die vom Gast selbst gewaehlte
    Figur/Fassung (`chrononaut_id`+`save`) EINER konkreten Anfrage, bis der
    Host sie nach ausdruecklicher Annahme uebernimmt (`_cmd_table_accept`).
    Liegt unter `run_dir` (derselbe ohnehin fuer die Admission GETEILTE
    Ablage, KEIN Zugriff auf Host-Onboarding/-Katalog)."""
    safe_table = table_key.replace("/", "_")
    safe_guest = guest_id.replace("/", "_")
    d = Path(run_dir) / "table_guest_offers"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{safe_table}__{safe_guest}.json"


def _write_table_guest_offer(
    run_dir: str | Path, table_key: str, guest_id: str, *, chrononaut_id: str, save: dict,
) -> None:
    from ..core.admission import _atomic_write_json

    _atomic_write_json(
        _table_guest_offer_path(run_dir, table_key, guest_id),
        {"table_key": table_key, "guest_id": guest_id, "chrononaut_id": chrononaut_id, "save": save},
    )


def _read_table_guest_offer(run_dir: str | Path, table_key: str, guest_id: str) -> dict | None:
    p = _table_guest_offer_path(run_dir, table_key, guest_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _clear_table_guest_offer(run_dir: str | Path, table_key: str, guest_id: str) -> None:
    p = _table_guest_offer_path(run_dir, table_key, guest_id)
    try:
        p.unlink()
    except OSError:
        pass


class NonInteractiveImportError(ValueError):
    """F-PROCESS-GAP (ZR-N2-LIVEBUNDLE-FRESH-20261018-R1, DELIVERABLE 5):
    `import_save_for_participant_noninteractive` deckt bewusst NUR den
    EINEN Fall ab, den ein frischer Hybrid-2+3-Lauf tatsaechlich braucht
    (allererster Import, keine bekannte Char-ID, keine aktive Bindung,
    kein Konflikt) -- jeder andere Fall (Konflikt/Sperre/Mehrdeutigkeit)
    bricht HIER laut ab, statt ihn zu raten/automatisch aufzuloesen."""


@dataclass
class ParticipantSaveIntakeOutcome:
    """R4-Nachzug (02_NACHZUG.md §A, Briefing A Punkt 1, Generalbefund
    F1/F5): rohes Ergebnis von `_decide_participant_save_intake` -- jeder
    Aufrufer entscheidet SELBST, wie er eine nicht-`register_new`-
    Entscheidung behandelt (ehrlich lokal anzeigen wie `_cmd_table_accept`,
    oder werfend wie der bestehende `import_save_for_participant_
    noninteractive`-Wrapper)."""
    action: str  # "register_new" | "noop_identical" | "parked" | "adopt_incoming" | "keep_existing"
    reason: str
    char_id: str | None = None
    block: dict | None = None
    tolerated: bool = False
    conflict_choice_available: bool = False


def _decide_participant_save_intake(
    *, catalog_dir: Path, onboarding_dir: Path, run_dir: Path | None, participant_id: str,
    raw_save_text: str, states_dir: Path | None = None, schema_path: Path | None = None,
    explicit_choice: str | None = None,
) -> ParticipantSaveIntakeOutcome:
    """R4-Nachzug (02_NACHZUG.md §A, Briefing A Punkt 1, Generalbefund
    F1/F5 "Annahme umgeht Importvertrag"): GEMEINSAME, REIN LESENDE
    Entscheidungs-Op fuer EINEN Teilnehmer, extrahiert aus `_cmd_import`s
    automatischem (nicht-interaktivem) Entscheidungsteil -- dieselben
    Produktfunktionen in DERSELBEN Reihenfolge wie dort:
    `import_export.preview_import_tolerant` -> Konfliktbasis (wie
    `_resolve_active_save`: zuerst der real veroeffentlichte Current-Save
    via `core_store.load_current_save_or_raise`, dann der
    Onboarding-Slot, zuletzt der getrennte `catalog.load_figure_save`-
    Figurenspeicher) -> Fremdzuordnungscheck `catalog.find_registration`
    (R2-Nachzug F5, NACH der Konfliktbasis -- `known_char_ids` kann durch
    die Konfliktbasis zusaetzlich ergaenzt worden sein, exakt wie bei
    `_cmd_import`) -> Aktivbindungs-/Abschlussauftragscheck
    (`core_store.chrononaut_active_binding`/`chrononaut_open_completion_
    order`) -> `import_export.resolve_import`. KEINE zweite
    Importregelimplementierung -- nur EIN gemeinsamer Entscheidungspunkt
    fuer beide Aufrufer unten. `states_dir`/`schema_path` sind additiv/
    optional (fehlen beide, bleibt die Konfliktbasis wie zuvor rein
    Onboarding-/Katalog-basiert -- `import_save_for_participant_
    noninteractive` deckt per Vertrag ohnehin nur frische Teilnehmer ohne
    jede Baseline ab und laesst sie daher weg).

    Deckt die OHNE Rueckfrage automatisch erreichbaren Entscheidungen ab
    (`register_new`/`noop_identical`/`parked`) UND, genau wie
    `import_export.resolve_import`, die beiden ausdruecklich GETROFFENEN
    Konfliktwahlen fuer Fall 3 (bekannte Char-ID, abweichender Stand, `11
    §5`): `explicit_choice="adopt_incoming"`/`"keep_existing"` wird 1:1 an
    `resolve_import` durchgereicht (exakt wie `_cmd_import`). Ohne
    `explicit_choice` bleibt Fall 3 automatisch `parked` -- kein
    automatisches Hochleveln/Mischen, kein Raten einer Wahl, die ein Mensch
    sonst treffen wuerde. Ein gerade NICHT lesbarer, aber bekannter
    Current (`core_store.CurrentSaveUnavailableError`, wie bei
    `_cmd_import`s `baseline_unresolved`) liefert ebenfalls `"parked"`
    (kontrolliert gehalten, keine Entscheidung auf Basis einer
    moeglicherweise veralteten Fassung).

    R5-Nachzug (Briefing A Punkt 1, Generalbefund F5 "bewusste Uebernahme
    am Host-Annahmeweg unerreichbar"): `ParticipantSaveIntakeOutcome.
    conflict_choice_available` markiert GENAU den Fall-3-Unterfall
    (aufloesbar durch 'a'/'k') unter den `parked`-Ergebnissen -- die
    beiden NICHT-waehlbaren `parked`-Gruende oben (Fremdzuordnung,
    `CurrentSaveUnavailableError`) geben bereits VOR `resolve_import`
    zurueck und tragen daher (Dataclass-Default) `False`. KEINE zweite
    Importregel -- dieselbe Fall-3-Bedingung wie `_cmd_import` (tui.py
    3303), nur hier am Outcome gespeichert statt lokal verbraucht.

    SCHREIBT NICHTS (R4-Generalnachschaerfung, Briefing A Nachtrag
    "keine wirksame halbe Aufnahme"): bewusst von
    `_write_participant_save_intake` GETRENNT, damit ein Aufrufer, der
    eine aeussere Zustandsmutation (z.B. `table_admission.accept_request`s
    Roster-Buchung) an eine ERFOLGREICHE Figurenuebernahme koppeln muss,
    diese Entscheidung VORHER read-only treffen kann -- eine geparkte
    Figur darf so NIE zu einer bereits wirksamen aeusseren Mutation ohne
    tatsaechlich uebernommene Figur fuehren (`_cmd_table_accept` nutzt
    genau das: Entscheidung VOR `accept_request`, Schreiben NACH
    `accept_request`, s. dort)."""
    preview = import_export.preview_import_tolerant(raw_save_text)
    incoming_block = preview.canonical_block if preview.canonical_block is not None else json.loads(raw_save_text)
    known_char_ids = {e.chrononaut_id for e in catalog.list_for_participant(catalog_dir, participant_id)}
    # Konfliktbasis wie `_cmd_import`s `_resolve_active_save`: zuerst der
    # real veroeffentlichte Stand, NUR wenn dafuer (noch) keine Version
    # existiert faellt dies auf den reinen Onboarding-Stand zurueck.
    onboarding_state = onboarding.peek(onboarding_dir, participant_id)
    baseline_block = onboarding_state.final_save if onboarding_state is not None else None
    if run_dir is not None and states_dir is not None and schema_path is not None:
        from ..core.persona_state import PersonaStateStore
        from ..core import store as core_store
        ps_store = PersonaStateStore(schema_path=schema_path)
        try:
            current = core_store.load_current_save_or_raise(run_dir, participant_id, ps_store, states_dir=states_dir)
        except core_store.CurrentSaveUnavailableError:
            return ParticipantSaveIntakeOutcome(
                action="parked", char_id=preview.char_id,
                reason=(
                    "der aktuell veroeffentlichte Spielstand ist gerade nicht lesbar -- keine "
                    "Konfliktentscheidung ohne geklaerte Autoritaet (kein Write)."
                ),
            )
        if current is not None:
            baseline_block = current
    existing_block_for_char_id = None
    if baseline_block is not None:
        baseline_char_id = zeitriss_saves.block_char_id(baseline_block)
        if baseline_char_id is not None:
            known_char_ids.add(baseline_char_id)
            if baseline_char_id == preview.char_id:
                existing_block_for_char_id = baseline_block
    if existing_block_for_char_id is None and preview.char_id in known_char_ids:
        existing_block_for_char_id = catalog.load_figure_save(catalog_dir, participant_id, preview.char_id)
    # R2-Nachzug (F5 §2, independent-r1-review.md F5): Fremdzuordnungs-
    # Konflikt VOR jedem Write -- identischer Check wie `_cmd_import`,
    # NACH der obigen Konfliktbasis (dieselbe Reihenfolge).
    #
    # R7-Nachzug (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R7, 01_NACHZUG.md
    # §1, STOP-EVIDENCE.md §3): der Check darf NICHT mehr an
    # `preview.char_id not in known_char_ids` haengen. Ein normaler privater
    # Gastimport kann dieselbe Char-ID ueber den GEMEINSAMEN Current bereits
    # als "bekannt" erscheinen lassen (oben :385-391 ergaenzt
    # `baseline_char_id` in `known_char_ids`); eine im HOSTKATALOG bereits
    # einem ANDEREN Teilnehmer zugeordnete, gerade inaktive Figur bliebe sonst
    # ungeprueft und wuerde ueber den R6-`noop_identical`-Hostprojektions-Write
    # (s. `_cmd_table_accept` :5319-5332) unzulaessig zusaetzlich fuer den Gast
    # registriert. Die Autoritaetsentscheidung ist `catalog.find_registration`
    # ueber ALLE Teilnehmer (der Katalogwriter prueft nur die eigene
    # Teilnehmerdatei) -- sie bleibt fremd, solange der Treffer einem anderen
    # `participant_id` gehoert. Eine tatsaechlich EIGENE Registrierung
    # (participant_id == self) ist kein Fremdkonflikt und laeuft wie bisher
    # weiter (bekannte eigene Figur, A20-Identisch-Retry). Der konfliktfreie
    # Erstimport VOR der ersten Admission schreibt in den GETRENNTEN privaten
    # Gastkatalog; im Hostkatalog ist die ID dort noch nicht vergeben
    # (find_registration == None) und bleibt daher unberuehrt.
    if preview.char_id is not None:
        foreign_entry = catalog.find_registration(catalog_dir, preview.char_id)
        if foreign_entry is not None and foreign_entry.participant_id != participant_id:
            return ParticipantSaveIntakeOutcome(
                action="parked", char_id=preview.char_id,
                reason=(
                    f"char_id={preview.char_id} ist bereits einem anderen Teilnehmer "
                    f"({foreign_entry.participant_id!r}) zugeordnet -- Fremdzuordnungs-"
                    "Konflikt, auch ohne aktiven Tischlock und auch wenn der gemeinsame "
                    "Gast-Current dieselbe Char-ID bereits als bekannt fuehrt (kein Write)."
                ),
            )
    active_binding = False
    open_completion_order = False
    if run_dir is not None and preview.char_id is not None:
        from ..core import store as core_store
        active_binding = core_store.chrononaut_active_binding(run_dir, preview.char_id)
        open_completion_order = core_store.chrononaut_open_completion_order(run_dir, preview.char_id)
    decision = import_export.resolve_import(
        incoming_block, known_char_ids=known_char_ids,
        existing_block_for_char_id=existing_block_for_char_id,
        active_binding=active_binding, open_completion_order=open_completion_order,
        explicit_choice=explicit_choice,
    )
    if decision.action in ("register_new", "adopt_incoming"):
        return ParticipantSaveIntakeOutcome(
            action=decision.action, reason=decision.reason, char_id=preview.char_id,
            block=decision.block, tolerated=preview.tolerated,
        )
    if decision.action == "keep_existing":
        return ParticipantSaveIntakeOutcome(
            action="keep_existing", reason=decision.reason, char_id=preview.char_id,
            block=decision.block,
        )
    if decision.action == "parked":
        conflict_choice_available = (
            explicit_choice is None
            and preview.char_id in known_char_ids
            and existing_block_for_char_id is not None
            and existing_block_for_char_id != incoming_block
        )
        return ParticipantSaveIntakeOutcome(
            action="parked", reason=decision.reason, char_id=preview.char_id,
            conflict_choice_available=conflict_choice_available,
        )
    if decision.action == "noop_identical":
        # R6 B (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R6, 01_NACHZUG.md §B,
        # STOP-EVIDENCE.md §3): der autoritative Save steht bereits identisch
        # im gemeinsamen Current -- fuer die blosse Importentscheidung ein
        # No-op. Damit die Annahme spaeter aber eine VOLLSTAENDIG aufloesbare
        # HOSTAUFNAHME herstellen kann (die im echten Launcher getrennten
        # Host-Onboarding-/Katalogwurzeln fehlen bei einem Erstimport VOR der
        # ersten Admission noch, s. `_cmd_table_accept`), fuehren wir hier den
        # identischen Block (== `existing_block_for_char_id` == incoming) UND
        # das `tolerated`-Flag mit. Das bleibt eine reine Lese-/Entscheidungs-
        # Op (SCHREIBT NICHTS) -- der eigentliche Hostprojektions-Write erfolgt
        # weiterhin nur ueber `_write_participant_save_intake` NACH dem Roster-
        # Accept und OHNE zweite Current-Version/Fortschrittswirkung.
        return ParticipantSaveIntakeOutcome(
            action="noop_identical", reason=decision.reason, char_id=preview.char_id,
            block=existing_block_for_char_id, tolerated=preview.tolerated,
        )
    return ParticipantSaveIntakeOutcome(action=decision.action, reason=decision.reason, char_id=preview.char_id)


def _write_participant_save_intake(
    outcome: ParticipantSaveIntakeOutcome, *, catalog_dir: Path, onboarding_dir: Path,
    participant_id: str, harvest_validator: ZeitrissHarvestValidator,
) -> None:
    """R4-Nachzug (Briefing A Nachtrag): fuehrt die tatsaechlichen Writes
    fuer eine BEREITS getroffene `"register_new"`-Entscheidung aus
    (Katalog-Figursave + Onboarding-Slot + Katalogregistrierung) --
    GETRENNT von `_decide_participant_save_intake` aufrufbar, damit ein
    Aufrufer seine eigene aeussere Mutation (Roster-Accept) ZWISCHEN
    Entscheidung und Schreiben platzieren kann.

    R5-Nachzug (Briefing A Punkt 2, bewusste Konfliktwahl F5): zusaetzlich
    gueltig fuer `"adopt_incoming"` -- GENAU DIESELBEN Writes wie
    `"register_new"`, nur mit dem ausdruecklich gewaehlten `outcome.block`
    (= incoming block, von `_decide_participant_save_intake` bereits so
    gesetzt) als aktiver Kopie. `"keep_existing"` schreibt NICHTS: B
    behaelt bewusst die bereits bei ihm REGISTRIERTE Fassung (dieselben
    Bytes stehen laut `11 §5`/`resolve_import` bereits unveraendert in
    `catalog`/`onboarding` -- kein erneutes Schreiben identischer Bytes,
    keine erneute Harvest-Validierung einer schon einmal gueltig
    gespeicherten Fassung). Jeder andere `outcome.action`-Wert ist ein
    Aufrufer-Fehler (interner Vertrag, kein Nutzerpfad)."""
    if outcome.action == "keep_existing":
        return
    # R6 B (01_NACHZUG.md §B, STOP-EVIDENCE.md §3): `noop_identical` fuehrt
    # GENAU DIESELBEN Host-Projektions-Writes aus wie `register_new`/
    # `adopt_incoming` (Katalog-Figursave + Host-Onboarding-Slot +
    # Katalogregistrierung). Das ist KEIN zweiter Current/Fortschritt (dieser
    # Write publiziert den Current ohnehin NICHT -- das bleibt dem Aufrufer
    # vorbehalten, der ihn fuer `noop_identical` bewusst auslaesst, weil der
    # Current bereits identisch vorliegt). Der Block ist der identische,
    # bereits akzeptierte Save (von `_decide_participant_save_intake` gesetzt).
    if outcome.action not in ("register_new", "adopt_incoming", "noop_identical"):
        raise ValueError(
            f"_write_participant_save_intake erwartet action in "
            f"('register_new', 'adopt_incoming', 'keep_existing', 'noop_identical'), "
            f"bekommen: {outcome.action!r} -- Aufrufer-Fehler, kein Nutzerpfad."
        )
    catalog.store_figure_save(catalog_dir, participant_id, outcome.char_id, outcome.block)
    onboarding.start_or_resume(onboarding_dir, participant_id)
    if outcome.tolerated:
        onboarding.complete_with_save_best_effort(onboarding_dir, participant_id, outcome.block)
    else:
        onboarding.complete_with_save(
            onboarding_dir, participant_id, outcome.block, harvest_validator, outcome.char_id,
        )
    catalog.register(catalog_dir, catalog.CatalogEntry(
        participant_id=participant_id, chrononaut_id=outcome.char_id, persona_key=participant_id,
    ))


def _apply_participant_save_intake(
    *, catalog_dir: Path, onboarding_dir: Path, run_dir: Path | None, participant_id: str,
    raw_save_text: str, harvest_validator: ZeitrissHarvestValidator,
    states_dir: Path | None = None, persona_state_store=None,
) -> ParticipantSaveIntakeOutcome:
    """Duenner Komfort-Wrapper: `_decide_participant_save_intake` +
    (nur bei `"register_new"`) `_write_participant_save_intake` in einem
    Aufruf -- fuer Aufrufer, die KEINE aeussere Mutation zwischen
    Entscheidung und Schreiben benoetigen (`import_save_for_participant_
    noninteractive`). `_cmd_table_accept` nutzt die beiden getrennten
    Funktionen DIREKT (s. dort), weil dort eine aeussere Roster-Mutation
    NICHT wirksam werden darf, solange die Figur geparkt bleibt."""
    outcome = _decide_participant_save_intake(
        catalog_dir=catalog_dir, onboarding_dir=onboarding_dir, run_dir=run_dir,
        participant_id=participant_id, raw_save_text=raw_save_text,
    )
    if outcome.action == "register_new":
        # Die Vorschau hat den normalen Ladevertrag bereits geprüft. Zusätzliche
        # Regeln eines eigenen Validators müssen vor dem ersten Schreibzugriff greifen.
        if not outcome.tolerated and type(harvest_validator) is not ZeitrissHarvestValidator:
            if not harvest_validator.validate_block(outcome.block, outcome.char_id):
                raise import_export.MalformedImportError("Spielstand für diesen Import nicht zulässig.")
        if states_dir is not None and persona_state_store is not None and run_dir is not None:
            from ..core import store as core_store
            # Der optionale Abgleich gehört zum Erstimport. Schon vor der
            # Registrierung prüfen, solange der Import wiederholbar ist.
            if core_store.load_current_save_or_raise(
                run_dir, participant_id, persona_state_store, states_dir,
            ) is not None:
                raise NonInteractiveImportError("Teilnehmer hat bereits einen aktuellen Spielstand.")
            core_store.preflight_current_save(
                run_dir, participant_id, outcome.block, persona_state_store, states_dir,
            )
        _write_participant_save_intake(
            outcome, catalog_dir=catalog_dir, onboarding_dir=onboarding_dir,
            participant_id=participant_id, harvest_validator=ZeitrissImportValidator(),
        )
    return outcome


def import_save_for_participant_noninteractive(
    *, catalog_dir: Path, onboarding_dir: Path, run_dir: Path | None, participant_id: str,
    raw_save_text: str, harvest_validator: ZeitrissHarvestValidator,
    states_dir: Path | None = None, persona_state_store=None,
):
    """Nicht-interaktives Gegenstueck zu `TuiSession._cmd_import` fuer GENAU
    den allerersten, konfliktfreien Import EINER Figur fuer einen NOCH
    FRISCHEN Teilnehmer (DELIVERABLE 5, 'normaler Produktimport' fuer
    p01_latch/p02_breach im Hybrid-2+3-Treiber): ruft DIESELBEN
    Produktfunktionen in DERSELBEN Reihenfolge wie die interaktive
    `_cmd_import` (`import_export.preview_import` ->
    `import_export.resolve_import` -> `catalog.store_figure_save` ->
    `onboarding.complete_with_save`) -- KEINE zweite Importregelimplementierung,
    NUR die TTY-Rueckfragen (Konfliktwahl/Bestaetigung) entfallen, weil
    dieser Aufrufer per Definition keinen der Faelle konstruiert, die eine
    Rueckfrage ausloesen wuerden (frischer `onboarding_dir`/`catalog_dir`,
    keine bekannte Char-ID, keine aktive Tischbindung).

    Wirft `NonInteractiveImportError`, wenn die Eingabe tatsaechlich einen
    der interaktiven Faelle (Konflikt/Sperre/Mehrdeutigkeit/Parken)
    trifft -- kein stilles Raten einer Wahl, die ein Mensch sonst am
    Prompt treffen wuerde.

    `states_dir`/`persona_state_store` (additiv, optional -- `None` =
    unveraendertes Verhalten, nur Katalog/Onboarding, kein `PersonaCreation
    Outcome`): wenn BEIDE gesetzt sind, wird NACH dem Import dieselbe
    Publikations-Abgleichfunktion aufgerufen, die `advance_community_
    creation` fuer jede ERSCHAFFENE Figur nutzt (`domain.zeitriss.
    community_creation._publication_reconcile` -- Current-Save-
    Veroeffentlichung, Persona-State, aktive Bindung), damit eine
    IMPORTIERTE Figur fuer den nachfolgenden Lobby-/Tischweg GENAU GLEICH
    'bereit' ist wie eine neu erschaffene -- kein zweiter, abweichender
    Bereitschaftsbegriff. Liefert dann ein `PersonaCreationOutcome`
    (`status='completed'`), sonst (ohne beide Parameter) den rohen,
    tatsaechlich uebernommenen Save-Block.

    R4-Nachzug (Briefing A Punkt 1): die eigentliche Entscheidungs-+
    Uebernahme-Op (Fremdzuordnungscheck/Konfliktbasis/Bindungscheck/
    `resolve_import`/tolerierter Pfad) ist jetzt in die GEMEINSAME
    `_apply_participant_save_intake` extrahiert (auch von
    `TuiSession._cmd_table_accept`s gebundener Gastannahme genutzt, s.
    dort) -- diese Funktion bleibt der werfende Wrapper fuer ihren EINEN
    dokumentierten Fall: Erfolg NUR bei `register_new`, jede andere
    Entscheidung (jetzt zusaetzlich inkl. des Fremdzuordnungschecks)
    bricht weiterhin mit `NonInteractiveImportError` ab. Additiv/neu
    gegenueber der vorherigen, bytegleichen Implementierung: ein
    tolerierbarer Cap-Ueberlauf-Rest (`preview_import_tolerant` statt dem
    vorherigen harten `preview_import`) scheitert jetzt nicht mehr blind
    an diesem EINEN Fall, sondern laeuft -- wie bei `_cmd_import` -- ueber
    den bestehenden `complete_with_save_best_effort`-Pfad durch."""
    from ..core import store as core_store
    try:
        outcome = _apply_participant_save_intake(
            catalog_dir=catalog_dir, onboarding_dir=onboarding_dir, run_dir=run_dir,
            participant_id=participant_id, raw_save_text=raw_save_text, harvest_validator=harvest_validator,
            states_dir=states_dir, persona_state_store=persona_state_store,
        )
    except (core_store.CurrentSaveConflictError, core_store.CurrentSaveUnavailableError):
        from ..domain.zeitriss.community_creation import PersonaCreationOutcome
        return PersonaCreationOutcome(
            participant_id, "blocked", reason="Speicherziel unklar. Erstimport bleibt offen.",
        )
    except import_export.MalformedImportError as e:
        raise NonInteractiveImportError(f"Import strukturell ungueltig, kein Write: {e}") from e
    if outcome.action != "register_new":
        raise NonInteractiveImportError(
            f"erwartete Entscheidung 'register_new' fuer einen frischen Import, bekommen: "
            f"{outcome.action!r} ({outcome.reason})."
        )
    if states_dir is not None and persona_state_store is not None and run_dir is not None:
        from ..domain.zeitriss.community_creation import _publication_reconcile
        return _publication_reconcile(
            run_dir=run_dir, states_dir=states_dir, onboarding_dir=onboarding_dir, catalog_dir=catalog_dir,
            persona_key=participant_id, final_save=outcome.block, ps_store=persona_state_store,
        )
    return outcome.block


class _OperatorControlScope:
    """O2 (ZR-BETREIBER-GASTERSCHAFFUNG, design.md §1d): Daemon-Kontroll-
    Thread als Context-Manager -- `__enter__` startet ihn VOR dem
    blockierenden `app_service.run_play_session`-Aufruf, `__exit__` beendet
    ihn IMMER (Erfolg UND jede Exception, da ein `with`-Block `__exit__`
    unabhaengig vom Ausgang garantiert aufruft) -- kein Leak, kein Haengen
    bei normalem Rundenende. Nur aktiv, wenn `operator_mode` UND ein
    gebundener `table_key` vorliegen (sonst No-Op: kein Thread, kein
    Overhead fuer jeden anderen, nicht-Betreiber-Rundenaufruf). Liest EINE
    Kontrollzeile nach der anderen ueber eine injizierbare Quelle (`session.
    operator_control_line_source`, Default: echtes Terminal-stdin via
    `select`, kein Busy-Poll) -- bei '/stop' ruft er `table_admission.
    request_table_stop` (O6-Autoritaet dort, dieser Thread ist nur die
    duenne Zuleitung) und beendet sich danach selbst (EIN wirksamer Stop
    pro Rundenaufruf reicht). '/zuschauer' druckt den aktuellen oeffentlichen
    Spektator-Stand (`store.spectator_view`, NIE `operator_view`) auf das
    Betreiberterminal, OHNE den Thread zu beenden -- derselbe Kontrollpfad
    bedient damit O2 (Stop) UND O4/§2 (Spektatorabruf WAEHREND des offenen
    Calls)."""

    def __init__(self, session: "TuiSession", *, operator_mode: bool, table_key: str | None,
                 table_id: str, run_dir, operator_id: str):
        self._session = session
        self._active = bool(operator_mode and table_key and run_dir is not None)
        self._table_key = table_key
        self._table_id = table_id
        self._run_dir = run_dir
        self._operator_id = operator_id
        self._thread = None
        self._stop_event = None

    def __enter__(self) -> "_OperatorControlScope":
        if not self._active:
            return self
        import threading
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="operator-control", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._active and self._stop_event is not None:
            self._stop_event.set()
            self._thread.join(timeout=0.5)
        return False

    def _loop(self) -> None:
        source = self._session.operator_control_line_source or self._default_line_source
        while not self._stop_event.is_set():
            try:
                line = source(self._stop_event)
            except Exception:
                return
            if not line:
                continue
            control = line.strip().lower()
            if control == "/stop":
                self._handle_stop()
                return
            if control == "/zuschauer":
                self._session._print_spectator_view(self._table_id)

    def _handle_stop(self) -> None:
        try:
            payload = table_admission.request_table_stop(
                self._run_dir, table_key=self._table_key, operator_id=self._operator_id,
                table_id=self._table_id,
                reason=f"Betreiber {self._operator_id!r} hat '/stop' waehrend eines offenen Zugs gesetzt.",
            )
        except table_admission.TableAdmissionError as e:
            self._session._print(f"Betreiber-Stop abgelehnt: {e}")
            return
        # R2-Nachzug F3a/F3b (ZR-BETREIBER-GASTERSCHAFFUNG, 2026-11-04,
        # STOP-BOUNDARY.md B3 "meldet immer 'wirksam ... VOR jedem Save'"):
        # `payload["decision"]` ist der ECHTE gewonnene Entscheid des
        # gemeinsamen atomaren Slots (`request_table_stop` wertet
        # `admission.try_commit_table_decision` bereits VOR diesem Write
        # aus) -- die alte pauschale Zusage galt auch dann, wenn der
        # Abschluss (`complete_section`) den Slot BEREITS VOR diesem Stop
        # gewonnen hatte ('plan_committed'). Jetzt ehrlich nach dem
        # tatsaechlich gefallenen Entscheid unterscheiden.
        decided = payload.get("decision")
        if decided == "stopped":
            self._session._print(
                "Betreiber-Stop gesetzt (/stop) -- wirksam an der naechsten Grenze, VOR jedem Save "
                "(der gemeinsame Entscheid ist gerade JETZT auf 'stopped' gefallen)."
            )
        elif decided == "plan_committed":
            self._session._print(
                "Betreiber-Stop registriert, ABER der Abschluss hat den gemeinsamen Entscheid "
                "bereits VOR diesem Stop gewonnen ('plan_committed') -- der bereits angenommene "
                "Fortschritt wird NICHT zurueckgerollt; nur neue Spielzuege sind ab jetzt gesperrt."
            )
        else:
            self._session._print(
                f"Betreiber-Stop registriert (gemeinsamer Entscheid bereits auf {decided!r} "
                "gefallen) -- kein weiterer Effekt auf einen anders entschiedenen Abschnitt."
            )

    @staticmethod
    def _default_line_source(stop_event) -> str | None:
        """Echtes Terminal-stdin, kein Busy-Poll: `select` blockiert bis zu
        0.2s auf neue Eingabe und prueft danach das `stop_event` erneut --
        damit liest der Thread NIE weiter, nachdem die Runde zurueckgekehrt
        ist (kein Wettlauf mit dem naechsten echten Spielzug-Prompt des
        Hauptthreads).

        Randfall geschlossenes/nicht-interaktives stdin (headless/Service/
        CI/Docker ohne TTY, vgl. `lab/cli.py` `_RefuseInput`): `select`
        meldet EOF DAUERHAFT als lesebereit und `readline()` liefert sofort
        `''` -- ohne Backoff wuerde die `_loop`-Schleife (`continue`) einen
        CPU-Kern fuer die ganze Dauer eines Modellaufrufs auf 100% pegeln.
        Darum wird ein echtes EOF (`''`) vom bloss-keine-Eingabe-Fall (`not
        ready`) unterschieden und ebenfalls mit `stop_event.wait(0.2)`
        abgefedert; echte zeilenweise Eingabe (TTY wie Pipe) bleibt
        unveraendert sofort verfuegbar."""
        import select
        import sys
        if stop_event.is_set():
            return None
        try:
            ready, _, _ = select.select([sys.stdin], [], [], 0.2)
        except (OSError, ValueError):
            stop_event.wait(0.2)
            return None
        if not ready:
            return None
        try:
            line = sys.stdin.readline()
        except (OSError, ValueError):
            return None
        if line == "":
            # EOF / geschlossenes stdin -- select bleibt sonst sofort
            # dauerlesebereit -> Backoff statt Heisslauf.
            stop_event.wait(0.2)
            return None
        return line


# R7-Nachzug A3 (01_NACHZUG.md A3, GENERAL-REVIEW.md §4): EINE gemeinsame
# Textquelle fuer den tieferen "Welcher Tisch?"-Read in `_cmd_menu_tisch`
# (beide Vorkommen, Gast- UND Host-Zeile) UND fuer die Erinnerung, die
# `_print_section_completion_card`/die Stopmeldung nach einer Unterbrechung
# zeigen, WENN genau dieser Read noch der tatsaechlich wartende Kontext ist
# (s. `_tisch_submenu_table_query_depth`) -- derselbe Wortlaut, kein zweiter,
# abweichender Text fuer dieselbe offene Frage.
_TISCH_WHICH_TABLE_PROMPT = "Welcher Tisch (Nummer aus der Liste oben oder table_key)? "


class TuiSession:
    def __init__(
        self,
        onboarding_dir: str | Path, catalog_dir: str | Path, participant_id: str,
        input_fn: Callable[[str], str] | None = None,
        print_fn: Callable[[str], None] | None = None,
        *,
        run_dir: str | Path | None = None,
        states_dir: str | Path | None = None,
        schema_path: str | Path | None = None,
        gm_transport_factory: Callable[[], object] | None = None,
        exports_dir: str | Path | None = None,
        persona_driver_factory: Callable[[str], object] | None = None,
        player_driver_factory: Callable[[str], object] | None = None,
        ascii_fallback: bool = False,
        host_capable: bool = True,
        input_ready_fn: Callable[[float], bool] | None = None,
        zeitgedanken: bool = True,
    ):
        self.onboarding_dir = Path(onboarding_dir)
        self.catalog_dir = Path(catalog_dir)
        self.participant_id = participant_id
        self._input = input_fn or input
        # R4 FIX6 (ZR-BETREIBER-GASTERSCHAFFUNG-20261104-R4, "Keine
        # konkurrierenden Leser desselben Eingabekanals"): optionaler,
        # NICHT-konsumierender Bereitschafts-Check ("liegt bereits eine
        # vollstaendige Zeile zum Lesen vor, OHNE sie zu konsumieren?") fuer
        # genau DIESEN `input_fn`. Default `None` fuer JEDEN bestehenden
        # Aufrufer (eingebautes `input`, jeder Test-Stub ohne dieses Keyword)
        # -- `_readline_guest_menu` unten faellt dann auf den unveraenderten
        # `_readline` zurueck (bytegleich). Nur `scripts/mmo_sim.py` setzt
        # dies fuer eine per `--guest-terminal` aufgebaute FIFO-Session
        # (s. dort `_FifoInputReader.ready`).
        self._input_ready_fn = input_ready_fn
        # R4 FIX6: Park-Flag -- waehrend ein host-getriebener Round-/
        # Dialog-Read fuer GENAU dieses (als Gast-Terminal registrierte)
        # Teilnehmer-Terminal aktiv ist (s. `_HumanDriver.decide`), signalisiert
        # dies dem eigenen Menue-Loop-Thread (`_readline_guest_menu`), die
        # FIFO NICHT zu konsumieren. Default clear, fuer JEDE Session
        # irrelevant, die nie als Gast-Terminal registriert wird (Default-
        # Solo/Operator bleibt unberuehrt -- niemand setzt das Flag).
        self._host_terminal_claimed = threading.Event()
        # R5 FIX1 (01_NACHZUG.md Arbeitsblock 1 Punkt 2, F1/UX-R4-01):
        # haelt fest, WELCHER Thread den obigen Claim aktuell setzt --
        # ermoeglicht `_claim_aware_readline`, einen VERSCHACHTELTEN Read
        # desselben (host-)Threads, der den Claim selbst gesetzt hat (z.B.
        # eine host-getriebene Abschlusskarten-Folgeaktion wie `io._cmd_
        # menu_tisch()`, die intern wieder `_readline_with_controls`
        # aufruft), sofort durchzulassen, statt auf den EIGENEN Claim zu
        # warten (Deadlock) -- OHNE dass jede verschachtelte Methode einen
        # eigenen `bypass_claim`-Parameter durchreichen muss. Ein ANDERER
        # Thread (der eigentliche Gast-Menue-Loop) sieht weiterhin "claimed
        # von fremdem Thread" und parkt wie bisher. Default `None`, fuer
        # JEDE nie als Gast-Terminal registrierte Session irrelevant.
        self._host_terminal_claim_owner: threading.Thread | None = None
        # R5 C (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R5, 01_NACHZUG.md §4,
        # GUEST-OPERATOR.md §5): gemeinsamer Ausschluss-Lock fuer die
        # tatsaechlich exklusive Besitzuebergabe des EINEN Gast-Eingabekanals
        # zwischen dem host-getriebenen Round-/Dialog-Read (`_HumanDriver.
        # decide`, setzt den Claim UNTER diesem Lock) und dem Gast-Menue-Loop
        # (`_readline_guest_menu`, prueft den Claim UND konsumiert die Zeile
        # ATOMAR unter demselben Lock). Das `_host_terminal_claimed`-Event
        # allein ist nur ein Signal, kein gegenseitiger Ausschluss -- es liess
        # ein Fenster zwischen Claim-Check und Konsum offen (TOCTOU). Der Lock
        # serialisiert Claim-Setzen und Check+Konsum, sodass eine Zeile
        # deterministisch GENAU EINEM Leser (dem produktzustandsrichtigen)
        # zufaellt. Fuer JEDE nie als Gast-Terminal registrierte Session
        # irrelevant (der Menue-Loop faellt dort bytegleich auf `_readline`
        # zurueck, s. `_readline_guest_menu`).
        self._terminal_read_lock = threading.Lock()
        # R4 FIX6: erst `register_guest_terminal` (unten) setzt dies auf
        # `True` -- nur DANN liest `_readline_guest_menu` getimed/Claim-
        # bewusst statt des bisherigen direkten `_readline`.
        self._is_registered_guest_terminal = False
        # R12-SAVECOMPAT (03_TERMINAL_UND_BILD.md): derselbe `print_fn`-
        # Rohaufruf wie bisher ("l print_fn or print"), aber JEDER Aufruf
        # geht zusaetzlich durch `rendering.render_for_terminal` -- EIN
        # Minimalrenderer fuer die bestehende Produktanzeige (Markdown-
        # Subset -> ANSI, gefaehrliche rohe Steuerzeichen aus Modelltext
        # entfernt), OHNE das an `onboarding`/`sl_log`/Save-Dateien
        # geschriebene Protokoll zu veraendern (die bekommen den
        # unveraenderten Rohtext weiterhin VOR diesem Aufruf, s. z.B.
        # `core.creation_service.run_admitted_creation_dialog`s
        # `onboarding_lib.record_pending_reply(..., sl_reply=sl_text, ...)`
        # VOR `print_fn(f"[SL] {sl_text}")`). `ascii_fallback` ist ein
        # expliziter, vom Aufrufer gesetzter Opt-in (Konstruktorparameter
        # ODER `MMO_SIM_TUI_ASCII_FALLBACK=1`, kein stiller Default-Verlust).
        ascii_fallback_env = os.environ.get("MMO_SIM_TUI_ASCII_FALLBACK") == "1"
        self._ascii_fallback = bool(ascii_fallback) or ascii_fallback_env
        # U4c (R3 Stage 2, 01_NACHZUG §U4c, "stimmige Zeitatmosphaere in
        # echten Wartephasen"): EIN opt-out-barer Schalter, exakt nach dem
        # bestehenden `ascii_fallback`-Muster (Konstruktorparameter ODER
        # Umgebungsvariable, kein stiller Verlust). Default AN fuer die
        # Produktatmosphaere; `MMO_SIM_TUI_ZEITGEDANKEN=0` schaltet ihn
        # hart ab (z.B. fuer voellig deterministische Vergleichslaeufe), ein
        # anderer gesetzter Wert laesst ihn an. Der Zeitgedanke feuert
        # HOECHSTENS EINE kurze Zeile je ECHTER Wartephase (s. `_zeitgedanke`
        # und seine beiden einzigen Aufrufstellen) -- kein Timer, kein Sleep,
        # kein zusaetzlicher Modellaufruf, keine wachsende Wand, deterministisch
        # (fester, nur bei echtem Feuern vorrueckender Index, kein Zufall/keine
        # Uhr). Die Zeilen enthalten bewusst WEDER `[SL] ` NOCH `Deine Aktion:`,
        # damit die substringzaehlenden Transkripttests unberuehrt bleiben.
        zeitgedanken_env = os.environ.get("MMO_SIM_TUI_ZEITGEDANKEN")
        if zeitgedanken_env is not None:
            self._zeitgedanken = zeitgedanken_env != "0"
        else:
            self._zeitgedanken = bool(zeitgedanken)
        self._zeitgedanke_index = 0
        raw_print = print_fn or print

        def _rendered_print(text: str) -> None:
            raw_print(rendering.render_for_terminal(text, ascii_fallback=self._ascii_fallback))

        self._print = _rendered_print
        self.exit_code = 0
        self._quit = False
        # Optionale Laufumgebung/SL-Anbindung fuer `l` (lokale Runde, I1/A4)
        # -- ohne diese vier Werte bleibt `l` eine ehrliche Statusmeldung
        # statt eines Spielversuchs ohne Produktionsgrundlage.
        self.run_dir = Path(run_dir) if run_dir is not None else None
        self.states_dir = Path(states_dir) if states_dir is not None else None
        self.schema_path = Path(schema_path) if schema_path is not None else None
        self.gm_transport_factory = gm_transport_factory
        # L1 (BUDGET_FLOW_REVIEW.md R2-BF-5, 02_RESTAUFTRAG.md §L L1): rein
        # In-Memory, NUR Anzeige-/Beobachtungszustand dieser Sitzung (keine
        # neue Autoritaet, kein Store) -- `_cmd_load_context_checkpoint`
        # bindet hier den tatsaechlich AUSGEFUEHRTEN Kontextaufbau
        # (`_own_system_context`-Ergebnis + eigener Save-Inhalt/Owner) an
        # die Sitzung, statt NUR eine Erfolgsmeldung zu drucken. Bleibt
        # `None`, solange dieser Ladepunkt nie bewusst aufgerufen wurde ODER
        # der letzte Aufruf an einem unlesbaren Current/fehlenden Save
        # gehalten hat (kein erfundener Platzhalterinhalt).
        self._loaded_context_checkpoint: dict | None = None
        self.exports_dir = Path(exports_dir) if exports_dir is not None else self.onboarding_dir.parent / "exports"
        # F2/K5 (WEGKARTE BLOCKER 2): optionaler Treiber-Baukasten fuer
        # eingeladene KI-Personas in der lokalen Runde ('l persona:<id>') --
        # ohne Konfiguration bleibt eine Persona-Einladung eine ehrliche
        # Fehlermeldung statt eines stillen Fallbacks (03 §4).
        self.persona_driver_factory = persona_driver_factory
        # A (General-Nachzug 2026-12-16, Werk #1 Zielsplit): optionale,
        # vom Aufrufer getrennt uebergebene Spielervertreter-Factory -- NUR
        # an den beiden Leader-Sitz-Konstruktionsstellen unten verwendet
        # (`leader_driver_factory = self.player_driver_factory or self.
        # persona_driver_factory`). `None` (JEDER bestehende Aufrufer ohne
        # dieses Keyword, z.B. `mmo_sim/lab/cli.py`): der Leader-Sitz nutzt
        # unveraendert `self.persona_driver_factory`, bytegleich zu vor
        # diesem Nachzug.
        self.player_driver_factory = player_driver_factory
        # SPIELFLUSS-SPEC.md ("Aktive Gruppe / Ausschluss"): rein In-Memory
        # fuer DIESE Sitzung -- KEINE neue Community-Struktur, nur eine
        # Markierung, welche bereits bestaetigten Community-Personas fuer
        # "Personas spielen lassen" (Catch-up/Vorspielen) NIE Kandidat sind.
        # Ausgeschlossene Personas nerven/blocken nie, sie sind einfach
        # nicht Teil des Catch-up-/Vorspiel-Pools dieser Sitzung.
        self._excluded_personas: set[str] = set()
        # ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U2 "Tisch-
        # Untermenue nummeriert"): rein In-Memory, NUR Anzeige-Zustand
        # dieser Sitzung (kein Store, keine Autoritaet) -- merkt sich die
        # zuletzt ueber `_cmd_table_search` gezeigten `table_key`s in
        # genau der angezeigten Reihenfolge, damit `_cmd_menu_tisch`
        # "[2] anfragen"/"[3] zurueckziehen"/"[4] status" eine NUMMER
        # gegen GENAU diese zuletzt gezeigte Liste aufloesen kann, statt
        # einen rohen `table_key` zu verlangen (der bleibt zusaetzlich als
        # Experten-/Kompatibilitaetsweg gueltig).
        self._last_table_search_offers: list[str] = []
        # R6-Nachzug (GENERAL-REVIEW.md §3/G-R6-02, 01_NACHZUG.md
        # Arbeitsblock1 Punkt1b): >0 fuer die GESAMTE Dauer, in der DIESE
        # Session in (mindestens) einem `_cmd_menu_tisch()`-Aufruf geparkt
        # ist -- EIN registriertes Gastterminal kann dort auf SEINEM
        # EIGENEN Thread blockiert bleiben, waehrend ein host-getriebener
        # Thread auf demselben Terminal (claim-aware) die Abschlusskarte
        # zeigt/eine Folgeaktion dispatcht, die selbst NOCHMAL (verschachtelt,
        # anderer Thread, GENAU dieselbe Instanz) `_cmd_menu_tisch()`
        # aufruft (z.B. die Gastfolge "Tisch suchen/beitreten"). EIN
        # Zaehler statt eines Bools, weil der verschachtelte Aufruf beim
        # Zurueckkehren NICHT faelschlich meldet "nicht mehr geparkt", wenn
        # der AEUSSERE (urspruenglich geparkte) Aufruf tatsaechlich noch
        # lebt (`+=1` beim Eintritt/`-=1` im `finally`, s. `_cmd_menu_
        # tisch`). Reine Anzeige-Breadcrumb dieser Sitzung (kein Store,
        # keine Autoritaet) -- erlaubt `_print_section_completion_card`,
        # nach der Karte GENAU das Menue erneut zu zeigen, das den naechsten
        # sichtbaren Tastendruck TATSAECHLICH konsumiert (statt pauschal
        # `render_boot_menu` zu drucken, waehrend der echte Leser weiterhin
        # im Tisch-Untermenue haengt).
        self._tisch_submenu_depth = 0
        # R7-Nachzug A3 (01_NACHZUG.md A3, GENERAL-REVIEW.md §4 "sichtbare
        # Ebene != wirklicher Leser"): `_tisch_submenu_depth` allein
        # unterscheidet NICHT, ob der konkret wartende Read innerhalb von
        # `_cmd_menu_tisch()` die ALLGEMEINE Auswahl ("Auswahl: ", Zeile
        # 1-9) ist, oder der TIEFERE "Welcher Tisch (Nummer ... oder
        # table_key)?"-Read (Zeile ~2168/~2197) -- in dem eine sichtbare
        # Zahl eine TISCHKENNUNG/INDEX bedeutet, keine Submenue-Auswahl.
        # Derselbe Zaehler-statt-Bool-Grund wie bei `_tisch_submenu_depth`
        # oben (verschachtelte Aufrufe DERSELBEN Instanz auf
        # unterschiedlichen Threads duerfen sich beim Verlassen nicht
        # gegenseitig faelschlich als "nicht mehr dort" melden). Reine
        # Anzeige-Breadcrumb dieser Sitzung (kein Store, keine Autoritaet) --
        # erlaubt `_print_section_completion_card`/der Stopmeldung, nach
        # einer Unterbrechung GENAU den tatsaechlich noch offenen
        # "Welcher Tisch?"-Dialog zu erhalten/anzuzeigen, statt
        # irrefuehrend die allgemeine Untermenue-Kopfzeile zu wiederholen.
        self._tisch_submenu_table_query_depth = 0
        # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2):
        # explizite, vom AUFRUFER (Launcher `scripts/mmo_sim.py`, aus
        # tatsaechlich vorhandener Hoststack-Konfiguration -- NICHT aus
        # `gm_transport_factory is not None`, Befund: beide Factory-
        # Closures sind lazy) gesetzte Kapazitaetsgrenze. Default `True`
        # haelt JEDEN bestehenden Aufrufer (Tests/Launcher ohne dieses
        # Keyword) bytegleich auf dem bisherigen Hostverhalten -- nur ein
        # explizit uebergebenes `host_capable=False` (Gastinstall, Wurzel A,
        # kein Hoststack) aktiviert die Gastgrenze in `_require_host`.
        self._host_capable = bool(host_capable)
        # R2-Nachzug (F2 §1): Seitenkanal fuer eine per `EndOfInput`
        # pausierte Rundenausfuehrung, s. `_cmd_local_round`-Kommentar an der
        # Zuweisungsstelle.
        self._pending_section_id: str | None = None
        # O2 (ZR-BETREIBER-GASTERSCHAFFUNG): schmaler Seitenkanal fuer die
        # FRUEHE Abschnittsbindung. Setzt `_cmd_table_start` VOR dem Aufruf
        # von `_cmd_local_round` auf die aktive `table_key`; `_cmd_local_round`
        # bindet damit die reale Store-`table_id` SOFORT nach `create_table_
        # from_offer_log` (vor dem ersten blockierenden Play-Request) in den
        # Admission-Record zurueck -- damit ein `request_table_stop` den Tisch
        # schon WAEHREND des ersten offenen Modellcalls eindeutig adressieren
        # kann. `None` fuer alle anderen Aufrufer (`l`/Fortsetzen), deren
        # Bindung unveraendert ueber den bestehenden Weg laeuft.
        self._pending_table_key: str | None = None
        # R3-Nachzug (F1 §1, 02_NACHZUG.md §A): schmaler, EHRLICH
        # gekennzeichneter In-Process-Teilnehmeranschluss (s. `register_
        # guest_terminal`-Docstring) -- bildet fuer EINEN angenommenen
        # Gast dessen EIGENE `TuiSession` (eigenes `input_fn`/`print_fn`,
        # NIEMALS diese Hostsession) ab, damit `_run_table_round`s
        # `_HumanDriver` seine Spielzug-Ein-/Ausgabe tatsaechlich AN
        # DIESEN Gast-Client richten kann, statt jeden Menschen ueber
        # dasselbe geteilte Hostterminal zu bedienen (design.md §1 "kein
        # Host-Fake, der alle Menschen ersetzt"). Leer per Default -- jeder
        # bestehende Aufrufer ohne `register_guest_terminal` bleibt
        # unveraendert beim geteilten-Terminal-Verhalten.
        self._table_guest_terminals: dict[str, "TuiSession"] = {}
        # R3 G3 (GUEST-OPERATOR.md B2 "fuehrt die freigegebene Gast-
        # Erschaffung weiterhin ueber seine eigene GM-Anbindung aus"):
        # Rueckrichtung zu `_table_guest_terminals` -- `register_guest_
        # terminal` (s.u.) traegt sich hier auf DIESER (Gast-)Session
        # unter dem Betreiber-`participant_id` ein, damit ein hostloser
        # Gast seine eigenen `gast-erschaffung-*`-Befehle auf die
        # registrierte ANBIETER-Session (`gm_transport_factory`/`run_dir`/
        # `onboarding_dir`) umleiten kann, OHNE eine eigene SL-Anbindung zu
        # benoetigen. Leer per Default -- unregistrierte Sessions (jeder
        # bestehende Aufrufer/Test) bleiben beim alten Verhalten (eigene
        # `self.run_dir`/`self.onboarding_dir`/`self.gm_transport_factory`,
        # z.B. geteilte Testwurzeln).
        self._creation_provider_sessions: dict[str, "TuiSession"] = {}
        # R4 U2 (01_NACHZUG.md U2 Punkt 3, PLAYER-UX-REVIEW.md F2): merkt
        # sich NUR, an welchen Betreiber diese Session ihre letzte eigene
        # Erschaffungsanfrage gestellt hat (`_cmd_gast_erschaffung_anfragen`
        # schreibt dies) -- erlaubt dem `[charaktere]`-Menue, "Eigenen
        # Erschaffungsdialog fortsetzen" ohne erneute rohe `operator_id`-
        # Eingabe anzubieten. Reine Anzeige-/Komfortkennung, KEINE eigene
        # Autoritaet (der tatsaechliche Dialog prueft weiterhin ueber
        # `creation_grants.ensure_valid_grant`).
        self._last_creation_request_operator_id: str | None = None
        # O2 (ZR-BETREIBER-GASTERSCHAFFUNG, design.md §1d): injizierbare
        # Kontrollzeilen-Quelle fuer den Daemon-Kontroll-Thread, der WAEHREND
        # eines offenen Betreiber-Rundenaufrufs (`_run_table_round`) `/stop`
        # entgegennimmt (der Hauptthread blockiert synchron im GM-/Persona-
        # Call, s. `core/runtime.py:submit_to_sl`). Signatur: Callable, nimmt
        # ein `threading.Event` (gesetzt, sobald die Runde zurueckkehrt) und
        # liefert entweder die naechste Kontrollzeile (str) oder `None` (noch
        # keine Zeile -- der Thread fragt dann erneut, bis das Event gesetzt
        # ist). `None` (Default) -- der Thread nutzt dann den eingebauten,
        # auf echtem Terminal-stdin basierenden Leser. Tests setzen hier eine
        # deterministische Fake-Quelle (kein echtes TTY noetig, s. Brief O2).
        self.operator_control_line_source: Callable[["threading.Event"], str | None] | None = None

    def register_guest_terminal(self, guest_id: str, guest_session: "TuiSession") -> None:
        """R3-Nachzug (F1 §1, 02_NACHZUG.md §A "eine schmale direkte/
        in-process Schnittstelle darf ... Teilnehmerentscheidungen ...
        transportieren"): registriert `guest_session` (eine EIGENSTAENDIGE
        `TuiSession` mit ihrem EIGENEN privaten `onboarding_dir`/
        `catalog_dir`/`input_fn`/`print_fn`, `host_capable=False`) als den
        tatsaechlichen Ein-/Ausgabeweg fuer `guest_id` WAEHREND der
        naechsten `_run_table_round`-Ausfuehrung dieser (Host-)Session.
        EHRLICH gekennzeichneter In-Process-Adapter (02_NACHZUG.md §A):
        steht fuer einen separaten lokalen Teilnehmer-Client, NICHT fuer
        einen Host-Fake, der alle Menschen ersetzt -- `guest_session`
        bleibt ihre eigene, von dieser Hostsession komplett unabhaengige
        Instanz; diese Methode schreibt NICHTS, sie verdrahtet nur, WESSEN
        `_print`/`_readline_with_controls` `_HumanDriver.decide()` fuer
        GENAU diesen Teilnehmer aufruft (s. dort).

        R3 G3 (GUEST-OPERATOR.md B2, Reuse statt zweiter Registrierungs-
        methode): derselbe Aufruf traegt zusaetzlich die RUECKRICHTUNG ein
        (`guest_session._creation_provider_sessions[self.participant_id]
        = self`), damit `guest_session`s eigene `gast-erschaffung-*`-
        Befehle (anfragen/abbrechen/dialog) die ANBIETER-Autoritaet
        (`gm_transport_factory`/`run_dir`/`onboarding_dir` DIESER
        Hostsession) auffinden koennen, OHNE eine eigene SL-Anbindung zu
        benoetigen -- derselbe lokale Terminalanschluss bedient beide
        Zwecke (Tischspiel UND Erschaffung), kein zweiter Mechanismus."""
        self._table_guest_terminals[guest_id] = guest_session
        guest_session._creation_provider_sessions[self.participant_id] = self
        # R4 FIX6 (ZR-BETREIBER-GASTERSCHAFFUNG-20261104-R4, "Keine
        # konkurrierenden Leser desselben Eingabekanals"): markiert
        # `guest_session` als registriertes Gast-Terminal -- NUR dann liest
        # ihr eigener Menue-Loop (`run()` -> `_readline_guest_menu`) getimed
        # und parkt waehrend eines aktiven `_host_terminal_claimed`-Claims
        # (s. `_HumanDriver.decide`), statt wie bisher blockierend direkt
        # gegen dieselbe FIFO zu konkurrieren.
        guest_session._is_registered_guest_terminal = True

    def _confirmed_guest_save_identity(
        self, persona_key: str, chrononaut_id: str, host_state: dict, raw_bytes: bytes | None,
        *, context: tuple[str, str, tuple[str, ...], dict[str, str]] | None,
    ) -> bool:
        """ZR3330-Save-Haertung: `context`
        ist `(table_id, section_id, members, chrononaut_ids)` des
        TATSAECHLICHEN Abschlusses (vom Aufrufer durchgereicht, s.
        `_writeback_registered_guest_saves`) -- ersetzt die fruehere
        Fassung, die `section_id` aus der zu pruefenden Persona-Historie
        selbst ableitete (`host_state['round_history'][str(rounds_played)]
        ["mission"]`). Ein in sich konsistenter Altstand (z.B. ein
        temporaer eingespieltes Runde-1-Paar) konnte die Pruefung dadurch
        auf seine EIGENEN historischen Belege lenken (`old_pair`).
        `host_state` dient dem Abgleich des bereits veroeffentlichten
        Live-Verweises (`published_ref`) UND, zusaetzlich zur reinen
        Tischidentitaet aus `context`, dem Abgleich der tatsaechlich
        gespielten Figur (`plays_char.character_id`) sowie der zuletzt
        verbuchten Runde (`round_history[str(rounds_played)].mission`)
        gegen die unabhaengigen Sollwerte -- die Persona-Historie legt den
        erwarteten Abschnitt NICHT selbst fest, der Tisch bleibt die
        Autoritaet. Fehlt `context` (None), KEIN Vertrauen, KEIN
        ungebundener Schreibweg.

        Ergaenzung 2 ("gemeinsames Final lesen, Form, Abschnitt, Tisch und
        Mitgliedschaft pruefen"): das Final MUSS zu `context`s `table_id`/
        `section_id` gehoeren UND `persona_key` MUSS in dessen `members`
        stehen -- ein leeres/fremdes Final bestaetigt niemanden (`final_empty`/`final_foreign`), ein im Final fehlender Gast wird
        NIE bestaetigt (`final_member`).

        Ergaenzung 3 ("den Plan an denselben Abschnitt und Tisch binden ...
        fuer jeden Gast dessen Eintrag als gueltiges Objekt verlangen"):
        der gepinnte Plan MUSS ebenfalls zu `context`s `table_id`/
        `section_id` gehoeren (`plan_foreign`) UND `persona_key`s
        Eintrag MUSS ein Objekt sein (`plan_missing`/`plan_type`) --
        ein fehlender/falsch typisierter Eintrag schaltet hier KEINE
        optionale Pruefung ab (anders als ein einfaches `plan_entry=None`
        an `_completion_guard_is_consistent`), sondern lehnt GENAU diesen
        EINEN Gast kontrolliert ab, OHNE einen Folgegast abzubrechen.

        Die eigentliche Identitaets-/Hash-/Pfad-/Planbindung uebernimmt
        GENAU die bereits bestehende Pruefung `core/store.py:
        _completion_guard_is_consistent` (NICHT dupliziert) -- `raw_bytes`
        wird ihr als `known_version_bytes` mitgegeben, damit sie die
        Versionsdatei NICHT ein zweites Mal von der Platte liest (GENAU EIN
        Puffer fuer Hash/Dekodierung/Validierung/Uebernahme bleibt erhalten,
        `between_reads`)."""
        from ..core import store as core_store
        if self.run_dir is None or self.states_dir is None or raw_bytes is None or context is None:
            return False
        try:
            table_id, section_id, members, chrononaut_ids = context
        except (TypeError, ValueError):
            return False
        if not isinstance(table_id, str) or not table_id or not isinstance(section_id, str) or not section_id:
            return False
        if persona_key not in members or chrononaut_ids.get(persona_key) != chrononaut_id:
            return False
        if not isinstance(host_state, dict):
            return False
        # Die Persona darf den erwarteten Abschnitt nicht selbst festlegen --
        # die aktuell GESPIELTE Figur und die ZULETZT verbuchte Runde muessen
        # den unabhaengigen Sollwerten entsprechen (Tisch=`chrononaut_id`,
        # Abschnitt=`section_id`), statt dass eine abweichende, aber in sich
        # konsistente Historie (eine andere Figur, ein anderer Abschnitt)
        # unbemerkt bestaetigt wird.
        plays_char = host_state.get("plays_char")
        if not isinstance(plays_char, dict) or plays_char.get("character_id") != chrononaut_id:
            return False
        rounds_played = host_state.get("rounds_played")
        if not isinstance(rounds_played, int) or isinstance(rounds_played, bool) or rounds_played < 1:
            return False
        round_history = host_state.get("round_history")
        if not isinstance(round_history, dict):
            return False
        latest_round = round_history.get(str(rounds_played))
        if not isinstance(latest_round, dict) or latest_round.get("mission") != section_id:
            return False
        published_ref = host_state.get(core_store._CURRENT_SAVE_REF_FIELD)
        if not isinstance(published_ref, dict):
            return False
        run_dir = Path(self.run_dir)
        try:
            final_data = json.loads(core_store._completion_final_path_for_read(run_dir, section_id).read_bytes())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        if not isinstance(final_data, dict):
            return False
        final_members = final_data.get("members")
        if (
            final_data.get("table_id") != table_id or final_data.get("section_id") != section_id
            or not isinstance(final_members, list) or persona_key not in final_members
        ):
            return False
        guard_path = core_store._completion_guard_path_for_read(run_dir, chrononaut_id, section_id)
        if not guard_path.exists():
            return False
        try:
            plan_data = json.loads(core_store._completion_plan_path_for_read(run_dir, section_id).read_bytes())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        if not isinstance(plan_data, dict):
            return False
        if plan_data.get("table_id") != table_id or plan_data.get("section_id") not in (None, section_id):
            return False
        plan_members = plan_data.get("members")
        plan_entry = plan_members.get(persona_key) if isinstance(plan_members, dict) else None
        if not isinstance(plan_entry, dict):
            return False
        return core_store._completion_guard_is_consistent(
            run_dir, guard_path, table_id=table_id, section_id=section_id,
            persona_key=persona_key, chrononaut_id=chrononaut_id,
            published_ref=published_ref, plan_entry=plan_entry,
            known_version_bytes=raw_bytes,
        )

    @staticmethod
    def _private_guest_write_conflict(guest_session, guest_id: str, char_id: str, block: dict) -> str | None:
        """Prüft die privaten Vorgaben und Schreibziele dieses Gasts ohne Nebenwirkungen."""
        from ..core import store as core_store
        from ..core.persona_state import PersonaStateStore, persona_state_write_targets
        cat_dir = Path(guest_session.catalog_dir)
        onboard_dir = Path(guest_session.onboarding_dir)
        index = catalog._path(cat_dir, guest_id)
        files = [onboarding._path(onboard_dir, guest_id), index, catalog._figure_save_path(cat_dir, guest_id, char_id)]
        configured = (
            guest_session.run_dir is not None and guest_session.states_dir is not None
            and guest_session.schema_path is not None
        )
        try:
            json.dumps(block, ensure_ascii=False).encode("utf-8")
            pairs = [(p, p.with_suffix(p.suffix + ".tmp")) for p in files]
            if configured:
                rd, sd = Path(guest_session.run_dir), Path(guest_session.states_dir)
                pairs.append(persona_state_write_targets(sd, guest_id))
            for target, tmp in pairs:
                if not (
                    core_store.write_target_available(target, replace=True)
                    and core_store.write_target_available(tmp)
                ):
                    return "Privates Schreibziel nicht verfügbar."
            data = catalog._load(index)
            entries = data.get("entries") if isinstance(data, dict) else None
            if not isinstance(entries, list):
                return "Ungültiger privater Figurenkatalog."
            for row in entries:
                entry = catalog.CatalogEntry(**row)
                if not isinstance(entry.chrononaut_id, str) or not entry.chrononaut_id:
                    return "Ungültige private Figurenkennung."
            json.dumps(data, ensure_ascii=False).encode("utf-8")
            prior = onboarding.peek(onboard_dir, guest_id)
            if prior is not None:
                json.dumps(prior.__dict__, ensure_ascii=False).encode("utf-8")
            if configured:
                state_store = PersonaStateStore(guest_session.schema_path)
                state = onboarding.prepare_participant_persona_state(state_store, sd, guest_id, char_id, block)
                state_store.validate_state(state)
                json.dumps(state, ensure_ascii=False).encode("utf-8")
                core_store.check_current_save_targets(rd, guest_id, block, state, state_store)
        except (*core_store._PREPARATION_ERRORS, core_store.CurrentSaveUnavailableError) as exc:
            return f"Privater Bestand nicht verwendbar ({type(exc).__name__})."
        return None

    def _writeback_registered_guest_saves(
        self, members_completed: list[str], *,
        context: tuple[str, str, tuple[str, ...], dict[str, str]] | None = None,
    ) -> frozenset[str]:
        """ZR3330-Save-Haertung: `context`
        ist `(table_id, section_id, members, chrononaut_ids)` des TATSAECHLICH
        gerade abgeschlossenen Tisches/Abschnitts -- der einzige echte
        Aufrufer (s. `_run_table_round`) uebergibt ihn direkt aus seinem
        eigenen Scope (derselbe Tisch/Abschnitt, den `run_play_session`
        gerade gespielt hat), KEINE Ableitung aus der zu pruefenden
        Persona-Historie mehr (`old_pair`: ein in sich konsistenter
        Altstand konnte die Pruefung bisher auf seine EIGENEN historischen
        Belege lenken). Fehlt `context` (None), findet KEIN Rueckschreiben
        statt -- kein ungebundener Schreibweg fuer historische/synthetische
        Aufrufer ohne diesen Kontext.

        ZR3330-Save-Haertung ("persoenliche Save-Rueckgabe fehlt"): SYMMETRISCHES Gegenstueck zu
        `register_guest_terminal` -- liest NACH echtem Abschluss
        (`_run_table_round`, `outcome.completion.success`) den JUST
        hostseitig veroeffentlichten Current-Save eines ueber
        `register_guest_terminal` angeschlossenen Gasts
        (`core_store.load_current_save_or_raise` unter DIESEM
        (Host-)`run_dir`/`states_dir`, derselbe Lese-/Autoritaetsweg wie
        jede andere Current-Lektuere) und schreibt ihn in GENAU DESSEN
        EIGENEN privaten Bestand zurueck (`guest_session.onboarding_dir`/
        `catalog_dir`, dieselben Produktfunktionen wie jede andere
        Uebernahme: `catalog.store_figure_save`+`catalog.register`+
        `onboarding.complete_with_save`) -- damit ein SPAETERER, frischer
        Leser auf der PRIVATEN Gastwurzel (neue `TuiSession`, Prozessende,
        KEINE Objektreferenz auf diese Hostsession) die tatsaechliche
        ABSCHLUSSfassung findet, nicht mehr die Startfassung. Betrifft NUR
        Teilnehmer mit `register_guest_terminal` (eigener privater
        Bestand, getrennt vom Host) -- der Host selbst UND ein Gast am
        geteilten Terminal (keine eigene `TuiSession`) bleiben
        UNVERAENDERT (ihr 'privater' Bestand IST der Hostbestand, kein
        zweiter Schreibvorgang noetig). Hat `guest_session` ZUSAETZLICH
        ihr EIGENES `states_dir`/`schema_path` konfiguriert (additiv,
        heute von keinem bestehenden Aufrufer gesetzt), wird dort
        ZUSAETZLICH derselbe Persona-State/Current-Publikationsweg
        (`onboarding.ensure_participant_persona_state`+`core_store.
        publish_current_save`) unter der EIGENEN Gastwurzel nachgezogen --
        kein GM-/Persona-Provideraufruf, reine Dateischreibvorgaenge."""
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            self._last_private_writeback_rejected = frozenset()
            return frozenset()
        from ..core.persona_state import PersonaStateStore
        from ..core import store as core_store
        host_ps_store = PersonaStateStore(schema_path=self.schema_path)
        # ZR3330-Save-Haertung: die
        # `persona_key`s, deren PRIVATE Ruecknahme hier NICHT uebernommen
        # wurde (s. `except ValueError` unten) -- der Aufrufer braucht diese
        # Menge, um `_print_section_completion_card`s `saved_now`-Signal auf
        # GENAU diese Personen zu korrigieren (sonst zeigt die Karte eine
        # falsche "gespeichert"-Zusage fuer einen privaten Stand, der in
        # Wahrheit unveraendert/geschuetzt blieb).
        private_writeback_rejected: set[str] = set()
        # ZR3330-Save-Haertung: erwartete
        # Mitglieder und gebundene Figuren muessen verwendet werden -- die erwartete
        # Figurenbindung je Gast kommt jetzt aus `context` (dem tatsaechlich
        # abgeschlossenen Tisch), NICHT mehr aus der eigenen, moeglicherweise
        # veralteten/ausgetauschten Persona-Historie dieses Gasts.
        context_members = context[2] if context is not None else ()
        context_chrononaut_ids = context[3] if context is not None else {}
        for guest_id, guest_session in self._table_guest_terminals.items():
            if guest_id not in members_completed:
                continue
            if context is None:
                # Kein typisierter Abschlusskontext -- kein ungebundener
                # Schreibweg.
                private_writeback_rejected.add(guest_id)
                continue
            # ZR3330-Save-Haertung: genau einen Rohpuffer fuer Hash, Dekodierung, Validierung und
            # Uebernahme verwenden. `raw_write_sink` nimmt GENAU die
            # Rohbytes auf, die `load_current_save_or_raise` fuer DIESE
            # Dekodierung bereits einmal gelesen hat -- dieselben Bytes
            # dienen unten sowohl der Guard-Hashpruefung als auch (ueber
            # `completed_block`, aus DENSELBEN Bytes dekodiert) der
            # tatsaechlichen Uebernahme. Keine zweite, separate Lesung der
            # Versionsdatei mehr (`between_reads`: die Bytes konnten
            # zwischen zwei getrennten Lesungen wechseln).
            raw_write_sink: dict = {}
            try:
                completed_block = core_store.load_current_save_or_raise(
                    self.run_dir, guest_id, host_ps_store, states_dir=self.states_dir,
                    raw_bytes_sink=raw_write_sink,
                )
            except core_store.CurrentSaveUnavailableError:
                # ZR3330-Save-Haertung (read_error): ein Lesefehler GENAU HIER verhindert
                # jedes Rueckschreiben in den privaten Bestand dieses Gasts
                # (unveraendert, s.u.) -- betraf bisher aber NICHT die
                # Kartenanzeige: ohne diesen Eintrag in `private_writeback_
                # rejected` zeigte `_print_section_completion_card` trotz
                # NIE geschriebenem privatem Stand faelschlich den
                # "Gueltiger neuer Spielstand gespeichert"-Erfolgstext -- der
                # gefangene Fehler zaehlte bisher NUR als Ablehnung, wenn er
                # aus `onboarding.complete_with_save` kam (s. `except
                # ValueError` unten). Derselbe Schutz gilt jetzt fuer BEIDE
                # Ablehnungsursachen gleich. Kein Rueckschreiben eines
                # moeglicherweise veralteten/falschen Stands (dieselbe
                # Vorsicht wie `_resolve_active_save`s `unresolved`-Pfad).
                private_writeback_rejected.add(guest_id)
                continue
            if completed_block is None:
                # ZR3330-Save-Haertung (`guest.missing`): dieser Zweig wird NICHT nur bei
                # einem echten Erstzustand (kein Vorgaengersave) erreicht,
                # sondern auch, wenn die referenzierte Versionsdatei
                # tatsaechlich existierte, aber inhaltlich kein Save-Objekt
                # trug (z.B. literales JSON `null`) -- `load_current_save_
                # or_raise` wirft dafuer KEINE `CurrentSaveUnavailableError`
                # (gueltiges JSON, kein Lese-/Parsefehler). Fuer einen
                # Gast, der laut `members_completed` bereits erfolgreich
                # geharvestet wurde, ist `None` deshalb GENAUSO eine
                # fehlgeschlagene private Uebernahme wie jeder andere hier
                # abgefangene Ablehnungsgrund -- vorher fehlte GENAU dieser
                # Eintrag in `private_writeback_rejected`, wodurch die
                # Karte trotz NIE geschriebenem privatem Stand faelschlich
                # den Erfolgstext zeigte.
                private_writeback_rejected.add(guest_id)
                continue
            if not isinstance(completed_block, dict):
                # ZR3330-Save-Haertung (`guest.wrong_type`): eine gueltig geparste, aber
                # NICHT-dict-foermige Current-Save-Version (z.B. `[]`) ist
                # hier KEIN Save-Objekt -- kontrollierte Ablehnung VOR jedem
                # Zugriff auf `characters[...]`, statt eines ungefangenen
                # `AttributeError`, das bisher die Verarbeitung JEDES
                # weiteren registrierten Gasts mit abbrach.
                private_writeback_rejected.add(guest_id)
                continue
            # ZR3330-Save-Haertung: die
            # Soll-Identitaet kommt aus dem bestaetigten Tisch-/Abschluss-
            # kontext (`host_ps_store`s bereits VOR dieser Runde gebundenes
            # `plays_char.character_id`, s. `onboarding.ensure_participant_
            # persona_state`) -- NICHT aus dem gelesenen Block selbst (die
            # Figur im Block kann ihre eigene Zugehoerigkeit nicht
            # bestaetigen). Zusaetzlich muessen GENAU diese gelesenen Bytes
            # durch GENAU den zugehoerigen, auf die LIVE-Sequenz dieser
            # Person gebundenen Abschluss-Guard bestaetigt sein (
            # `_confirmed_guest_save_identity`, s. dort) -- das faengt eine
            # schemafaehige Drift bei gleicher Figuren-ID (`same_id_
            # drift`) UND einen zufaellig hash-passenden, aber laengst
            # ueberholten Guard einer frueheren Sektion (`history_
            # stale`) ab, die eine reine ID-/Irgendein-Hash-Pruefung nicht
            # sieht.
            try:
                host_state = host_ps_store.load_state(guest_id, states_dir=self.states_dir)
            except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
                # ZR3330-Save-Haertung (`state_bad_second`): dieser ZWEITE Persona-State-
                # Read (der erste geschah bereits INNERHALB von `load_
                # current_save_or_raise` oben, um die Live-Referenz
                # aufzuloesen) las bisher NUR `FileNotFoundError` ab --
                # zwischenzeitlich defektes JSON (z.B. durch einen externen
                # Schreibfehler GENAU zwischen beiden Lesungen) brach als
                # ungefangener Fehler die gesamte Methode ab und nahm damit
                # JEDEM WEITEREN registrierten Gast (auch einem voellig
                # gesunden) seine private Uebernahme. Ein unlesbarer
                # zweiter State ist fuer DIESEN EINEN Gast GENAUSO eine
                # fehlende Bindung wie ein fehlender State (unten:
                # `expected_char_id is None` -> kontrollierte Ablehnung,
                # kein Rueckschreiben) -- jeder ANDERE Gast wird unabhaengig
                # davon unten unveraendert weiterverarbeitet.
                host_state = None
            # ZR3330-Save-Haertung: die
            # Soll-Figur kommt aus `context_chrononaut_ids` (dem tatsaechlich
            # abgeschlossenen Tisch) -- VORHER wurde sie aus `host_state`s
            # eigenem `plays_char.character_id` abgeleitet, derselben Datei,
            # die ein Altstand-Tausch (`old_pair`) ersetzen konnte.
            expected_char_id = context_chrononaut_ids.get(guest_id)
            if (
                not isinstance(expected_char_id, str) or not expected_char_id
                or guest_id not in context_members
                or not self._confirmed_guest_save_identity(
                    guest_id, expected_char_id, host_state, raw_write_sink.get("raw_bytes"),
                    context=context,
                )
            ):
                # `wrong_owner`/`same_id_drift`: die gelesenen Bytes
                # entsprechen keinem bestaetigten Abschluss-Guard fuer GENAU
                # diese Person+Figur -- kein Vertrauen auf unbestaetigte/
                # moeglicherweise veraenderte Bytes, kein Rueckschreiben.
                private_writeback_rejected.add(guest_id)
                continue
            char_id = zeitriss_saves.block_char_id(completed_block)
            if char_id is None or char_id != expected_char_id:
                # ZR3330-Save-Haertung (`guest.no_id`): derselbe Fall wie direkt oberhalb,
                # nur fuer einen strukturell geladenen, aber ID-losen Block
                # (z.B. eine Versionsdatei ohne `characters[0].id`) -- auch
                # dieser Fall ist fuer einen laut `members_completed`
                # bereits erfolgreich geharvesteten Gast eine fehlgeschlagene
                # private Uebernahme, kein stiller Normalfall. Ein Block mit
                # ABWEICHENDER eigener ID (`char_id != expected_char_id`)
                # ist zusaetzlich ein Widerspruch zur
                # bestaetigten Identitaet, selbst wenn die Guard-Bindung
                # oben aus irgendeinem Grund bestand.
                private_writeback_rejected.add(guest_id)
                continue
            # Vor dem ersten privaten Write fuer GENAU diesen Gast: die
            # nachweislich benoetigten Ziele (Onboarding/Katalog/Figursave,
            # optional der eigene Persona-/Current-Speicher) auf bereits
            # vorhandene Konflikte pruefen -- erkannt, bevor irgendetwas
            # fuer diesen Gast geschrieben wird, kein pauschaler Catch nach
            # einer bereits begonnenen Teilveroeffentlichung.
            conflict = self._private_guest_write_conflict(guest_session, guest_id, char_id, completed_block)
            if conflict is not None or not ZeitrissHarvestValidator().validate_block(completed_block, char_id):
                private_writeback_rejected.add(guest_id)
                continue
            onboarding.start_or_resume(guest_session.onboarding_dir, guest_id)
            try:
                onboarding.complete_with_save(
                    guest_session.onboarding_dir, guest_id, completed_block, ZeitrissHarvestValidator(), char_id,
                )
            except ValueError:
                # ZR3330-Save-Haertung: der private Stand bleibt bei nicht
                # annehmbarer Rueckgabe geschuetzt -- der hostseitig
                # veroeffentlichte Stand kann eine EHRLICHE best-effort-
                # Rettung mit verbleibenden Strukturfehlern sein (`store.
                # complete_section(best_effort=True)`) -- GENAU dafuer wirft
                # `onboarding.complete_with_save` kontrolliert `ValueError`
                # (derselbe Validator wie ueberall, NICHT gelockert). Diese
                # eine, ERWARTETE Ablehnung darf NICHT ungefangen bis zum
                # Aufrufer durchreichen (das wuerde die Karte/die Abarbeitung
                # ANDERER registrierter Gaeste abbrechen) -- der PRIVATE
                # Bestand dieses EINEN Gasts bleibt dabei unveraendert/
                # geschuetzt (kein Teilschreibvorgang: weder `onboarding.
                # complete_with_save` selbst noch die folgenden Katalog-/
                # Persona-State-Writes laufen fuer `guest_id`), jeder ANDERE
                # registrierte Gast wird unabhaengig davon unten unveraendert
                # weiterverarbeitet.
                private_writeback_rejected.add(guest_id)
                continue
            catalog.store_figure_save(guest_session.catalog_dir, guest_id, char_id, completed_block)
            catalog.register(guest_session.catalog_dir, catalog.CatalogEntry(
                participant_id=guest_id, chrononaut_id=char_id, persona_key=guest_id,
            ))
            if (
                guest_session.run_dir is not None
                and guest_session.states_dir is not None
                and guest_session.schema_path is not None
            ):
                guest_ps_store = PersonaStateStore(schema_path=guest_session.schema_path)
                onboarding.ensure_participant_persona_state(
                    guest_ps_store, guest_session.states_dir, guest_id, char_id, completed_block,
                )
                core_store.publish_current_save(
                    guest_session.run_dir, guest_id, completed_block, guest_ps_store, guest_session.states_dir,
                )
        # Instanzgebundenes Gedaechtnis (NICHT nur der Rueckgabewert):
        # `_print_section_completion_card` wird teils DIREKT (ohne den
        # vollen `_run_table_round`-Orchestrierungsweg) auf DEMSELBEN
        # Host-Objekt aufgerufen -- s. dortiger Check. Wird bei JEDEM
        # Aufruf GANZ neu gesetzt (kein Akkumulieren ueber mehrere Runden
        # hinweg -- eine spaetere, tatsaechlich erfolgreiche Ruecknahme
        # fuer denselben Gast darf eine fruehere Ablehnung nicht dauerhaft
        # nachwirken lassen).
        self._last_private_writeback_rejected = frozenset(private_writeback_rejected)
        return self._last_private_writeback_rejected

    def _readline(self, prompt: str) -> str:
        try:
            return self._input(prompt)
        except EOFError as e:
            raise EndOfInput() from e

    def _claim_aware_readline(self, prompt: str) -> str:
        """R5 FIX1 (01_NACHZUG.md Arbeitsblock 1 Punkt 2, R4-RETURN-CODE-
        EVIDENCE-REVIEW.md F1, PLAYER-UX-REVIEW.md UX-R4-01): verallgemeinert
        das mit R4 FIX6 eingefuehrte Einzelleser-Suspend-Gate (urspruenglich
        NUR fuer den Menue-Loop-Toplevel-Read, s. `_readline_guest_menu`) auf
        JEDEN blockierenden Konsum eines per `register_guest_terminal`
        angeschlossenen Gast-Terminals -- insbesondere die bisher
        unkoordinierten Reads des Tisch-Untermenues (`_cmd_menu_tisch`) und
        jeden anderen `_readline_with_controls`-Aufruf auf einem solchen
        Terminal. Vorher benutzte NUR der Toplevel-Read dieses Suspend-Gate;
        `_readline_with_controls` (von Untermenues, Erschaffungsdialogen,
        Abschlusskarten-Folgeaktionen etc. genutzt) las bisher IMMER direkt
        und konkurrierte so mit einem host-getriebenen Claim-Read um
        dieselbe FIFO (F1/UX-R4-01: Tisch-Untermenue-Read bei der alten
        Zeile 1992, Abschlusskarten-Read bei der alten Zeile 8617).

        Mechanismus (unveraendert gegenueber der bisherigen
        `_readline_guest_menu`-Logik, nur umbenannt/wiederverwendbar
        gemacht): OHNE registriertes Gast-Terminal ODER OHNE einen vom
        Aufrufer gesetzten `_input_ready_fn` (jeder bestehende Aufrufer/
        Test, Default-Solo-/Operatorsession) bleibt dies bytegleich der
        direkte `_readline`-Aufruf. NUR fuer ein registriertes Gast-Terminal
        MIT `_input_ready_fn` (von `scripts/mmo_sim.py` fuer die FIFO-
        Eingabe gesetzt): `_input_ready_fn(timeout)` prueft NICHT-
        KONSUMIEREND (select-basiert, dieselbe 0.2s-Backoff-Kadenz wie der
        bestehende Kontroll-FIFO-Leser `_fifo_control_line_source`), ob
        bereits eine vollstaendige Zeile wartet, OHNE sie zu lesen. Ist
        `_host_terminal_claimed` gesetzt (ein host-getriebener Round-/
        Dialog-/Karten-Read fuer GENAU dieses Terminal laeuft gerade, s.
        `_HumanDriver.decide`, `_dispatch_completion_card_choice`), wird
        NICHT konsumiert -- diese Methode parkt (kurzer Sleep) und prueft
        erneut, bis der Claim wieder frei ist. Erst wenn der Claim zum
        Zeitpunkt des tatsaechlichen Konsums (dem nachfolgenden `_readline`-
        Aufruf) frei ist, wird die Zeile gelesen -- der erneute Claim-Check
        UNMITTELBAR vor diesem Aufruf schliesst das Fenster, in dem ein
        Claim genau zwischen Bereitschafts-Check und Konsum dazukommen
        koennte (Zeile bleibt bis dahin unkonsumiert in der FIFO, kein
        Verlust, da ein reiner `select`-Bereitschafts-Check nichts liest).

        Kein Hang/Deadlock: jeder host-getriebene privilegierte Read (der
        den Claim selbst SETZT) ruft `_readline_with_controls(...,
        bypass_claim=True)` auf und geht damit NIE ueber diese Methode --
        er claimt VOR seinem eigenen Read und clearet IMMER in einem
        `finally` danach (s. `_HumanDriver.decide`,
        `_dispatch_completion_card_choice`-Aufrufer) -- der Claim ist also
        niemals dauerhaft gesetzt, dieser Menue-/Untermenue-Loop wartet
        hoechstens fuer die Dauer EINES echten Spielzugs/einer Reflexion/
        einer Kartenauswahl, nie unbegrenzt.

        Verschachtelter Read DESSELBEN Threads (R5 FIX1): haelt der host-
        getriebene Thread den Claim bereits (z.B. eine Abschlusskarten-
        Folgeaktion wie `io._cmd_menu_tisch()`, intern wieder ueber
        `_readline_with_controls` lesend, OHNE dass jede verschachtelte
        Methode einen eigenen `bypass_claim` durchreichen muesste), erkennt
        `_host_terminal_claim_owner is threading.current_thread()` dies und
        liest direkt -- NUR ein FREMDER Thread (der eigentliche Gast-Menue-
        Loop) parkt weiterhin."""
        if not self._is_registered_guest_terminal or self._input_ready_fn is None:
            return self._readline(prompt)
        # R3 U1 (01_NACHZUG.md §21, schliesst die belegte R2-C1-Prompt-
        # Timingkante): die richtige Aufforderung EINMAL sichtbar machen,
        # BEVOR auf Eingabebereitschaft gewartet wird. Vorher gab der
        # getimede Pfad das Menueprompt erst beim tatsaechlichen Konsum aus
        # (nach gemeldeter Bereitschaft) -- der per FIFO angeschlossene Gast
        # sah seine Aufforderung also nie rechtzeitig und musste blind
        # tippen. Die Zeile wird danach OHNE erneutes Prompt konsumiert
        # (`self._readline("")`), damit keine doppelt sichtbare Frage am
        # (geteilten) Gastschirm entsteht. Der Einzelleser-/Claimschutz unten
        # bleibt unveraendert: uebernimmt spaeter ein host-getriebener Round-/
        # Dialogleser den Kanal (Claim), parkt der Konsum weiter -- die bereits
        # gezeigte Aufforderung bleibt die gueltige offene Frage und wird NICHT
        # erneut ausgegeben.
        if prompt:
            self._print(prompt)
        while True:
            if self._host_terminal_claimed.is_set():
                if self._host_terminal_claim_owner is threading.current_thread():
                    # Verschachtelter Read desselben claim-haltenden Threads
                    # (s. Docstring) -- NICHT auf den eigenen Claim warten.
                    # Prompt wurde oben bereits einmal sichtbar gemacht --
                    # hier NUR noch konsumieren, ohne es erneut auszugeben.
                    return self._readline("")
                time.sleep(0.05)
                continue
            try:
                ready = self._input_ready_fn(0.2)
            except (OSError, ValueError):
                ready = False
            if not ready:
                continue
            # R5 C (01_NACHZUG.md §4, GUEST-OPERATOR.md §5): Claim-Recheck UND
            # Konsum ATOMAR unter dem gemeinsamen Ausschluss-Lock. Der host-
            # getriebene Read setzt seinen Claim UNTER demselben Lock (s.
            # `_HumanDriver.decide`) -- damit ist das fruehere TOCTOU-Fenster
            # geschlossen: entweder haelt dieser Thread den Lock und sieht den
            # Claim NICHT gesetzt (dann war es zum Konsumzeitpunkt wirklich der
            # Gast-Lesepfad und genau diese eine Zeile wird hier konsumiert),
            # ODER der Host hat den Claim bereits (unter dem Lock) gesetzt und
            # der Recheck parkt erneut, OHNE zu konsumieren (die Zeile bleibt in
            # der FIFO fuer den Host-Read). Kein Deadlock: der Lock wird nur fuer
            # den Recheck + den EINEN `_readline`-Konsum gehalten, der Host haelt
            # ihn nur fuer das kurze Claim-Setzen.
            with self._terminal_read_lock:
                if self._host_terminal_claimed.is_set():
                    continue
                # R7-Nachzug A2 (01_NACHZUG.md A2, GENERAL-REVIEW.md §3
                # "Bereitschaftspruefung vor dem Lock und spaeterer
                # blockierender Read ohne erneute Bereitschaftspruefung"):
                # das obige `ready` (Zeile ~1292) wurde AUSSERHALB dieses
                # Locks geprueft -- zwischen diesem Check und der
                # Lockuebernahme kann der privilegierte host-getriebene Read
                # (`_HumanDriver.decide`, derselbe Lock beim Claim-Setzen,
                # s. oben) die URSPRUENGLICH bereite Zeile bereits
                # konsumiert UND seinen Claim wieder freigegeben haben,
                # BEVOR dieser Thread hier ankommt -- der Claim-Recheck
                # direkt darueber sieht dann faelschlich "frei". Ohne
                # diesen zusaetzlichen, ebenfalls NICHT-konsumierenden
                # Bereitschafts-Recheck (derselbe `_input_ready_fn`,
                # Timeout 0 -- reiner Sofort-Poll, keine neue Wartezeit)
                # wuerde der folgende `_readline("")` dann BLOCKIEREND auf
                # eine NOCH NICHT getippte neue Zeile warten, WAEHREND
                # dieser Lock gehalten bleibt (der `with`-Block endet erst
                # bei Rueckkehr) -- der naechste host-getriebene Read kann
                # dann seinen eigenen Claim (ebenfalls unter diesem Lock,
                # `_HumanDriver.decide`/9459ff) nicht mehr setzen und sein
                # Aktions-/Notizprompt erscheint nie (genau der in
                # `repeat-proof.txt` beobachtete ausbleibende Prompt). Bei
                # "immer noch bereit" (kein Interleaving) ist dieser Poll
                # sofort wahr -- bytegleiches Verhalten/Timing fuer den
                # normalen Einzelleser-Fall ohne Host-Konkurrenz.
                try:
                    still_ready = self._input_ready_fn(0)
                except (OSError, ValueError):
                    still_ready = False
                if not still_ready:
                    continue
                # R3 U1: Prompt wurde oben bereits einmal sichtbar gemacht --
                # hier NUR noch konsumieren, ohne es erneut auszugeben.
                return self._readline("")

    def _readline_guest_menu(self, prompt: str) -> str:
        """R4 FIX6 (ZR-BETREIBER-GASTERSCHAFFUNG-20261104-R4, "Keine
        konkurrierenden Leser desselben Eingabekanals; keine zufaellige
        Befehlsweitergabe an den GM"): Einzelleser-Koordination fuer den
        Menue-Loop-Toplevel-Read (`run()`, Boot-Auswahl) EINES per
        `register_guest_terminal` angeschlossenen Gast-Terminals.

        R5 FIX1: delegiert jetzt an `_claim_aware_readline` (s. dort fuer
        den vollstaendigen Mechanismus) -- EIN gemeinsamer Mechanismus statt
        einer zweiten Kopie, da `_readline_with_controls` denselben
        Mechanismus jetzt ebenfalls fuer ihre eigenen Konsumaufrufe nutzt
        (Untermenues, Erschaffungsdialoge, Abschlusskarten-Folgeaktionen)."""
        return self._claim_aware_readline(prompt)

    # UX04/05 (02 §C, "Einmaliger zentraler, kontextbewusster Bedienvertrag
    # statt ad-hoc-Abfangen in zehn Dialogen"): EIN gemeinsamer Satz
    # reservierter Steuerzeilen, erreichbar an den wesentlichen Prompts
    # (Boot-Auswahl, Erschaffungsantwort, Spielzug) -- Hilfe/Stand/Verlauf
    # geben NUR Information zurueck und fragen DIESELBE Zeile erneut ab
    # (kein Zugverbrauch, kein GM-/Persona-Call, bisherige Auswahl/Text
    # bleibt unberuehrt, weil der Aufrufer bei 'help'/'status'/'history'
    # schlicht nie verlassen wird). `/zurueck`/`/abbrechen`/`/pause` werden
    # NICHT hier interpretiert -- das bleibt Sache des jeweiligen Aufrufers
    # (unterschiedliche Bedeutung je Kontext, 02 §C: Abbruch waehrend eines
    # offenen Abschnitts heisst Pause, nicht Rollback). Ein literaler Text,
    # der wie eine Steuerzeile aussieht, bleibt ueber ein fuehrendes '\'
    # eingebbar (Escape, s. 02 §C 'erklaerte Escape-/Texteingabe').
    _CONTROL_TOKENS = ("/zurueck", "/abbrechen", "/pause", "/stand", "/verlauf", "/bogen")

    def _control_help_text(self, context: str, *, is_leader: bool = True) -> str:
        # W24b (BRIEF-W24b.md Punkt 3): die vorherige PAUSCHALE Zusage
        # "/abbrechen (Vorgang verwerfen)" war ueberall dieselbe, obwohl die
        # tatsaechliche Wirkung je Kontext unterschiedlich ist (s. die
        # einzelnen `control in ("zurueck", "abbrechen", "pause")`-Zweige
        # dieser Datei): NUR waehrend eines laufenden Spielabschnitts
        # (Kontext "Spielzug") wirkt `/abbrechen` wie `/pause` (02 §C, kein
        # Rollback). An jedem Erschaffungs-/Auswahl-/Importkontext dagegen
        # verwirft es NUR die gerade offene, unbestaetigte Eingabe/Auswahl
        # dieses Schritts -- bereits gespeicherte/veroeffentlichte Figuren-
        # und Erschaffungsdaten bleiben unveraendert und fortsetzbar,
        # NIEMALS werden dabei schon publizierte Bytes geloescht.
        #
        # ZR-VOLLENDUNG-OHNE-LAN-20261106-R1 (01_AUFTRAG §4, 02_ABNAHME V4):
        # die bisherige "Spielzug"-Zeile sagte PAUSCHAL "wie /pause", obwohl
        # der tatsaechliche `_run_table_round.decide()`-Zweig (s. dort) DREI
        # Faelle unterscheidet: ohne Betreiber-Admissionsbindung bleibt
        # '/abbrechen' reine Pause; AN einem Betreiber-Tisch VOR dem
        # gemeinsamen Abschluss-Entscheid (`request_table_stop` -> decision
        # 'stopped') ist es ein echter, ENDGUELTIGER Verwurf des Abschnitts;
        # NACH gewonnenem Entscheid ('plan_committed') nur noch Restabschluss
        # des bereits angenommenen Fortschritts (kein Rollback). Die Hilfe am
        # Spielzug-Prompt kennt die aktuelle Tischbindung nicht und nennt
        # deshalb beide Wege ehrlich nebeneinander, statt nur Pause.
        if context == "Spielzug":
            abbrechen_line = (
                "/abbrechen (ohne Betreiber-Tisch waehrend dieses laufenden Abschnitts wie "
                "/pause: kontrolliert pausieren, kein Rollback; an einem Betreiber-Tisch "
                "dagegen VOR dem gemeinsamen Abschluss-Entscheid ein echter, ENDGUELTIGER "
                "Verwurf des Abschnitts und NACH dem Entscheid nur noch Restabschluss des "
                "bereits angenommenen Fortschritts -- ebenfalls kein Rollback)"
            )
            # R5 FIX3a (01_NACHZUG.md Arbeitsblock 1 Punkt 3, F3/UX-R4-03):
            # `!save`/`!speichern` (`domain.zeitriss.policy.SAVE_COMMANDS`,
            # `is_save_command`) war bereits die bestehende, voll
            # funktionsfaehige Abschlussaktion -- NUR an dieser Hilfe (und
            # damit am Spielzug-Weg) bisher unsichtbar, nur aus externer
            # Doku bekannt. Keine neue Saveautoritaet/-architektur: derselbe
            # Leader-Textbefehl, den `core/runtime.py:SectionRuntime.
            # completion_hit` (`explicit_completion_attempt`) und `policy.
            # build_save_command_completion_fallback` bereits auswerten. Die
            # fachliche Voraussetzung (sicherer HQ-/Debriefkontext) bleibt
            # bei der bestehenden SaveGuard -- lehnt sie ab, erklaert die SL
            # selbst ueber ihre bestehende feste Meldung ("SaveGuard: <Grund>
            # - HQ-Save gesperrt.", `policy.is_saveguard_rejection`), die wie
            # jede andere SL-Antwort am Bildschirm erscheint. Nur der Leader
            # (`last_leader_input`, `core/runtime.py`) kann damit abschliessen
            # -- ein Gast sieht hier ehrlich, dass dies nicht sein eigener
            # Befehl ist, statt eine Illusion falscher Wirkung zu erzeugen.
            if is_leader:
                save_line = (
                    "!save bzw. !speichern (schliesst den Abschnitt regulaer ab, wenn ein "
                    "sicherer HQ-/Debriefkontext vorliegt -- sonst erklaert die Spielleitung "
                    "selbst die fehlende Voraussetzung; kein Sofortspeichern, keine neue "
                    "Saveautoritaet)"
                )
            else:
                save_line = (
                    "!save bzw. !speichern schliesst den Abschnitt ab -- NUR wirksam, wenn "
                    "die Leitung (Leader) dieser Runde es sendet, nicht bei einem Gastbeitrag"
                )
        else:
            abbrechen_line = (
                "/abbrechen (verwirft nur die gerade offene, unbestaetigte Eingabe/"
                "Auswahl dieses Schritts -- bereits gespeicherte/veroeffentlichte "
                "Daten bleiben unveraendert und fortsetzbar, nie geloescht)"
            )
            save_line = None
        save_segment = f" · {save_line}" if save_line else ""
        return (
            f"Hilfe ({context}): /zurueck (eine Ebene zurueck) · {abbrechen_line} · /stand "
            "(aktueller Stand) · /verlauf (bisherige SL-Antworten dieses Schritts) · "
            "/bogen (eigener Charakterbogen, letzter gespeicherter Stand -- lokal, kein "
            "GM-Aufruf, kein Zugverbrauch) · "
            "/pause (kontrolliert pausieren -- der zuletzt gueltige, bereits gespeicherte "
            f"Stand bleibt erhalten, kein Datenverlust){save_segment}. '?' oder '/hilfe' "
            "zeigt diesen Text erneut, verbraucht keinen Zug/Request. Text, der wie "
            "eine Steuerzeile aussieht, aber als normaler Text gemeint ist: mit "
            "fuehrendem '\\' eingeben (z.B. '\\/pause' wird als Text '/pause' gesendet)."
        )

    def _readline_with_controls(
        self, prompt: str, *, context: str, history: list[str] | None = None,
        speaker_pid: str | None = None, bypass_claim: bool = False, is_leader: bool = True,
    ) -> tuple[str, str | None]:
        """Liest eine Zeile und erkennt die reservierten Steuerzeilen oben.
        Liefert `(text, control)` — `control` ist `None` fuer normalen
        Nutztext (inkl. entschaerftem Escape-Text), sonst einer der Werte in
        `_CONTROL_TOKENS` (ohne fuehrenden Slash: 'zurueck'/'abbrechen'/
        'pause'/'stand'/'verlauf' werden bereits HIER fuer Stand/Verlauf
        beantwortet und erneut abgefragt — nur 'zurueck'/'abbrechen'/'pause'
        werden an den Aufrufer zurueckgereicht, weil deren Wirkung vom
        jeweiligen Kontext abhaengt).

        R5 FIX1 (01_NACHZUG.md Arbeitsblock 1, F1/UX-R4-01): der tatsaechliche
        Konsum geht jetzt standardmaessig ueber `_claim_aware_readline` --
        JEDER Aufruf auf einem per `register_guest_terminal` angeschlossenen
        Gast-Terminal (Tisch-Untermenue, Erschaffungsdialoge, Abschlusskarten-
        Folgeaktionen etc.) wartet damit korrekt, waehrend ein host-
        getriebener Claim auf GENAU diesem Terminal aktiv ist, statt
        unkoordiniert um dieselbe FIFO zu konkurrieren. `bypass_claim=True`
        ist AUSSCHLIESSLICH fuer die wenigen host-getriebenen Aufrufer
        reserviert, die den Claim fuer GENAU diesen Read selbst SETZEN
        (`_HumanDriver.decide`, der Rundenbeitritts-Consent und der
        Abschlusskarten-Dispatcher) -- ohne diesen Bypass wuerde so ein
        Aufrufer auf seinen EIGENEN, soeben gesetzten Claim warten
        (Deadlock). Jeder bestehende Aufrufer OHNE registriertes Gast-
        Terminal (Default-Solo-/Operatorsession) bleibt unabhaengig von
        `bypass_claim` bytegleich beim direkten `_readline`-Aufruf (s.
        `_claim_aware_readline`s eigener Bypass-Zweig).

        WICHTIG (02 §C): ein bare `?` zaehlt NUR, wenn es die GESAMTE
        (getrimmte) Eingabe ist — ein Fragezeichen irgendwo im Satz bleibt
        unveraendert Nutztext, da hier auf Gleichheit, nicht auf Teilstring
        geprueft wird.

        G04/UX20 (General-Befund G04, W3-Hunk selektiv uebernommen, s.
        W3-REUSE.md): `speaker_pid` (optional, Default `None` ->
        `self.participant_id`, unveraendertes Verhalten fuer JEDEN
        bestehenden Aufrufer ohne dieses Argument) laesst `/stand` den Stand
        der GERADE EINGEBENDEN Person zeigen, nicht pauschal den aeusseren
        Sessionteilnehmer -- `_HumanDriver.decide()` (geteiltes Terminal,
        mehrere Menschen) uebergibt hier ihre eigene `_pid`.

        G04/UX20 `/verlauf`: zeigt nicht mehr nur still `history[-10:]` --
        eine wiederholte `/verlauf`-Eingabe INNERHALB desselben Prompts
        blaettert sichtbar weiter zurueck (10er-Seiten), bis der Anfang der
        vollstaendig erhaltenen (nie gekuerzten) Historie erreicht ist. Nur
        die ANZEIGE blaettert -- `history` selbst und der an das Modell
        gehende Kontext bleiben unveraendert/vollstaendig."""
        verlauf_shown = 0
        while True:
            raw = self._readline(prompt) if bypass_claim else self._claim_aware_readline(prompt)
            stripped = raw.strip()
            key = stripped.lower()
            if key.startswith("\\/") or key.startswith("\\?"):
                return raw[1:], None
            if key in ("?", "/hilfe", "/?"):
                self._print(self._control_help_text(context, is_leader=is_leader))
                continue
            if key == "/stand":
                card = self._build_resume_card(participant_id=speaker_pid)
                if card is None:
                    self._print("Kein aktueller Stand vorhanden.")
                else:
                    detail = render_boot_menu(card)
                    stand_lines = [ln for ln in detail.splitlines() if ln.strip().startswith("Fortsetzen:")]
                    self._print(stand_lines[0].strip() if stand_lines else "Stand vorhanden, keine Fortsetzen-Zeile.")
                continue
            if key == "/verlauf":
                if not history:
                    self._print("Kein bisheriger Verlauf in diesem Schritt.")
                else:
                    total = len(history)
                    page_size = 10
                    end = max(0, total - verlauf_shown)
                    start = max(0, end - page_size)
                    page = history[start:end]
                    for line in page:
                        self._print(line)
                    verlauf_shown += len(page)
                    if start > 0:
                        self._print(f"... {start} weitere, aeltere Eintraege -- '/verlauf' erneut fuer mehr.")
                    else:
                        self._print(f"(Anfang des Verlaufs erreicht, {total} Eintraege gesamt.)")
                continue
            if key == "/bogen":
                # WP-P2-B: lokaler, read-only Charakterbogen -- verbraucht
                # KEINEN Zug/Request, derselbe Prompt (`continue`) laeuft
                # danach unveraendert weiter, exakt wie '/stand'/'/verlauf'
                # oben. Ingame bleibt '!bogen' (ohne Slash) unveraendert ein
                # an die SL weitergereichter Text/GM-Befehl -- NUR die
                # Slash-Form wird hier abgefangen.
                self._cmd_show_bogen(speaker_pid=speaker_pid)
                continue
            if key == "/zurueck":
                return raw, "zurueck"
            if key == "/abbrechen":
                return raw, "abbrechen"
            if key == "/pause":
                return raw, "pause"
            return raw, None

    class _ParticipantFocusGuard:
        """UX07 (02 §D.2, 'Die anschliessende Erschaffung oder der Import
        laufen nach bewusster Fokusuebernahme unter GENAU ihrer ID'):
        schaltet `session.participant_id` NUR fuer die Laufzeit des
        `with`-Blocks auf eine andere, bereits registrierte ID um und
        restauriert sie IMMER (auch bei Exception/EOF) danach. Aendert
        NICHTS an `_cmd_new_or_switch_character`/`_cmd_import`/deren
        Hilfsmethoden selbst -- die lesen/schreiben bereits korrekt ueber
        `self.participant_id`, der strukturelle Mangel war nur das Fehlen
        eines UI-Wegs, diesen Zeiger temporaer und bewusst zu wechseln
        (OFFENE_BEDIENBEFUNDE.md Punkt 6 referenziert dieselbe Luecke fuer
        den Rollentausch-Fall; dies ist der enger gefasste, tatsaechlich
        beauftragte Fall: eine NEU registrierte Person bekommt ihre EIGENE
        erste Figur, kein Rollentausch einer bestehenden Figur)."""

        def __init__(self, session: "TuiSession", target_pid: str):
            self._session = session
            self._target = target_pid
            self._original: str | None = None

        def __enter__(self) -> "TuiSession":
            self._original = self._session.participant_id
            self._session.participant_id = self._target
            return self._session

        def __exit__(self, exc_type, exc, tb) -> bool:
            self._session.participant_id = self._original
            return False

    def _cmd_register_new_person(self) -> None:
        """UX07: registriert eine NEUE lokale Person ueber die VORHANDENE
        `ParticipantRegistry` (keine zweite Personendatenwelt, derselbe
        Speicherort wie `_local_round_select_humans`), bestaetigt die
        Fokusuebernahme (wiederverwendet `_local_round_handoff`, derselbe
        bewusste Uebernahme-Vertrag wie bei einer Terminaluebergabe) und
        laesst die Person DANACH unter GENAU ihrer eigenen ID eine Figur
        erschaffen oder importieren -- ohne `--participant`/CLI-Neustart.
        Abbruch/EOF an jedem Schritt: klarer Rueckweg, KEINE Aenderung
        (Registrierung bleibt bestehen, falls bereits geschrieben; keine
        Figur wird ohne bestaetigte Fokusuebernahme angelegt).

        G05/P07 (General-Befund 'P07_REGISTRATION_IGNORES_FOREIGN_WRITER'):
        derselbe Lab-Owner-Guard wie `_cmd_new_or_switch_character`/
        `_cmd_import` jetzt VOR dem ersten Registry-Write dieses Wegs --
        vorher pruefte nur der frueh im Skript laufende Guard
        (`scripts/mmo_sim.py:_foreign_active_lab_owner`), ein WAEHREND einer
        bereits offenen TUI aktiv werdender fremder Lab-Lauf blieb fuer
        'registrieren' unbewacht. Kein fremdes Lock wird geloescht oder
        uebernommen, keine neue Ownerregel -- derselbe rein lesende
        `active_lock_pid`-Guard wie ueberall sonst.

        G02/P01 (General-Befund 'P01_CONTROL_AS_PERSON_NAME', W3-Hunk
        selektiv uebernommen, s. W3-REUSE.md): der Namensprompt nutzt jetzt
        denselben kontextbewussten Leser (`_readline_with_controls`) statt
        eines rohen `_readline` -- '/abbrechen'/'/zurueck'/'/pause' werden
        dadurch als Abbruch verarbeitet statt woertlich als Anzeigename
        gespeichert zu werden ('?'/'/hilfe'/'/stand'/'/verlauf' bleiben wie
        ueberall reine Information, kein Zugverbrauch, derselbe Prompt wird
        danach erneut gestellt). Ein literaler Text, der wie eine Steuerzeile
        aussieht, bleibt ueber das erklaerte fuehrende '\\' eingebbar."""
        if self._lab_active_guard("Registrierung"):
            return
        from ..registry.participants import ParticipantRegistry

        try:
            display, control = self._readline_with_controls(
                "Name der neuen lokalen Person (leer = abbrechen): ",
                context="Neue Person registrieren",
            )
        except EndOfInput:
            self._print("\nRegistrierung abgebrochen (EOF) -- keine Aenderung.")
            return
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("Registrierung abgebrochen -- keine Aenderung.")
            return
        display = display.strip()
        if not display:
            self._print("Registrierung abgebrochen -- kein Name eingegeben, keine Aenderung.")
            return
        registry = ParticipantRegistry(self._local_round_registry_dir())
        # R6 (T-Befund 3, UX02/UX07, Korrekturzyklus 1): bei Namensgleichheit
        # die bestehende Person erkennen (reine Lesefunktion, s. `registry/
        # participants.py:find_by_display_name`) und "als bestehende <Name>
        # fortsetzen" anbieten -- vorher erzeugte ein erneutes 'registrieren'
        # mit demselben Anzeigenamen (z.B. nach Ctrl-C + Neustart)
        # stillschweigend eine ZWEITE, komplett neue ID unter demselben
        # Namen (02 §D.1: "Altbestand nicht neu anlegen"). Mehrere
        # bereits bestehende Treffer (seltener Altfall, z.B. aus der Zeit
        # VOR diesem Fix) werden ehrlich benannt, aber nicht automatisch
        # aufgeloest -- das bleibt eine bewusste Neu-Registrierung, um
        # keine falsche Person zu waehlen.
        existing_matches = registry.find_by_display_name(display)
        target_participant = None
        if len(existing_matches) == 1:
            self._print(
                f"Bereits bekannt: '{display}' ist schon registriert (von einer frueheren Sitzung). "
                "Als diese bestehende Person fortsetzen, statt eine zweite Registrierung unter "
                "demselben Namen anzulegen?"
            )
            # Q01 (REVIEW.md R01, 05.10.2026, `:386-389`): dieser Prompt las
            # vorher roh (`self._readline`) -- '/abbrechen'/'/zurueck'/
            # '/pause' wurden woertlich als (ungueltige) j/n-Antwort
            # behandelt, `answer == "j"` blieb False, und der Code fiel
            # DANACH in den "else"-Zweig unten durch, der stattdessen eine
            # ZWEITE, komplett neue Registrierung unter demselben Namen
            # anlegte -- exakt der vom Review belegte Doppel-Datensatz nach
            # Abbruch. Derselbe zentrale Leser (`_readline_with_controls`)
            # wie an den anderen Prompts dieser Funktion: eine Steuerzeile
            # wird HIER lokal verarbeitet (kein Speichern/Weiterleiten als
            # j/n-Antwort) und bricht die GESAMTE Registrierung ab, bevor
            # irgendein Write passiert -- verwirft nur den aktuellen
            # Entwurf (den gerade eingegebenen Namen), kein Rueckbau der
            # bereits bestehenden Person. '?'/'/hilfe'/'/stand'/'/verlauf'
            # bleiben wie ueberall reine Information (derselbe Prompt wird
            # danach erneut gestellt).
            try:
                answer_raw, control = self._readline_with_controls(
                    "Als bestehende Person fortsetzen? [j/n]: ",
                    context="Bestehende Person bestaetigen",
                )
            except EndOfInput:
                self._print("\nRegistrierung abgebrochen (EOF) -- keine Aenderung.")
                return
            if control in ("zurueck", "abbrechen", "pause"):
                self._print(
                    "Registrierung abgebrochen -- keine Aenderung (weder zweite Registrierung "
                    f"noch Fortsetzung als '{display}')."
                )
                return
            answer = answer_raw.strip().lower()
            if answer == "j":
                target_participant = existing_matches[0]
        elif len(existing_matches) > 1:
            self._print(
                f"'{display}' ist bereits MEHRFACH registriert ({len(existing_matches)} bestehende "
                "Eintraege unter diesem Namen) -- keine automatische Auswahl, um keine falsche Person "
                "zu uebernehmen. Es wird eine weitere, eigene Registrierung angelegt."
            )
        if target_participant is not None:
            self._print(f"Fortsetzung als bestehende Person '{display}' bestaetigt.")
            new_participant = target_participant
        else:
            # Q06 (REVIEW.md R04, 05.10.2026): derselbe `_lab_active_guard`
            # stand bisher NUR vor dem Namensdialog (oben, Funktionsanfang)
            # -- ein WAEHREND dieser Eingabe (Name + evtl. j/n-Bestaetigung)
            # erst aktiv werdender FREMDER Lab-Lock blieb fuer den
            # tatsaechlichen Registry-Write danach unbewacht (General-Probe
            # Q06: 'OWNER_ACTIVATED_DURING_NAME_PROMPT' -> trotzdem
            # 'Neu registriert'). Erneuter Aufruf UNMITTELBAR vor diesem
            # gemeinsamen Write -- derselbe rein lesende Guard, kein
            # Loeschen/Uebernehmen eines fremden Locks, keine neue
            # Ownerregel. Der fruehe Guard am Funktionsanfang bleibt
            # unveraendert bestehen (deckt den Fall ab, dass der Lock schon
            # VOR dem ersten Prompt aktiv ist, spart in diesem Fall die
            # Namenseingabe selbst).
            if self._lab_active_guard("Registrierung"):
                return
            new_participant = registry.register_participant(kind="human", display_name=display)
            self._print(
                f"Neu registriert: {new_participant.participant_id} ({display}). "
                "Figur-/Katalogdaten bleiben eine gemeinsame Ablage -- nur die ID aendert sich."
            )
        if not self._local_round_handoff(new_participant.participant_id):
            self._print(
                f"Fokus bleibt bei '{self.participant_id}' -- '{new_participant.participant_id}' "
                "ist registriert, aber noch nicht aktiv uebernommen. Spaeter ueber "
                "'registrieren' erneut moeglich (Registrierung bleibt erhalten)."
            )
            return
        with self._ParticipantFocusGuard(self, new_participant.participant_id):
            self._print(f"Fokus uebernommen: du bist jetzt als '{self.participant_id}' aktiv.")
            # R9 (C-K2, UX02, Korrekturzyklus 1): die Erstfuehrung ist jetzt
            # pro `participant_id` gefuehrt (s. `onboarding_prefs.py`) --
            # sie wird hier direkt nach der Fokusuebernahme gezeigt, wenn
            # GENAU diese (neue) Person sie noch nie gesehen hat. Reine
            # Anzeige (0 GM-/Persona-Calls), kein zusaetzlicher
            # `_readline`-Aufruf, daher keine verschobene Eingabezeile fuer
            # bestehende Tests.
            self._maybe_show_first_run_intro()
            # R10 (W10, C2-bestaetigter MUSS-Blocker UX04/UX05): derselbe
            # kontextbewusste Leser (`_readline_with_controls`) wie an den
            # anderen Stellen dieser Funktion -- vorher nahm der rohe
            # `_readline` hier '/stand'/'?'/'/hilfe'/'/verlauf'/'/zurueck'/
            # '/abbrechen'/'/pause' woertlich als (ungueltige) Figur-Wahl
            # statt sie als Steuerzeilen zu beantworten bzw. kontrolliert
            # abzubrechen. `has_existing_figure` (reine Lesefunktion, kein
            # neuer Schreibzugriff) unterscheidet den Re-Fokus-Fall (Person
            # hat schon eine Figur, z.B. Ben/CHR-BEN) von einer wirklich
            # neuen Person ohne Figur, damit die Abschluss-/Abbruchmeldung
            # den tatsaechlichen Figurstatus nennt statt faelschlich immer
            # "ohne eigene Figur" zu behaupten.
            has_existing_figure = bool(
                catalog.list_for_participant(self.catalog_dir, self.participant_id)
            )
            try:
                raw, control = self._readline_with_controls(
                    "Fuer diese Person [n] Figur erschaffen oder [i] importieren: ",
                    context="Figur erschaffen oder importieren",
                )
            except EndOfInput:
                self._print("\nKeine Erschaffung/Import gewaehlt (EOF).")
                raw, control = "", None
            choice = raw.strip().lower()
            if control in ("zurueck", "abbrechen", "pause"):
                if has_existing_figure:
                    self._print(
                        "Abgebrochen -- die vorhandene Figur dieser Person bleibt erhalten, "
                        "kein Erschaffungs-/Importvorgang gestartet."
                    )
                else:
                    self._print("Abgebrochen -- Person bleibt ohne eigene Figur registriert.")
            elif choice == "n":
                self._cmd_new_or_switch_character()
            elif choice == "i":
                self._cmd_import()
            elif has_existing_figure:
                self._print(
                    "Kein neuer Erschaffungs-/Importweg gewaehlt -- die vorhandene Figur dieser "
                    "Person bleibt erhalten, Fokus geht zurueck."
                )
            else:
                self._print("Kein Erschaffungs-/Importweg gewaehlt -- Person bleibt ohne eigene Figur registriert.")
        self._print(f"Fokus zurueck bei '{self.participant_id}' (deine urspruengliche Identitaet).")

    def _cmd_menu_spielen(self) -> None:
        """KISS-Submenue 'Spielen' (02 §A) — dispatcht additiv auf die
        UNVERAENDERTEN Kommandos `g`/`l`(Runde zusammenstellen) bzw. `c`/`b`
        (Meine KI-Spielgemeinschaft). Kein neuer Spielweg, nur Benennung +
        Steuerzeilen-Zugriff.

        [3]/[4] (SPIELFLUSS-SPEC.md Abschnitt 3, 2026-10-21): "Personas
        spielen lassen" (Catch-up, spielergesteuert, NIE automatisch) und
        die "aktive Gruppe"-Ausschluss-Bedienung. [5] (M1-Fix, BL1-FIX-
        SPEC.md 2026-10-21): "Vorspielen" ist derselbe Orchestrator
        (`core.catchup.run_catch_up`, `max_rounds=1`), aber ein EIGENER,
        klar benannter Ausloese-Moment -- vorher war `max_rounds` im
        gesamten Produktpfad nie erreichbar (M1: bei bereits erreichter
        Paritaet tat [3] nichts, obwohl genau das der Vorspielen-Fall der
        Spec ist, "du musst mal weg"). Dein eigenes Tischspiel ([1]/[2])
        bleibt dadurch UNVERAENDERT nie geblockt -- alles rein additive,
        vom Spieler ausgeloeste Aktionen.

        ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U1 "Rollen-
        Gating"): ALLE fuenf Optionen fuehren auf `_require_host`-gegatete
        Methoden (`_cmd_local_round`/`_cmd_community`/`_cmd_catch_up_
        personas`/`_cmd_active_group_settings` -- Solo/Einladen/KI-
        Verwaltung/Catch-up sind kategorisch Hostaktionen). Ein reiner
        Gast (`not self._host_capable`) wuerde sonst erst NACH Anzeige
        dieses scheinbar normalen Untermenues (und je nach Option erst
        tief darin) an der Hostgrenze scheitern -- hier VOR der Anzeige
        ein ehrlicher, klarer Hinweis samt dem tatsaechlichen Gastweg
        ('[tisch]'), kein neuer Dienst.

        U2 ("konsistentes Zurueck/Tippfehler"): eine ungueltige Auswahl
        zeigt jetzt dieses Untermenue erneut (Schleife, Vorbild `_cmd_menu_
        charaktere`), statt den gesamten Aufbau unbegruendet zu verlassen
        -- jede GUELTIGE Auswahl beendet die Methode weiterhin sofort nach
        der Aktion (unveraendertes Verhalten)."""
        if not self._host_capable:
            self._print(
                "Spielen ist als Gast nicht verfuegbar (Solo/KI-Verwaltung/Catch-up sind "
                "Hostaktionen) -- zum Mitspielen bei einem Betreiber: '[tisch]' (suchen/anfragen)."
            )
            return
        while True:
            # BF-4-Fix (BUDGET_FLOW_REVIEW.md BF-4, Umsetzungsform Punkt 2):
            # dieselbe Bedingung wie `_cmd_resume_or_continue`s Tischzweig
            # (`card.chrononaut_id is not None and card.open_section_id is
            # not None`) -- NUR dann ist "diesen offenen Abschnitt
            # fortsetzen" ueberhaupt real moeglich. [6] kollidiert mit
            # keinem bestehenden Eintrag (feste [1]-[5] oben).
            #
            # L2-Nachzug (BUDGET_FLOW_REVIEW.md R2-BF-4): `or` mit den
            # lesend ermittelten offenen KI-Tisch-/Sectionbindungen --
            # kurzschliesst (keine zusaetzliche Kandidatenermittlung), wenn
            # die eigene Karte bereits eine offene Bindung liefert.
            card = self._build_resume_card()
            has_open_section = (
                card is not None and card.chrononaut_id is not None and card.open_section_id is not None
            ) or bool(self._open_ki_table_resume_candidates())
            extra_line = (
                "  [6] Diesen offenen Abschnitt fortsetzen" if has_open_section else ""
            )
            self._print(
                "Spielen -- [1] Runde zusammenstellen  [2] Meine KI-Spielgemeinschaft  "
                "[3] Personas spielen lassen (Catch-up)  [4] Aktive Gruppe/Ausschluss  "
                "[5] Personas vorspielen lassen (1 Abschnitt vor -- du spielst danach deinen)"
                + extra_line + " (/zurueck fuer Hauptmenue)"
            )
            text, control = self._readline_with_controls(
                "Auswahl: ", context="Spielen-Untermenue",
            )
            if control in ("zurueck", "abbrechen", "pause"):
                return
            choice = text.strip()
            if choice == "1":
                self._cmd_local_round_setup()
            elif choice == "2":
                self._cmd_community()
                self._print("Weitere Option in 'Meine KI-Spielgemeinschaft': [b] Personas zusammenbringen.")
            elif choice == "3":
                self._cmd_catch_up_personas()
            elif choice == "4":
                self._cmd_active_group_settings()
            elif choice == "6" and has_open_section:
                self._cmd_resume_open_section()
            elif choice == "5":
                self._cmd_catch_up_personas(vorspielen=True)
            else:
                self._print(f"Unbekannte Auswahl: {choice!r} -- bitte erneut waehlen.")
                continue
            return

    def _cmd_catch_up_personas(self, vorspielen: bool = False) -> None:
        """SPIELFLUSS-SPEC.md Abschnitt 3 ("Personas spielen lassen"): EINE
        vom Spieler ausgeloeste Aktion, Catch-up UND Vorspielen sind
        mechanisch DIESELBE Maschine (`core.catchup.run_catch_up`), nur ein
        anderer Ausloese-Moment -- `vorspielen=False` (Menuepunkt [3],
        Default) zielt auf DEINE aktuelle Abschnittszahl (`target=None`,
        nur Kandidaten, die HINTER dir liegen). Kandidaten = bereite
        Community-Personas MINUS du selbst MINUS ausgeschlossen
        (`self._excluded_personas`) MINUS Mitglieder deines Tisches
        (Catch-up: `core.store.current_or_recent_table_members` --
        aktuell/zuletzt gespielt; Vorspielen: `core.store.
        current_active_table_members` -- NUR ein wirklich aktiv laufender
        Tisch, s. P1-Fix unten) MINUS bereits auf deiner Abschnittszahl.
        Reuse: `core.catchup.run_catch_up` ist die einzige Spielmechanik
        hier -- keine zweite Tisch-/GM-Logik.

        M1-Fix (BL1-FIX-SPEC.md 2026-10-21): `vorspielen=True` (Menuepunkt
        [5]) ist der vorher im gesamten Produktpfad unerreichbare
        `max_rounds`-Pfad -- jede wahlbare Persona spielt JETZT GENAU EINEN
        Abschnitt UEBER ihre eigene Zahl hinaus (`max_rounds=1`),
        UNABHAENGIG davon, ob sie vor/hinter/gleichauf mit dir ist (anders
        als Catch-up gibt es hier keine "hinter mir"-Vorbedingung -- genau
        der von der Spec verlangte "ich muss mal weg, lass die Personas
        ihren Abschnitt vorspielen"-Fall, der bei bereits erreichter
        Paritaet ueber [3] bisher wirkungslos war).

        P1-Fix (BL1-FIX-SPEC-R4 2026-10-21): `current_or_recent_table_
        members` lieferte fuer Vorspielen faelschlich auch die Mitglieder
        des zuletzt GESCHLOSSENEN Tisches -- direkt NACH einem
        abgeschlossenen Gruppenabschnitt waren cqb/face damit fuer [5]
        unerreichbar, obwohl ihr gemeinsamer Abschnitt bereits fertig war.
        Vorspielen zieht jetzt `current_active_table_members` ab (nur ein
        WIRKLICH laufender Abschnitt schuetzt), Catch-up bleibt bei der
        breiteren `current_or_recent_table_members`-Abzugsmenge."""
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            self._print(
                "Personas spielen lassen erfordert eine konfigurierte Laufumgebung (run_dir/"
                "states_dir/schema_path) -- hier nicht konfiguriert, keine Aktion."
            )
            return
        from ..lab.runner import active_lock_pid
        pid = active_lock_pid(self.run_dir, exclude_pid=os.getpid())
        if pid is not None:
            self._print(
                f"Personas spielen lassen: ein aktiver Lab-Lauf (pid={pid}) kontrolliert diese "
                "Datenablage — kein zweiter schreibender Controller (H-D)."
            )
            return

        from ..core import catchup, store as core_store
        ready_keys = catchup.ready_persona_keys(self)
        # M1-Fix (BL1-FIX-SPEC-R4, P1): Vorspielen [5] schuetzt NUR einen
        # WIRKLICH aktiv laufenden gemeinsamen Abschnitt (current_active_
        # table_members, KEIN Closed-Fallback) -- die Mitglieder eines
        # bereits geschlossenen Tisches sind fuer Vorspielen wieder
        # wahlbar. Catch-up [3] behaelt den breiteren Schutz (current_or_
        # recent_table_members) unveraendert.
        if vorspielen:
            current_table = core_store.current_active_table_members(self.run_dir, self.participant_id)
        else:
            current_table = core_store.current_or_recent_table_members(self.run_dir, self.participant_id)
        eligible_pool = ready_keys - {self.participant_id} - self._excluded_personas - current_table
        if not eligible_pool:
            self._print(
                "Personas spielen lassen: aktuell keine wahlbaren Kandidaten (alle entweder an "
                "deinem Tisch, ausgeschlossen oder noch nicht spielbereit)."
            )
            return

        counts = core_store.sections_played_by_participant(self.run_dir)
        if vorspielen:
            # M1-Fix: Vorspielen hat KEINE "hinter mir"-Vorbedingung -- jede
            # wahlbare Persona darf unabhaengig von ihrer eigenen Zahl einen
            # Abschnitt vorlegen (`run_catch_up`s `max_rounds` traegt das
            # bereits: `per_target = eigene_zahl + max_rounds`, IMMER > eigene
            # Zahl).
            behind = sorted(eligible_pool)
            action_label = "Vorspielen (je 1 Abschnitt ueber die eigene Zahl hinaus)"
        else:
            my_count = counts.get(self.participant_id, 0)
            behind = sorted(pk for pk in eligible_pool if counts.get(pk, 0) < my_count)
            if not behind:
                self._print(
                    f"Personas spielen lassen: alle wahlbaren Kandidaten sind bereits bei deiner "
                    f"Abschnittszahl ({my_count}) -- kein Catch-up noetig (fuer Vorspielen vor "
                    "deinem naechsten Abschnitt: Menuepunkt [5])."
                )
                return
            action_label = f"Catch-up (bis zu deiner Abschnittszahl {my_count})"

        # FLOW-1-Fix (ZR-UPDATE-RESUME-REPARATUR 2026-11-23, 05 §B3/06 §C6):
        # fuer Vorspielen ([5]) zeigt die Prompt-Zeile zusaetzlich die
        # vorhandene Tischbindung (`current_table`, s.o. -- fuer Vorspielen
        # IMMER leer, da `current_active_table_members` abgezogen wurde;
        # bleibt die Information trotzdem sichtbar statt implizit). Fuer
        # Catch-up ([3]) bleibt die Anzeige unveraendert (eigener, bereits
        # bestehender und durch test_r4_organic_player_flow_2026_10_21.py
        # ausdruecklich geschuetzter "leer = alle wahlbaren Kandidaten"-
        # Vertrag -- NICHT Gegenstand dieses Befunds).
        if vorspielen and current_table:
            self._print(f"Hinweis: dein eigener Tisch ({sorted(current_table)}) ist von Vorspielen ausgenommen.")
        # BF-4-Fix (BUDGET_FLOW_REVIEW.md BF-4, "Kleinster Nachzug"
        # Z.105/Umsetzungsform Punkt 1): zusaetzlich zu den bisherigen
        # Persona-Keys zeigt die Kandidatenzeile jetzt eine laufende
        # 1-basierte Nummer je Kandidat -- die Eingabe unten akzeptiert
        # BEIDE Formen gleichzeitig (kommagetrennt gemischt moeglich),
        # bestehende Key-Eingaben (`test_p1_vorspielen_closed_table_
        # 2026_10_21.py`, `test_r4_organic_player_flow_2026_10_21.py`)
        # bleiben dadurch unveraendert gueltig.
        self._print(
            f"Wahlbare Kandidaten fuer {action_label} (Abschnitte bisher): "
            + ", ".join(f"{i}) {pk}({counts.get(pk, 0)})" for i, pk in enumerate(behind, start=1))
        )
        empty_hint = (
            "leer/zurueck = nichts ausfuehren" if vorspielen else f"leer = alle {behind}"
        )
        raw, control = self._readline_with_controls(
            f"Welche jetzt spielen lassen? (kommagetrennt, Namen oder Nummern 1-{len(behind)}, "
            f"{empty_hint}): ",
            context="Personas-spielen-lassen-Auswahl",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("Personas spielen lassen abgebrochen -- kein Fenster gestartet.")
            return
        raw = raw.strip()
        if not raw:
            if vorspielen:
                # FLOW-1-Fix (05 §B3 "leer/Zurueck startet nichts", 06 §C6
                # "kein ueberraschender Start aller Personas"): [5] ist eine
                # bewusste Einzelaktion ("du spielst danach deinen
                # [Abschnitt]"), kein impliziter "starte fuer alle"-Default
                # wie beim breiteren Catch-up [3] -- vor dem Fix waehlte
                # leere Eingabe hier ALLE wahlbaren Kandidaten, was fuer ein
                # absichtlich begrenztes "ich muss mal weg"-Vorspielen eine
                # ueberraschend grosse, ungewollte Wirkung (und Kosten durch
                # B1/B2 gegatete Requests) ausloesen konnte.
                self._print("Personas vorspielen lassen: nichts ausgewaehlt -- kein Fenster gestartet.")
                return
            chosen = set(behind)
        else:
            requested_tokens = {p.strip() for p in raw.split(",") if p.strip()}
            chosen = set()
            unknown = set()
            for tok in requested_tokens:
                if tok in behind:
                    chosen.add(tok)
                elif tok.isdigit() and 1 <= int(tok) <= len(behind):
                    chosen.add(behind[int(tok) - 1])
                else:
                    unknown.add(tok)
            if unknown:
                self._print(
                    f"Personas spielen lassen: {sorted(unknown)} sind keine wahlbaren Kandidaten "
                    f"(wahlbar: {behind}, Nummern 1-{len(behind)}) -- kein Fenster gestartet."
                )
                return

        self._print(
            f"⏳ Das spielt jetzt den/die Abschnitt(e) von {sorted(chosen)} -- du wartest "
            "(dein eigenes Tischspiel ist davon unberuehrt)."
        )
        # U4c (01_NACHZUG §U4c): echte Wartephase #2 -- waehrend andere ihre
        # Abschnitte spielen, wartest du sichtbar. Genau EINE kurze
        # Zeit-Atmosphaere-Zeile direkt an diesem bereits markierten Warte-
        # Indikator (kein Timer/Sleep, kein zusaetzlicher Modellaufruf).
        _zg = self._zeitgedanke()
        if _zg:
            self._print(_zg)
        # FLOW-1-Fix (05 §B3 "vorhandenes max_windows tatsaechlich setzen,
        # z.B. 1 Fenster/Schritt"): vor dem Fix erhielt `run_catch_up` weder
        # `max_windows` noch `on_window` -- der verdeckte Default
        # (`catchup.DEFAULT_MAX_WINDOWS == 200`) war die tatsaechlich
        # wirksame Grenze fuer [5], obwohl die Anzeige "1 Abschnitt vor"
        # verspricht. `max_rounds=1` begrenzt nur das ABSCHNITTSZIEL je
        # Persona (NICHT die Anzahl interner Lobby-Fenster/Requests, s.
        # Modulvertrag oben) -- `max_windows=1` macht den Schritt wirklich
        # kurz: hoechstens EIN `run_lobby_window`-Aufruf, danach Bedien-
        # kontrolle zurueck; "noch offen" bleibt ehrlich offen und kann
        # durch erneutes Waehlen von [5] fortgesetzt werden (kein
        # automatisches Weiterlaufen, keine zweite Recoverylogik). Catch-up
        # ([3]) behaelt den bisherigen grosszuegigen Sicherheits-Cap
        # unveraendert (kein in diesem Befund belegter Bedarf, Risiko fuer
        # bestehende Mehrfenster-Catch-up-Regressionen vermeiden).
        report = catchup.run_catch_up(
            self, selected=chosen, current_table_members=current_table,
            target=None, max_rounds=1 if vorspielen else None,
            max_windows=1 if vorspielen else catchup.DEFAULT_MAX_WINDOWS,
        )
        for note in report.notes:
            self._print(f"  {note}")
        self._print(
            f"Personas spielen lassen beendet: Start {report.start_counts} -> Ende "
            f"{report.end_counts} (Fenster: {report.windows_run}, gestoppt: {report.stopped}"
            f"{' (' + report.stopped_reason + ')' if report.stopped_reason else ''}, "
            f"blockiert/kein Fortschritt: {report.blocked or '(keine)'})."
        )
        # N06-R (RECOVERY_REVIEW R2 Z.68): der haeufige R1-Vorsperre-Stop
        # (`report.recovery_pause`, additiv ueber lobby_flow/catchup
        # durchgereicht) erreichte bisher NIE das bereits gebaute Recovery-
        # Menue -- nur der seltene `OpenReservationExistsError`-except weiter
        # unten rief `_offer_orphan_recovery_menu` auf. Gilt fuer BEIDE
        # Ausloeser dieser Methode (Catch-up `vorspielen=False` UND
        # Vorspielen `vorspielen=True`), da beide denselben `report =
        # catchup.run_catch_up(...)`-Aufruf oben teilen. Andere STOPPED-
        # Gruende (z.B. Sicherheits-Fenstergrenze) lassen `recovery_pause`
        # auf dem Default `False` -- kein Menue, keine Verhaltensaenderung.
        if report.stopped and report.recovery_pause:
            self._offer_orphan_recovery_menu()

    def _open_ki_table_resume_candidates(self) -> list["_OpenKiTableCandidate"]:
        """L2 (BUDGET_FLOW_REVIEW.md R2-BF-4, 02_RESTAUFTRAG.md §L L2):
        lesend ermittelte, NUMMERIERBARE Liste tatsaechlich offener KI-
        Tisch-/Sectionbindungen -- schliesst die Luecke, dass ein Operator
        OHNE eigenen offenen Tisch (`_build_resume_card()` liefert dann
        `open_section_id=None`) seine gewaehlten KI-Personas dort bisher
        NICHT fortsetzen konnte, weil `[6]`/`_cmd_resume_open_section`
        bisher ausschliesslich an `self.participant_id` band.

        Scope/Filter: DIESELBE bereits bestehende Kandidatenmenge wie
        Catch-up/Vorspielen (`catchup.ready_persona_keys(self)` minus
        `self._excluded_personas`, 'bestehende Zustaendigkeit/Filter') --
        KEIN ungefilterter Lobby-/Tischweg, keine Oracle-/RUSH-/Dronov-
        Sonderfaelle. Fuer jeden Kandidaten wird `_build_resume_card(
        participant_id=pk)` (bereits bestehend, additiv seit G04/UX20)
        wiederverwendet -- KEINE eigene Bindungslogik hier. Ein bekannter,
        gerade nicht lesbarer Current (`authority_unresolved`) wird NICHT
        als Kandidat angeboten (kein Resume auf ungeklaerter Grundlage).
        Mehrere Personas am SELBEN Tisch (`open_section_id` gleich) ergeben
        GENAU EINEN nummerierten Eintrag mit allen verstaendlichen
        Figurennamen (`last_valid_save_summary`, dieselbe Quelle wie die
        Karte selbst) statt interner `pk`s."""
        if self.run_dir is None:
            return []
        from ..core import catchup
        try:
            ready_keys = catchup.ready_persona_keys(self)
        except (OSError, ValueError, KeyError):
            return []
        candidate_pks = sorted(ready_keys - self._excluded_personas)
        by_section: dict[str, _OpenKiTableCandidate] = {}
        for pk in candidate_pks:
            card = self._build_resume_card(participant_id=pk)
            if card is None or card.chrononaut_id is None or card.open_section_id is None:
                continue
            if card.authority_unresolved:
                continue
            display_name = card.last_valid_save_summary or pk
            existing = by_section.get(card.open_section_id)
            if existing is None:
                by_section[card.open_section_id] = _OpenKiTableCandidate(
                    open_section_id=card.open_section_id, chrononaut_id=card.chrononaut_id,
                    member_names=[display_name], member_pks=[pk],
                )
            else:
                existing.member_names.append(display_name)
                existing.member_pks.append(pk)
        return [by_section[section_id] for section_id in sorted(by_section)]

    def _cmd_resume_open_section(self) -> None:
        """BF-4 (BUDGET_FLOW_REVIEW.md Abschnitt BF-4, Umsetzungsform
        Punkt 2): gezieltes Wiederaufnehmen der bereits bestehenden Tisch-/
        Sectionbindung -- WIEDERVERWENDET dieselbe bereits bestehende
        Autoritaet wie `_cmd_resume_or_continue`s Tischzweig
        (`_resolve_bound_table_for_resume` -> `_resume_bound_table`),
        NICHT `catchup.run_catch_up`. Dadurch bekommen bereits
        abgeschlossene Mitspieler KEINE neue Catch-up-Zielzaehlung/
        Einladung, eine ungewaehlte Persona KEINEN Driver/Request/Lock --
        genau der in BF-4 geforderte, von [3]/[5] (Catch-up/neues
        Vorspielen) unterscheidbare zweite Weg. Kein neuer Dienst, keine
        neue Spielschleife.

        L2-Nachzug (BUDGET_FLOW_REVIEW.md R2-BF-4): die eigene Karte bleibt
        die ERSTE Autoritaet (unveraendertes Verhalten fuer JEDEN Operator
        mit eigenem offenen Tisch). NUR wenn die eigene Karte KEINE offene
        Bindung liefert, bietet dieser Weg ZUSAETZLICH eine lesend
        ermittelte, nummerierte Auswahl der tatsaechlich offenen KI-Tisch-/
        Sectionbindungen an (`_open_ki_table_resume_candidates`) -- der
        Operator muss dafuer KEIN Mitglied des KI-Tisches sein. Dieselbe
        gebundene Autoritaet (`_resolve_bound_table_for_resume`/
        `_resume_bound_table`) fuehrt danach fort, keine zweite Hierarchie."""
        card = self._build_resume_card()
        if card is not None and card.chrononaut_id is not None and card.open_section_id is not None:
            table = self._resolve_bound_table_for_resume(card.chrononaut_id, card.open_section_id)
            if table is None:
                self._print(
                    f"Diesen offenen Abschnitt fortsetzen nicht moeglich: die gebundene "
                    f"Tischzuordnung ('{card.open_section_id}') ist gerade nicht eindeutig lesbar -- "
                    "kein automatischer Solo-/Ersatztisch, kein Fenster gestartet (sicherer Stopp)."
                )
                return
            self._resume_bound_table(table)
            return
        candidates = self._open_ki_table_resume_candidates()
        if not candidates:
            self._print(
                "Diesen offenen Abschnitt fortsetzen: aktuell keine real gebundene offene "
                "Tisch-/Sectionbindung -- keine Aktion."
            )
            return
        self._print(
            "Diesen offenen Abschnitt fortsetzen: kein eigener offener Tisch, aber offene KI-"
            "Tisch-/Sectionbindungen gefunden -- nummerierte Auswahl:"
        )
        for i, cand in enumerate(candidates, start=1):
            self._print(f"  {i}) {', '.join(cand.member_names)} (Section {cand.open_section_id})")
        raw, control = self._readline_with_controls(
            f"Welche Bindung fortsetzen? (Nummer 1-{len(candidates)}, leer/zurueck = nichts "
            "ausfuehren): ",
            context="Offene-KI-Tischbindung-Auswahl",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("Diesen offenen Abschnitt fortsetzen abgebrochen -- keine Aktion.")
            return
        raw = raw.strip()
        if not raw:
            self._print("Diesen offenen Abschnitt fortsetzen: nichts ausgewaehlt -- keine Aktion.")
            return
        if not raw.isdigit() or not (1 <= int(raw) <= len(candidates)):
            self._print(
                f"Diesen offenen Abschnitt fortsetzen: '{raw}' ist keine gueltige Nummer "
                f"(1-{len(candidates)}) -- keine Aktion."
            )
            return
        chosen = candidates[int(raw) - 1]
        table = self._resolve_bound_table_for_resume(chosen.chrononaut_id, chosen.open_section_id)
        if table is None:
            self._print(
                f"Diesen offenen Abschnitt fortsetzen nicht moeglich: die gewaehlte "
                f"Tischzuordnung ('{chosen.open_section_id}') ist gerade nicht eindeutig lesbar -- "
                "kein automatischer Solo-/Ersatztisch, kein Fenster gestartet (sicherer Stopp)."
            )
            return
        # L2-Nachzug (BUDGET_FLOW_REVIEW.md "Verbleibender konkreter Fehler"):
        # `candidates`/`chosen.member_*` zeigen NUR die bereits um
        # `self._excluded_personas` gefilterte Teilmenge -- die tatsaechliche
        # Tischbindung (`table.members`) kann trotzdem einen ausgeschlossenen,
        # in der Auswahl unsichtbaren Partner enthalten (derselbe Table, z.B.
        # Alpha erlaubt + Beta ausgeschlossen). VOR jedem Driverbau wird die
        # vollstaendige reale Besetzung gegen die bestehende Ausschlussmenge
        # gegengeprueft -- ein Treffer ist ein sicherer Stopp (kein stilles
        # Entfernen des Partners, keine Alpha-only-Ersatzfortsetzung, kein
        # implizites Ueberschreiben des Ausschlusses). Eine vollstaendig
        # erlaubte Tischbesetzung (kein Treffer) laeuft unveraendert weiter.
        blocked_members = sorted(set(table.members) & self._excluded_personas)
        if blocked_members:
            self._print(
                f"Diesen offenen Abschnitt fortsetzen nicht moeglich: die gewaehlte "
                f"Tischzuordnung ('{chosen.open_section_id}') bindet mindestens ein ausgeschlossenes "
                f"Mitglied ({', '.join(blocked_members)}) -- kein Driver/Request fuer ausgeschlossene "
                "Mitglieder, keine partielle Ersatzfortsetzung (sicherer Stopp)."
            )
            return
        self._resume_bound_table(table)

    def _cmd_active_group_settings(self) -> None:
        """SPIELFLUSS-SPEC.md Abschnitt 3 ("aktive Gruppe/Ausschluss"):
        einfache Umschalt-Bedienung -- Reuse der bestehenden Teilmengen-
        Auswahl-Idee (`lab/cli.py --personas`/`ai_personas`), KEINE neue
        Community-Struktur. Ausgeschlossene Personas sind fuer 'Personas
        spielen lassen' NIE Kandidat (s. `_cmd_catch_up_personas`)."""
        if self.run_dir is None:
            self._print("Aktive Gruppe erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        from ..core import catchup
        ready_keys = sorted(catchup.ready_persona_keys(self) - {self.participant_id})
        if not ready_keys:
            self._print("Aktive Gruppe: keine spielbereiten Personas in deiner Community.")
            return
        active = [pk for pk in ready_keys if pk not in self._excluded_personas]
        excluded = [pk for pk in ready_keys if pk in self._excluded_personas]
        self._print(
            f"Aktive Gruppe (nimmt an Catch-up/Vorspielen teil): {active or '(keine)'}\n"
            f"Ausgeschlossen (nie Kandidat, blockt/nervt nie): {excluded or '(keine)'}"
        )
        raw, control = self._readline_with_controls(
            "Persona ausschliessen/wieder aufnehmen (Name eingeben zum Umschalten, leer = "
            "unveraendert zurueck): ", context="Aktive-Gruppe-Einstellung",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            return
        raw = raw.strip()
        if not raw:
            return
        if raw not in ready_keys:
            self._print(f"Aktive Gruppe: {raw!r} ist keine bekannte spielbereite Persona ({ready_keys}).")
            return
        if raw in self._excluded_personas:
            self._excluded_personas.discard(raw)
            self._print(f"'{raw}' wieder in der aktiven Gruppe.")
        else:
            self._excluded_personas.add(raw)
            self._print(f"'{raw}' ausgeschlossen -- nie mehr Catch-up-/Vorspiel-Kandidat, bis wieder aufgenommen.")

    def _cmd_menu_charaktere(self) -> None:
        """KISS-Submenue 'Charaktere' (02 §A) — dispatcht additiv auf die
        UNVERAENDERTEN Kommandos `n`/`i`/`e`.

        W24b (BRIEF-W24b.md Punkt 2): zeigt sich selbst erneut, wenn die
        darunterliegende Figurwahl (`_cmd_new_or_switch_character`) explizit
        ueber `/zurueck` verlassen wurde (Rueckgabe `True`), statt wie
        vorher pauschal bis ins Hauptmenue durchzufallen -- '/zurueck'/
        '/abbrechen'/'/pause' DIREKT an diesem Untermenue-Prompt gehen
        unveraendert sofort zurueck ins Hauptmenue.

        ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U1 "Gast-
        Erschaffung ueber das normale Menue"): fuer einen Gast
        (`not self._host_capable`) erscheint zusaetzlich `[4] Gast-
        Erschaffungsanfrage an Betreiber stellen` -- derselbe bestehende,
        NICHT gegatete Dienst (`_cmd_gast_erschaffung_anfragen`), nur mit
        einer nummerierten Betreiberauswahl statt der rohen Wortbefehl-
        Syntax `gast-erschaffung-anfragen <operator_id>` (die bleibt als
        Experten-/Kompatibilitaetsweg unveraendert bestehen). Fuer einen
        Host erscheint die Zeile NICHT (eigene Figur entsteht fuer Hosts
        unveraendert ueber [1]).

        R4 U2 (01_NACHZUG.md U2 Punkt 2/3, PLAYER-UX-REVIEW.md F2 "Die
        tatsaechliche Betreiber-Annahme/-Ablehnung und der anschliessende
        Gastdialog sind weiter nur ueber rohe Aliase erreichbar"): fuer
        einen GAST erscheint zusaetzlich `[5] Eigenen Erschaffungsdialog
        fortsetzen`, SOBALD diese Session zuvor ueber [4] eine eigene
        Anfrage gestellt hat (`self._last_creation_request_operator_id`,
        reine Komfortkennung) -- dispatcht additiv auf den unveraenderten
        `_cmd_gast_erschaffung_dialog`. Fuer einen HOST-FAEHIGEN Teilnehmer
        (Host ODER figurfreier Betreiber, `self._host_capable`) erscheint
        STATTDESSEN `[4] Gast-Erschaffungsanfragen entscheiden (annehmen/
        ablehnen)` -- dispatcht additiv auf die UNVERAENDERTEN, weiterhin
        `_require_host`-gegateten `_cmd_gast_erschaffung_annehmen`/
        `_ablehnen`, nur mit einer nummerierten Auswahl der tatsaechlich an
        diesen Betreiber gerichteten offenen Anfragen statt der rohen
        `gast-erschaffung-annehmen/-ablehnen <guest_id>`-Syntax (die bleibt
        als Experten-/Kompatibilitaetsweg unveraendert bestehen). Kein
        neues Discovery-/Auth-Protokoll, keine neue Freigabeautoritaet.

        U2 ("konsistentes Zurueck/Tippfehler"): eine ungueltige Auswahl
        zeigt jetzt dieses Untermenue erneut, statt den gesamten Aufbau
        unbegruendet zu verlassen -- JEDE gueltige Auswahl beendet die
        Methode weiterhin sofort nach der Aktion (unveraendert, ausser
        [1]s bereits bestehender eigener Rueckkehr-Schleife oben)."""
        while True:
            extra_lines = ""
            if not self._host_capable:
                extra_lines = "  [4] Gast-Erschaffungsanfrage an Betreiber stellen"
                if self._last_creation_request_operator_id is not None:
                    extra_lines += "  [5] Eigenen Erschaffungsdialog fortsetzen"
            elif self.run_dir is not None:
                extra_lines = "  [4] Gast-Erschaffungsanfragen entscheiden (annehmen/ablehnen)"
            self._print(
                "Charaktere -- [1] Auswaehlen/neu erstellen  [2] Importieren  "
                "[3] Exportieren/ansehen  [6] Bogen anzeigen – letzter Speicherstand  "
                # F2 (ZR-SPIELANSCHLUSS-FEINSCHLIFF-20261205, Humanplay-Beleg
                # Rohz.1522-1532/2663-2676): reine Textergaenzung -- grenzt
                # diesen Weg (gespeicherten Stand neu laden) sichtbar gegen
                # 'Solo-Fortsetzen' ab und nennt die Chat-Entsprechung
                # '!laden' (masterprompt_v6.md Z.766 'derselbe Load-Pfad'),
                # kein neuer Dispatch, keine neue Lade-Autoritaet.
                "[7] Laden/Kontext aufbauen (gespeicherten Stand laden, Halt vor erstem Zug; "
                "Chat-Entsprechung: '!laden')"
                + extra_lines + " (/zurueck fuer Hauptmenue)"
            )
            text, control = self._readline_with_controls(
                "Auswahl: ", context="Charaktere-Untermenue",
            )
            if control in ("zurueck", "abbrechen", "pause"):
                return
            choice = text.strip()
            if choice == "1":
                if self._cmd_new_or_switch_character():
                    continue
                return
            elif choice == "2":
                self._cmd_import()
                return
            elif choice == "3":
                self._cmd_export()
                return
            # WP-P2-B: [6] fest (nie durch die bedingten [4]/[5] oben belegt)
            # -- dieselbe Methode wie der Hauptmenue-Alias 'bogen'/'!bogen'
            # und '/bogen' an jedem anderen Prompt, kein zweiter Lesepfad.
            #
            # 02_ANSCHLUSS.md §2/REVIEW.md §6 (Stage D): VOR dem eigentlichen
            # Bogen-Aufruf steht jetzt additiv `_select_managed_persona_or_
            # self()` -- OHNE eigenen bereits bestaetigten Bestand
            # (`_known_ai_overview()` leer, der heute ueberwiegende
            # Default-Fall) liefert sie SOFORT `self.participant_id` zurueck,
            # OHNE einen zusaetzlichen Prompt zu lesen -- bytegleiches
            # Verhalten zu vorher fuer jede Session ohne Bestand. Erst bei
            # einem nicht-leeren eigenen Bestand erscheint die zusaetzliche,
            # auf GENAU diese Liste begrenzte Auswahl; Leer-/Zurueck-/
            # ungueltige Eingabe dort bleibt folgenlos (`None`, `continue`
            # zeigt dieses Untermenue erneut).
            elif choice in ("6", "bogen", "!bogen"):
                target = self._select_managed_persona_or_self()
                if target is None:
                    continue
                if target == self.participant_id:
                    self._cmd_show_bogen()
                else:
                    self._cmd_show_bogen(speaker_pid=target)
                return
            # BF-5-Fix (BUDGET_FLOW_REVIEW.md BF-5): [7] fest (nie durch die
            # bedingten [4]/[5] oben belegt, s. Docstring oben) -- bewusster
            # Lade-/Kontextaufbau mit Halt vor dem ersten Spielzug.
            #
            # 02_ANSCHLUSS.md §2/REVIEW.md §6 (Stage D): dieselbe additive
            # Auswahl wie bei [6] oben -- ohne eigenen Bestand bytegleich
            # `self._cmd_load_context_checkpoint()` (kein neues Argument),
            # erst mit nicht-leerem Bestand wirkt die Auswahl auf den
            # persoenlichen Current der GEWAEHLTEN verwalteten Persona
            # (`persona_key=target`), NICHT auf einen Identitaetswechsel
            # dieser Sitzung.
            elif choice == "7":
                target = self._select_managed_persona_or_self()
                if target is None:
                    continue
                if target == self.participant_id:
                    self._cmd_load_context_checkpoint()
                else:
                    self._cmd_load_context_checkpoint(persona_key=target)
                return
            elif choice == "4" and not self._host_capable:
                self._cmd_gast_erschaffung_anfragen_menu()
                return
            elif (
                choice == "5" and not self._host_capable
                and self._last_creation_request_operator_id is not None
            ):
                self._cmd_gast_erschaffung_dialog_menu()
                return
            elif choice == "4" and self._host_capable and self.run_dir is not None:
                self._cmd_gast_erschaffung_entscheiden_menu()
                return
            else:
                self._print(f"Unbekannte Auswahl: {choice!r} -- bitte erneut waehlen.")
                continue

    def _select_managed_persona_or_self(self) -> str | None:
        """Stage D (02_ANSCHLUSS.md §2, REVIEW.md §6): additiver Auswahl-
        schritt vor [6]/[7] im Charaktere-Untermenue -- macht eine bereits
        BERECHTIGT VERWALTETE Persona aus dem eigenen bestaetigten Bestand
        (`_known_ai_overview()`, dieselbe Lesequelle wie `_cmd_community`/
        die KI-Auswahl in `_local_round_select_ai`, 0 Calls, kein Bootstrap)
        fuer [6]/[7] erreichbar, OHNE eine freie Owner-ID-Eingabe zuzulassen
        -- die Auswahl ist strikt auf die Positionen dieser einen Liste
        begrenzt (jede andere Eingabe ist unbekannt/abgelehnt, s. unten),
        kein neuer Freitext-ID-Pfad.

        Bleibt der eigene Bestand leer (der heute ueberwiegende Default-
        Fall, z.B. keine Community bestaetigt), liefert dies SOFORT
        `self.participant_id` zurueck, OHNE `_readline_with_controls`
        aufzurufen -- bytegleiches Verhalten/kein zusaetzlicher Lesevorgang
        fuer jeden bestehenden Aufrufer/Test ohne Bestand.

        Liefert `None` bei Zurueck/Abbrechen/Pause, bei leerer Eingabe und
        bei jeder nicht zuordenbaren Eingabe (Zahl ausserhalb der Liste,
        nicht-numerischer Text) -- GENAU das macht die Auswahl selbst
        folgenlos (02_ANSCHLUSS.md §2 'Leere/Zurueck-/ungueltige/fremde
        Auswahl bleibt folgenlos'): der Aufrufer loest in all diesen
        Faellen KEINE Aktion aus. '0' waehlt explizit die eigene Figur
        (`self.participant_id`) -- KEIN Identitaetswechsel, nur der
        Rueckgabewert dieser reinen Auswahlfunktion."""
        own_overview = self._known_ai_overview()
        if not own_overview:
            return self.participant_id
        numbered = "  ".join(
            f"[{i}] {label}" for i, (_pk, label) in enumerate(own_overview, start=1)
        )
        self._print(
            f"Figur fuer Bogen/Laden waehlen -- [0] Eigene Figur ({self.participant_id})  "
            + numbered + "  (/zurueck fuer Abbrechen)"
        )
        text, control = self._readline_with_controls(
            "Auswahl: ", context="Charaktere-Figurauswahl",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            return None
        choice = text.strip()
        if choice == "":
            return None
        if choice == "0":
            return self.participant_id
        if choice.isascii() and choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(own_overview):
                return own_overview[idx][0]
        self._print(f"Unbekannte Auswahl: {choice!r} -- Figurauswahl abgebrochen.")
        return None

    def _cmd_load_context_checkpoint(self, *, persona_key: str | None = None) -> None:
        """BF-5 (BUDGET_FLOW_REVIEW.md Abschnitt BF-5/R2-BF-5): bewusster
        Lade-/Kontextaufbau fuer die aktuelle Figur -- nutzt DENSELBEN
        bereits bestehenden Kompatibilitaets-Ladeweg wie jeder andere echte
        Spielaufrufer (`_resolve_active_save` mit dem unveraenderten
        Default `apply_compat_load=True`, KEIN neuer Mechanismus, keine
        Save-Neuerzeugung). `_apply_pending_compat_load` meldet einen real
        gefundenen offenen Kompatibilitaetsfall bereits selbst ehrlich
        ('adopted'/'hold').

        Stage D (02_ANSCHLUSS.md §2): `persona_key` (additiv, Default
        `None` -> `self.participant_id`, bytegleiches Verhalten fuer JEDEN
        bestehenden Aufrufer ohne dieses Argument) laesst diesen Ladepunkt
        wahlweise fuer eine ANDERE, aus dem eigenen bestaetigten Bestand
        AUSGEWAEHLTE verwaltete Persona wirken (`_select_managed_persona_
        or_self()` im Charaktere-Untermenue) -- GENAU derselbe Lade-/
        Kompatweg, nur mit einem anderen `persona_key`, KEIN zweiter
        Mechanismus. `self.participant_id`/`last_participant.json`/
        Registrierung/Kampagne dieser Sitzung bleiben davon unberuehrt --
        dies waehlt/laedt nur den persoenlichen Current der GENANNTEN
        Persona, kein Identitaetswechsel der handelnden Session.

        L1-Nachzug (RECOVERY_REVIEW/BUDGET_FLOW_REVIEW R2-BF-5, 02_RESTAUFTRAG
        §L L1): die VORHERIGE Fassung pruefte `final_save` nur auf `None` und
        meldete DANACH unbedingt "Kontext aufgebaut", OHNE den vorhandenen
        Persona-/Runtime-Kontextbuilder `_own_system_context` je auszufuehren
        -- ein normaler Budgetstop/Gegenfall waere fuer den Test ununterscheidbar
        von einem echten Aufbau gewesen. Jetzt wird `_own_system_context`
        TATSAECHLICH aufgerufen und ihr Ergebnis (Persona-State-Render + der
        bereits oben aufgeloeste eigene Current) an `self._loaded_context_
        checkpoint` gebunden -- beobachtbar fuer Aufrufer/Tests, NICHT nur
        die Erfolgsmeldung. `resolved_active_save=(final_save, unresolved)`
        reicht den HIER bereits aufgeloesten Stand durch, damit `_own_system_
        context` NICHT selbst ein zweites Mal `_resolve_active_save` (und
        damit potenziell `_apply_pending_compat_load`) aufruft -- derselbe
        geladene Stand wird konsistent weiterverwendet, keine doppelte
        Kompatreparatur.

        Unterscheidet sich von der reinen Bogen-Anzeige (`_cmd_show_bogen`,
        nutzt NUR `load_current_save_or_raise` OHNE Kompat-Adoption) --
        dieser Ladepunkt ist deshalb kein als SL-Fresh-Load-PASS getarnter
        Bogen-/Karten-Read (BF-5 Z.125). Stoppt bewusst NACH dem Laden:
        kein neuer Abschnitt, keine Einladung, kein Missionsfortschritt
        allein durch diesen Schritt -- aktive Fortsetzung bleibt eine
        weitere bewusste Aktion ('spielen'/[charaktere] [1])."""
        participant_id = persona_key if persona_key is not None else self.participant_id
        state = onboarding.peek(self.onboarding_dir, participant_id)
        onboarding_final_save = state.final_save if state is not None else None
        is_managed_target = persona_key is not None
        onboarding_fallback = None if is_managed_target else onboarding_final_save
        final_save, unresolved = self._resolve_active_save(
            participant_id, onboarding_fallback, apply_compat_load=True,
        )
        if unresolved:
            self._loaded_context_checkpoint = None
            self._print(
                "Laden/Kontext aufbauen nicht moeglich: der veroeffentlichte Spielstand ist "
                "gerade nicht lesbar -- kein Ersatzstand uebernommen (sicherer Stopp)."
            )
            return
        if final_save is None:
            self._loaded_context_checkpoint = None
            self._print(
                "Laden/Kontext aufbauen: noch kein gespeicherter Spielstand fuer diese Figur "
                "vorhanden -- nichts zu laden."
            )
            return
        context_text = self._own_system_context(
            participant_id, resolved_active_save=(final_save, unresolved),
        )
        self._loaded_context_checkpoint = {
            "persona_key": participant_id, "context": context_text, "save": final_save,
        }
        own_characters = final_save.get("characters") if isinstance(final_save, dict) else None
        own_character = own_characters[0] if isinstance(own_characters, list) and own_characters else {}
        identity_hint = (own_character or {}).get("name") or (own_character or {}).get("id") or participant_id
        save_id_hint = final_save.get("save_id") if isinstance(final_save, dict) else None
        self._print(
            f"Laden/Kontext aufbauen: Kontext fuer '{participant_id}' aus dem persoenlichen "
            f"Current aufgebaut (Save-ID {save_id_hint!r}, Figur {identity_hint!r}; dieselbe "
            "Autoritaet wie ein echter Spielstart)."
        )
        self._print(
            "Laden/Kontext aufbauen: Halt vor dem ersten Spielzug -- kein neuer Abschnitt, keine "
            "Einladung, kein Missionsfortschritt allein durch dieses Laden. Aktive Fortsetzung "
            "ist ein weiterer bewusster Schritt (z.B. 'spielen' oder '[charaktere]' -> [1])."
        )

    def _print_tisch_submenu_header(self, show_host_line: bool) -> None:
        """Gemeinsame Kopfzeile des Tisch-Untermenues -- extrahiert aus
        `_cmd_menu_tisch` (R6-Nachzug G-R6-02), damit `_print_section_
        completion_card` nach der Karte GENAU dieselbe Zeile erneut zeigen
        kann, wenn der tatsaechliche Dispatcher weiterhin dieses
        Untermenue ist (s. `_tisch_submenu_depth`), statt eines dort
        irrefuehrenden `render_boot_menu`."""
        self._print(
            "Tisch -- [1] Offene Tische suchen  [2] Tisch anfragen  "
            "[3] Anfrage zurueckziehen  [4] Status/Hostentscheidung ansehen "
            "(/zurueck fuer Hauptmenue)"
        )
        if show_host_line:
            self._print(
                "  Betreiber/Host -- [5] Tisch anbieten  [6] Anfrage annehmen  "
                "[7] Anfrage ablehnen  [8] Tisch starten  [9] Zuschauer/Verlauf ansehen"
            )

    def _cmd_menu_tisch(self, *, acting_pid: str | None = None) -> None:
        """KISS-Submenue 'Tisch' (R3-Nachzug F1 §1, 02_NACHZUG.md §A):
        bindet den bisher nur als Wortalias erreichbaren Tischdienst
        (`tisch-suchen`/`tisch-anfragen`/`tisch-zurueckziehen`/
        `tisch-status`) verstaendlich in die normale Gastfuehrung ein --
        'ein neuer reiner Gast kann ein lokales Angebot auswaehlen, seine
        Figur/Fassung zur Aufnahme anbieten, die Anfrage zurueckziehen und
        die Hostentscheidung sehen.' Dispatcht additiv auf dieselben,
        UNVERAENDERTEN gegateten/ungegateten Methoden (kein zweiter
        Admission-Pfad) -- fuer Host UND Gast gleich erreichbar, da Suche/
        Anfrage/Ruecknahme/Status ausdruecklich NICHT host-only sind.

        R6-Nachzug (GENERAL-REVIEW.md §2/G-R6-01, 01_NACHZUG.md Arbeitsblock1
        Punkt1a): neuer optionaler `acting_pid` (Default `None` ->
        `self.participant_id`, bytegleiches Verhalten fuer JEDEN
        bestehenden Aufrufer ohne dieses Argument, z.B. `run()`s eigener
        Worteintrag 'tisch'). NUR `_print_section_completion_card` uebergibt
        hier die tatsaechliche Kartenperson `pid`, wenn `io is self`
        (geteilter Bildschirm OHNE eigenes Gastterminal) -- vorher bezog
        sich jede Aktion in diesem Untermenue IMMER auf `self.
        participant_id` (die AEUSSERE Person), egal wer gerade an der Karte
        'Tisch suchen/beitreten' gewaehlt hatte. Jetzt: die Betreiberzeile
        [5]-[9] erscheint NUR, wenn die tatsaechlich HANDELNDE Person
        (`acting_pid`) selbst die aeussere, host-faehige Person ist
        (`effective_host`) -- eine zweite Person am geteilten Terminal
        bekommt NIE die Hostzeile der ersten. `_cmd_table_request_join`/
        `_cmd_table_withdraw` binden die tatsaechliche Anfrage/Ruecknahme an
        `acting_pid`, NICHT an `self.participant_id` (s. dortiger
        Docstring) -- KEIN globales Umschreiben von `self.participant_id`
        oder `self._host_capable` (das wuerde parallele Leser/Threads auf
        dieselbe falsche Person umschalten), nur dieser EINE explizite
        Parameter wird bis zu den Callees durchgereicht."""
        acting_pid = self.participant_id if acting_pid is None else acting_pid
        effective_host = acting_pid == self.participant_id and self._host_capable
        # ZR-VOLLENDUNG-OHNE-LAN-20261106-R1 (01_AUFTRAG §2, 02_ABNAHME V1/V5):
        # die Betreiber-/Hostaktionen (Anbieten/Annehmen/Ablehnen/Starten/
        # Zuschauen) waren bisher NUR als "Experten-/Hostaliase" genannt und
        # damit ohne Quellcode-/Dokusuche nicht auffindbar. Fuer eine
        # tatsaechlich host-faehige HANDELNDE Person (`effective_host`)
        # stehen sie jetzt als benannte Menueoptionen [5]-[9] bereit und
        # dispatchen ADDITIV auf GENAU dieselben, unveraenderten
        # `_require_host`-gegateten Methoden wie die Wortaliase (kein
        # zweiter Admission-Pfad). Die Gastzeile [1]-[4] bleibt bytegleich
        # (geschuetzt von test_r3_f1_tisch_menu_wiring.py); ein reiner Gast
        # sieht die Hostzeile nicht und wuerde an `_require_host` ohnehin
        # abgewiesen.
        self._tisch_submenu_depth += 1
        try:
            while True:
                self._print_tisch_submenu_header(effective_host)
                text, control = self._readline_with_controls(
                    "Auswahl: ", context="Tisch-Untermenue", speaker_pid=acting_pid,
                )
                if control in ("zurueck", "abbrechen", "pause"):
                    return
                choice = text.strip()
                if choice == "1":
                    self._cmd_table_search([])
                    continue
                if choice in ("2", "3", "4"):
                    # U2 ("[2] anfragen/[3] zurueckziehen/[4] status loesen
                    # eine NUMMER gegen die zuletzt gezeigten Angebote auf"):
                    # dieselbe Liste, die `_cmd_table_search` zuletzt zeigte --
                    # eine rohe `table_key`-Eingabe bleibt unveraendert als
                    # Experten-/Kompatibilitaetsweg gueltig (kein Pflichtwissen
                    # der Nummer).
                    if self._last_table_search_offers:
                        self._print(
                            "Zuletzt gezeigte Tische: "
                            + ", ".join(
                                f"[{i}] '{tk}'" for i, tk in enumerate(self._last_table_search_offers, start=1)
                            )
                        )
                    self._tisch_submenu_table_query_depth += 1
                    try:
                        key_raw, key_control = self._readline_with_controls(
                            _TISCH_WHICH_TABLE_PROMPT,
                            context="Tisch-Untermenue", speaker_pid=acting_pid,
                        )
                    finally:
                        self._tisch_submenu_table_query_depth -= 1
                    if key_control in ("zurueck", "abbrechen", "pause"):
                        continue
                    key_raw = key_raw.strip()
                    if not key_raw:
                        self._print("Kein table_key eingegeben -- zurueck zum Tisch-Untermenue.")
                        continue
                    if key_raw.isdigit() and 1 <= int(key_raw) <= len(self._last_table_search_offers):
                        table_key = self._last_table_search_offers[int(key_raw) - 1]
                    else:
                        table_key = key_raw
                    if choice == "2":
                        self._cmd_table_request_join([table_key], acting_pid=acting_pid)
                    elif choice == "3":
                        self._cmd_table_withdraw([table_key], acting_pid=acting_pid)
                    else:
                        self._cmd_table_status([table_key])
                    continue
                if effective_host and choice in ("5", "6", "7", "8", "9"):
                    if self._last_table_search_offers:
                        self._print(
                            "Zuletzt gezeigte Tische: "
                            + ", ".join(
                                f"[{i}] '{tk}'" for i, tk in enumerate(self._last_table_search_offers, start=1)
                            )
                        )
                    self._tisch_submenu_table_query_depth += 1
                    try:
                        key_raw, key_control = self._readline_with_controls(
                            _TISCH_WHICH_TABLE_PROMPT,
                            context="Tisch-Untermenue", speaker_pid=acting_pid,
                        )
                    finally:
                        self._tisch_submenu_table_query_depth -= 1
                    if key_control in ("zurueck", "abbrechen", "pause"):
                        continue
                    key_raw = key_raw.strip()
                    if not key_raw:
                        self._print("Kein table_key eingegeben -- zurueck zum Tisch-Untermenue.")
                        continue
                    if key_raw.isdigit() and 1 <= int(key_raw) <= len(self._last_table_search_offers):
                        table_key = self._last_table_search_offers[int(key_raw) - 1]
                    else:
                        table_key = key_raw
                    if choice in ("6", "7"):
                        # U2 ("Host [6] annehmen/[7] ablehnen: offene Anfragen
                        # als nummerierte Liste zeigen, Gast per Nummer
                        # waehlen"): reine Lesefunktion (`load_record`, 0
                        # Writes) auf GENAU denselben Record, den `_cmd_table_
                        # accept`/`_cmd_table_reject` gleich darauf selbst
                        # wieder laden -- keine neue Autoritaet, nur Anzeige.
                        # Ein (noch) unbekannter `table_key` zeigt schlicht
                        # keine Liste; die rohe `guest_id`-Eingabe bleibt
                        # unveraendert als Experten-/Kompatibilitaetsweg
                        # gueltig.
                        record = table_admission.load_record(self.run_dir, table_key) if self.run_dir else None
                        open_requests = list(record.get("requests", [])) if record else []
                        if open_requests:
                            self._print(
                                "Offene Anfragen: "
                                + ", ".join(f"[{i}] '{g}'" for i, g in enumerate(open_requests, start=1))
                            )
                        guest_raw, guest_control = self._readline_with_controls(
                            "Welcher Gast (Nummer aus der Liste oben oder guest_id)? ",
                            context="Tisch-Untermenue", speaker_pid=acting_pid,
                        )
                        if guest_control in ("zurueck", "abbrechen", "pause"):
                            continue
                        guest_raw = guest_raw.strip()
                        if not guest_raw:
                            self._print("Kein guest_id eingegeben -- zurueck zum Tisch-Untermenue.")
                            continue
                        if guest_raw.isdigit() and 1 <= int(guest_raw) <= len(open_requests):
                            guest_id = open_requests[int(guest_raw) - 1]
                        else:
                            guest_id = guest_raw
                        if choice == "6":
                            self._cmd_table_accept([table_key, guest_id])
                        else:
                            self._cmd_table_reject([table_key, guest_id])
                        continue
                    if choice == "5":
                        self._cmd_table_offer([table_key])
                    elif choice == "8":
                        self._cmd_table_start([table_key])
                    else:
                        self._cmd_table_zuschauer([table_key])
                    continue
                # U2 ("konsistentes Zurueck/Tippfehler"): eine ungueltige
                # Auswahl zeigt jetzt dasselbe Tisch-Untermenue erneut, statt
                # den gesamten Aufbau unbegruendet bis ins Hauptmenue zu
                # verlassen (Vorbild `_cmd_menu_charaktere`). Jede GUELTIGE
                # Auswahl oben bleibt unveraendert (eigenes `continue`/Dispatch
                # pro Zweig).
                self._print(f"Unbekannte Auswahl: {choice!r} -- bitte erneut waehlen.")
        finally:
            # R6-Nachzug (G-R6-02): egal ob regulaer ('zurueck'/'abbrechen'/
            # 'pause') oder per EndOfInput (EOF) verlassen -- der Zaehler
            # muss IMMER dekrementiert werden, sonst bliebe eine Session,
            # die dieses Untermenue bereits verlassen hat, faelschlich als
            # "noch dort geparkt" markiert. `-=1` statt `= False`: ein
            # VERSCHACHTELTER Aufruf (z.B. die host-getriebene Gastfolge
            # waehrend der aeussere, urspruenglich geparkte Gast-Thread noch
            # in SEINEM EIGENEN `_cmd_menu_tisch()`-Read haengt) darf beim
            # eigenen Verlassen NICHT den aeusseren, noch lebenden Aufruf
            # als "nicht mehr geparkt" melden (s. `_tisch_submenu_depth`-
            # Docstring in `__init__`).
            self._tisch_submenu_depth -= 1

    _INTRO_LINES = (
        "  1) Die Spielleitung (SL) fuehrt die Welt -- du entscheidest deine Figur.",
        "  2) Gespielt wird in Abschnitten; der letzte gueltige Save ist deine Fortsetzungsbasis.",
        # R4 (T-Befund 1, UX04/05, Korrekturzyklus 1): die alte Zeile
        # bewarb '/stand'/'/verlauf'/'/pause' unpraezise als "an jeder
        # Eingabe" -- '?'/'/hilfe'/'/stand' sind das tatsaechlich,
        # '/verlauf'/'/pause' gelten dagegen nur im laufenden
        # Spielabschnitt (sonst ehrlicher Hinweis statt Ausfuehrung).
        "  3) Hilfe ohne Modellanfrage: '?'/'/hilfe'/'/stand' an jeder Eingabe; "
        "'/verlauf'/'/pause' im laufenden Spielabschnitt.",
    )

    def _maybe_show_first_run_intro(self) -> None:
        """UX02 (02 §B): kurze Erstfuehrung, NICHT blockierend (kein
        `_readline`-Aufruf hier) -- 'ueberspringbar' ist dadurch der
        denkbar guenstigste Fall: es gibt nichts zu beantworten, die
        naechste normale Auswahl laeuft sofort weiter, kein bestehendes
        Testskript verliert dadurch eine Eingabezeile. Die Praeferenz liegt
        GETRENNT vom v7-Save/Onboarding-Scratch (`onboarding_prefs.py`) --
        ein fehlender/defekter Wert zeigt die Fuehrung einfach erneut,
        beruehrt aber NIE Figur-/Katalogdaten (0 GM-/Persona-Calls, reine
        Anzeige). 'einfuehrung' im Hauptmenue zeigt denselben Text jederzeit
        erneut (Wiederholbarkeit, 02 §B)."""
        from . import onboarding_prefs
        data_root = self.onboarding_dir.parent
        # R9 (C-K2, UX02, Korrekturzyklus 1): PRO `participant_id` statt
        # pro `data_root` -- vorher sah nur die GLOBAL erste Person, die
        # dieses Datenverzeichnis je gestartet hat, die Erstfuehrung; jede
        # ueber 'registrieren' neu hinzukommende Person auf demselben
        # Geraet bekam sie NIE automatisch angezeigt (nur manuell ueber
        # 'einfuehrung' abrufbar). Dieselbe fail-soft-Semantik bleibt
        # erhalten (reine Anzeige-Praeferenz, kein Figur-/Katalogbezug).
        prefs = onboarding_prefs.load(data_root, self.participant_id)
        if prefs.tutorial_seen:
            return
        self._print("Kurze Einfuehrung (jederzeit erneut über 'einfuehrung' im Hauptmenue):")
        for line in self._INTRO_LINES:
            self._print(line)
        onboarding_prefs.mark_tutorial_seen(data_root, self.participant_id)

    def _cmd_show_intro_again(self) -> None:
        """UX02: dieselbe Fuehrung jederzeit erneut abrufbar -- eigener,
        neuer Menuewort-Dispatch ('einfuehrung'/'tutorial'), beruehrt
        `_cmd_settings()` NICHT (kein zusaetzlicher Readline-Aufruf dort,
        keine Regression fuer bestehende 's'-Tests)."""
        self._print("Einfuehrung:")
        for line in self._INTRO_LINES:
            self._print(line)

    def _cmd_menu_fortsetzen(self) -> None:
        """KISS 'Fortsetzen' (02 §A/§E): fuehrt NUR dann tatsaechlich fort,
        wenn `_build_resume_card()` einen real existierenden, zu diesem
        Teilnehmer gehoerenden Stand ausweist (UX11) — ohne Beleg wird
        Fortsetzen NICHT zum Neuanfang (02 §A: 'ausblenden oder deaktiviert
        mit einem kurzen ehrlichen Hinweis'), es startet insbesondere KEINE
        neue Runde/Community an dieser Stelle.

        G03-Gesamtfix (dieselbe Autoritaet fuer Karte UND Dispatch):
        - UX12: ein bekannter, aber GERADE nicht lesbarer Current
          (`card.authority_unresolved`) ist ein sicherer STOPP -- kein
          stiller Rueckfall auf eine evtl. veraltete Fassung, keine neue
          Runde als getarnter Ersatz.
        - P04/Q07 (REVIEW.md R03, 05.10.2026): eine offene, noch nicht
          abgeschlossene Erschaffung (`card.pending_creation`) OHNE jede
          bereits existierende Figur liefert jetzt eine eigene,
          unterscheidbare Fortsetzen-Antwort UND bindet sie tatsaechlich an
          den vorhandenen Verlauf -- `_cmd_new_or_switch_character()` wird
          direkt aufgerufen (derselbe Weg wie 'n'/[charaktere], derselbe
          `onboarding_key`), ein echter Erschaffungszug folgt (kein reiner
          Wegweiser-Text mehr, der vorher sogar bei einer real offenen
          Erschaffung ohne jeden weiteren Zug kam).
        - P09: eine real gebundene, noch offene Mehrpersonen-Tischbindung
          (`card.open_section_id`, dieselbe Lock-Autoritaet wie die Karte)
          hat Vorrang vor dem pauschalen Solo-Aufruf -- `_resume_bound_table`
          setzt GENAU diesen Tisch mit seiner tatsaechlichen, bereits
          akzeptierten Besetzung fort (kein `_cmd_local_round([])`, das
          strukturell einen ANDEREN -- leeren -- Tisch-Namensraum trifft,
          s. `_cmd_local_round`-Docstring 'table_id = local-<leader>
          [-<gaeste>]'). Bleibt die gebundene Tischzuordnung trotz
          bekanntem Lock nicht eindeutig lesbar, ist das ebenfalls ein
          sicherer Stopp (UX12), kein automatischer Solo-/Ersatztisch."""
        card = self._build_resume_card()
        # R2 (C-M2, UX11): Gate auf `community_id ODER chrononaut_id ODER
        # pending_creation ODER authority_unresolved` -- eine offene
        # Erschaffung oder ein bekannter, nur gerade nicht lesbarer Current
        # sind ebenfalls ein real fortsetzbarer/zu behandelnder Zustand,
        # keine leere Karte.
        if card is None or not (
            card.community_id or card.chrononaut_id or card.pending_creation or card.authority_unresolved
        ):
            self._print(
                "Fortsetzen: kein tatsaechlich fortsetzbarer Stand gefunden (weder Community noch "
                "Figur-Save) — bitte zuerst 'spielen'/'charaktere' fuer einen Start nutzen."
            )
            return
        if card.authority_unresolved:
            self._print(
                "Fortsetzen nicht moeglich: der aktuell veroeffentlichte Spielstand ist gerade "
                "nicht lesbar -- keine Fortsetzen-Autoritaet (kein Reparaturwrite, kein Rueckfall "
                "auf eine aeltere Fassung, keine neue Runde als Ersatz)."
            )
            return
        # R2-Folgefix: `card.community_id` kann jetzt (Solo-Figur ohne
        # Community) real `None` sein -- kein literales "None" in der
        # Anzeige (UX22-Vertrag, wie bereits in `render_boot_menu`).
        community_display = card.community_id or "keine Community"
        self._print(f"Fortsetzen: {community_display} · {card.participant_id} · {card.chrononaut_id or '—'}.")
        if card.chrononaut_id is not None and card.open_section_id is not None:
            table = self._resolve_bound_table_for_resume(card.chrononaut_id, card.open_section_id)
            if table is None:
                self._print(
                    f"Fortsetzen nicht moeglich: die gebundene Tischzuordnung ('{card.open_section_id}') "
                    "ist gerade nicht eindeutig lesbar -- kein automatischer Solo-/Ersatztisch, keine "
                    "alte Save-Uebernahme (sicherer Stopp)."
                )
                return
            # ZR-DISCARD-UNPLAYED-SOLO-20261126-N2-WINDOW1 (General-Nachzug
            # r3, 2026-11-27): der atomare Entscheid-Slot (`admission.try_
            # commit_table_decision`) ist durabel geschrieben, sobald EIN
            # Verwurf gewonnen hat -- ein Absturz zwischen diesem Commit und
            # `_finalize_genuine_table_abort` (Lock noch gebunden) darf den
            # laengst gefallenen Entscheid nicht verschlucken: HIER, GLEICH
            # nach dem Aufloesen des gebundenen Tisches, zuerst den
            # eigenen Verwurf idempotent zu Ende fuehren -- KEIN Resume, KEIN
            # Discard-Offer, KEINE erneute Bestaetigung, KEIN Modellcall.
            # `plan_committed`/fremde oder mehrdeutige Bindung faellt bewusst
            # durch (normaler Weg, schuetzt gewonnenen Abschluss bzw. fremde
            # Locks). Gemeinsamer Helper `_follow_through_authorized_discard`
            # (N2-Nachzug r3): derselbe terminale Abschluss ist JETZT an
            # jedem echten Resume-Wiedereinstieg erreichbar, nicht nur hier.
            if self._follow_through_authorized_discard(table, card.chrononaut_id):
                return
            # ZR-DISCARD-UNPLAYED-SOLO-20261126 (Linus-Fix, PR3321-Stage-5-
            # Nachzug): ein beweisbar-unbenutzter eigener Solo-Abschnitt
            # (s. `_discard_unplayed_solo_eligible`-Docstring fuer die
            # vollstaendige Matrix) bindet die Figur sonst dauerhaft fest --
            # `/abbrechen` existiert an dieser Stelle noch nicht (der
            # Rundenaufruf unten hat noch nicht begonnen), VOR jedem Modell-/
            # Persona-/Reflexionscall bietet der normale Fortsetzen-Weg hier
            # deshalb zusaetzlich die ausdrueckliche Wahl, den Abschnitt
            # dauerhaft zu verwerfen. JEDER andere Fall (benutzt, Mehrperson,
            # fremder Owner, unlesbar) faellt durch -- `_resume_bound_table`
            # unten bleibt bytegleich das einzige Verhalten.
            #
            # ZR-DISCARD-UNPLAYED-SOLO-20261126-REWORK (TOCTOU/Concurrency-
            # Haertung): derselbe Lab-Guard wie `_resume_bound_table`
            # (tui.py:3294) -- ohne ihn blieb dieser Zweig der EINZIGE
            # schreibende Fortsetzen-Pfad ohne Schutz vor einem zweiten
            # schreibenden Controller (aktiver Lab-Lauf). Ist kein Lab-Lauf
            # aktiv (Normalfall), liefert der Guard `False` -> Ablauf
            # bytegleich wie bisher.
            if self._lab_active_guard("Verwerfen (ungespielter Solo-Abschnitt)"):
                return
            # ZR-DISCARD-UNPLAYED-SOLO-20261126-N3 (General-Nachzug
            # 2026-11-27): ein zielgebundenes Artefakt des eigenen Abschnitts
            # (Plan/Final/Correction/Raw-Archiv), das NICHT eindeutig als
            # 'benutzt' oder 'abwesend' lesbar ist, ist ein sicherer Halt --
            # weder Verwurf noch automatisches Resume (s. `_discard_
            # unclear_blocking_reason`-Docstring).
            unclear_reason = self._discard_unclear_blocking_reason(table, card.chrononaut_id)
            if unclear_reason is not None:
                self._print(unclear_reason)
                return
            if self._discard_unplayed_solo_eligible(table, card.chrononaut_id):
                choice_text, choice_control = self._readline_with_controls(
                    "Dieser Abschnitt wurde noch NICHT gespielt (kein Zug, keine SL-Antwort). "
                    "[1] Fortsetzen  [2] Ungespielten Abschnitt verwerfen -- letzten Spielstand "
                    "behalten  (/zurueck fuer keine Aenderung): ",
                    context="Fortsetzen (ungespielter Solo-Abschnitt)",
                )
                if choice_control in ("zurueck", "abbrechen", "pause"):
                    self._print("Abgebrochen -- keine Aenderung, der gebundene Abschnitt bleibt wie er ist.")
                    return
                if choice_text.strip() == "2":
                    confirm_text, confirm_control = self._readline_with_controls(
                        "Wirklich diesen ungespielten Abschnitt ENDGUELTIG verwerfen? Dein letzter "
                        "Spielstand bleibt unveraendert erhalten, es wird NICHTS gespeichert/geerntet. "
                        "[j/n]: ",
                        context="Ungespielten Abschnitt verwerfen -- Bestaetigung",
                    )
                    if confirm_control in ("zurueck", "abbrechen", "pause") or confirm_text.strip().lower() not in (
                        "j", "ja", "y", "yes",
                    ):
                        self._print(
                            "Kein Verwurf -- keine Aenderung vorgenommen. Der Abschnitt bleibt "
                            "gebunden; 'fortsetzen' startet ihn weiterhin regulaer."
                        )
                        return
                    self._discard_unplayed_solo_section(table, card.chrononaut_id)
                    return
            self._resume_bound_table(table)
            return
        if card.chrononaut_id is None and card.pending_creation:
            # Q07 (REVIEW.md R03, 05.10.2026, vormals ":637ff"): dieser Zweig
            # gab bisher NUR einen Wegweiser-Text aus ("bitte ueber
            # '[n]'/[charaktere] fortsetzen") -- kein Erschaffungszug folgte,
            # der Fake-GM-Zaehler blieb 0. Anzeige (`card.pending_creation`,
            # oben aus `_build_resume_card`) UND Ausfuehrung nutzen jetzt
            # DENSELBEN Zustandsentscheid: dieselbe Methode, die 'n'/
            # [charaktere] bereits fuer eine offene Erschaffung aufruft
            # (`_cmd_new_or_switch_character`, bindet ueber denselben
            # unveraenderten `onboarding_key=self.participant_id`-Scratch an
            # genau den Auftrag, den `onboarding.peek` fuer die Karte
            # gelesen hat) wird HIER direkt weiterverwendet -- kein neuer
            # Vorgang, keine zweite Erschaffungsautoritaet, derselbe echte
            # SL-Dialog setzt beim naechsten Schritt fort (`turn_idx=len(
            # state.steps)`), inklusive aller bestehenden Guards (Lab-
            # Aktivitaet, Admission-Gate, SL-Anbindungspruefung).
            self._print(
                "Fortsetzen: eine begonnene Figur-Erschaffung ist noch offen -- wird jetzt direkt "
                "fortgesetzt (derselbe Erschaffungsauftrag, kein neuer Vorgang)."
            )
            self._cmd_new_or_switch_character()
            return
        # ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U1 "Resume
        # rollengerecht"): dieser Solo-Fallback ruft `_cmd_local_round([])`,
        # dessen ALLERERSTE Anweisung `_require_host(...)` ist (s. dort) --
        # ein reiner Gast (`not self._host_capable`) OHNE gebundenen Tisch
        # (sonst waere der obige `card.open_section_id`-Zweig schon
        # gelaufen) erreichte diese Zeile bisher trotzdem und bekam NUR die
        # rohe `GuestCapabilityError`-Hostgrenze zu sehen -- "Fortsetzen"
        # endete im Host-Gate, statt den tatsaechlich moeglichen Weg zu
        # nennen. Reine Anzeige/Wegweiser, KEIN neuer Dienst: derselbe
        # bereits bestehende Tischdienst ([tisch]-Menue, `_cmd_table_
        # search`/`_cmd_table_request_join`) bleibt der einzige Weg fuer
        # einen figurfuehrenden Gast ohne Tisch, wieder mitzuspielen.
        if not self._host_capable:
            figur_hinweis = (
                f"deine Figur '{card.chrononaut_id}'" if card.chrononaut_id else "deine Figur"
            )
            self._print(
                f"Fortsetzen als Gast nicht moeglich: Solo spielen ist eine Hostaktion. "
                f"{figur_hinweis} ist aktuell an keinem Tisch gebunden -- nutze '[tisch]' "
                "(Offene Tische suchen / anfragen), um mit dieser Figur bei einem Betreiber "
                "wieder mitzuspielen. Keine Aenderung, kein Modellaufruf."
            )
            return
        self._cmd_local_round([])

    def _resolve_bound_table_for_resume(self, chrononaut_id: str, table_id: str):
        """G03/P09: laedt GENAU den Tisch, an den `chrononaut_id` laut Lock
        gebunden ist -- dieselbe `table_id`, die bereits auf der Karte steht
        (`core.store.locked_table_id`). Reiner Lesezugriff, kein Write.
        Liefert `None` bei JEDEM nicht eindeutig sicheren Fall (Tischdatei
        nicht ladbar, Tisch nicht `active`, `chrononaut_id` tatsaechlich
        nicht Mitglied) -- der Aufrufer behandelt `None` HIER als sicheren
        STOPP (UX12: die Karte zeigte bereits einen bekannten Lock; ein
        nicht auflösbares Detail darf nicht in einen stillen Solo-Fallback
        kippen)."""
        if self.run_dir is None:
            return None
        from ..core import store as core_store
        try:
            table = core_store.Table.load(self.run_dir, table_id)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return None
        if table.status != "active":
            return None
        if chrononaut_id not in table.chrononaut_ids.values():
            return None
        return table

    def _discard_unplayed_solo_eligible(self, table, chrononaut_id: str) -> bool:
        """ZR-DISCARD-UNPLAYED-SOLO-20261126 (Linus-Fix, PR3321-Stage-5-
        Nachzug): True NUR fuer einen beweisbar-unbenutzten EIGENEN Solo-
        Abschnitt -- jede andere Konstellation (benutzt, Mehrperson, fremder
        Owner, unlesbar) liefert `False` (sicherer Default: `_cmd_menu_
        fortsetzen` bietet dann KEINEN Verwurf an, heutiges Resume-Verhalten
        unveraendert). "Beweisbar-unbenutzt" ist mehr als `sl_log == []`:

        - der Tisch ist `active`, hat GENAU den aufrufenden Teilnehmer als
          einziges Mitglied UND Leader, OHNE `operator_meta.operator_id`
          (kein Betreibertisch) -- `create_table_from_offer_log` schreibt
          `operator_meta` IMMER (Ableitungs-Metadaten), nur `operator_id`
          selbst markiert einen Betreiberlauf (s. `_cmd_local_round`s
          `operator_mode`-Zweig).
        - der Lock bindet GENAU diese Figur an GENAU diesen Tisch
          (`Lobby.is_locked`) -- kein Raten bei einer bereits verschobenen/
          fremden Bindung.
        - `table.sl_log`/`table.table_messages` sind leer UND die SL-
          Historiendatei dieses Tisches (`gm_sessions/<table_id>/sl_
          history.jsonl`, von `GmOwuiTransport.__init__` bereits beim
          Konstruieren angelegt, NICHT erst beim ersten Turn) ist entweder
          abwesend oder inhaltlich leer -- die bloße Verzeichnis-/
          Dateiexistenz allein ist KEIN Benutzt-Beweis.
        - KEIN Requestdatensatz (`request_ledger`, jeder Zustand) traegt
          diese `table_id` -- 0 jemals reservierte/versandte Anfragen.
        - KEIN offener Completion-Plan UND KEIN `__final.json` fuer diesen
          Tisch (`core_store.has_open_completion_plan`/`has_final_record`)
          -- ein bereits gewonnener Abschlussplan wird NIE durch "leer
          verwerfen" entwertet. (Der chrononaut-gebundene Completion-Guard
          wird bewusst NICHT separat geprueft: er wird ausschliesslich
          WAEHREND der Ernte NACH echtem Spiel geschrieben, s. `store.
          finalize_section_after_reflection` -- bei leerem `sl_log` kann er
          strukturell nie existieren.)
        - KEIN `save_corrections`-Datensatz UND KEIN `save_corrections_raw`-
          Archiv fuer den deterministischen Gruppen-Repair-Key dieses
          Tisches/Abschnitts/Chrononauten.

        "Unlesbar != leer" (02_NACHZUG-Vertrag): jeder Lesefehler auf einer
        tatsaechlich vorhandenen, fuer diese Pruefung relevanten Datei
        liefert hier `False` (sicherer Stopp), NIE eine stille Behandlung
        als abwesend."""
        if self.run_dir is None:
            return False
        owner = self.participant_id
        if table.status != "active":
            return False
        if table.leader != owner or list(table.members) != [owner]:
            return False
        if table.chrononaut_ids.get(owner) != chrononaut_id:
            return False
        if (table.operator_meta or {}).get("operator_id") is not None:
            return False
        if table.sl_log or table.table_messages:
            return False
        from ..core import store as core_store
        lobby = core_store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
        if lobby.is_locked(chrononaut_id) != table.table_id:
            return False
        # REWORK r3 (D): konvergiert auf denselben Helfer wie der Writer
        # (`adapters.gm_owui.GmOwuiTransport.__init__`) und der analoge
        # Spiegel in `recovery_ops._discard_recovery_new_section_work_
        # present` -- alle drei muessen sich auf denselben physischen
        # Verzeichnisnamen einigen (korrigiert nebenbei die bisherige
        # `\`-Escape-Drift, reale table_ids tragen kein `\`).
        #
        # NACHZUG r4 (01_REVIEW.md "Doppelbestand", history_discard_gate):
        # `core_store.resolve_gm_session_history_dir` statt der reinen
        # `resolve_for_read`-Verzeichnis-Praeferenz -- ein leerer Digest-
        # Ordner neben einem einzigen echten legacy-Historienordner wuerde
        # sonst faelschlich als "keine Historie" gelesen (s. dort fuer die
        # volle Begruendung). Ein widerspruechlicher Doppelbestand ist
        # GENAUSO wenig 'beweisbar unbenutzt' wie eine gefundene Historie --
        # kein Discard auf unklarer Grundlage.
        try:
            gm_session_dir = core_store.resolve_gm_session_history_dir(self.run_dir, table.table_id)
        except core_store.AmbiguousLegacyStateError:
            return False
        history_path = gm_session_dir / "sl_history.jsonl"
        if history_path.exists():
            try:
                history_text = history_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return False
            if history_text.strip():
                return False
        from ..core import request_ledger
        try:
            if request_ledger.records_for_table(self.run_dir, table.table_id):
                return False
        except request_ledger.IndeterminateRequestRecordError:
            return False
        if core_store.has_open_completion_plan(self.run_dir, table.table_id):
            return False
        if core_store.has_final_record(self.run_dir, table.table_id):
            return False
        from ..core import save_compatibility as core_save_compatibility
        from ..core import save_correction as core_save_correction
        from ..domain.zeitriss import save_correction as domain_save_correction
        section_id = f"{table.table_id}-section"
        repair_key = domain_save_correction.group_repair_key(table.table_id, section_id, chrononaut_id)
        try:
            if core_save_correction.load_record(self.run_dir, repair_key) is not None:
                return False
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        try:
            if core_save_compatibility.read_raw_archive(self.run_dir, repair_key):
                return False
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        return True

    def _discard_candidate_hard_identity_match(self, table, chrononaut_id: str) -> bool:
        """General-Nachzug r7 (ZEITRISS-ALTAIR-DISCARD-RECOVERY-20261127-r7,
        Fall `stopped_solo_tisch_start_after_real_group_rebind`): reiner
        Identitaets-Scope-Filter (Leader/einziges Mitglied/Chrononaut-Match/
        kein Betreiber), OHNE jede Lock-ZUSTANDS-Pruefung -- aus
        `_discard_candidate_identity_match` extrahiert, damit
        `_follow_through_authorized_discard` die harte Identitaet von der
        Lock-ANWENDBARKEIT trennen kann. Grund: ein eigener bereits
        'stopped' entschiedener Verwurf, dessen Figur inzwischen regulaer
        an einen ANDEREN eigenen Tisch gebunden ist (Lock zeigt auf einen
        fremden table_id, Identitaet unveraendert dieselbe), ist ein
        geschuetzter Halt (Fall 3 der Vertragsmatrix), kein 'hier nicht
        zustaendig' (Fall 1) -- ein nacktes `_discard_candidate_identity_
        match`-False wuerde beide Faelle gleich behandeln und Fall 3
        faelschlich in den normalen Resume durchfallen lassen.

        R11-Nachzug (B2-Rest 2): die eigentliche Filterlogik lebt jetzt im
        gemeinsamen `core.recovery_ops.discard_candidate_hard_identity_match`
        (Window 2 `core/store.py`s `create_table_from_offer_log` ruft
        denselben Helfer, keine Duplikat-Teilmenge mehr an zwei Stellen) --
        byte-identisches Verhalten, nur der `self.run_dir is None`-Guard
        (rein TUI-Session-spezifisch) bleibt hier."""
        if self.run_dir is None:
            return False
        from ..core.recovery_ops import discard_candidate_hard_identity_match
        return discard_candidate_hard_identity_match(table, self.participant_id, chrononaut_id)

    def _discard_candidate_identity_match(self, table, chrononaut_id: str) -> bool:
        """ZR-DISCARD-UNPLAYED-SOLO-20261126-NACHZUG (General-Befund N2/N3,
        2026-11-27; Lock-Zustand verallgemeinert General-Nachzug r6,
        ZEITRISS-ALTAIR-DISCARD-RECOVERY-20261127-r6): gemeinsamer
        Identitaets-/Lock-Scope-Filter fuer den N2-Window-1-Check (oben in
        `_cmd_menu_fortsetzen`, ueber `_follow_through_authorized_discard`)
        UND die N3-Klassifikation (`_discard_unclear_blocking_reason`) --
        dieselben Bindungsfelder wie `_discard_unplayed_solo_eligible`
        (Leader/einziges Mitglied/Chrononaut/kein Betreiber), aber OHNE
        dessen Benutzt-Pruefung (sl_log/Requests/Plan/Final/Correction/Raw).
        Reiner Scope-Filter: 'ist das ueberhaupt der eigene gebundene
        Solo-Tisch dieses Teilnehmers', unabhaengig davon, ob er gerade
        benutzt/bereits entschieden/unklar ist -- beide Aufrufer liegen
        bereits im `card.open_section_id`-Bound-Zweig (Tisch strukturell
        `active`, s. `_resolve_bound_table_for_resume`).

        r6-Nachzug (Fall `general_discard_r5_caller_probe`): der Lock-Teil
        dieses Filters war bisher ein Exact-Match
        (`lobby.is_locked(chrononaut_id) == table.table_id`) und diente
        damit GLEICHZEITIG als Identitaets-Scope UND als vollstaendige
        Anwendbarkeitsentscheidung. Fuer einen NEUEN Verwurf
        (`_discard_unplayed_solo_eligible`, das den Exact-Match weiterhin
        unveraendert selbst prueft) ist das richtig -- ein frischer Verwurf
        braucht den tatsaechlich noch gehaltenen Lock. Fuer die
        RECOVERY-Anwendbarkeit (Aufrufer: `_follow_through_authorized_
        discard`, IMMER erst NACH `decision.get("decision")=="stopped"`)
        ist der Exact-Match zu eng: nach echter Teilfinalisierung (Crash
        zwischen `release_chrononaut` und dem `closed`-Persist, s. `core.
        store.create_table_from_offer_log`s Window-2-Kommentar) ist der Lock
        bereits legitim frei (`None`), OHNE dass das etwas an Identitaet
        oder Eigentuemerschaft aendert -- derselbe Fall, den Window2 schon
        trug (dort gibt es diesen Filter gar nicht erst, weil Window2 ohne
        Lock-Pruefung direkt auf den durablen Entscheid geht). Deshalb jetzt:
        anwendbar bei Lock `== table.table_id` (noch gebunden) ODER Lock
        `is None` (legitim frei) -- ein Lock, der tatsaechlich auf eine
        ANDERE `table_id` zeigt (echter Konflikt, z.B. eine inzwischen neu
        begonnene Bindung desselben Chrononauten), bleibt weiterhin
        ABLEHNEND. Identitaet (Leader/Mitglieder/Chrononaut-Match/kein
        Betreiber oben) bleibt unveraendert hart; nur die Lock-ZUSTANDS-
        Pruefung wurde von 'genau dieser Tisch haelt den Lock' zu 'kein
        FREMDER Tisch haelt den Lock' erweitert.

        r7-Nachzug: die harte Identitaetspruefung ist jetzt nach
        `_discard_candidate_hard_identity_match` extrahiert (Verhalten hier
        unveraendert); diese Methode bleibt fuer ihre bestehenden Aufrufer
        (`_discard_unclear_blocking_reason`, N2-Window-1-Check) weiterhin
        der kombinierte Identitaets-+Lock-Zustands-Filter. `_follow_through_
        authorized_discard` ruft stattdessen den reinen Identitaets-Helfer
        direkt, um Fall 3 (andere eigene Bindung) von Fall 1 (fremd/
        mehrdeutig) unterscheiden zu koennen."""
        if not self._discard_candidate_hard_identity_match(table, chrononaut_id):
            return False
        from ..core import store as core_store
        lobby = core_store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
        locked_table_id = lobby.is_locked(chrononaut_id)
        return locked_table_id is None or locked_table_id == table.table_id

    def _follow_through_authorized_discard(self, table, chrononaut_id) -> bool:
        """General-Nachzug r3 (N2), geschaerft General-Nachzug r4 (N2-R1,
        ZEITRISS-ALTAIR-DISCARD-RECOVERY-20261127-r4, Fall
        `stopped_recovery_with_pending_real_ledger_request`): gemeinsamer
        terminaler Abschluss eines bereits durabel 'stopped' entschiedenen
        EIGENEN Solo-Verwurfs, aufrufbar an JEDEM echten Resume-
        Wiedereinstieg (zentrales Fortsetzen, Spielen->6 /
        `_resume_bound_table`, oeffentliches l / `_cmd_local_round`). Gibt
        True zurueck, wenn ein terminal verworfener eigener Solo-Tisch JETZT
        idempotent finalisiert wurde (Lock geloest + closed) ODER ein
        geschuetzter Halt ausgeloest wurde -- der Aufrufer darf dann NICHT
        weiter resumen/erzeugen. False -> normaler Weg. Die Nachfuehrung ist
        ein schreibender Pfad und laeuft deshalb unter derselben
        gemeinsamen `_SharedWriterExclusivity` wie der frische Verwurf.
        `plan_committed`/fremde oder mehrdeutige Bindung faellt durch
        (identity_match False).

        r4-N2-R1-Haertung: zwischen dem durablen 'stopped'-Commit (vor
        Finalizer, Crash/Absturz-Fenster VOR `_finalize_genuine_table_abort`)
        und diesem spaeteren Resume kann ein separater OS-Prozess unter
        echter `_SharedWriterExclusivity` (z.B. ein GM-Request-Writer) einen
        diesem Tisch zugeordneten Requestdatensatz angelegt haben, ODER ein
        zielgebundenes Artefakt (Plan/Final/Correction/Raw) kann gerade
        unklar/unlesbar sein. Beides waere bei blindem Finalize verloren/
        ueberschrieben bzw. als unlesbar=abwesend fehlinterpretiert worden.
        Deshalb FRISCH unter der Exclusivity (NACH `fresh = Table.load(...)`,
        VOR dem Finalize) geprueft ueber den gemeinsamen Helfer
        `core.recovery_ops.discard_recovery_blocking_reason` (r5-Nachzug,
        General-Nachzug r5, ZEITRISS-ALTAIR-DISCARD-RECOVERY-20261127-r5,
        Fall `bound_window1_with_received`): kanonisch offen nach Ledger-SSOT
        ist `state != "accounted"` (`request_ledger.open_requests_for_table`)
        -- das schliesst `reserved`, `sent` UND `received` ein (`received`
        ist offen, weil `finish_received()` seinen durablen Checkpoint
        bereits im ERSTEN Write schreibt; die nachgelagerte Buchung kann
        danach abbrechen, der Datensatz bleibt ehrlich bei `received`
        haengen). Liegt vorliegende Arbeit/Unklarheit vor, geschuetzter Halt
        -- KEIN `_finalize_genuine_table_abort`, KEIN Lock-Release, der
        Request bleibt vollstaendig unangetastet (nicht geloescht/
        abgerechnet/disponiert), der `stopped`-Entscheid wird NICHT
        zurueckgedreht. Nur im konsistenten Fall (kein offener/unklarer
        Request, nichts unklar an den Zielartefakten) wird wie bisher
        finalisiert. Derselbe Helfer wird von Window2 (`core/store.py`s
        `create_table_from_offer_log`) verwendet -- EIN gemeinsamer
        Bewertungsvertrag, keine Duplikat-Teilmenge an zwei Stellen.

        r7-Nachzug (Fall `stopped_solo_tisch_start_after_real_group_
        rebind`): nach der harten Identitaetspruefung (jetzt `_discard_
        candidate_hard_identity_match`, OHNE Lock-Zustand) wird die
        Lock-Lage HIER direkt ausgewertet, getrennt von der Identitaet.
        Zeigt der Lock auf eine ANDERE eigene `table_id` (dieselbe
        Identitaet, aber inzwischen regulaer umgebunden), ist das Fall 3:
        frueher geschuetzter Halt, NOCH VOR Exclusivity-Erwerb, Fresh-Load,
        `discard_recovery_blocking_reason` und Finalize -- kein neuer
        Request, kein GM-/Persona-Call, der alte `stopped`-Entscheid und
        alle bestehenden Locks bleiben unangetastet.

        r8-Nachzug (General-Review R8, Fall `window1_real_group_rebind_
        between_precheck_and_writer_acquisition`): dieser fruehe Lockread
        ist NUR NOCH eine schnelle sichere Ablehnung, NICHT mehr die
        autoritative Freigabe -- zwischen ihm und dem tatsaechlichen
        Erwerb von `_SharedWriterExclusivity` kann ein separater OS-
        Schreiber unter DERSELBEN Sicherung die Figur regulaer neu binden
        (echte Boundary-Probe, kein theoretisches Fenster). Die Lock-Lage
        wird deshalb INNERHALB der gehaltenen Exclusivity, NACH `fresh =
        Table.load(...)` und VOR `discard_recovery_blocking_reason`/
        Finalize, ERNEUT gelesen -- derselbe Dreifall-Vertrag wie in
        `core/store.py` (Window 2). Nur wenn auch dieser frische Read
        `None` oder `== fresh.table_id` ist, geht es wie bisher in
        Blocking-Reason-Pruefung/Finalize weiter."""
        if self.run_dir is None:
            return False
        from ..core import admission as core_admission
        decision = core_admission.read_table_decision(self.run_dir, table.table_id)
        if decision is None or decision.get("decision") != "stopped":
            return False
        if not self._discard_candidate_hard_identity_match(table, chrononaut_id):
            return False
        from ..core import store as core_store
        lobby = core_store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
        locked_table_id = lobby.is_locked(chrononaut_id)
        if locked_table_id is not None and locked_table_id != table.table_id:
            # r7-Nachzug (Fall `stopped_solo_tisch_start_after_real_group_
            # rebind`): Identitaet passt (hart, oben), aber die Figur ist
            # inzwischen regulaer an einen ANDEREN eigenen Tisch gebunden --
            # Fall 3 der Vertragsmatrix, kein Fall 1. Frueher geschuetzter
            # Halt VOR Exclusivity-Erwerb, Fresh-Load, Requestanlage und
            # Finalize; der alte `stopped`-Entscheid, die neue Bindung und
            # alle bestehenden Locks bleiben unangetastet.
            self._print(
                "Fortsetzen: der bereits autorisierte Verwurf dieses Abschnitts bleibt geschuetzt -- "
                "die Figur ist inzwischen regulaer an eine andere Bindung uebergegangen (kein "
                "Abschluss, kein Resume, keine Modellanfrage; neue Bindung und bestehende Locks "
                "unangetastet)."
            )
            return True
        from ..core.recovery_ops import (
            _SharedWriterExclusivity,
            RecoveryExclusivityUnavailableError,
            discard_recovery_blocking_reason,
            discard_recovery_fresh_decision_confirmed,
        )
        try:
            with _SharedWriterExclusivity(self.run_dir):
                fresh = core_store.Table.load(self.run_dir, table.table_id)
                # R9-Nachzug (B2, General-Review R8 §5): der Entscheid (oben,
                # Zeile ~3409) UND die harte Identitaet (oben, Zeile ~3412)
                # wurden bisher nur VOR dem Exclusivity-Erwerb gelesen -- ein
                # frueher positiver Treffer ist nach Vertrag KEINE spaetere
                # Mutationsautoritaet. Beide werden deshalb HIER, FRISCH
                # unter der tatsaechlich gehaltenen Exclusivity und gegen
                # `fresh` (nicht das aeltere `table`-Argument), ERNEUT
                # bestaetigt -- derselbe gemeinsame Helfer wie Window 2
                # (`core/store.py`, keine Duplikat-Teilmenge). Eine erst
                # JETZT entstandene Abweichung faellt NICHT in den normalen
                # Resume (das waere eine vermeintliche Unzustaendigkeit),
                # sondern ist ein geschuetzter Halt wie Fall 3 unten: KEIN
                # Finalize, KEINE Bindungsaenderung, KEINE Requestanlage.
                if not discard_recovery_fresh_decision_confirmed(
                    self.run_dir, fresh.table_id
                ) or not self._discard_candidate_hard_identity_match(fresh, chrononaut_id):
                    self._print(
                        "Fortsetzen: der vor dem Sperrenerwerb erkannte autorisierte Verwurf "
                        "bestaetigt sich unter der tatsaechlich gehaltenen Schreibsperre nicht "
                        "mehr frisch (Entscheid/Identitaet) -- geschuetzter Halt, kein Abschluss, "
                        "kein Resume, keine Modellanfrage; bestehende Bindung/Entscheid unangetastet."
                    )
                    return True
                # r8-Nachzug (ZEITRISS-ALTAIR-DISCARD-RECOVERY-20261127-r8,
                # Fall `window1_real_group_rebind_between_precheck_and_
                # writer_acquisition`): der Lockcheck oben (vor Exclusivity-
                # Erwerb, Zeile ~3404) ist nur eine FRUEHE sichere Ablehnung,
                # NICHT mehr die autoritative Freigabe -- zwischen jenem Read
                # und hier kann ein separater OS-Schreiber unter DERSELBEN
                # `_SharedWriterExclusivity` die Figur regulaer an einen
                # ANDEREN eigenen Tisch gebunden haben (General-Review R8,
                # belegt ueber `evidence/general_discard_r7_fresh_boundary_
                # probe.py`). Deshalb wird der Lock HIER, innerhalb der
                # tatsaechlich gehaltenen Exclusivity und NACH dem frischen
                # `Table.load`, ERNEUT gelesen -- derselbe Dreifall-Vertrag
                # wie in `core/store.py` (Window 2, Zeile ~463-482). Fall 3:
                # geschuetzter Halt, KEIN Finalize, KEINE Bindungsaenderung,
                # KEINE Requestanlage; der alte `stopped`-Entscheid, die neue
                # Bindung und alle bestehenden Locks bleiben unangetastet.
                fresh_locked_table_id = lobby.is_locked(chrononaut_id)
                if fresh_locked_table_id is not None and fresh_locked_table_id != fresh.table_id:
                    self._print(
                        "Fortsetzen: der bereits autorisierte Verwurf dieses Abschnitts bleibt "
                        "geschuetzt -- die Figur ist inzwischen regulaer an eine andere Bindung "
                        "uebergegangen (kein Abschluss, kein Resume, keine Modellanfrage; neue "
                        "Bindung und bestehende Locks unangetastet)."
                    )
                    return True
                # r5-Nachzug (General-Nachzug r5, ZEITRISS-ALTAIR-DISCARD-
                # RECOVERY-20261127-r4/r5, Fall `bound_window1_with_
                # received`): der gemeinsame Helfer (`core.recovery_ops.
                # discard_recovery_blocking_reason`) ersetzt die vorherige
                # hartcodierte Teilmenge `state in ("reserved","sent")` --
                # `received` fehlte dort, obwohl `finish_received()` seinen
                # durablen Checkpoint bereits im ERSTEN Write schreibt
                # (s. dort/`request_ledger.open_requests_for_table`). Der
                # Helfer prueft jetzt die Ledger-SSOT (`state !=
                # "accounted"`, inkl. `received`) UND dieselbe Unklar-
                # Artefaktpruefung wie bisher -- Window2 (`core/store.py`s
                # `create_table_from_offer_log`) verwendet DENSELBEN Helfer,
                # keine Duplikat-Teilmenge mehr an zwei Stellen.
                blocking_reason = discard_recovery_blocking_reason(
                    self.run_dir, fresh, chrononaut_id
                )
                if blocking_reason is not None:
                    self._print(
                        "Fortsetzen: ein bereits autorisierter Verwurf dieses Abschnitts kann gerade "
                        "nicht abgeschlossen werden -- es liegt noch nicht abgeschlossene Arbeit an "
                        "diesem Abschnitt vor (sicherer Stopp, kein Verwurf-Abschluss, kein Resume, "
                        "keine Modellanfrage; Anfrage/Bindung unangetastet)."
                    )
                    return True
                self._finalize_genuine_table_abort(lobby, fresh, None)
        except RecoveryExclusivityUnavailableError:
            self._print(
                "Fortsetzen: ein bereits autorisierter Verwurf dieses Abschnitts kann gerade "
                "nicht abgeschlossen werden -- ein anderer aktiver Schreiber haelt die "
                "gemeinsame Schreibsperre (sicherer Stopp, kein Resume)."
            )
            return True
        self._print(
            "Fortsetzen: ein bereits autorisierter Verwurf dieses Abschnitts wird jetzt "
            "abgeschlossen -- keine neue Runde, keine erneute Bestaetigung."
        )
        return True

    def _discard_unclear_blocking_reason(self, table, chrononaut_id: str) -> str | None:
        """ZR-DISCARD-UNPLAYED-SOLO-20261126-N3 (General-Befund N3,
        2026-11-27): zielgebundene strikte Zweitpruefung NUR fuer die vier
        zielgebundenen Artefakte des eigenen Abschnitts/Figur (`section_id
        = <table_id>-section`, `repair_key = group_repair_key(table_id,
        section_id, chrononaut_id)`): `completion/<section_id>__plan.json`,
        `completion/<section_id>__final.json`, `save_corrections_raw/
        <repair_key>.json`, `save_corrections/<repair_key>.json`.

        Je Artefakt drei Faelle: abwesend -> neutral (`None`, weiter so wie
        bisher); konsistent benutzt (parst sauber im erwarteten Typ mit
        passender Bindung) -> ebenfalls `None` (die bestehende Eligibility-
        Pruefung oben entwertet den Verwurf darueber bereits regulaer, kein
        zweiter Guard hier noetig); UNKLAR (JSON-Parsefehler, falscher
        Wurzeltyp, `dict` ohne passende `table_id`, oder OSError/
        UnicodeDecodeError beim Lesen einer vorhandenen Datei) -> eine
        menschenlesbare Halt-Begruendung (sicherer Stopp: kein Verwurf, kein
        automatisches Resume/Modellcall -- 'unlesbar/unklar' darf NIE durch
        die tolerante Default-Behandlung der bestehenden Reader
        (`read_raw_archive`/`load_record`/`_open_completion_order_for_
        table`/`_table_has_final`, die unklare Treffer bewusst grosszuegig
        als 'abwesend' lesen) in einen stillen Auto-Resume kippen -- GENAU
        dieser Nachzug haertet NUR diese eine, zielgebundene Freigabe, OHNE
        die tolerante Semantik dieser Reader fuer ihre eigentlichen,
        bereits bestehenden Aufrufer zu veraendern.

        Scope: NUR fuer den eigenen gebundenen Solo-Kandidaten (`_discard_
        candidate_identity_match`) -- eindeutig fremde/historische
        Vorgaenge anderer Tische sind kein Sperrgrund.

        r5-Nachzug (General-Nachzug r5): die eigentliche Artefaktpruefung
        ist jetzt nach `core.recovery_ops.discard_unclear_blocking_reason`
        extrahiert (derselbe gemeinsame Helfer, den auch Window2 ueber
        `discard_recovery_blocking_reason` verwendet) -- diese Methode
        bleibt nur noch das Identitaets-Gate + die Fortsetzen/Verwerfen-
        spezifische Nachrichtenform der beiden bestehenden Aufrufer
        (`_cmd_menu_fortsetzen`-Vorab-Check, `_discard_unplayed_solo_
        section`s N1/N3-Recheck), byte-identisch zur vorherigen inline
        Fassung."""
        if not self._discard_candidate_identity_match(table, chrononaut_id):
            return None
        from ..core.recovery_ops import (
            discard_unclear_blocking_reason as _shared_discard_unclear_blocking_reason,
        )
        reason = _shared_discard_unclear_blocking_reason(self.run_dir, table, chrononaut_id)
        if reason is None:
            return None
        return f"Fortsetzen/Verwerfen nicht moeglich -- {reason}"

    def _discard_unplayed_solo_section(self, table, chrononaut_id: str) -> None:
        """ZR-DISCARD-UNPLAYED-SOLO-20261126 (Linus-Fix): wird NUR NACH
        ausdruecklicher Bestaetigung (s. `_cmd_menu_fortsetzen`) UND NACH
        `_discard_unplayed_solo_eligible() is True` aufgerufen. Committet
        denselben gemeinsamen atomaren Entscheid-Slot wie `table_admission.
        request_table_stop` (`admission.try_commit_table_decision(...,
        "stopped")`) und finalisiert danach ueber den bestehenden
        `_finalize_genuine_table_abort` (`operator_table_key=None` -- ad-hoc
        Solo-Tisch ohne Admission-Bindung, s. dessen Docstring: No-op fuer
        `table_admission.close_table` ohne Bindung).

        Reihenfolge Precondition->Bestaetigung->atomarer Commit->Finalize
        ist crash-/retry-sicher: gewinnt ein ANDERER Entscheid (z.B. ein
        inzwischen regulaer gewonnener Abschluss) den Slot zuerst, wird HIER
        NICHT finalisiert (kein Entwerten eines gewonnenen Abschlusses).
        Liegt bereits `"stopped"` von einem frueheren eigenen (z.B.
        abgebrochenen) Versuch, ist das Finalisieren ein idempotenter
        No-op-Erfolg (`release_chrononaut`/`status`-Check pruefen das
        bereits selbst).

        TOCTOU/Concurrency-Rework (2026-11-27): zwischen der Eligibility-
        Pruefung in `_cmd_menu_fortsetzen` und diesem Commit liegen ZWEI
        unbegrenzte j/n-Prompts -- genug Zeit, dass ein konkurrierender
        Lab-Batch-Writer echten `sl_log`/`table_messages`-Fortschritt auf
        denselben Tisch schreibt. `table.persist()` ist ein Wholesale-Write
        ALLER Felder (store.py:299-310, kein Merge); wuerde HIER weiterhin
        der vor den Prompts geladene Stale-`table` an `_finalize_genuine_
        table_abort` durchgereicht, wuerde dessen `persist()` den
        zwischenzeitlich echten Fortschritt mit dem leeren Stale-Snapshot
        ueberschreiben. Deshalb UNMITTELBAR vor dem Commit: frisch von
        Platte laden (`fresh`), bei Lesefehler/fehlender Datei sicherer
        Stopp OHNE Commit ("unlesbar != leer", wie `_discard_unplayed_solo_
        eligible`). Ist der Tisch noch `active` (die Entscheidung dieses
        Aufrufs stuende noch aus) aber `sl_log`/`table_messages` sind NICHT
        mehr leer, hat genau dieser Wettlauf stattgefunden -- sicherer
        Abbruch OHNE Commit, nichts angetastet, der konkurrent geschriebene
        Fortschritt bleibt unberuehrt auf Platte. Ist der Tisch dagegen
        bereits `closed` (idempotenter Retry/Crash-Resume -- der Entscheid
        ist laengst gefallen, dieser Aufruf finalisiert nur nach), greift
        dieser Zusatz-Gate bewusst NICHT: `_finalize_genuine_table_abort`
        persistiert ohnehin nur bei `status != "closed"`, ein bereits
        geschlossener Tisch kann durch den erneuten Durchlauf nicht mehr
        ueberschrieben werden. Ab hier wird AUSSCHLIESSLICH `fresh` weiter-
        verwendet (Commit-`table_id` UND `_finalize_genuine_table_abort`),
        nie mehr der Stale-Parameter `table`.

        N1-Nachzug (General-Befund N1, 2026-11-27): der obige Fresh-Reload-
        Re-Check pruefte bisher NUR `sl_log`/`table_messages` erneut -- ein
        waehrend der zwei unbegrenzten Prompts konkurrierend ANGELEGTER
        Request (`request_ledger.begin`, z.B. ein paralleler Join-/Preis-
        Check) oder ein frisch aktiv gewordener Lab-Lauf blieb dabei
        unsichtbar (keiner von beiden veraendert `sl_log`). Statt des
        schmalen Checks laeuft HIER jetzt die VOLLE `_discard_unplayed_
        solo_eligible`-Pruefung auf `fresh` -- dieselbe Matrix wie der
        Erstcheck in `_cmd_menu_fortsetzen`, aber unmittelbar vor dem Commit
        neu gebunden an Identitaet/Besetzung/Lock/Requests/Plan/Final/
        Correction/Raw. Davor zusaetzlich ein zweiter, frischer Lab-Guard
        (der einmalige Guard vor dem ersten Prompt deckt die beiden
        nachfolgenden unbegrenzten Prompts nicht ab). Gilt NUR fuer den
        frischen Verwurf (`fresh.status == "active"`) -- die idempotente
        Nachfuehrung eines bereits `stopped` entschiedenen (ggf. noch
        `active`, Finalize aber nie erreichten) Tisches laeuft unveraendert
        weiter in den Commit-Versuch unten (der Decision-Commit selbst
        aendert keines der hier geprueften Felder).

        N1/N3-Nachzug r3 (General-Befund N1+N3, 2026-11-27): ZWEI weitere
        Haertungen am selben Mutationsrand. Erstens laeuft der strenge
        Unklar-Check (`_discard_unclear_blocking_reason`, bisher NUR einmal
        VOR den beiden unbegrenzten Prompts im Menue) HIER ein zweites Mal
        auf `fresh` -- eines der vier klassifizierten Artefakte (Plan/
        Final/Correction/Raw) kann GENAU waehrend der zwei Prompts entstehen
        und war bisher am Mutationsrand unsichtbar (der schmalere `_discard_
        unplayed_solo_eligible`-Recheck klassifiziert diese Artefakte nicht
        als 'unklar', sondern als schlicht 'benutzt'/'nicht eligible' --
        beides faellt bereits auf denselben sicheren Stopp zurueck, ABER mit
        der falschen, zu generischen Meldung; der Unklar-Check HIER liefert
        die korrekte, spezifische). Zweitens laeuft der gesamte Mutations-
        koerper (Fresh-Reload->Lab-Guard->Unklar-Check->Re-Eligibility->
        Commit->Finalize) jetzt INNERHALB von `_SharedWriterExclusivity`
        (`core.recovery_ops`, derselbe nicht-blockierende `fcntl.flock` auf
        `lab.lock.json` wie ein aktiver `LabRunner`) -- bisher produktseitig
        nirgends genutzt, also ohne bestehende Re-Entrancy; `active_lock_
        pid`/`try_commit_table_decision`/die Store-Pfade/`_finalize_
        genuine_table_abort` fassen diesen Lock NICHT an (rein lesend bzw.
        ungenutzt), ein Deadlock ist damit ausgeschlossen. Ein konkurrierender
        zweiter Schreiber (z.B. ein kooperierender Erwerbsversuch GENAU
        zwischen letztem erfolgreichem Re-Eligibility-Read und Commit)
        scheitert jetzt am Erwerb selbst (`RecoveryExclusivityUnavailableError`,
        sicherer Stopp, kein Entscheid committet) STATT auf einer veralteten
        Zwischenlesung weiterzulaufen. Die Exclusivity wird erst HIER, NACH
        der Bestaetigung im Menue, erworben -- es wird NIE auf eine
        Benutzereingabe unter gehaltener Exclusivity gewartet."""
        from ..core import admission as core_admission
        from ..core import store as core_store
        from ..core.recovery_ops import _SharedWriterExclusivity, RecoveryExclusivityUnavailableError
        owner = self.participant_id
        try:
            with _SharedWriterExclusivity(self.run_dir):
                try:
                    fresh = core_store.Table.load(self.run_dir, table.table_id)
                except Exception:
                    self._print(
                        "Verwurf nicht moeglich -- Tischzustand nicht frisch lesbar (sicherer Stopp, "
                        "kein Entscheid committet)."
                    )
                    return
                if fresh.status == "active":
                    if self._lab_active_guard("Verwerfen (ungespielter Solo-Abschnitt)"):
                        return
                    unclear_reason = self._discard_unclear_blocking_reason(fresh, chrononaut_id)
                    if unclear_reason is not None:
                        self._print(unclear_reason)
                        return
                    if not self._discard_unplayed_solo_eligible(fresh, chrononaut_id):
                        self._print(
                            "Verwurf nicht moeglich -- der Abschnitt ist zwischenzeitlich nicht mehr "
                            "beweisbar-unbenutzt (frische Vollpruefung unmittelbar vor dem Commit); "
                            "nichts angetastet, kein Entscheid committet."
                        )
                        return
                won, decision = core_admission.try_commit_table_decision(
                    self.run_dir, fresh.table_id, "stopped",
                    participant_id=owner, chrononaut_id=chrononaut_id,
                    reason=(
                        f"'{owner}' hat ueber 'fortsetzen' einen beweisbar-unbenutzten eigenen "
                        "Solo-Abschnitt verworfen (Discard-unplayed-solo-section)."
                    ),
                )
                decided = "stopped" if won else str(decision.get("decision", "unknown"))
                if decided == "stopped":
                    lobby = core_store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
                    self._finalize_genuine_table_abort(lobby, fresh, None)
                    self._print(
                        "Abschnitt wirklich verworfen -- ENDGUELTIG, kein Fortsetzen moeglich, kein "
                        "neuer Fortschritt uebernommen. Dein letzter Spielstand bleibt unveraendert "
                        "erhalten; die betroffene Figurenbindung ist jetzt frei fuer eine neue "
                        "Gruppenbildung/Solo-Runde ueber den normalen Produktweg."
                    )
                elif decided == "plan_committed":
                    self._print(
                        "Verwurf nicht moeglich -- dieser Abschnitt wurde inzwischen regulaer "
                        "abgeschlossen (Abschluss hat den gemeinsamen Entscheid gewonnen), kein "
                        "Entwerten eines bereits gewonnenen Abschlusses."
                    )
                else:
                    self._print(
                        f"Verwurf nicht moeglich -- der gemeinsame Entscheid fuer diesen Abschnitt ist "
                        f"bereits auf {decided!r} gefallen, kein erneuter Verwurf."
                    )
        except RecoveryExclusivityUnavailableError:
            self._print(
                "Verwurf nicht moeglich -- ein anderer aktiver Schreiber (Lab-/Recovery-Lauf) "
                "haelt gerade die gemeinsame Schreibsperre; sicherer Stopp, kein Entscheid "
                "committet."
            )
            return

    def _resume_bound_table(self, table) -> None:
        """G03/P09 (ZEITRISS Terminal UX-1, Korrekturzyklus 2, General-
        Befund 'P09_MAIN_RESUME_TWO_PERSON_SECTION'): setzt einen bereits
        bestehenden, real gebundenen Tisch (Leader- ODER Gast-Resume, z.B.
        nach einem echten OS-Neustart) tatsaechlich fort -- OHNE den
        Einladungs-/Konsens-Loop aus `_cmd_local_round` erneut zu
        durchlaufen. Die Mitgliedschaft dieses Tisches ist bereits real
        zugesagt/gebunden (sonst wuerde die Tischdatei nicht existieren) --
        ein erneuter Consent-Dialog oder ein erneuter Persona-Modellaufruf
        fuer bereits aufgenommene Mitglieder waere ein verbotener
        Doppelcall/Publikation. Jeder MENSCH am geteilten Geraet bestaetigt
        weiterhin ueber `_local_round_handoff` (`guided=True`), bevor er
        tatsaechlich eingibt -- kein KI-Ersatz, kein stiller zweiter
        Schreiber. `table.leader`/`table.members`/`table.chrononaut_ids`
        bleiben unveraendert (kein Write hier, `_run_table_round` schreibt
        ausschliesslich ueber den bestehenden `app_service.run_play_session`-
        Pfad, identisch zum frischen Einladungsweg).

        N2-Nachzug r3 (General-Befund N2, 2026-11-27): GANZ am Anfang,
        VOR jeder Leader-/Konfigurationsaufloesung -- derselbe terminale
        Verwurfsabschluss wie im `_cmd_menu_fortsetzen`-Bound-Zweig
        (`_follow_through_authorized_discard`) ist HIER genauso faellig,
        weil dieser Einstieg (Spielen->6 / `tisch-start`-Resume / KI-
        Kandidaten-Resume) einen bereits durabel 'stopped' entschiedenen
        eigenen Tisch sonst erneut resumen wuerde -- GM-/Persona-Calls
        eingeschlossen."""
        if self.run_dir is not None:
            owner_cid = table.chrononaut_ids.get(self.participant_id)
            if owner_cid is not None and self._follow_through_authorized_discard(table, owner_cid):
                return
        if self.run_dir is None or self.states_dir is None or self.schema_path is None or self.gm_transport_factory is None:
            self._print(
                "Fortsetzen (gebundener Tisch) erfordert eine konfigurierte Laufumgebung (run_dir/"
                "states_dir/schema_path) und eine SL-Anbindung (gm_transport_factory) — hier nicht "
                "konfiguriert, kein Spielstart."
            )
            return
        if self._lab_active_guard("Fortsetzen (gebundener Tisch)"):
            return
        from ..core import store as core_store
        from ..core.persona_state import PersonaStateStore

        humans = {pid for pid, _name in self._local_round_list_humans()}
        # R4 FIX2 (G2, SESSION-AND-CRITIC.md §2): die lokale `Participant
        # Registry` deckt NUR Menschen am GETEILTEN Geraet (A24) ab -- ein
        # ueber `register_guest_terminal` admittierter Gast (z.B. ein
        # menschlicher Tisch-LEADER mit eigenem FIFO-Terminal) steht dort
        # NIE, weil er nie denselben lokalen Registrierungsweg durchlaeuft.
        # `_table_guest_terminals` ist dieselbe bereits bestehende, ehrlich
        # gekennzeichnete Autoritaet (s. `register_guest_terminal`-
        # Docstring: "EIN EHRLICH gekennzeichneter In-Process-Adapter ...
        # steht fuer einen separaten lokalen Teilnehmer-Client") -- ein
        # dort registrierter Schluessel ist PER DEFINITION ein echter
        # Mensch mit eigenem Terminal, nie eine KI-Persona. Additiv: nimmt
        # der bestehenden Registry-Quelle nichts weg, erweitert sie nur um
        # eine zweite, ebenfalls bereits echte Autoritaetsquelle.
        humans |= set(self._table_guest_terminals.keys())

        def _is_persona_member(pid: str) -> bool:
            return pid != self.participant_id and pid not in humans

        leader_id = table.leader
        leader_persona_id = leader_id if _is_persona_member(leader_id) else None
        try:
            resolved_leader = self._resolve_member(leader_id)
        except _ActiveSaveUnresolved:
            self._print(
                "Fortsetzen nicht moeglich: der aktuell veroeffentlichte Spielstand des Leaders ist "
                "gerade nicht lesbar -- kein Spielstart, bis die tatsaechliche Autoritaet geklaert ist."
            )
            return
        if resolved_leader is None or resolved_leader[1] != table.chrononaut_ids.get(leader_id):
            self._print(
                f"Fortsetzen nicht moeglich: die Leaderzuordnung des gebundenen Tisches "
                f"'{table.table_id}' ist nicht konsistent lesbar -- kein automatischer Ersatz "
                "(sicherer Stopp)."
            )
            return
        active_save, _leader_chrono = resolved_leader
        hold_reason = self._final_deceased_hold(
            _leader_chrono, active_save, completing_table_id=table.table_id,
        )
        if hold_reason is not None:
            self._print(f"Fortsetzen nicht moeglich: {hold_reason}")
            return
        leader_driver = None
        if leader_persona_id:
            # A (General-Nachzug 2026-12-16, Werk #1 Zielsplit): der interne
            # Spielervertreter (KI-Leader-Sitz) nutzt die eigene, separat
            # konfigurierbare Player-Factory, falls vorhanden -- UNGESETZT
            # delegiert `default_player_driver_factory` bereits intern 1:1
            # an dieselbe Persona-Aufloesung, dieser Fallback hier greift nur
            # fuer Aufrufer, die dieses Keyword nie gesetzt haben (z.B. Lab).
            leader_driver_factory = self.player_driver_factory or self.persona_driver_factory
            if leader_driver_factory is None:
                self._print(
                    f"Fortsetzen nicht moeglich: KI-Leader '{leader_persona_id}' erfordert eine "
                    "konfigurierte Persona-Anbindung (persona_driver_factory) — hier nicht konfiguriert."
                )
                return
            # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2):
            # Defense-in-depth -- `_resume_bound_table` selbst bleibt
            # gast-erreichbar (reines Fortsetzen eines bereits gebundenen
            # Tisches ist "spielen nach Annahme"), aber das TREIBEN eines
            # KI-Leaders erfordert Hostfaehigkeit. Nur dieser Zweig
            # (`leader_persona_id` gesetzt) gated -- ein reiner
            # Menschen-Tisch erreicht diese Zeile nie.
            self._require_host(f"Fortsetzen: KI-Leader '{leader_persona_id}' treiben")
            try:
                leader_driver = leader_driver_factory(leader_persona_id)
            except Exception:
                self._print(self._opaque_boundary_error(f"Fortsetzen: KI-Leader '{leader_persona_id}' nicht moeglich"))
                return

        guest_specs: list[tuple[str, bool, dict, object | None]] = []
        for pid in table.members:
            if pid == leader_id:
                continue
            is_persona = _is_persona_member(pid)
            try:
                resolved = self._resolve_member(pid)
            except _ActiveSaveUnresolved:
                self._print(
                    f"Fortsetzen nicht moeglich: der aktuell veroeffentlichte Spielstand von '{pid}' "
                    "ist gerade nicht lesbar -- kein Spielstart, bis die tatsaechliche Autoritaet "
                    "geklaert ist."
                )
                return
            if resolved is None or resolved[1] != table.chrononaut_ids.get(pid):
                self._print(
                    f"Fortsetzen nicht moeglich: die Mitgliedzuordnung ('{pid}') des gebundenen "
                    f"Tisches '{table.table_id}' ist nicht konsistent lesbar -- kein automatischer "
                    "Ersatz (sicherer Stopp)."
                )
                return
            guest_active_save, _guest_chrono = resolved
            hold_reason = self._final_deceased_hold(
                _guest_chrono, guest_active_save, completing_table_id=table.table_id,
            )
            if hold_reason is not None:
                self._print(f"Fortsetzen nicht moeglich: {hold_reason}")
                return
            driver = None
            if is_persona:
                if self.persona_driver_factory is None:
                    self._print(
                        f"Fortsetzen nicht moeglich: '{pid}' erfordert eine konfigurierte Persona-"
                        "Anbindung (persona_driver_factory) — hier nicht konfiguriert."
                    )
                    return
                # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B: Defense-in-
                # depth, analog zum Leaderzweig oben -- nur wenn DIESES
                # Mitglied eine Persona ist.
                self._require_host(f"Fortsetzen: Persona-Mitglied '{pid}' treiben")
                try:
                    driver = self.persona_driver_factory(pid)
                except Exception:
                    self._print(self._opaque_boundary_error(f"Fortsetzen: '{pid}' nicht moeglich"))
                    return
            guest_specs.append((pid, is_persona, guest_active_save, driver))

        ps_store = PersonaStateStore(schema_path=self.schema_path)
        lobby = core_store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
        lobby.join(leader_id)
        for guest_id, _is_p, _save, _driver in guest_specs:
            lobby.join(guest_id)
        self._print(
            f"Gebundener Tisch erkannt ({table.table_id}, Mitglieder: {table.members}) -- wird mit "
            "dieser tatsaechlichen Besetzung fortgesetzt (keine neue Einladung, keine Doppelcalls)."
        )
        # R2-Nachzug (Critic-Auflage 2, F1/O2): ein resuemierter gebundener
        # BETREIBER-Tisch (`operator_meta` traegt einen `operator_id`) muss
        # Betreibermodus + den bereits gebundenen Admission-Schluessel an die
        # Runde weiterreichen -- sonst ist `_OperatorControlScope` ein No-Op
        # und der Betreiber verliert nach Pause/Neustart-Resume real seine
        # `/stop`-Faehigkeit waehrend eines laufenden GM-/Persona-Calls (O2-
        # Regression NUR im neuen F1-Operatorpfad). Reiner host-id-freier
        # Reverse-Lookup (dieselbe Funktion wie der Admission-Reconcile unten),
        # kein Write, keine Neu-Zuweisung der bereits persistierten
        # Betreiberidentitaet. `operator_table_key=None` bleibt -- wie im
        # kanonischen Pfad (`_cmd_local_round`) -- eine zulaessige Kombination.
        resume_operator_mode = bool(
            getattr(table, "operator_meta", None) and table.operator_meta.get("operator_id")
        )
        resume_operator_table_key: str | None = None
        if resume_operator_mode and self.run_dir is not None:
            resume_admission_key, _resume_admission_host = table_admission.find_admission_for_section(
                self.run_dir, table.table_id,
            )
            resume_operator_table_key = resume_admission_key
        self._run_table_round(
            table, lobby, ps_store, leader_id, leader_persona_id, leader_driver, active_save, guest_specs,
            guided=True, current_focus_pid=self.participant_id,
            operator_mode=resume_operator_mode, operator_table_key=resume_operator_table_key,
        )
        # R3-Nachzug (F2 §2, independent-r2-review.md F2 "der normale
        # Fortsetzenweg enthaelt KEINE Admission-Abschlussbuchung"): dieser
        # Methode erreichen ZWEI Aufrufer (`_cmd_menu_fortsetzen`s normaler
        # Fortsetzen-Menueweg UND `_cmd_table_start`s eigener Reconcile-
        # Zweig oben) -- beide muessen DIESELBE Admission nachfuehren,
        # sobald der real gebundene Abschnitt tatsaechlich schliesst,
        # sonst bleibt die Admission nach genau DIESEM Weg fuer immer
        # faelschlich `state="started"` (der konkrete, in der Review
        # benannte Fall). Reine Reverse-Lookup (`find_admission_for_
        # section`, host-id-frei) + idempotenter `close_table`-Aufruf MIT
        # dem dort tatsaechlich persistierten `host_id` (NIE geraten) --
        # ein Gast-Resume darf diese Buchfuehrung genauso ausloesen wie ein
        # Host-Resume, ohne selbst Hostautoritaet zu bekommen. Kein Effekt,
        # wenn der Abschnitt noch offen ist oder gar keine Admission dafuer
        # existiert (z.B. ein Tisch, der nie ueber `table_admission`
        # angeboten wurde).
        if self.run_dir is not None:
            try:
                reloaded_status = core_store.Table.load(self.run_dir, table.table_id).status
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                reloaded_status = None
            if reloaded_status == "closed":
                admission_table_key, admission_host_id = table_admission.find_admission_for_section(
                    self.run_dir, table.table_id,
                )
                if admission_table_key is not None and admission_host_id is not None:
                    try:
                        table_admission.close_table(
                            self.run_dir, table_key=admission_table_key, host_id=admission_host_id,
                        )
                    except table_admission.TableAdmissionError:
                        pass

    def _build_resume_card(self, participant_id: str | None = None) -> ResumeCard | None:
        """11 §2: eine verstaendliche Fortsetzen-Karte aus vorhandenen
        Daten bauen -- vorher wurde IMMER `render_boot_menu(None)` gerufen
        (Review-Befund I3: 'Fortsetzen-Karte wird dort nie befuellt').

        G04/UX20 (General-Befund G04, `_readline_with_controls`, W3-Hunk
        selektiv uebernommen, s. W3-REUSE.md): optionaler `participant_id`
        (Default `None` -> `self.participant_id`, unveraendertes Verhalten
        fuer JEDEN bestehenden Aufrufer ohne dieses Argument) laesst `/stand`
        an einem geteilten Terminal den Stand der GERADE EINGEBENDEN Person
        zeigen statt pauschal des aeusseren Sessionteilnehmers -- dieselbe
        Lesefunktion/Autoritaet fuer jede gueltige lokale Teilnehmer-ID.

        UX-1/UX11-Fix (OFFENE_BEDIENBEFUNDE.md Punkt 1, General-Befund G01):
        `community_id` war HIER vorher fest `None` codiert -- die Bedingung
        in `render_boot_menu()` (`resume.community_id`) war dadurch ueber den
        normalen Startweg STRUKTURELL NIE erfuellbar, die Fortsetzen-Zeile
        erschien nie, auch nicht bei vorhandenem Stand. Jetzt: reine
        Lesefunktion `community_bootstrap.peek` (bereits produktiv in
        `_cmd_community` genutzt, kein neuer Speicherort, kein Write) prueft
        die tatsaechlich real existierende, zu DIESEM Teilnehmer gehoerende
        Gemeinschaft `community-<participant_id>` -- NUR wenn `run_dir`
        konfiguriert ist (ohne Laufumgebung bleibt die Karte wie vorher ohne
        Community-Teil, kein Regressionsrisiko fuer die vielen Tests ohne
        `run_dir`). Ein nicht lesbarer/defekter Bootstrap-Datensatz faellt
        auf `None` zurueck (Anzeige bleibt sicher, kein Absturz) -- die
        tatsaechliche Autoritaetspruefung beim echten Fortsetzen-Versuch
        (`_cmd_community`/`_cmd_local_round`) bleibt davon unberuehrt und
        eigenstaendig fehlerfest (UX12). Kein Schreibzugriff beim blossen
        Kartenaufbau (02 §E: 'Keine neuen Saves/Claims/Personas allein beim
        Oeffnen der Karte').

        G03/P03 (General-Befund 'P03_STALE_RESUME_SUMMARY'): die Karte nutzte
        HIER bisher AUSSCHLIESSLICH `onboarding.peek(...).final_save` fuer
        die Zusammenfassung -- einen bereits veroeffentlichten NEUEREN
        Current (`core.store.publish_current_save`, z.B. nach einem
        gespielten Abschnitt) zeigte sie dadurch NIE, obwohl genau dieser
        Current dieselbe Autoritaet ist, die jeder echte Spielstart nutzt
        (`self._resolve_active_save`, von `_cmd_local_round`/`_resolve_member`
        bereits produktiv verwendet). Jetzt DIESELBE Funktion/Autoritaet wie
        der tatsaechliche Start -- Karte und Dispatch koennen dadurch nicht
        mehr auseinanderlaufen. Ein bekannter, aber GERADE nicht lesbarer
        Current (`unresolved=True`) wird ehrlich als solcher markiert
        (`authority_unresolved`, UX12) statt stillschweigend auf den
        (ggf. veralteten) Onboarding-Stand zurueckzufallen -- kein
        Reparaturwrite, reine Anzeige/Signalisierung.

        G03/P04 (General-Befund 'P04_OPEN_CREATION_NOT_OFFERED'): eine
        bereits BEGONNENE, aber noch nicht abgeschlossene Erschaffung
        (`onboarding.peek(...).status == 'in_progress'`) lieferte bisher
        `None` -- obwohl es dafuer real etwas Fortsetzbares gibt. Jetzt wird
        dieser Zustand als eigenes Flag benannt (kein erfundener Chrononaut/
        Save), getrennt von einem offenen SPIELabschnitt (`open_section_id`)
        und von einem bereits abgeschlossenen Save.

        `open_section_id` traegt jetzt die tatsaechliche Tisch-/Lock-
        Bindung (`core.store.locked_table_id`, reiner Lesezugriff auf
        `locks.json`) statt des vorherigen Literals 'aktiv' -- der Dispatch
        (`_cmd_menu_fortsetzen`) kann so dieselbe konkrete ID verwenden wie
        die Anzeige, statt sie durch einen Platzhaltertext zu verdecken."""
        participant_id = participant_id or self.participant_id
        chrononaut_id = catalog.last_selected(self.catalog_dir, participant_id)
        state = onboarding.peek(self.onboarding_dir, participant_id)
        onboarding_final_save = state.final_save if state is not None else None
        # LOAD-1-Fix (05 §B4/B5, 06 §D4): Kartenaufbau ist reine Anzeige --
        # `apply_compat_load=False` unterdrueckt den bisher UNBEDINGTEN
        # `_apply_pending_compat_load`-Aufruf (kann reparieren/publizieren
        # und bei konfigurierter SL einen echten GM-Transport konstruieren/
        # aufrufen, s. dessen Docstring). Separater reiner Lesecheck
        # darunter zeigt einen GEFUNDENEN Bedarf nur an, loest ihn nicht
        # aus -- der bewusste Lade-/Reparaturweg (echter Spielzug/Export/
        # Import) nutzt `_resolve_active_save` weiterhin mit Default
        # `apply_compat_load=True`, unveraendert.
        final_save, unresolved = self._resolve_active_save(
            participant_id, onboarding_final_save, apply_compat_load=False,
        )
        pending_compat_load = False
        if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
            try:
                pending_compat_load = self._find_latest_pending_compat_export(participant_id) is not None
            except (OSError, ValueError, KeyError):
                pending_compat_load = False
        pending_creation = state is not None and state.status == "in_progress"
        community_id: str | None = None
        open_section_id: str | None = None
        if self.run_dir is not None:
            try:
                from ..domain.zeitriss.community_bootstrap import peek as peek_bootstrap
                candidate_id = f"community-{participant_id}"
                existing = peek_bootstrap(self.run_dir / "community", candidate_id)
                if existing is not None:
                    community_id = candidate_id
            except (OSError, ValueError, KeyError):
                community_id = None
            if chrononaut_id is not None:
                try:
                    from ..core import store as core_store
                    open_section_id = core_store.locked_table_id(self.run_dir, chrononaut_id)
                except (OSError, ValueError):
                    open_section_id = None
        if (
            chrononaut_id is None and final_save is None and community_id is None
            and not unresolved and not pending_creation
        ):
            return None
        if unresolved:
            summary = "aktueller Spielstand gerade nicht lesbar -- keine Fortsetzen-Autoritaet (kein Reparaturwrite)"
        elif final_save is not None:
            summary = None
            chars = final_save.get("characters")
            if isinstance(chars, list) and chars and isinstance(chars[0], dict):
                # W45: das echte v7-Schema fuehrt das Figurenlevel unter
                # `lvl` (saveGame.v7.export.schema.json, Pflichtfeld) -- das
                # alte `level` wurde nie vom Schema verlangt, nur von
                # schmalen Legacy-Testfixtures zufaellig mitgefuehrt;
                # `lvl` hat Vorrang, `level` bleibt als reiner Fallback.
                lvl = chars[0].get("lvl", chars[0].get("level", "?"))
                summary = f"{chars[0].get('name', '?')} (Level {lvl})"
                # ZR-KERN-FEINSCHLIFF-K2: ein persoenlicher Final-Save mit
                # `status=="deceased"` ist ein gueltiger, sichtbarer
                # Abschluss (Legendenabschied) -- die Karte benennt ihn
                # eindeutig als Finale (ansehen/exportieren jederzeit
                # moeglich), statt ihn wie einen normal fortsetzbaren Stand
                # anzuzeigen. Reine Lesefunktion (`zeitriss_saves.
                # is_final_deceased`), kein Write, keine Statusmutation.
                if zeitriss_saves.is_final_deceased(final_save):
                    # ZR-KERN-FEINSCHLIFF-K3-N1 (02 §B2): ein tatsaechlich
                    # noch OFFENER Abschluss darf nicht "abgeschlossen"
                    # heissen. Zuerst der am Kartenkontext bereits
                    # vorhandene Tischbezug (`open_section_id`, s. oben --
                    # `locked_table_id`), sonst (kein aktueller Tischlock)
                    # der figurgebundene Leser (`chrononaut_open_completion_
                    # order`) als ehrlicher, schwaecherer Rueckfall. Reine
                    # Lesefunktion, kein Write, kein neues Feld/Menue.
                    has_open_completion = False
                    if self.run_dir is not None and chrononaut_id is not None:
                        from ..core import store as core_store
                        if open_section_id is not None:
                            has_open_completion = (
                                core_store.open_completion_order_for_table(self.run_dir, open_section_id)
                                is not None
                            )
                        else:
                            has_open_completion = core_store.chrononaut_open_completion_order(
                                self.run_dir, chrononaut_id,
                            )
                    if has_open_completion:
                        summary = (
                            f"{summary} -- Abschluss ausstehend (Legendenabschied in Arbeit, "
                            "Restabschluss offen): ansehen/exportieren jederzeit moeglich "
                            "('[charaktere] -> [3] Exportieren/ansehen', 'e', '/bogen'); keine neue "
                            "Solo-/Beitrittsaufnahme mit dieser Figur, bitte bewusst eine andere/neue "
                            "Figur waehlen."
                        )
                    else:
                        summary = (
                            f"{summary} -- Legendenabschied abgeschlossen (Final-Save, "
                            "status=deceased): ansehen/exportieren jederzeit moeglich "
                            "('[charaktere] -> [3] Exportieren/ansehen', 'e', '/bogen'); kein neuer "
                            "Spielstart mit dieser Figur, bitte bewusst eine andere/neue Figur waehlen."
                        )
        elif pending_creation:
            summary = "Figur-Erschaffung begonnen, noch nicht abgeschlossen (fortsetzen ueber 'n'/[charaktere])"
        else:
            summary = None
        return ResumeCard(
            community_id=community_id, participant_id=participant_id,
            chrononaut_id=chrononaut_id, last_valid_save_summary=summary,
            open_section_id=open_section_id, pending_creation=pending_creation,
            authority_unresolved=unresolved, pending_compat_load=pending_compat_load,
        )

    def _opaque_boundary_error(self, context: str, *, attempted: bool = False) -> str:
        """G05 (ZEITRISS Terminal UX-1, Korrekturzyklus 2, General-Befund
        'P06_RAW_FACTORY_DETAIL_EXPOSED'): EINE gemeinsame, ruhige
        Fehlermeldung fuer alle Fehler an der externen GM-/Persona-/CLI-
        Grenze (`gm_transport_factory`/`persona_driver_factory`-Aufrufe und
        ihre unmittelbaren Transportfehler) -- NIE die urspruengliche
        Exception-/Traceback-/Key-/Promptdetails im Spielertext, egal was
        die konkrete Anbindung konkret wirft (z.B. ein Secret-Fragment in
        einer defekten Factory). Kein Fallback, kein zusaetzlicher Call;
        das Originaldetail bleibt ausschliesslich der echten Exception
        selbst (fuer einen separaten, hier nicht erweiterten technischen
        Beleg/Log) vorbehalten, nicht der Spieleransicht.

        Q05B (REVIEW.md R04, 05.10.2026, UX18): `attempted` unterscheidet
        VOR-Anfrage-gescheitert von Anfrage-versucht/Ergebnis-unklar --
        vorher behauptete diese EINE Meldung an JEDER Aufrufstelle "kein
        Modellaufruf", auch dort, wo `lobby_service.request_admitted_
        decision`/`_admitted_invite_decision` zuvor bereits `request_
        ledger.begin()` UND den tatsaechlichen `driver.decide(ctx)`-Aufruf
        ausgefuehrt hatten, bevor die Ausnahme hier ankam (Fabrikbau
        `persona_driver_factory(...)`/`gm_transport_factory(...)` bleibt
        dagegen echt vor-Anfrage, `attempted` bleibt dort `False`, der
        Standardwert aendert also kein bestehendes Verhalten). Kein
        falsches Nullaufruf-/Nullkostenversprechen, kein automatischer
        Retry (der Aufrufer bricht weiterhin einfach ab), weiterhin keine
        Secret-/Traceback-Ausgabe in beiden Zweigen."""
        if attempted:
            return (
                f"{context} — technischer Fehler an der externen Anbindung NACH einem bereits "
                "versuchten Aufruf (Ergebnis unklar, moeglicherweise bereits Wirkung/Kosten "
                "entstanden) -- kein automatischer erneuter Versuch. Keine Fehlerdetails in "
                "dieser Ansicht (Schutz vor Secret-/Innendetail-Lecks)."
            )
        return (
            f"{context} — technischer Fehler an der externen Anbindung, kein Modellaufruf. "
            "Keine Fehlerdetails in dieser Ansicht (Schutz vor Secret-/Innendetail-Lecks)."
        )

    def _require_host(self, action: str) -> None:
        """ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2):
        REDIGIERTE Gastgrenze, Muster `_opaque_boundary_error` oben (keine
        Stack-/Pfaddetails) -- aber eine KAPAZITAETS-/ROLLENGRENZE
        (`self._host_capable`), keine Transportstoerung. Im Gastmodus ist
        JEDE Hostaktion (Tisch anbieten, Solo spielen, eigene Personas/
        Persona-Einladung, accept/reject/remove/start) kategorisch
        gesperrt -- UNABHAENGIG davon, ob `gm_transport_factory`/
        `persona_driver_factory` lokal konfiguriert sind (Befund: beide
        Factory-Closures sind lazy, `is not None` beweist KEINE
        Hostfaehigkeit, s. `mmo_sim/adapters/factories.py`). Jeder
        Aufrufer (Methodeneintritt UND Defense-in-depth direkt vor einer
        Factory-Instanziierung) nutzt GENAU diesen Helfer -- kein
        zweiter Gastgrenz-Text. `run()` faengt `GuestCapabilityError`
        zentral neben `EndOfInput` ab, damit JEDER Aufrufer (Hotkey,
        Wortalias, Untermenue) ohne eigenes try/except denselben ruhigen
        Rueckweg bekommt."""
        if not self._host_capable:
            raise GuestCapabilityError(
                f"{action} — nur im Hostmodus moeglich (Gastmodus: nur eigene Figur verwalten, "
                "Tische suchen/anfragen, spielen nach Annahme). Kein Modellaufruf, keine Aenderung."
            )

    # R3-06 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261118-r3): normale
    # Default-VORSCHLAEGE fuer den interaktiven Budget-Dialog unten --
    # NUR Vorschlagswerte, die der Betreiber im Dialog sieht und bestaetigen/
    # aendern muss (kein heimliches Hochsetzen, keine automatische
    # Freigabe). Ueberschreibbar per Env, analog zu den `MMO_SIM_SYNTHETIC_
    # *`-Tarifen in `core/admission.py` -- niemals stillschweigend ein
    # anderer Vorschlag ohne Betreiberbestaetigung.
    _DEFAULT_OPERATOR_BUDGET_MAX_TURNS = 200
    _DEFAULT_OPERATOR_BUDGET_MAX_SECONDS = 4.0 * 3600.0
    _DEFAULT_OPERATOR_BUDGET_MAX_USD = 5.0

    def _offer_operator_budget_setup(self, run_dir: "str | Path", reason: str) -> bool:
        """R3-06: der normale Solo-/Betreiberweg muss die erforderliche
        Betreiber-Live-/Budgetfreigabe HERSTELLEN koennen, ohne `lab.
        status.json` von Hand anzulegen (General-Befund: r2 brauchte dafuer
        einen manuellen Dateieingriff). Wird NUR aufgerufen, wenn noch GAR
        KEINE `lab.status.json` existiert (echter Erstfall) -- ist bereits
        eine Betreibergrenze gesetzt und nur erschoepft, bietet dieser
        Dialog NICHTS an (das ist R3-07s Zustaendigkeit, kein heimliches
        Hochsetzen einer bestehenden Grenze durch diese Stelle). Der
        Aufrufer ist an dieser Stelle garantiert bereits `_require_host`-
        gegatet (dieselbe Methode wird nur NACH einem erfolgreichen
        `_require_host`-Aufruf erreicht) -- ein Gast erreicht diesen Dialog
        nicht und erhaelt daraus keine Betreiberrechte."""
        from ..core import admission as core_admission

        status_path = Path(run_dir) / "lab.status.json"
        if status_path.exists():
            return False

        self._print(
            "\n  Fuer den ersten Zug ist eine begrenzte Betreiber-/Budgetfreigabe noetig "
            f"({reason})."
        )
        self._print(
            "  Das ist eine bewusste, von dir gesetzte Obergrenze (Anfragen/Zeit/Dollar) -- "
            "kein unbegrenzter Zugriff, jederzeit per Reset aenderbar."
        )
        ans = self._readline("  Jetzt eine begrenzte Freigabe einrichten? (j/n) [j]: ").strip().lower()
        if ans not in ("", "j", "y", "ja", "yes"):
            self._print("  Uebersprungen -- kein Modellaufruf ohne Freigabe.")
            return False

        def _ask_int(prompt: str, default: int) -> int:
            raw = self._readline(f"  {prompt} [{default}]: ").strip()
            if not raw:
                return default
            try:
                value = int(raw)
                if value <= 0:
                    raise ValueError
                return value
            except ValueError:
                self._print(f"  Ungueltig, verwende Vorschlag {default}.")
                return default

        def _ask_float(prompt: str, default: float) -> float:
            raw = self._readline(f"  {prompt} [{default}]: ").strip()
            if not raw:
                return default
            try:
                value = float(raw)
                if not (value > 0):
                    raise ValueError
                return value
            except ValueError:
                self._print(f"  Ungueltig, verwende Vorschlag {default}.")
                return default

        max_turns = _ask_int("Max. Anfragen (Turns) fuer diese Freigabe", self._DEFAULT_OPERATOR_BUDGET_MAX_TURNS)
        max_seconds = _ask_float(
            "Max. aufsummierte Anfragedauer (Sekunden)", self._DEFAULT_OPERATOR_BUDGET_MAX_SECONDS,
        )
        max_usd = _ask_float("Max. Dollar (USD, Providerwaehrung)", self._DEFAULT_OPERATOR_BUDGET_MAX_USD)

        try:
            core_admission.grant_operator_budget(
                run_dir, max_turns=max_turns, max_seconds=max_seconds, max_usd=max_usd,
            )
        except core_admission.OperatorBudgetAlreadyGrantedError as e:
            self._print(f"  {e}")
            return False
        except core_admission.OperatorBudgetCorruptedStatusError as e:
            # R4-02-Fix: dieselbe fail-closed-Meldung wie bei
            # `_offer_operator_budget_raise` -- eine beschaedigte
            # lab.status.json wird auch hier NICHT stillschweigend als
            # leeres Profil ueberschrieben.
            self._print(f"  {e}")
            return False
        self._print(
            f"  ✓ Freigabe eingerichtet: max. {max_turns} Anfragen, {max_seconds:.0f}s, {max_usd:.2f} USD."
        )
        return True

    # R5P02 (ZEITRISS TERMINAL-UX1-R6-FERTIGSTELLUNG): die EINZIGEN
    # `PersonaCreationOutcome.reason`-Praefixe aus
    # `domain/zeitriss/community_creation.py`, die ein `error`-Outcome
    # NACHWEISLICH VOR jedem Request (`gm_transport_factory`/
    # `persona_driver_factory` wirft beim Fabrikbau, oder gar kein
    # Bootstrap-Profilentwurf gefunden) zuordnen -- gelesen, nicht
    # geaendert, reine Textanker wie der bestehende Redaktionsabgleich in
    # `_redact_creation_status_text`. JEDER andere `error`-Grund (z.B. ein
    # nach echtem `gm_transport.turn()` gefangener Fehler aus
    # `core/creation_service.run_admitted_creation_dialog`) ist belegt
    # versucht.
    _PRE_REQUEST_CREATION_ERROR_PREFIXES = (
        "kein Bootstrap-Profilentwurf fuer ",
        "SL-Anbindung nicht verfuegbar: ",
        "Persona-Anbindung nicht verfuegbar: ",
    )

    def _is_confirmed_pre_request_creation_error(self, reason: object) -> bool:
        """`True` NUR, wenn `reason` nachweislich einem der obigen,
        bekannten Vor-Anfrage-Faelle entspricht -- jeder unbekannte/fehlende
        Grund liefert `False` (sicherer Default: im Zweifel als belegt
        versucht behandeln, NIE faelschlich 'kein Modellaufruf' behaupten)."""
        return isinstance(reason, str) and reason.startswith(self._PRE_REQUEST_CREATION_ERROR_PREFIXES)

    def _lab_active_guard(self, action_label: str) -> bool:
        """G3b (Headless-/Lab-Lobbydurchstich, Bau-GO 2026-09-27, REVIEW-
        HEADLESS-BETRIEBSGRENZEN.md Probe 05): derselbe Guard wie in
        `_cmd_lobby_initiative`/`_cmd_local_round` (`active_lock_pid(...,
        exclude_pid=os.getpid())`), jetzt als gemeinsamer Baustein fuer ALLE
        uebrigen TUI-Schreibwege (Erschaffung/Import/Community) -- vorher
        sassen die Guards nur vor `b`/`l`; ein aktiver Lab-Lauf blieb fuer
        `n`/`i`/`c` ein unbewachter zweiter Schreiber auf Katalog/Marker/
        State/Current (Probe 05: 7 Dateien bei lebendem Labowner). Liefert
        `True`, wenn eine Ablehnung ausgesprochen wurde -- der Aufrufer
        bricht dann SOFORT ab, vor jedem Write. `run_dir is None` (kein
        Lab-faehiges Setup) bleibt unveraendert (kein Guard moeglich/noetig,
        identisch zu den bestehenden Aufrufstellen). Lesende `lab status`/
        `lab attach` bleiben von diesem Guard unberuehrt."""
        if self.run_dir is None:
            return False
        from ..lab.runner import active_lock_pid
        pid = active_lock_pid(self.run_dir, exclude_pid=os.getpid())
        if pid is None:
            return False
        self._print(
            f"{action_label}: ein aktiver Lab-Lauf (pid={pid}) kontrolliert diese Datenablage "
            "— kein zweiter schreibender Controller (H-D/G3b). Nur lesende Ansicht moeglich "
            "('python scripts/mmo_sim.py lab status/attach')."
        )
        return True

    def _cmd_new_or_switch_character(self) -> bool:
        """A17 (WEGKARTE §8, 11 §3, REVIEW-P2V.md A17 OFFEN): echter,
        fortsetzbarer SL-Erschaffungsdialog statt einer einzelnen fest
        gespeicherten Frage/Antwort. Der Assistent oeffnet ueber den
        `gm_transport_factory` (derselbe GM-Transport-Vertrag wie das Spiel,
        eigene Chat-Identitaet `onboarding-<participant_id>` -- D3-konform
        getrennt vom Spielverlauf) einen Dialog: SL-Frage anzeigen, Antwort
        des Menschen einholen, SOFORT persistieren (Crash-Sicherheit, s.
        `onboarding.record_step`), bis die SL-Antwort einen strukturell
        gueltigen v7-Save-Block enthaelt. Bricht der Mensch vorher ab (EOF),
        bleibt die Erschaffung offen/fortsetzbar (kein Dummy-Save, kein
        gezaehlter Fortschritt). Ohne konfigurierte SL-Anbindung bleibt dies
        ein ehrlicher Teilstand (kein stiller Fallback auf eine Dummyfigur).

        W24b (BRIEF-W24b.md Punkt 2): liefert `True` genau dann, wenn die
        Figurwahl selbst (Kontext "Figurwahl", s. unten) ueber `/zurueck`
        verlassen wurde -- ein direkter Aufrufer mit eigener Untermenue-
        Ebene (`_cmd_menu_charaktere`) nutzt das, um GENAU diese Ebene
        erneut zu zeigen statt pauschal bis ins Hauptmenue durchzufallen.
        Jeder andere Rueckweg (abbrechen/pause/EOF/abgeschlossene Auswahl)
        liefert `False`/`None` -- bestehende Aufrufer, die den Rueckgabewert
        ignorieren, verhalten sich unveraendert."""
        if self._lab_active_guard("Neue/wechselnde Figur"):
            return
        entries = catalog.list_for_participant(self.catalog_dir, self.participant_id)
        # W4 (F4, PLAN-CRITIC.md Auflage 4: "echte Auswahl-Eingabe in n
        # statt nur Anzeige/'bereits abgeschlossen'"): bei bereits
        # registrierten Figuren wird jetzt WIRKLICH gefragt, statt nur
        # read-only aufzulisten und bei `completed` sofort abzubrechen --
        # der Mensch waehlt entweder eine bestehende Figur zum Aktivieren
        # (Chrononaut-ID) oder startet ausdruecklich eine WEITERE
        # Erschaffung ('neu').
        force_new = False
        # r2-Nacharbeit (02_NACHARBEITSAUFTRAG.md §1, 01_UNABHAENGIGE_REVIEW.md
        # §3 BLOCKER "human_fresh_reset"): `onboarding_key` bleibt die
        # UNVERAENDERTE `self.participant_id`-Datei fuer die normale erste
        # Erschaffung/Fortsetzung (Rueckwaertskompatibilitaet, viele
        # bestehende Tests lesen genau diesen Schluessel). NUR fuer eine
        # BEWUSST NEUE Zusatzerschaffung (force_new) bekommt der Dialog eine
        # EIGENE, von `onboarding.bind_attempt` VOR dem ersten Request
        # dauerhaft gebundene Generation -- analog zu `domain.zeitriss.
        # community_creation._additional_onboarding_key` fuer die
        # Persona-Seite. Vorher ersetzte `force_new=True` IMMER denselben
        # Scratch an der UNVERAENDERTEN `self.participant_id`-Datei, WAEHREND
        # der menschliche `creation_dialog` ueber `run_admitted_creation_
        # dialog`s `participant_id` weiterhin an dieselben Requestledger-
        # Operationsfelder (`table_id=None, section_id=None, role=
        # "creation_dialog", turn_idx=0, participant=self.participant_id`)
        # gebunden blieb wie die vorherige Erschaffung -- eine zweite
        # bewusst neue Erschaffung fand darin den laengst abgerechneten
        # ALTEN Save wieder (`request_ledger.find_durable_result`) und
        # publizierte ihn als neue Fertigstellung, wobei der inzwischen
        # erspielte Fortschritt der ersten neuen Figur ueberschrieben wurde.
        onboarding_key = self.participant_id
        fresh_generation: int | None = None
        # E2E-Nacharbeit B1-MENUE (2026-10-02, 02_B1B2_NACHZUG.md §C): eine
        # bereits angenommene, aber nach einem Katalog-/Figursave-I/O-Fehler
        # noch nicht vollstaendig persistierte Zusatzfigur-Erschaffung einer
        # Persona wird HIER sichtbar als EIGENE, von 'neu' GETRENNTE Auswahl
        # angeboten (`domain.zeitriss.community_creation.find_resumable_
        # additional_creation`, reine Lesefunktion) -- 'neu' bleibt
        # unveraendert ein bewusst NEUER, eigener Vorgang (erfordert
        # weiterhin eine eigene Menschenfigur-Erschaffung); 'fortsetzen'
        # erfordert KEINE weitere Menschenfigur und KEINE erneute
        # Einladungsentscheidung -- reiner Nachtrag bereits real erhaltener
        # Savebytes ueber denselben, bereits gebundenen Vorgang (0
        # zusaetzliche SL-/Einladungsaufrufe).
        from ..domain.zeitriss.community_creation import find_resumable_additional_creation
        resumable = find_resumable_additional_creation(self.onboarding_dir)
        if entries:
            active_id = catalog.active_chrononaut_id(self.catalog_dir, self.participant_id)
            self._print("Vorhandene Figuren:")
            for idx, e in enumerate(entries, start=1):
                # ZR-KERN-FEINSCHLIFF-K3-N1 (02 §B4)/K3-N2 (02 §N2-B): rein
                # anzeigende Kennzeichnung von Quelle UND tatsaechlichem
                # Finalstatus -- Herkunft allein ist kein Finalstatus, eine
                # normale und eine finale Archivfigur duerfen nicht
                # dasselbe undifferenzierte "Archiv" bekommen. Die aktive
                # Figur spiegelt den veroeffentlichten Current
                # (`_read_current_final_status`, char-gebunden an
                # `e.chrononaut_id` -- ein bewusst abweichender ALTER
                # Onboardingstand wird NICHT stattdessen massgeblich); jede
                # andere liegt getrennt im eigenen Figur-Archiv
                # (`catalog.load_figure_save`, defensiv umschlossen). KEINE
                # erfundenen Statusmetadaten im Katalog, nur Anzeigetext,
                # kein Reparaturwrite.
                if e.chrononaut_id == active_id:
                    active_status = self._read_current_final_status(
                        self.run_dir, self.states_dir, self.schema_path,
                        self.participant_id, e.chrononaut_id,
                    )
                    if active_status == "final":
                        marker = " (aktiv, Legendenabschied abgeschlossen)"
                    elif active_status == "unreadable":
                        marker = " (aktiv, Status derzeit nicht lesbar)"
                    else:
                        marker = " (aktiv, aus aktuellem Spielstand)"
                else:
                    try:
                        archived = catalog.load_figure_save(self.catalog_dir, self.participant_id, e.chrononaut_id)
                    except (OSError, ValueError):
                        archived = None
                        marker = " (Archiv, Status nicht lesbar)"
                    else:
                        if archived is None:
                            marker = " (Archiv, Status nicht lesbar)"
                        elif zeitriss_saves.is_final_deceased(archived):
                            marker = " (Archiv, Legendenabschied abgeschlossen)"
                        else:
                            marker = " (Archiv)"
                name = self._effective_display_name(e)
                label = f"{name} " if name else ""
                self._print(f"  [{idx}] {label}{e.chrononaut_id}{marker}")
            prompt = (
                "Nummer oder Name zum Aktivieren eingeben (Chrononaut-ID bleibt als Detailweg "
                "moeglich), oder 'neu' fuer eine weitere Erschaffung"
            )
            if resumable:
                self._print("Offene, bereits angenommene Zusatzfigur-Erschaffung(en) (noch ohne eigenen Save):")
                for r in resumable:
                    self._print(f"  - fortsetzen:{r['persona_key']}")
                prompt += ", oder 'fortsetzen:<persona-id>' fuer eine offene Zusatzfigur"
            # F02 (W18, Brief §Fachvertrag 1): dieser Prompt las vorher roh
            # (`self._readline`) -- '/hilfe'/'/zurueck'/'/abbrechen'/'/pause'
            # etc. gingen dadurch als woertliche Chrononaut-ID/Persona-ID an
            # `_switch_active_figure`/`_resume_additional_persona_creation`
            # (roher W11-Matrixbefund, Zeile 6). Derselbe zentrale Leser wie
            # an jedem anderen Prompt: '?'/'/hilfe'/'/stand'/'/verlauf'
            # werden DORT bereits lokal beantwortet (kein Verlassen dieser
            # Methode, also kein Figurwechsel/Erschaffungs-/Importturn).
            # '/zurueck'/'/abbrechen'/'/pause' kommen hier als `control`
            # zurueck -- eine Steuerzeile loest HIER explizit KEINEN
            # Figurwechsel und KEINEN neuen Erschaffungs-/Importvorgang aus
            # (0 Writes/Calls).
            choice, control = self._readline_with_controls(prompt + ": ", context="Figurwahl")
            if control in ("zurueck", "abbrechen", "pause"):
                self._print(
                    "Lokal verarbeitet -- keine Figurauswahl, kein neuer Erschaffungs-/"
                    "Importvorgang. Bestehende Figuren bleiben unveraendert."
                )
                # W24b (BRIEF-W24b.md Punkt 2): `/zurueck` meldet "eine
                # Ebene zurueck" an den Aufrufer (True) -- `/abbrechen`/
                # `/pause` behalten das bisherige Verhalten (Rueckfall bis
                # zum naechsten eigenstaendigen Aufrufer, i.d.R.
                # Hauptmenue), weil nur Punkt 2 explizit `/zurueck` betrifft.
                return control == "zurueck"
            choice = choice.strip()
            # ZR-PR3317-NACHZUG-20261124 §B (REVIEW.md Abschnitt 4): Leerstring/
            # Whitespace (blosses Enter) ist bei VORHANDENEN Figuren weder eine
            # Auswahl noch das ausdrueckliche 'neu' -- fiel vorher mangels
            # Treffer in BEIDEN folgenden Zweigen bis zu `force_new = True`
            # durch und loeste damit ungefragt einen kostenpflichtigen
            # Erschaffungsdialog aus. Abfangen VOR jeder Generationsbindung,
            # derselbe Rueckweg (Hinweis + `return`) wie bei einer ungueltigen
            # Auswahl unten (`selection_error`) -- keine neue Bestaetigungsschicht.
            if not choice:
                self._print(
                    "Keine Eingabe erkannt -- bitte Nummer/Name einer vorhandenen Figur "
                    "oder 'neu' fuer eine weitere Erschaffung eingeben."
                )
                return
            if resumable and choice.lower().split(":", 1)[0] == "fortsetzen":
                self._resume_additional_persona_creation(choice, resumable)
                return False
            if choice and choice.lower() not in ("neu", "n", "new"):
                resolved, selection_error = self._resolve_character_choice(choice, entries)
                if selection_error is not None:
                    self._print(selection_error)
                    return
                self._switch_active_figure(resolved, entries)
                return
            force_new = True
            try:
                fresh_generation = onboarding.bind_attempt(
                    self.onboarding_dir, _human_fresh_attempt_key(self.participant_id),
                    seed_generation=len(entries) + 1,
                )
            except (OSError, ValueError) as e:
                self._print(
                    f"Neue Erschaffung nicht moeglich (Vorgangsbindung fehlgeschlagen: {e}) -- "
                    "HALT vor jedem Modellaufruf, kein Ueberschreiben eines bestehenden Auftrags."
                )
                return
            onboarding_key = _human_fresh_onboarding_key(self.participant_id, fresh_generation)
        # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2, Gate-
        # Punkt 2, "_cmd_new_or_switch_character-Hostpfad"): ab hier beginnt
        # der Host-Pfad (neue SL-Erschaffung) -- jeder Aufrufer, der eine
        # BESTEHENDE Figur gewaehlt hat (`_switch_active_figure` oben),
        # kehrt bereits VORHER zurueck und erreicht diesen Gate-Punkt nie.
        # Gilt fuer BEIDE Faelle, die hierher durchfallen: 'neu' explizit
        # gewaehlt (force_new=True) UND der allererste Aufruf ohne
        # vorhandene Figur (entries leer, force_new bleibt False).
        self._require_host("Neue Chrononauten-Erschaffung (SL-Dialog)")
        state = onboarding.start_or_resume(self.onboarding_dir, onboarding_key)
        if state.status == "completed":
            if fresh_generation is not None:
                # B1-Fix (r2-Nacharbeit 2026-10-02, 04_NAECHSTE_SESSION.md §2):
                # ein frueherer Lauf hat fuer DIESELBE, noch nicht
                # `resolve_attempt`-markierte Generation bereits einen
                # gueltigen Save erhalten (`onboarding.complete_with_save`,
                # unten in `run_admitted_creation_dialog`) -- die
                # Katalogpersistenz/Publikation ist aber NICHT abgeschlossen
                # (sonst waere diese Generation bereits resolviert und
                # `onboarding_key` zeigte auf eine NEUE, noch leere
                # Generation statt auf dieses `completed`-Dokument). Setzt
                # DENSELBEN Vorgang mit den bereits empfangenen Savebytes
                # fort -- KEIN zweiter SL-Request, KEINE zweite neue Figur.
                self._finish_new_character_creation(state.final_save, fresh_generation, force_new)
                return
            if state.pending_first_publication is not None:
                self._resume_first_publication(state)
                return
            self._print(f"Erschaffung bereits abgeschlossen (Save vorhanden fuer {self.participant_id}).")
            return
        if self.run_dir is None or self.gm_transport_factory is None:
            self._print(
                "Neue Erschaffung erfordert eine konfigurierte SL-Anbindung (run_dir + "
                "gm_transport_factory) fuer den echten Erschaffungsdialog — hier nicht "
                "konfiguriert, kein Dialogstart (Live-Setup, s. docs/mmo-sim.md)."
            )
            return
        from ..core.admission import read_admission_block
        # ZR-LOCAL-TOKENHOST-N1-05 (B1): Vorabgate bleibt VOR jeder Transport-
        # konstruktion (ein Aufrufer darf `gm_transport_factory` bewusst NICHT
        # antasten, solange die Admission nicht frei ist) -- liest `dollar_
        # billed` ueber `_tui_early_gate_dollar_billed()` aus demselben
        # Provider-Resolver, den auch die Transport-Factory selbst nutzt,
        # OHNE den Transport zu konstruieren. Vorher nahm dieses Gate IMMER
        # den Default `True` an, was einen echten lokalen Lauf mit `max_usd=0`
        # IMMER geblockt haette, bevor der instanzgebundene Rollencheck in
        # `core/creation_service.run_admitted_creation_dialog` je erreicht wird.
        blocked, reason = read_admission_block(self.run_dir, dollar_billed=_tui_early_gate_dollar_billed())
        if blocked:
            # R3-06: der normale Solo-/Betreiberweg darf hier nicht nur
            # abbrechen und auf einen externen Dateieingriff verweisen --
            # der Host bekommt JETZT, im normalen Dialog, die Moeglichkeit,
            # eine begrenzte Freigabe selbst einzurichten (nur beim echten
            # Erstfall ohne jede `lab.status.json`, s. `_offer_operator_
            # budget_setup`-Docstring). Gelingt das, wird NEU geprueft,
            # statt blind weiterzulaufen.
            if self._offer_operator_budget_setup(self.run_dir, reason):
                blocked, reason = read_admission_block(self.run_dir, dollar_billed=_tui_early_gate_dollar_billed())
            if blocked:
                self._print(f"Erschaffungsdialog blockiert (Admission-Gate: {reason}) — kein Modellaufruf.")
                return
        import inspect
        try:
            accepts_id = len(inspect.signature(self.gm_transport_factory).parameters) >= 1
        except (TypeError, ValueError):
            accepts_id = False
        onboarding_chat_id = f"onboarding-{self.participant_id}"
        # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B: Defense-in-depth --
        # VOR dem `try`, damit ein Gastaufruf nicht als Transportfehler
        # verschluckt wird (der Methodeneintritt-Gate oben deckt den
        # Normalfall bereits ab, dies ist der zweite Ring).
        self._require_host("Erschaffungsdialog: SL-Anbindung")
        try:
            gm_transport = self.gm_transport_factory(onboarding_chat_id) if accepts_id else self.gm_transport_factory()
        except Exception:
            self._print(self._opaque_boundary_error("Erschaffungsdialog: SL-Anbindung nicht verfuegbar"))
            return
        self._print("Erschaffungsdialog gestartet/fortgesetzt (echter SL-Dialog, fortsetzbar, kein JSON noetig).")
        turn_idx = len(state.steps)
        initial_outgoing = state.steps[-1]["answer"] if state.steps else (
            "Ich moechte einen neuen Chrononauten erschaffen. Spiele mir zuerst die ausfuehrliche "
            "Einleitung (den Weltauftakt des Sessionstarts) und fuehre mich DANACH Schritt fuer Schritt "
            "durch die Erschaffung."
        )

        def _human_get_reply(_turn_idx: int, _sl_text: str) -> ReplyResult:
            # Menschlicher Antwortgeber: kein eigener Modellrequest (wie vor
            # dieser Extraktion) -- `EndOfInput` bei EOF propagiert
            # unveraendert bis `run()` (I2-Kern-Extraktion, s.
            # `core/creation_service.py`-Docstring).
            #
            # Q02 (REVIEW.md R01, 05.10.2026, vormals `:1070-1077`): dieser
            # Prompt las vorher roh (`self._readline`) -- '/hilfe' UND
            # '/abbrechen' gingen dadurch als woertliche Antwort sowohl in
            # den Onboardingzustand (`onboarding.record_step`, ueber
            # `run_admitted_creation_dialog`) ALS AUCH an den synthetischen
            # GM (drei Fake-GM-Aufrufe fuer eine einzige wirkliche Absicht).
            # Derselbe zentrale Leser (`_readline_with_controls`) wie an
            # jedem anderen Prompt: '?'/'/hilfe'/'/stand'/'/verlauf' werden
            # DORT bereits lokal beantwortet (kein Verlassen dieser
            # Methode, also erst recht kein GM-Call). '/zurueck'/
            # '/abbrechen'/'/pause' kommen hier als `control` zurueck und
            # werden NICHT als `kind="answer"` an die SL gesendet --
            # `ReplyResult(kind="paused", ...)` haelt den bereits
            # persistierten Dialogfortschritt unveraendert offen/
            # fortsetzbar (derselbe Vertrag wie ein Admission-Gate-Stop,
            # s. `core/creation_service.ReplyResult`-Docstring), KEIN
            # weiterer SL-/GM-Request fuer diesen Versuch. Literaler Text,
            # der wie eine Steuerzeile aussieht, bleibt ueber das erklaerte
            # fuehrende '\\' eingebbar und erreicht die SL unveraendert als
            # Nutztext (inkl. JSON/Mehrzeilentext, da `_readline_with_
            # controls` nur die GESAMTE getrimmte Zeile vergleicht).
            raw, control = self._readline_with_controls(
                "Deine Antwort: ", context="Erschaffungsantwort",
            )
            if control in ("zurueck", "abbrechen", "pause"):
                self._print(
                    "Lokal verarbeitet -- diese Steuerzeile wird NICHT als Antwort an die SL "
                    "gesendet. Fortschritt bleibt erhalten, spaeter mit 'n'/[charaktere] fortsetzbar."
                )
                return ReplyResult(kind="paused", reason=f"human_local_{control}")
            return ReplyResult(kind="answer", text=raw)

        # I2-Kern-Extraktion (MAIN-DATENWEGENTSCHEIDUNG.md §3, "kleine
        # gemeinsame Erschaffungs-/App-Service-Extraktion"): der GM-Turn-
        # Mechanismus (Admission-Gate FRISCH pro Turn, body-basierte
        # Reservierung, Requestledger-Bindung, v7-Save-Erkennung,
        # `onboarding.complete_with_save`) ist jetzt in
        # `core/creation_service.run_admitted_creation_dialog` -- derselbe
        # Kern, den `domain/zeitriss/community_creation.py` fuer die
        # Persona-getriebene Community-Erstgeneration nutzt (persona-driver
        # ersetzt `_human_get_reply`). Verhalten/Printtexte fuer den
        # menschlichen Pfad bleiben BYTEGLEICH zum vorherigen Inline-Code.
        outcome = run_admitted_creation_dialog(
            run_dir=self.run_dir, onboarding_dir=self.onboarding_dir,
            # r2-Nacharbeit (s. Docstring/Kommentar an der Aufrufstelle oben):
            # `onboarding_key` ist fuer eine bewusst neue Zusatzerschaffung
            # eine EIGENE, dauerhaft gebundene Generation -- NICHT mehr
            # `self.participant_id` -- damit `request_ledger`s
            # Operationsidentitaet (`role="creation_dialog", turn_idx,
            # participant`) zwei verschiedene bewusst neue Erschaffungen
            # NICHT mehr ueber dieselben Requestfelder verwechselt.
            participant_id=onboarding_key, turn_idx_start=turn_idx,
            initial_outgoing=initial_outgoing, gm_transport=gm_transport,
            get_reply=_human_get_reply, harvest_validator=ZeitrissHarvestValidator(),
            print_fn=self._print, role="creation_dialog",
        )
        if outcome.status == "completed":
            self._finish_new_character_creation(outcome.save_block, fresh_generation, force_new)
            return

    def _resume_first_publication(self, state: onboarding.OnboardingState) -> None:
        """Nur den eigenen verhinderten Erstabschluss ohne weiteren Dialog nachholen."""
        from ..core import store as core_store
        from ..core.persona_state import PersonaStateStore

        pk = self.participant_id
        block = state.final_save
        try:
            if (
                self.run_dir is None or self.states_dir is None or self.schema_path is None
                or state.participant_id != pk or not isinstance(block, dict)
                or not isinstance(state.pending_first_publication, str)
                or state.pending_first_publication != onboarding.first_publication_key(
                    pk, self.run_dir, block, state.final_save_best_effort,
                    unbound=state.pending_first_publication.startswith("first:"),
                )
            ):
                raise ValueError("Zuordnung nicht belegt.")
            char_id = zeitriss_saves.block_char_id(block)
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            if (
                not char_id or catalog.list_for_participant(self.catalog_dir, pk)
                or catalog.active_chrononaut_id(self.catalog_dir, pk) is not None
                or catalog.find_registration(self.catalog_dir, char_id, strict=True) is not None
                or catalog._figure_save_path(Path(self.catalog_dir), pk, char_id).exists()
                or core_store.load_current_save_or_raise(self.run_dir, pk, ps_store, self.states_dir) is not None
                or core_store.chrononaut_active_binding(self.run_dir, char_id)
                or core_store.chrononaut_open_completion_order(self.run_dir, char_id, strict=True)
            ):
                raise ValueError("Erstzustand unklar.")
            targets = (
                onboarding._path(self.onboarding_dir, pk),
                catalog._path(Path(self.catalog_dir), pk),
                catalog._figure_save_path(Path(self.catalog_dir), pk, char_id),
            )
            for target in targets:
                if not (
                    core_store.write_target_available(target, replace=True)
                    and core_store.write_target_available(target.with_suffix(target.suffix + ".tmp"))
                ):
                    raise ValueError("Offener Vorgang kann nicht abgeschlossen werden.")
            core_store.preflight_current_save(self.run_dir, pk, block, ps_store, self.states_dir)
        except (*core_store._PREPARATION_ERRORS, core_store.CurrentSaveUnavailableError):
            self._print("Erste Figur noch nicht freigegeben. Zuordnung und Speicherziel prüfen.")
            return
        self._finish_new_character_creation(block, None, False, resuming_first=True)

    def _finish_new_character_creation(
        self, save_block: dict, fresh_generation: int | None, force_new: bool,
        *, resuming_first: bool = False,
    ) -> None:
        """Gemeinsamer Abschluss-/Publikationspfad fuer eine neue
        Erschaffung -- erreicht sowohl von einem GERADE fertig gewordenen
        SL-Dialog (`outcome.save_block`) ALS AUCH von einer Wiederaufnahme
        eines bereits `completed`, aber noch nicht vollstaendig
        publizierten Vorgangs (`state.final_save`, s. Aufrufstelle oben) --
        in BEIDEN Faellen sind das dieselben, bereits einmal real erhaltenen
        Savebytes, NIE ein neuer Modellaufruf.

        B1-Fix (r2-Nacharbeit 2026-10-02, 04_NAECHSTE_SESSION.md §2):
        `onboarding.resolve_attempt` markiert diese Generation ERST NACH
        erfolgreicher Katalogpersistenz (`catalog.register` UND `catalog.
        store_figure_save`) als abgeschlossen -- vorher geschah das VOR
        diesen beiden Writes; ein gewoehnlicher Katalog-I/O-Fehler
        (`OSError`) hinterliess dadurch eine bereits resolvierte Generation
        OHNE durchgefuehrte Persistenz. Der naechste Menue-Reentry ('n' ->
        'neu') bindet dann ueber `bind_attempt` eine NEUE Generation (die
        alte gilt ja als erledigt) und startet einen ZWEITEN echten
        SL-Dialog -- der erste, bereits erhaltene Save (`state.final_save`)
        bleibt fuer immer unregistriert/ungespeichert, eine zweite Figur
        entsteht statt der Fortsetzung der ersten (01_UNABHAENGIGE_REVIEW.md
        B1). Resolve passiert deshalb HIER, NACH beiden Writes, NIE davor.

        B2-Fix (r2-Nacharbeit 2026-10-02, 04_NAECHSTE_SESSION.md §3): BEVOR
        irgendein Katalog-/Current-Write fuer `candidate_char_id` passiert,
        wird geprueft, ob diese ID BEREITS (bei einem BELIEBIGEN Teilnehmer,
        s. `catalog.find_registration`) registriert ist UND dort mit
        ABWEICHENDEN Bytes gespeichert ist -- ein struktureller Save mit
        einer bereits vergebenen/fremden char_id (SL-Fehlverhalten/
        Verwechslung) darf NIE automatisch den bestehenden Stand
        ueberschreiben (sichtbarer kontrollierter Konflikt/HOLD statt
        stillem Ueberschreiben, kein automatischer Zweitrequest, keine
        Konfliktentscheidung ohne Nutzereingabe). Die EIGENE, bereits
        teilregistrierte neue Figur (identische Bytes, aus einem fruehereren
        Teilschritt DIESER Generation, z.B. B1-Resume nach einem
        `store_figure_save`-Fehler mit bereits erfolgreichem `register`)
        bleibt davon klar unterschieden -- deckungsgleiche/noch nicht
        vorhandene Bytes gelten NICHT als Konflikt, nur ein ABWEICHENDER
        bereits gespeicherter Stand haelt an."""
        candidate_char_id = zeitriss_saves.block_char_id(save_block)
        if candidate_char_id is None:
            self._print(
                "Erschaffung nicht abschliessbar: der uebernommene Save enthaelt keine "
                "auswertbare Chrononaut-ID -- kein Katalog-/Current-Write, Vorgang bleibt offen."
            )
            return
        # E2E-Nacharbeit (2026-10-02, 02_B1B2_NACHZUG.md §B/§A): dieselbe
        # reale Aktivitaets-/Current-Autoritaet wird HIER EINMALIG ermittelt
        # und unten (Aktivierungs-/Sperrlogik) WIEDERVERWENDET -- nicht
        # zweimal aufgeloest (derselbe Lesevorgang, s. `_resolve_real_
        # active_chrononaut_id`-Docstring zu I4-Nachzug).
        active_before, active_current, unresolved = self._resolve_real_active_chrononaut_id()
        existing_registration = catalog.find_registration(self.catalog_dir, candidate_char_id)
        if existing_registration is not None:
            if existing_registration.participant_id != self.participant_id:
                # B2-OWNER: bekannte FREMDE Eigentuemerschaft haelt
                # UNABHAENGIG von Save-Inhaltsgleichheit oder einem
                # fehlenden Archivsave -- weder Byte-Gleichheit noch ein
                # fehlender Fremd-Save beweist eine eigene
                # Auftragszugehoerigkeit zu dieser ID.
                self._print(
                    f"Erschaffung angehalten: char_id={candidate_char_id} ist bereits einem "
                    f"anderen Teilnehmer ({existing_registration.participant_id!r}) zugeordnet -- "
                    "kontrollierter Konflikt, kein automatisches Uebernehmen/Umbenennen. Vorgang "
                    "bleibt offen, kein zweiter Modellaufruf."
                )
                return
            # Auftragsbindung-Nachzug (2026-10-02,
            # 02_RESTNACHZUG_AUFTRAGSBINDUNG.md §2, ersetzt die vorherige
            # inhaltsbasierte B2-CURRENT/"abweichend"-Pruefung vollstaendig):
            # eine bestehende EIGENE Registrierung ist NUR dann diesem
            # Aufruf zuzurechnen, wenn `onboarding.attempt_claim_matches`
            # belegt, dass GENAU diese `candidate_char_id` bereits unter
            # GENAU `fresh_generation` beansprucht wurde (derselbe, noch
            # offene -- oder gerade jetzt zum ersten Mal abzuschliessende --
            # Auftrag). Blosse Inhaltsgleichheit mit dem Archiv, ein
            # fehlendes Archiv ODER ein aktiver Katalogzeiger sind KEIN
            # Ersatz dafuer: eine bereits VOLLSTAENDIG abgeschlossene
            # (resolvte) fruehere Generation + ein bewusst NEUER Auftrag
            # (neue Generation), dessen SL zufaellig dieselbe ID/denselben
            # Inhalt liefert, erfuellt `attempt_claim_matches` NICHT (der
            # Claim-Datensatz nennt noch die ALTE Generation) -- HOLD. Ein
            # legitimer B1-Resume (Register lief durch, Figursave/Current-
            # Publikation scheiterte) erfuellt ihn SEHR WOHL, weil
            # `record_attempt_claim` (s.u.) den Claim bereits beim ERSTEN
            # Durchlauf DIESER Generation geschrieben hat, BEVOR
            # irgendein ueberschreibender Write passierte.
            own_claim_ok = fresh_generation is not None and onboarding.attempt_claim_matches(
                self.onboarding_dir, _human_fresh_attempt_key(self.participant_id),
                generation=fresh_generation, char_id=candidate_char_id,
            )
            if not own_claim_ok:
                self._print(
                    f"Erschaffung angehalten: char_id={candidate_char_id} gehoert nicht nachweislich "
                    "zu diesem offenen Erschaffungsauftrag (bereits vorhandene eigene Registrierung "
                    "ohne passende Auftragsbindung -- gleicher Teilnehmer, gleicher Inhalt oder ein "
                    "fehlendes Archiv beweisen keine Zugehoerigkeit) -- kontrollierter Konflikt, kein "
                    "automatischer Erfolg. Vorgang bleibt offen, kein zweiter Modellaufruf."
                )
                return
        # Inaktive Registrierungen publizieren keinen Current. Nur die
        # echte Aktivierung vor Auftragsbindung und Register pruefen.
        locked = False
        if (
            not unresolved and self.run_dir is not None
            and active_before is not None and active_before != candidate_char_id
        ):
            from ..core import store as core_store
            locked = (
                core_store.chrononaut_active_binding(self.run_dir, active_before)
                or core_store.chrononaut_open_completion_order(self.run_dir, active_before)
            )
        ps_store = None
        if (
            not unresolved and not locked and self.run_dir is not None
            and self.states_dir is not None and self.schema_path is not None
        ):
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            try:
                core_store.preflight_current_save(
                    self.run_dir, self.participant_id, save_block, ps_store, self.states_dir,
                )
            except core_store.CurrentSaveConflictError:
                if fresh_generation is None and not force_new and active_before is None and active_current is None:
                    try:
                        onboarding.set_first_publication_pending(
                            self.onboarding_dir, self.participant_id, self.run_dir, save_block, pending=True,
                        )
                    except (OSError, ValueError, TypeError, core_store.CurrentSaveUnavailableError):
                        self._print("Erstsave erhalten. Wiederaufnahme nicht gesichert. Speicherziel prüfen.")
                        return
                self._print("Erschaffung angehalten: Speicherziel nicht verfuegbar. Vorgang bleibt offen.")
                return
        if fresh_generation is not None:
            # Auftragsbindung JETZT dauerhaft festhalten -- VOR dem ersten
            # ueberschreibenden Write unten (Register/Figursave/Current).
            # Idempotent bei Reentry derselben Generation/ID (I/O-Fehler
            # zwischen hier und `resolve_attempt`, s. B1-Fix-Docstring).
            onboarding.record_attempt_claim(
                self.onboarding_dir, _human_fresh_attempt_key(self.participant_id),
                generation=fresh_generation, char_id=candidate_char_id,
            )
        # G1-Fix (Nacharbeit 2026-10-03, REWORK-BRIEF.md G1): Persona-Paritaet
        # (`community_creation.py:1016`, `has_figure_save`) -- der EIGENE
        # Figuren-Archivsave fuer `candidate_char_id` (falls vorhanden) wird
        # HIER EINMALIG geladen, VOR jedem Katalog-Write, und unten (statt
        # eines unbedingten Writes) zum Schutz vor einem Wiederaufnahme-
        # Rueckfall genutzt. IA-1-Nachzug (Nacharbeit 2026-10-03,
        # BRIEF-IA1.md): derselbe geladene Wert (`own_archive_before`, NICHT
        # nur sein Vorhandensein) wird WEITER UNTEN zusaetzlich fuer den
        # Ziel-Archiv-Inhaltsvergleich (IA-1-Guard) wiederverwendet -- kein
        # zweiter Lesevorgang noetig.
        own_archive_before = catalog.load_figure_save(
            self.catalog_dir, self.participant_id, candidate_char_id,
        )
        has_figure_save = own_archive_before is not None
        # R05-Restintegrationsfix (WEGKARTE §4, REVIEW-P2R.md R-A):
        # derselbe autoritative Fertigstellungsweg wie `_cmd_import`
        # -- ein akzeptierter Save fuehrt NICHT nur zu einem
        # Onboarding-/Katalogeintrag, sondern auch zur echten
        # Persona-State-/Current-Save-Publikation, ohne die eine
        # als 'tischbereit' gemeldete Figur keinen Folgeabschnitt
        # abschliessen kann (Test 05).
        # A21 (WEGKARTE §8, 11 §6): Katalogregistrierung, s. `_cmd_import`.
        catalog.register(self.catalog_dir, catalog.CatalogEntry(
            participant_id=self.participant_id, chrononaut_id=candidate_char_id,
            persona_key=self.participant_id,
        ))
        # W4 (F4, Test 07): eigene, dauerhafte Savebytes JEDER
        # registrierten Figur -- unabhaengig davon, ob diese neue
        # Erschaffung gerade aktiv wird oder (bei gesperrter
        # aktiver Figur) inaktiv registriert bleibt.
        # G1-Fix (REWORK-BRIEF.md G1): NUR schreiben, wenn noch KEIN eigenes
        # Archiv existiert -- exakt die Persona-Paritaet
        # (`community_creation.py:1035`, `if not has_figure_save:`). Der
        # vorher UNBEDINGTE Write ueberschrieb bei einem zweiten Resume
        # derselben offenen Generation ein inzwischen (z.B. durch
        # switch-away) fortgeschrittenes eigenes Archiv transient mit dem
        # alten `save_block` (Current blieb dabei korrekt geschuetzt, s.
        # CC-1-Guard unten -- nur das Archiv fiel zurueck). B1-Resume nach
        # store-Fehler (Archiv ABSENT, weil `register` lief, `store_figure_
        # save` aber vorher scheiterte) schreibt weiterhin -- `has_figure_
        # save` ist dort `False` -- ebenso die Erst-Erschaffung (Test 07/W4,
        # kein Archiv vorhanden).
        if not has_figure_save:
            catalog.store_figure_save(self.catalog_dir, self.participant_id, candidate_char_id, save_block)
        # CC-1-Fix (02_CLAIM_CURRENT_NACHZUG.md, UNABHAENGIGER Current-/
        # Standautoritaets-Schutz ZUSAETZLICH zum Claim-Gate oben): das
        # Auftragsbindung-Claim-Gate oben beweist nur, dass `candidate_
        # char_id` zu DIESEM offenen Erschaffungsauftrag gehoert -- es
        # beweist NICHT, dass `save_block` (der hier zu publizierende
        # Erstsave) noch der aktuelle Stand dieser Figur ist. Ein Resume
        # DERSELBEN, bereits aktiven Figur (`active_before ==
        # candidate_char_id`) ueberspringt den weiter unten folgenden
        # `locked`-Block UND `_sync_outgoing_active_figure` (No-op bei
        # gleicher ID) -- ohne diesen zusaetzlichen, vom Claim UNABHAENGIGEN
        # Inhaltsvergleich gegen den real geladenen `active_current` wuerde
        # ein inzwischen real fortgeschrittener Stand hier stillschweigend
        # auf den Erstsave zurueckgesetzt. Bei Abweichung: fail-closed HOLD
        # (nicht publizieren, Current bleibt erhalten, kein zweiter Modell-/
        # Einladungsaufruf). Bei Gleichheit (echter idempotenter
        # Teilabschluss): normal fertigstellen, keine maskierte No-op-
        # Loesung.
        #
        # IA-1-Nachzug (BRIEF-IA1.md, ehrlicher Abschlussstatus): dieser
        # Guard UND der neue IA-1-Guard direkt darunter sitzen jetzt
        # ABSICHTLICH VOR `onboarding.resolve_attempt` (vorher direkt nach
        # `store_figure_save`, s. B1-Fix-Docstring oben) -- ein HOLD hier
        # darf die Generation NICHT als erledigt markieren (vorher: Meldung
        # sagte "Vorgang bleibt offen", `resolved` war aber bereits `true`,
        # ein klarer Widerspruch). `unresolved`/`locked` WEITER UNTEN bleiben
        # UNVERAENDERT vor `resolve_attempt` erreichbar -- das sind keine
        # Inhaltskonflikte, sondern bereits abgeschlossene (nur inaktive)
        # Registrierungen, deren `resolved=true` unveraendert korrekt bleibt.
        if (
            active_current is not None
            and zeitriss_saves.block_char_id(active_current) == candidate_char_id
            and active_current != save_block
        ):
            self._print(
                f"Erschaffung angehalten: char_id={candidate_char_id} hat bereits einen abweichenden, "
                "spaeter erspielten aktuellen Spielstand -- kontrollierter Konflikt, kein automatisches "
                "Ueberschreiben. Vorgang bleibt offen, kein zweiter Modellaufruf."
            )
            return
        # IA-1-Fix (BRIEF-IA1.md, archiv-resume-nachzug): CC-1 oben greift
        # NUR, wenn `candidate_char_id` SELBST die aktuell aktive Figur ist
        # -- bei einem normalen Wegwechsel (eine ANDERE Figur ist aktiv)
        # gehoert `active_current` nicht `candidate_char_id`, CC-1 feuert
        # nicht. Ein Claim beweist nur Auftragseigentum, ein vorhandenes
        # Archiv (G1) nur dessen Existenz -- KEINES der beiden beweist, dass
        # `save_block` noch der aktuelle Stand DIESER (dann inaktiven)
        # Figur ist. Deshalb HIER ein vom Claim/von CC-1/G1 UNABHAENGIGER
        # Ziel-Archiv-Inhaltsvergleich: existiert `own_archive_before`
        # (derselbe oben bereits geladene Wert) UND weicht er inhaltlich von
        # `save_block` ab (die Figur ist also, UNABHAENGIG davon, welche
        # ANDERE Figur gerade aktiv ist, selbst bereits fortgeschritten) ->
        # fail-closed HOLD: NICHT aktivieren/publizieren, Archiv UND Current
        # bleiben unberuehrt, kein zweiter Modell-/Einladungsaufruf. Erst-
        # Erschaffung (kein Archiv) und B1-Resume-nach-store-Fehler (Archiv
        # ABSENT) sowie ein echter idempotenter Teilabschluss (Archiv ==
        # save_block) sind davon unberuehrt (`own_archive_before is None`
        # bzw. `== save_block`) und laufen normal durch. Kein Level-
        # Heuristik/Merge/Downgrade.
        if own_archive_before is not None and own_archive_before != save_block:
            self._print(
                f"Erschaffung angehalten: char_id={candidate_char_id} hat bereits ein abweichendes, "
                "eigenes, fortgeschrittenes Figuren-Archiv -- kontrollierter Konflikt, kein "
                "automatisches Ueberschreiben. Vorgang bleibt offen, kein zweiter Modellaufruf."
            )
            return
        # B1-Fix (s. Docstring oben): ERST JETZT, NACH erfolgreicher
        # Katalogpersistenz UND NACH den beiden obigen Inhaltskonflikt-
        # Guards (CC-1/IA-1, s. deren Kommentare), gilt diese Generation
        # fuer `bind_attempt` als abgeschlossen -- die NAECHSTE bewusst neue
        # Erschaffung bekommt eine WEITERE, neue Generation (kein
        # Wiederaufnehmen dieses jetzt fertigen Vorgangs). Nur fuer den
        # force_new-Pfad gebunden (fresh_generation is None sonst).
        if fresh_generation is not None:
            onboarding.resolve_attempt(
                self.onboarding_dir, _human_fresh_attempt_key(self.participant_id), fresh_generation,
            )
        # I4 Luecke 2 (02_ABNAHME_I4 Weg 2, Vertrag §3 B): die REALE
        # Bindung der BISHERIGEN aktiven Figur wird HIER geprueft --
        # VOR jeder Current-/State-Publikation. Vorher wurde
        # UNBEDINGT publiziert (Zeile unten lief immer zuerst) und
        # erst danach `bind_for_section(..., has_open_section=False)`
        # aufgerufen -- ein Literal, das NIE `True` wurde und die
        # eigene Schutzlogik von `bind_for_section` strukturell
        # umging: eine neue Figur ersetzte damit eine tischgebundene
        # aktive Figur als Current, obwohl deren Abschnitt/
        # Abschlussauftrag offen blieb (`has_open_section=False` ist
        # KEIN Ersatz fuer die echte Autoritaetspruefung, Vertrag §3
        # B).
        #
        # I4-Nachzug (Vertrag §3 A/T1b): 'aktive Figur' wurde bereits OBEN
        # (E2E-Nacharbeit, vor der Identitaetspruefung) ueber `_resolve_
        # real_active_chrononaut_id` bestimmt (reale Current-Fassung, NICHT
        # der ggf. veraltete `catalog.active_chrononaut_id`-Zeiger) und wird
        # hier WIEDERVERWENDET (`active_before`/`active_current`/
        # `unresolved`, derselbe Lesevorgang -- kein zweiter Aufruf noetig).
        if unresolved:
            self._print(
                f"Erschaffung abgeschlossen: char_id={candidate_char_id}. Der Spielstand der "
                "bisherigen aktiven Figur ist gerade nicht lesbar -- neue Figur bleibt INAKTIV "
                "registriert (Savebytes gesichert), kein Aktivwechsel ohne geklaerte Autoritaet."
            )
            return
        if locked:
            self._print(
                f"Erschaffung abgeschlossen: char_id={candidate_char_id}. Aktive Figur '{active_before}' hat einen "
                "offenen Abschnitt/Abschlussauftrag -- neue Figur bleibt INAKTIV registriert (Savebytes gesichert)."
            )
            return
        # I4 Luecke 1 (s. `_sync_outgoing_active_figure`): die
        # bisherige aktive Figur (falls vorhanden und ungebunden)
        # wird VOR dem Ueberschreiben von Current mit ihrem zuletzt
        # real veroeffentlichten Stand im Katalog gesichert.
        self._sync_outgoing_active_figure(candidate_char_id, active_before, active_current)
        if ps_store is not None:
            onboarding.ensure_participant_persona_state(
                ps_store, self.states_dir, self.participant_id, candidate_char_id, save_block,
            )
            core_store.publish_current_save(
                self.run_dir, self.participant_id, save_block, ps_store, self.states_dir,
            )
        try:
            catalog.bind_for_section(self.catalog_dir, self.participant_id, candidate_char_id, has_open_section=False)
        except catalog.ActiveBindingError:
            # Defensiv: der reale Sperr-Check oben haette diesen Fall
            # bereits per fruehem `return` abgefangen (kein
            # Doppelpfad, analog `_switch_active_figure`).
            self._print(
                f"Erschaffung abgeschlossen: char_id={candidate_char_id}. Aktive Figur hat einen "
                "offenen Abschnitt -- neue Figur bleibt INAKTIV registriert (Savebytes gesichert)."
            )
            return
        if resuming_first:
            onboarding.set_first_publication_pending(
                self.onboarding_dir, self.participant_id, self.run_dir, save_block, pending=False,
            )
        self._print(f"Erschaffung abgeschlossen: char_id={candidate_char_id}. Figur ist jetzt tischbereit.")
        # Gate B (02_PERSONA_NEUER_CHRONONAUT.md Zielfall, Terminal-
        # Bestand/Neustart-Auftrag 2026-10-02): genau an DIESER Stelle --
        # der Mensch hat soeben bewusst eine ZUSAETZLICHE eigene Figur
        # gewaehlt (force_new, s.o.) -- bietet die Gelegenheit, eine
        # bekannte Persona zu demselben gemeinsamen Frischstart
        # einzuladen (01_AUFTRAG §Gate B: "Ein bewusst gestarteter
        # Wunsch an die ausgewaehlte Persona ... reicht. Keine
        # automatische Nachfrage an die ganze Community"). Nur fuer den
        # force_new-Fall (nicht fuer eine blosse Figuraktivierung) --
        # `_invite_persona_fresh_start` selbst bleibt No-op ohne
        # konfigurierte Laufumgebung.
        if force_new:
            self._invite_persona_fresh_start()
        return

    # R5-Sicherheitsnachzug (01_SICHERHEITSNACHZUG.md Nachtrag, 2026-10-06,
    # Befund "sichtbares IA-1-HOLD erwartet"): `status == "blocked"` wird in
    # `community_creation.py` fuer MEHRERE, verschiedene, intern-authored
    # (vertrauenswuerdige) Gruende verwendet (Archiv-HOLD, abweichender
    # Current-Stand, Current-Autoritaet unlesbar, Claim-Mismatch,
    # Fremd-Owner, fehlende Chrononaut-ID, Admission-Gate). Jede dieser
    # Ankerphrasen ist eine mehrwortige, mit dem jeweiligen `reason`-Text in
    # `community_creation.py` exakt uebereinstimmende Teilzeile (nur dort
    # gelesen, nie geaendert) -- ein blosses Vorkommen von "Archiv"/
    # "blocked"/"Admission" als Einzelwort reicht NICHT zur Klassifikation
    # (s. `_redact_creation_status_text` unten). Die Admission-Gate-Gruende
    # selbst (`core.admission.read_admission_block`) sind heterogen und
    # matchen keine dieser Ankerphrasen -- sie fallen bewusst auf den
    # bisherigen Default-Text in `known["blocked"]` durch.
    _BLOCKED_REASON_ANCHORS = (
        (
            "fortgeschrittenes Figuren-Archiv",
            "geschuetztes eigenes, fortgeschrittenes Figuren-Archiv -- Vorgang "
            "offen, kein automatisches Ueberschreiben/Neuerstellen, Fortschritt "
            "bleibt erhalten, spaeter fortsetzbar.",
        ),
        (
            "spaeter erspielten aktuellen Spielstand",
            "abweichender, spaeter erspielter aktueller Spielstand -- Vorgang "
            "offen, kein automatisches Ueberschreiben, Fortschritt bleibt "
            "erhalten, spaeter fortsetzbar.",
        ),
        (
            "nicht strengt lesbar",
            "Current-Save-Autoritaet gerade nicht sicher lesbar -- Vorgang "
            "offen, keine Aktivierung/Publikation ohne geklaerten Stand, "
            "spaeter fortsetzbar.",
        ),
        (
            "nicht nachweislich zu diesem offenen Zusatzfigur-Auftrag",
            "Zugehoerigkeit zu diesem offenen Zusatzfigur-Auftrag nicht "
            "nachweisbar -- kontrollierter Konflikt, kein automatischer "
            "Erfolg, Vorgang bleibt offen, spaeter fortsetzbar.",
        ),
        (
            "ist bereits einem anderen Teilnehmer",
            "Figur ist bereits einem anderen Teilnehmer zugeordnet -- "
            "kontrollierter Konflikt, kein automatisches Uebernehmen/"
            "Umbenennen, Vorgang bleibt offen, spaeter fortsetzbar.",
        ),
        (
            "auswertbare Chrononaut-ID im final_save",
            "abgeschlossener Auftrag ohne auswertbare Chrononaut-ID -- "
            "Vorgang offen, spaeter fortsetzbar.",
        ),
    )

    def _redact_creation_status_text(self, status: str, reason: object = None) -> str:
        """R4-Sicherheitsnachzug (01_SICHERHEITSNACHZUG.md, 2026-10-05,
        Review-Befund M01/R3P01/R3P02), R5-Nachtrag (2026-10-06, sichtbares
        IA-1-HOLD): reiner Fehlertext-Formatter fuer die beiden Zusatzfigur-
        Druckpunkte unten -- ersetzt ein rohes `outcome.reason` (kann eine
        fremde Transport-/Exception-/Validierungsdetailzeile aus
        `core/creation_service.py` bzw. `domain/zeitriss/
        community_creation.py` enthalten) durch eine verstaendliche, eng an
        den tatsaechlichen internen Status gebundene Textzeile. Bekannte
        Statuswerte werden eng abgebildet; ein unbekannter Statuswert wird
        NICHT blind interpoliert, sondern bekommt denselben neutralen Text
        wie der zusammengefuehrte Outcome-Druckpunkt (01 §Textanforderungen):
        Vorgang fehlgeschlagen, Fortschritt bleibt erhalten, kein
        automatischer weiterer Versuch, moegliche bereits entstandene
        Wirkung/Kosten nicht ausgeschlossen.

        R5-Nachtrag: NUR fuer `status == "blocked"` wird `reason`
        zusaetzlich gegen `_BLOCKED_REASON_ANCHORS` geprueft (mehrwortige,
        eindeutige Ankerphrasen, die exakt den intern-authored Gruenden in
        `community_creation.py` entsprechen) -- matcht eine Ankerphrase,
        wird die zugehoerige feste, eigene, sichere Kategorietextzeile
        zurueckgegeben (z.B. die Archiv-HOLD-Zeile mit dem Wort "Archiv").
        Matcht keine, faellt `status == "blocked"` auf den unveraenderten
        Admission-Gate-Default-Text zurueck. `status == "error"` (dessen
        `reason` eine fremde Exception-/Transport-/Validierungsdetailzeile
        ODER ein kuenstlich mit "Archiv" praeparierter Text sein kann) wird
        NIE gegen diese Ankerphrasen geprueft -- immer derselbe neutrale,
        redigierte Text, nie Kategorie, nie Echo. Kein roher `reason`-
        Durchlass, keine Secret-Blacklist, keine Core-Abhaengigkeit -- reine
        lokale Textzuordnung, keine Entscheidungs-/Navigations-/
        Persistenzlogik."""
        if status == "blocked" and reason is not None:
            reason_text = str(reason)
            for anchor, category_text in self._BLOCKED_REASON_ANCHORS:
                if anchor in reason_text:
                    return category_text
        known = {
            "blocked": (
                "Admission-Gate blockiert -- kein Modellaufruf, Fortschritt "
                "bleibt erhalten, spaeter fortsetzbar."
            ),
            "no_driver": (
                "keine konfigurierte SL-/Persona-Anbindung -- kein Modellaufruf, "
                "Fortschritt bleibt erhalten, spaeter fortsetzbar."
            ),
            "paused": "Vorgang pausiert -- Fortschritt bleibt erhalten, spaeter fortsetzbar.",
            "error": (
                "Anbindung/Vorgang fehlgeschlagen, Fortschritt bleibt erhalten, kein "
                "automatischer weiterer Versuch. Moegliche bereits entstandene "
                "Wirkung/Kosten nicht ausgeschlossen."
            ),
        }
        return known.get(
            status,
            (
                "Vorgang fehlgeschlagen, Fortschritt bleibt erhalten, kein "
                "automatischer weiterer Versuch. Moegliche bereits entstandene "
                "Wirkung/Kosten nicht ausgeschlossen."
            ),
        )

    def _invite_persona_fresh_start(self) -> None:
        """Gate B (02_PERSONA_NEUER_CHRONONAUT.md Zielfall, Terminal-
        Bestand/Neustart-Auftrag 2026-10-02): nach der soeben gewaehlten
        ZUSAETZLICHEN eigenen Figur (s. Aufrufstelle oben) kann der Mensch
        eine bekannte, bereits spielende KI-Persona einladen, EBENFALLS
        einen ZUSAETZLICHEN eigenen Chrononauten zu erschaffen, damit beide
        gemeinsam auf Level 1 frisch beginnen koennen. Freiwilligkeit (02
        verbindlich): die Persona kann zustimmen, ablehnen oder pausieren
        (echter Entscheidungsvertrag ueber `core.lobby_service.request_
        admitted_decision`, DERSELBE Vertrag wie eine Tischeinladung in
        `_cmd_local_round` -- kein erfundenes Accept, kein verdeckter
        Ersatz durch eine andere Persona). Eine Ablehnung/Pause/Blockade
        erzeugt KEINE neue Figur -- ihre alte Figur, die Community/das
        Roster und alle fremden Personadaten bleiben vollstaendig
        unveraendert; der hoehere, bestehende Einladungs-/Importweg
        (`_cmd_local_round`, `_cmd_import`) bleibt ein unveraenderter,
        zulaessiger Alternativweg.

        Reine Gelegenheit, kein Erschaffungsdialog/keine Zustimmung
        vorwegnehmend (01_AUFTRAG §Gate B): nur EINE ausdruecklich benannte
        Persona wird gefragt, keine automatische Vollgruppen-/Community-
        Nachfrage. Ohne konfigurierte Laufumgebung/SL-/Persona-Anbindung
        bleibt dies ein stiller No-op (dieselbe ehrliche Teilstandsregel
        wie der uebrige Erschaffungsdialog, kein Stub-Erfolg).

        ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2, Gate-
        Punkt 2): Methodeneintritt-Gate -- eine Persona-Einladung IST eine
        Hostaktion. Heute nur ueber den bereits gegateten Host-Pfad von
        `_cmd_new_or_switch_character` erreichbar (`_finish_new_character_
        creation`) -- dieser zweite Gate-Punkt ist Defense-in-depth fuer
        den Fall eines spaeteren, direkten Aufrufers."""
        self._require_host("Frischstart-Einladung an bekannte Persona")
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            return
        if self.gm_transport_factory is None or self.persona_driver_factory is None:
            return
        # F02 (W18, Brief §Fachvertrag 2): dieser Prompt las vorher roh
        # (`self._readline`) -- '/hilfe' etc. gingen dadurch als woertliche
        # Persona-ID in den Einladungs-/Katalogabgleich unten. Derselbe
        # zentrale Leser wie an jedem anderen Prompt: '?'/'/hilfe'/'/stand'/
        # '/verlauf' werden DORT bereits lokal beantwortet; '/zurueck'/
        # '/abbrechen'/'/pause' kommen hier als `control` zurueck -- eine
        # Steuerzeile spricht HIER explizit KEINE Einladung aus (kein
        # Modellaufruf, 0 Calls). Der Formatter/Outcome-Druck dieser
        # Funktion bleibt unveraendert W17-fix, nur diese EINGABE-Zeile
        # wird hier gebunden.
        try:
            persona_key, control = self._readline_with_controls(
                "Bekannte Persona zu einem gemeinsamen Frischstart einladen "
                "(Persona-ID, leer = nein): ",
                context="Frischstart-Einladung",
            )
        except EndOfInput:
            self._print("\nEinladung zum gemeinsamen Frischstart abgebrochen (EOF) -- keine Aenderung.")
            return
        if control in ("zurueck", "abbrechen", "pause"):
            self._print(
                "Lokal verarbeitet -- keine Einladung ausgesprochen, kein Modellaufruf, keine Aenderung."
            )
            return
        persona_key = persona_key.strip()
        if not persona_key or persona_key == self.participant_id:
            return
        entries = catalog.list_for_participant(self.catalog_dir, persona_key)
        if not entries:
            self._print(
                f"'{persona_key}' hat noch keine bestehende Figur -- kein Zusatzfigur-Fall "
                "(regulaere Erschaffung/Einladung ueber [c]/[l], kein Frischstart-Spezialweg noetig)."
            )
            return

        from ..adapters.base import decision_contract_instruction, interpret_decision_contract
        from ..core import lobby_service
        from ..domain.zeitriss.community_creation import advance_additional_persona_creation

        # r2-Nacharbeit (02_NACHARBEITSAUFTRAG.md §2, 01_UNABHAENGIGE_REVIEW.md
        # §4 BLOCKER "audit_loss_reuses_accept"): `role`+`participant` allein
        # identifizieren eine Operation NICHT eindeutig ueber die gesamte
        # Laufzeit von `run_dir` hinweg -- eine SPAETERE, inhaltlich
        # unabhaengige Einladung an dieselbe, bereits bekannte Persona (vom
        # Produkt selbst als Regelfall vorgesehen) wuerde sonst faelschlich
        # die laengst abgeschlossene Alt-Antwort ueber `find_durable_result`
        # wiederverwenden, OHNE die Persona fuer DIESE Gelegenheit real zu
        # fragen (Freiwilligkeitsverstoss). Die FRUEHERE Nacharbeit (End-Critic
        # 2026-10-02, Finding 1) band dafuer einen wachsenden, aus der
        # bereits vorhandenen Logzeilenzahl (`lobby_service.read_offer_log`)
        # abgeleiteten Bestandteil an offer_id/section_id -- DIESES Log ist
        # aber ausdruecklich best-effort-Audit (`append_offer_log_record`
        # faengt `OSError` bewusst ab, s. dort). Ein fehlschlagender
        # Audit-Append liess den Zaehler stehen bleiben: die naechste,
        # inhaltlich unabhaengige Gelegenheit bekam DIESELBE offer_id/
        # section_id wie die bereits abgeschlossene vorherige und
        # `find_durable_result` reichte deren laengst erteilte Zustimmung
        # unveraendert weiter, OHNE `driver.decide()` fuer die neue
        # Gelegenheit je aufzurufen.
        #
        # `onboarding.bind_attempt` bindet die Generation dieser Einladungs-
        # GELEGENHEIT jetzt GETRENNT von Auditzeilen/Kataloganzahl, VOR dem
        # ersten Modellaufruf, durabel (kein best-effort-Write) -- ein
        # Schreib-/Zuordnungsfehler HIER haelt kontrolliert an (s.u.), statt
        # ueber einen Zaehler/eine UUID hinwegzuspringen. Eine bereits
        # resolvierte (abgeschlossene) Generation fuer dieselbe (Mensch,
        # Persona)-Paarung erhaelt beim naechsten Aufruf automatisch eine
        # NEUE Generation; eine NOCH NICHT resolvierte (z.B. nach einem
        # Transportfehler/Admission-Block) wird unveraendert WIEDERAUFGENOMMEN
        # (dieselbe offer_id/section_id, derselbe bereits erhaltene Entscheid
        # ueber `find_durable_result` -- kein Doppelrequest).
        # `invite_generation` bindet NUR die Identitaet der Einladungs-
        # GELEGENHEIT selbst (offer_id/section_id/Resolve-Lifecycle) -- die
        # davon GETRENNTE Erschaffungs-`generation` fuer `advance_additional_
        # persona_creation` (unten, nach `accept`) bleibt unveraendert aus der
        # tatsaechlichen Kataloganzahl abgeleitet (wie vor dieser Nacharbeit):
        # eine abgelehnte/pausierte Gelegenheit verbraucht dadurch KEINE
        # Erschaffungs-Generation, die eine spaeter tatsaechlich angenommene
        # Gelegenheit fuer dieselbe Persona dann uebersehen oder ueberspringen
        # wuerde.
        try:
            invite_generation = onboarding.bind_attempt(
                self.onboarding_dir, _fresh_start_invite_attempt_key(self.participant_id, persona_key),
                seed_generation=len(entries) + 1,
            )
        except (OSError, ValueError) as e:
            self._print(
                f"Einladung an '{persona_key}' nicht moeglich (Vorgangsbindung fehlgeschlagen: {e}) -- "
                "HALT vor jedem Modellaufruf, keine Zustimmung angefordert/wiederverwendet."
            )
            return
        offer_id = f"fresh-start-invite-{persona_key}-{self.participant_id}-{invite_generation}"
        ctx = {
            "system": self._own_system_context(persona_key),
            "user": (
                f"'{self.participant_id}' hat gerade selbst eine ZUSAETZLICHE eigene Figur "
                "erschaffen und moechte gemeinsam mit dir frisch auf Level 1 beginnen. Du bist "
                "frei, dies anzunehmen, abzulehnen oder zu pausieren -- deine bisherige Figur "
                "bleibt in jedem Fall unveraendert und spielbereit.\n"
                + decision_contract_instruction(offer_id, persona_key)
            ),
            "decision_contract": {"offer_id": offer_id, "participant_id": persona_key},
        }
        self._append_invitation_log({
            "type": "offer", "offer_id": offer_id,
            "ts": datetime.datetime.now().isoformat(),
            "from": self.participant_id, "wants": [persona_key], "kind": "fresh_start_invite",
        })
        # G05/P06 (General-Befund 'P06_RAW_FACTORY_DETAIL_EXPOSED'): dieser
        # Factory-Aufruf stand vorher VOR jedem schuetzenden `try` -- eine
        # fehlende/fehlerhafte Persona-Konfiguration konnte hier ungefangen
        # durchschlagen (moeglicher Python-Traceback statt einer ruhigen
        # Textzeile). Jetzt derselbe kontrollierte, redigierte Rueckweg wie
        # bei KI-Leader/Gast-Einladung.
        # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B: Defense-in-depth --
        # `_require_host` VOR dem `try`, damit ein Gast-Aufruf (sollte er je
        # bis hierher durchschlagen) nicht in der folgenden `except
        # Exception` als Transportfehler verschluckt wird.
        self._require_host(f"Einladung an '{persona_key}' zum gemeinsamen Frischstart")
        try:
            driver = self.persona_driver_factory(persona_key)
        except Exception:
            self._print(self._opaque_boundary_error(f"Einladung an '{persona_key}' zum gemeinsamen Frischstart nicht moeglich"))
            return
        try:
            decision, block_reason = lobby_service.request_admitted_decision(
                self.run_dir, driver, ctx, role="fresh_start_invite", participant=persona_key,
                section_id=f"fresh-start-{persona_key}-{self.participant_id}-{invite_generation}",
            )
        except Exception:  # Transportfehler -- kein Auto-Accept, Gelegenheit bleibt offen/resumierbar.
            self._print(self._opaque_boundary_error(
                f"Einladung an '{persona_key}' zum gemeinsamen Frischstart nicht zustande gekommen",
                attempted=True,
            ))
            return
        if decision is None:
            # Admission-Gate blockiert -- Gelegenheit bleibt ABSICHTLICH offen
            # (kein `resolve_attempt`): ein spaeterer Aufruf bekommt dieselbe
            # Generation/offer_id und damit denselben, bereits begonnenen
            # Vorgang zurueck, statt einen neuen zu beginnen oder die
            # Blockade zu ueberspringen.
            self._print(f"Einladung an '{persona_key}' blockiert (Admission-Gate: {block_reason}) — kein Modellaufruf.")
            return
        if decision.decision in ("accept", "reject"):
            decision_kind = decision.decision
        else:
            decision_kind, _explanation = interpret_decision_contract(
                decision.text, offer_id=offer_id, participant_id=persona_key,
            )
        self._append_invitation_log({
            "type": "response", "offer_id": offer_id,
            "ts": datetime.datetime.now().isoformat(),
            "from": persona_key, "decision": decision_kind, "origin_source": decision.origin_source,
        })
        # Eine tatsaechliche Entscheidung (accept ODER reject) liegt jetzt
        # vor -- diese Gelegenheit ist abgeschlossen (resolved), GETRENNT
        # vom (weiterhin best-effort) Auditlog oben. Der NAECHSTE Aufruf
        # fuer dieselbe (Mensch, Persona)-Paarung bekommt dadurch eine neue
        # Generation statt diese bereits entschiedene Gelegenheit erneut
        # anzutreffen.
        onboarding.resolve_attempt(
            self.onboarding_dir, _fresh_start_invite_attempt_key(self.participant_id, persona_key), invite_generation,
        )
        if decision_kind != "accept":
            self._print(
                f"'{persona_key}' hat die Einladung zum gemeinsamen Frischstart nicht angenommen "
                f"(Entscheidung: {decision_kind}) -- ihre alte Figur bleibt unveraendert, keine neue Figur."
            )
            return
        community_id = f"community-{self.participant_id}"
        generation = len(entries) + 1
        outcome = advance_additional_persona_creation(
            run_dir=self.run_dir, states_dir=self.states_dir, schema_path=self.schema_path,
            onboarding_dir=self.onboarding_dir, catalog_dir=self.catalog_dir,
            community_id=community_id, generation=generation, persona_key=persona_key,
            gm_transport_factory=self.gm_transport_factory, persona_driver_factory=self.persona_driver_factory,
            print_fn=self._print,
        )
        if outcome.status in ("completed", "already_ready"):
            self._print(
                f"'{persona_key}' hat ihre Zusatzfigur erschaffen: char_id={outcome.chrononaut_id}. "
                f"{outcome.reason or 'Figur ist tischbereit.'}"
            )
        else:
            self._print(
                f"'{persona_key}': Zusatzfigur-Erschaffung {outcome.status} -- "
                f"{self._redact_creation_status_text(outcome.status, outcome.reason)}"
            )

    def _resume_additional_persona_creation(self, choice: str, resumable: list[dict]) -> None:
        """E2E-Nacharbeit B1-MENUE (2026-10-02, 02_B1B2_NACHZUG.md §C):
        Gegenstueck zu `_invite_persona_fresh_start` fuer den Fall, dass
        eine Persona eine Einladung bereits ANGENOMMEN hat und ihre eigene
        Zusatzfigur-Erschaffung bereits vollstaendig DURCHGEFUEHRT wurde
        (`advance_additional_persona_creation`s SL-Dialog ist `completed`),
        aber die anschliessende Katalogpersistenz nach einem gewoehnlichen
        `register`/`store_figure_save`-I/O-Fehler noch offen ist (s.
        `community_creation.find_resumable_additional_creation`).

        Ruft `advance_additional_persona_creation` mit DERSELBEN, bereits
        gebundenen `generation` erneut auf -- die Funktion selbst erkennt
        `state.status == "completed"` und holt NUR die Katalogpersistenz
        nach (`_publication_reconcile_additional`), OHNE jeden neuen SL-
        Turn. KEINE erneute Einladungsentscheidung (Freiwilligkeit wurde
        bereits bei der urspruenglichen Annahme real eingeholt -- dies ist
        reiner Nachtrag bereits vorliegender Bytes, kein neues Angebot,
        kein Consent-Autofill fuer eine ANDERE/neue Gelegenheit). 'neu'
        bleibt davon unberuehrt ein getrennter, bewusst neuer Vorgang."""
        parts = choice.split(":", 1)
        requested_persona_key = parts[1].strip() if len(parts) == 2 and parts[1].strip() else None
        if requested_persona_key is None:
            if len(resumable) == 1:
                requested_persona_key = resumable[0]["persona_key"]
            else:
                self._print(
                    "Mehrere offene Zusatzfigur-Vorgaenge -- bitte 'fortsetzen:<persona-id>' angeben: "
                    + ", ".join(sorted(r["persona_key"] for r in resumable))
                )
                return
        match = next((r for r in resumable if r["persona_key"] == requested_persona_key), None)
        if match is None:
            self._print(f"Kein offener Zusatzfigur-Vorgang fuer '{requested_persona_key}' gefunden -- keine Aenderung.")
            return
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            self._print("Fortsetzen erfordert eine konfigurierte Laufumgebung (run_dir/states_dir/schema_path).")
            return
        from ..domain.zeitriss.community_creation import advance_additional_persona_creation
        outcome = advance_additional_persona_creation(
            run_dir=self.run_dir, states_dir=self.states_dir, schema_path=self.schema_path,
            onboarding_dir=self.onboarding_dir, catalog_dir=self.catalog_dir,
            community_id=f"community-{self.participant_id}", generation=match["generation"],
            persona_key=requested_persona_key,
            gm_transport_factory=self.gm_transport_factory, persona_driver_factory=self.persona_driver_factory,
            print_fn=self._print,
        )
        if outcome.status in ("completed", "already_ready"):
            self._print(
                f"'{requested_persona_key}' Zusatzfigur-Erschaffung fortgesetzt: char_id={outcome.chrononaut_id}. "
                f"{outcome.reason or 'Figur ist jetzt tischbereit.'}"
            )
        else:
            self._print(
                f"'{requested_persona_key}': Fortsetzen {outcome.status} -- "
                f"{self._redact_creation_status_text(outcome.status, outcome.reason)}"
            )

    def _resolve_real_active_chrononaut_id(self) -> tuple[str | None, dict | None, bool]:
        """I4-Nachzug (02_ABNAHME_I4-AA, Vertrag §3 A): massgeblich fuer
        'wer ist wirklich aktiv' ist die real VEROEFFENTLICHTE Current-
        Fassung (`store.load_current_save_or_raise` -> `zeitriss_saves.
        block_char_id`), NICHT der ggf. veraltete `catalog.active_
        chrononaut_id`-Zeiger. Dieses Feld kann durch das bereits vor I4
        bestehende Absturzfenster zwischen `core_store.publish_current_save`
        und `catalog.bind_for_section` veraltet sein, waehrend Current
        selbst schon den neuen Stand traegt (End-Critic-Befund BLOCKER 1,
        2026-09-25 erneut bestaetigt: dieses veraltete Feld ist KEINE
        harmlose Anzeigeverzoegerung, sondern wurde bislang an mehreren
        Stellen als Autoritaet fuer Rueckgabe-/Sperrentscheidungen
        missbraucht, s. `_switch_active_figure`/`_cmd_import`/`_cmd_new_or_
        switch_character`).

        Weicht der Katalogzeiger von der realen Autoritaet ab, wird er HIER
        konsistent nachgezogen (`catalog.bind_for_section`, dieselbe
        bestehende Persistenz, kein neuer Speicherort) -- ein
        `ActiveBindingError` dabei ist defensiv unerheblich (Aufrufer prueft
        eine echte Sperre ueber den zurueckgegebenen `real_id` ohnehin
        separat, kein Doppelpfad).

        Liefert `(chrononaut_id, current_block, unresolved)`:
        `unresolved=True` heisst, ein BEKANNTER Current-Save konnte gerade
        NICHT gelesen werden (`store.CurrentSaveUnavailableError`, Vertrag
        §3 B) -- die reale Autoritaet bleibt in diesem Fall UNGEKLAERT; der
        Aufrufer MUSS den Uebergang kontrolliert ablehnen statt auf den
        (ggf. veralteten) Katalogzeiger auszuweichen. Ohne konfigurierte
        Laufumgebung oder ohne existierenden Current-Save bleibt der
        Katalogzeiger der einzig verfuegbare (unveraenderte) Rueckfall --
        das ist der legitime Erstzustand vor jeder Publikation."""
        catalog_active = catalog.active_chrononaut_id(self.catalog_dir, self.participant_id)
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            return catalog_active, None, False
        from ..core.persona_state import PersonaStateStore
        from ..core import store as core_store
        ps_store = PersonaStateStore(schema_path=self.schema_path)
        try:
            current = core_store.load_current_save_or_raise(
                self.run_dir, self.participant_id, ps_store, states_dir=self.states_dir,
            )
        except core_store.CurrentSaveUnavailableError:
            return catalog_active, None, True
        if current is None:
            return catalog_active, None, False
        real_id = zeitriss_saves.block_char_id(current)
        if real_id is None:
            return catalog_active, current, False
        if real_id != catalog_active:
            try:
                catalog.bind_for_section(self.catalog_dir, self.participant_id, real_id, has_open_section=False)
            except catalog.ActiveBindingError:
                pass  # defensiv, kein Doppelpfad -- Aufrufer prueft locked separat.
        return real_id, current, False

    def _sync_outgoing_active_figure(
        self, new_chrononaut_id: str, outgoing_id: str | None, outgoing_current: dict | None,
    ) -> None:
        """I4 Luecke 1 (02_ABNAHME_I4 Weg 1, Vertrag §3 A/C): vor JEDEM
        Aktivwechsel (Auswahl, Import, fertige Erschaffung -- 11 §6/Vertrag
        §3 B: 'dieselbe reale Bindungsentscheidung') wird der zuletzt real
        veroeffentlichte Current-Save der BISHERIGEN aktiven Figur in ihre
        EIGENE Katalog-Persistenz gesichert (`catalog.store_figure_save`).

        Ohne diesen Schritt haelt `catalog.store_figure_save` fuer jede
        Figur nur den Stand ihres letzten Imports/ihrer Erschaffung fest
        (dort zuletzt geschrieben, s. `_cmd_import`/`_cmd_new_or_switch_
        character`) -- ein gueltiger Abschnittsabschluss aktualisiert diese
        Kopie NICHT (er schreibt nur ueber `core.store.publish_current_save`
        / `_resume_and_harvest` den Single-Slot-Store). Ein spaeterer
        Rueckwechsel (`catalog.load_figure_save`) wuerde dann den
        veralteten Import-/Erschaffungsstand statt des zuletzt erspielten
        Fortschritts neu als Current publizieren (A -> B -> A Regression,
        02_ABNAHME_I4 Test 02). No-op ohne bisherige aktive Figur/Fassung
        oder wenn die Zielfigur bereits aktiv ist.

        I4-Nachzug (2026-09-25): `outgoing_id`/`outgoing_current` werden vom
        Aufrufer bereits einmalig ueber `_resolve_real_active_chrononaut_id`
        aufgeloest (dieselbe reale Current-Fassung, nicht der ggf.
        veraltete Katalogzeiger, und derselbe Lesevorgang statt eines
        zweiten -- wichtig fuer testbare Einmal-Fehlerinjektion an der
        Versionsdatei). Diese Funktion selbst liest nichts mehr; sie
        persistiert nur noch, was der Aufrufer bereits als reale Autoritaet
        ermittelt hat. Ein `bind_for_section`-Fehlschlagen NACH dieser
        Funktion (an der Aufrufstelle) ist WEITERHIN kein Datenverlust,
        aber die vorher hier dokumentierte Einstufung des veralteten
        Katalogzeigers als 'harmlose, selbstheilende Anzeigeverzoegerung'
        war zu optimistisch: unkorrigiert diente er andernorts als
        Autoritaet fuer Rueckgabe-/Sperrentscheidungen (s. `_resolve_real_
        active_chrononaut_id`) -- dieser Fix schliesst genau das."""
        if outgoing_id is None or outgoing_current is None or outgoing_id == new_chrononaut_id:
            return
        catalog.store_figure_save(self.catalog_dir, self.participant_id, outgoing_id, outgoing_current)

    def _effective_display_name(self, entry) -> str:
        """R5P01 (ZEITRISS TERMINAL-UX1-R6-FERTIGSTELLUNG, General-Befund
        'Figurname nicht erreichbar'): WEDER `_cmd_new_or_switch_character`s
        Erschaffungs-Publikationsweg NOCH `_cmd_import` setzen je einen
        `CatalogEntry.display_name` (keine Aufrufstelle von `catalog.
        register` uebergibt ihn) -- Anzeige UND Namensaufloesung fielen
        dadurch IMMER auf die reine Chrononaut-ID zurueck, selbst wenn der
        tatsaechlich gespeicherte v7-Save einen echten `characters[0].name`
        trug. Liest denselben bereits vorhandenen reinen Leser wie
        `_switch_active_figure` (`catalog.load_figure_save`, NUR fuer
        `entry.participant_id`/`entry.chrononaut_id` -- nie eine fremde
        Figur) -- KEINE Katalog-/Save-Mutation, KEINE neue persistente
        Namensquelle, nur ein zusaetzlicher Lesevorgang zur Anzeige/
        Aufloesung. `display_name` (falls je gesetzt) bleibt Vorrang; ein
        fehlender/unlesbarer/strukturell leerer Save liefert weiterhin ''
        (Aufrufer fallen dann wie bisher auf die rohe Chrononaut-ID
        zurueck, kein Rateweg)."""
        if entry.display_name:
            return entry.display_name
        save_block = catalog.load_figure_save(self.catalog_dir, entry.participant_id, entry.chrononaut_id)
        if not isinstance(save_block, dict):
            return ""
        chars = save_block.get("characters")
        if isinstance(chars, list) and chars and isinstance(chars[0], dict):
            name = chars[0].get("name")
            if isinstance(name, str) and name.strip():
                return name
        return ""

    def _resolve_character_choice(
        self, choice: str, entries: list,
    ) -> tuple[str, str | None]:
        """F02 (W18, Brief §Fachvertrag 1): normale Auswahl ueber eine
        STABILE Auswahlnummer (1-basierter Index in der vom autoritativen
        Katalog-Leser `catalog.list_for_participant` gelieferten Reihenfolge,
        s. Aufrufstelle) oder ueber einen eindeutigen Anzeigenamen
        (`_effective_display_name`, s. dort -- `CatalogEntry.display_name`
        sofern gesetzt, SONST der real gespeicherte `characters[0].name` aus
        dem eigenen v7-Save, R5P01-Fix) -- die Chrononaut-ID bleibt
        ZUSAETZLICH direkt eingebbar (bewusster Detail-/
        Kompatibilitaetsweg, unveraendertes Verhalten fuer bestehende
        Aufrufer/Tests, die eine ID eintippen).

        Liefert `(resolved, error_message)`. Bei eindeutiger Nummern- oder
        Namensaufloesung ist `error_message` `None` und `resolved` die
        aufgeloeste Chrononaut-ID. Bei einer Namensdublette ODER einer
        Nummer ausserhalb des Bereichs wird NICHT geraten -- `resolved`
        bleibt die rohe Eingabe (fuer eine konsistente Fehlermeldung an der
        Aufrufstelle) und `error_message` enthaelt den Hinweistext; der
        Aufrufer bricht dann OHNE Aktivwechsel ab. Ohne Nummern-/Namenstreffer
        wird die rohe Eingabe unveraendert als Chrononaut-ID-Kandidat
        zurueckgegeben -- dieselbe Pruefung wie vor dieser Erweiterung
        (`_switch_active_figure`s `known_ids`-Abgleich) entscheidet dann
        ueber gueltig/unbekannt."""
        trimmed = choice.strip()
        if trimmed.isdigit():
            idx = int(trimmed)
            if 1 <= idx <= len(entries):
                return entries[idx - 1].chrononaut_id, None
            return choice, f"Keine Figur mit Nummer {idx} -- verfuegbar: 1..{len(entries)}."
        name_matches = [
            (i, e) for i, e in enumerate(entries, start=1)
            if self._effective_display_name(e).strip().lower() == trimmed.lower()
        ] if trimmed else []
        if len(name_matches) == 1:
            return name_matches[0][1].chrononaut_id, None
        if len(name_matches) > 1:
            dupes = ", ".join(f"[{i}] {e.chrononaut_id}" for i, e in name_matches)
            return choice, f"Name {choice!r} ist nicht eindeutig -- bitte Nummer oder ID angeben ({dupes})."
        return choice, None

    def _can_publish_figure(self, char_id: str, block: dict) -> bool:
        """Aktivierung vor der ersten Änderung an beiden Figuren prüfen."""
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            return True
        from ..core import store as core_store
        from ..core.persona_state import PersonaStateStore
        try:
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            state = onboarding.prepare_participant_persona_state(
                ps_store, self.states_dir, self.participant_id, char_id, block,
            )
            core_store.preflight_current_save(
                self.run_dir, self.participant_id, block, ps_store, self.states_dir, state=state,
            )
        except core_store._PREPARATION_ERRORS:
            self._print("Speicherziel nicht verfügbar. Die bisherige Figur bleibt unverändert.")
            return False
        return True

    def _switch_active_figure(self, chosen_id: str, entries: list) -> None:
        """W4 (F4, "echte Auswahl-Eingabe in n"): aktiviert eine bereits
        registrierte, bisher inaktive Figur -- laedt ihre eigenen,
        getrennt persistierten Savebytes (`catalog.load_figure_save`, NICHT
        den Single-Slot-Store einer ANDEREN Figur) und publiziert sie als
        neuen Current-Save. Ein Wechsel wird abgelehnt, solange die
        BISHERIGE aktive Figur einen offenen Abschnitt/Abschlussauftrag hat
        (dieselbe Sperrsemantik wie `_cmd_import`s Aktivwechsel, 11 §6).

        I4-Nachzug (Vertrag §3 A/T1a/T1b): 'bisherige aktive Figur' wird
        HIER ueber `_resolve_real_active_chrononaut_id` bestimmt (reale
        Current-Fassung), NICHT ueber den ggf. nach einem unterbrochenen
        Wechsel veralteten `catalog.active_chrononaut_id`-Zeiger -- sonst
        wuerde (T1a) ein bereits aktives Ziel faelschlich als 'inaktiv'
        behandelt und aus seinem veralteten Katalogstand neu publiziert
        (Fortschritts-Rollback), und (T1b) die Sperrpruefung gegen die
        falsche (unlocked) alte ID statt die real gebundene Figur pruefen
        (Bindungsumgehung)."""
        known_ids = {e.chrononaut_id for e in entries}
        if chosen_id not in known_ids:
            self._print(f"Unbekannte Chrononaut-ID {chosen_id!r} — keine Aenderung (verfuegbar: {sorted(known_ids)}).")
            return
        active_id, active_current, unresolved = self._resolve_real_active_chrononaut_id()
        if unresolved:
            self._print(
                f"Wechsel zu '{chosen_id}' nicht moeglich: der Spielstand der bisherigen aktiven Figur "
                "ist gerade nicht lesbar — kein Wechsel, bis die tatsaechliche Autoritaet geklaert ist "
                "(Fassung bleibt ungefaehrdet, spaeter erneut versuchen)."
            )
            return
        if chosen_id == active_id:
            self._print(f"'{chosen_id}' ist bereits die aktive Figur.")
            return
        locked = False
        if self.run_dir is not None and active_id is not None:
            from ..core import store as core_store
            locked = (
                core_store.chrononaut_active_binding(self.run_dir, active_id)
                or core_store.chrononaut_open_completion_order(self.run_dir, active_id)
            )
        if locked:
            self._print(
                f"Wechsel zu '{chosen_id}' nicht moeglich: aktive Figur '{active_id}' hat einen "
                "offenen Abschnitt/Abschlussauftrag — zuerst abschliessen oder Sitzung fortsetzen (11 §6)."
            )
            return
        save_block = catalog.load_figure_save(self.catalog_dir, self.participant_id, chosen_id)
        if save_block is None:
            self._print(f"Fuer '{chosen_id}' liegen keine gespeicherten Savebytes vor — Wechsel nicht moeglich.")
            return
        if not self._can_publish_figure(chosen_id, save_block):
            return
        # I4 Luecke 1 (s. `_sync_outgoing_active_figure`): die bisherige
        # aktive Figur wird VOR dem Ueberschreiben von Current mit ihrem
        # zuletzt real veroeffentlichten Stand im Katalog gesichert.
        self._sync_outgoing_active_figure(chosen_id, active_id, active_current)
        if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            onboarding.ensure_participant_persona_state(
                ps_store, self.states_dir, self.participant_id, chosen_id, save_block,
            )
            core_store.publish_current_save(
                self.run_dir, self.participant_id, save_block, ps_store, self.states_dir,
            )
        try:
            catalog.bind_for_section(self.catalog_dir, self.participant_id, chosen_id, has_open_section=False)
        except catalog.ActiveBindingError:
            pass  # bereits oben ueber `locked` behandelt -- defensiv, kein Doppelpfad.
        self._print(f"Aktive Figur gewechselt: {active_id!r} -> {chosen_id!r}.")

    def _cmd_import(self) -> None:
        if self._lab_active_guard("Import"):
            return
        self._print(
            "JSON-Datei-Pfad ODER Mehrzeilentext einfuegen, Ende mit einer Zeile 'ENDE' "
            "('/abbrechen' oder '/zurueck' als ERSTE Zeile bricht ab, kein Write):"
        )
        lines = []
        while True:
            line = self._readline("")
            # R5b (T-Befund, UX05/UX16, Korrekturzyklus 1): nur die ERSTE
            # Zeile wird auf einen Abbruchbefehl geprueft (exakte
            # Gleichheit) -- kein globaler Parser, der JEDE Zeile des
            # Mehrzeilen-JSON-Texts als Steuerzeile interpretiert (echter
            # v7-Save-Text beginnt nie mit genau dieser Zeile). Das ist der
            # klar benannte Abbruchweg, der hier vorher fehlte (ein
            # eingegebenes '/abbrechen' wurde bisher einfach als Teil des
            # einzufuegenden Texts gewertet und landete ungueltig in
            # `json.loads`).
            if not lines and line.strip() in ("/abbrechen", "/zurueck"):
                self._print("Import abgebrochen -- kein Text uebernommen, kein Write.")
                return
            if line.strip() == "ENDE":
                break
            lines.append(line)
        raw = "\n".join(lines).strip()
        if not raw:
            self._print("Kein Text erhalten — Import abgebrochen (kein Write).")
            return
        # I3/Test 06: ein angebotener DATEIPFAD (genau eine Zeile, verweist
        # auf eine existierende Datei) wird GELESEN statt als roher JSON-Text
        # geparst -- vorher ging jede Eingabe direkt in `json.loads`.
        # W45: ein einzeiliger voller v7-JSON-Text kann die Pfadkomponenten-
        # Laengengrenze des Dateisystems ueberschreiten -- `Path.is_file()`
        # wirft dann OSError (ENAMETOOLONG) statt False zu liefern. Das ist
        # erkennbar KEIN Dateipfad, also faellt die Eingabe kontrolliert auf
        # den rohen-JSON-Zweig zurueck statt mit Traceback abzubrechen.
        if len(lines) == 1:
            try:
                is_path = Path(raw).is_file()
            except OSError:
                is_path = False
            if is_path:
                candidate_path = Path(raw)
                try:
                    raw = candidate_path.read_text(encoding="utf-8")
                except OSError as e:
                    self._print(f"Datei konnte nicht gelesen werden: {e}")
                    return
        try:
            preview = import_export.preview_import_tolerant(raw)
        except import_export.MalformedImportError as e:
            # R8 (T-Befund 4, UX05/UX18, Korrekturzyklus 1): `preview_import`
            # (mmo_sim/domain/zeitriss/import_export.py, ausserhalb des hier
            # erlaubten Edit-Scopes) haengt bei einem JSON-Parserfehler den
            # ROHEN Python-`json`-Fehlertext an (z.B. "Expecting value: line
            # 1 column 1 (char 0)") -- technisches Fachchinesisch fuer
            # Laien. Nur die ANZEIGE hier wird laientauglich gemacht (kein
            # Traceback, kein rohes Exception-Detail); der "kein
            # Write"-Schutz und alle anderen (bereits verstaendlichen)
            # Schema-Meldungen bleiben unveraendert.
            msg = str(e)
            if msg.startswith("kein gueltiges JSON:"):
                msg = (
                    "der eingegebene Text/die Datei ist kein gueltiges JSON (z.B. fehlende "
                    "Anfuehrungszeichen, Kommas oder Klammern) — bitte Text/Datei pruefen und "
                    "erneut versuchen."
                )
            self._print(f"Import abgelehnt (strukturell ungueltig, kein Write): {msg}")
            return
        self._print(f"Vorschau: char_id={preview.char_id} level={preview.level} Herkunft=extern importiert")

        # Teilpaket C (J4, RECONCILIATION-V3): `preview_import_tolerant`
        # liefert `tolerated=True` NUR fuer den EINEN strukturell nicht
        # reparierbaren Rest (Cap-Ueberlauf, s. import_export.py), NIE fuer
        # einen fehlgebundenen/unvollstaendigen Envelope (der bleibt oben im
        # `except`-Zweig haengen). Vor jeder Weiterverarbeitung: Warnung
        # PROMINENT zeigen + AUSDRUECKLICHE namentliche Bestaetigung (eigene
        # Teilnehmer-ID tippen, NICHT nur j/n) -- ein blosses 'j' wuerde die
        # sichtbare Rest-Warnung zu leicht uebergehen lassen.
        if preview.tolerated:
            self._print("=" * 60)
            self._print(
                "WARNUNG -- TOLERIERTER FREMDIMPORT (nicht vollstaendig schemakonform, "
                "wird NUR als best-effort uebernommen):"
            )
            for w in preview.warnings:
                self._print(f"  - {w}")
            self._print(
                "Dieser tolerierte Cap-Ueberlauf-Rest verschwindet NICHT schon durch "
                "den Import: er wird erst beim naechsten tatsaechlichen Speichern aus "
                "einer echten Spiel-/Hostsitzung ueber den normalen Speicherweg "
                "bereinigt -- und nur dieser benannte Rest, keine pauschale Zusage, "
                "dass jede Restwarnung automatisch verschwindet (kein Fake-DONE). "
                f"Zur Bestaetigung deine Teilnehmer-ID eintippen ({self.participant_id!r}):"
            )
            try:
                confirm_name, confirm_control = self._readline_with_controls(
                    "Teilnehmer-ID zur Bestaetigung: ", context="Toleranter Fremdimport (Restwarnung)",
                )
            except EndOfInput:
                self._print("\nImport abgebrochen (EOF) -- kein Write, Entwurf verworfen.")
                return
            if confirm_control in ("zurueck", "abbrechen", "pause"):
                self._print("Import abgebrochen -- kein Write, Entwurf verworfen.")
                return
            if confirm_name.strip() != self.participant_id:
                self._print("Teilnehmer-ID stimmt nicht -- Import abgebrochen (kein Write).")
                return
            self._print("=" * 60)

        # F5/K4 (WEGKARTE BLOCKER 1): Vorschau allein uebernimmt nichts --
        # ab hier tatsaechliche Uebernahme ueber `import_export.resolve_import`
        # (11 §5, vier Zielzuordnungsfaelle) + `onboarding.complete_with_save`.
        incoming_block = preview.canonical_block if preview.canonical_block is not None else json.loads(raw)
        known_char_ids = {e.chrononaut_id for e in catalog.list_for_participant(self.catalog_dir, self.participant_id)}
        existing_state = onboarding.peek(self.onboarding_dir, self.participant_id)
        existing_onboarding_save = existing_state.final_save if existing_state is not None else None
        # A7/D1 (WEGKARTE §8, Plan-Critic A7, Test 06): Konfliktbasis ist
        # der aktuell PUBLIZIERTE Stand (`_resolve_active_save`), NICHT
        # `onboarding.final_save` -- sonst publiziert 'bisherigen Stand
        # behalten' einen veralteten Erschaffungsstand als neue aktuelle
        # Version und wirft echten Fortschritt weg.
        # I4-Nachzug (Vertrag §3 A/B, R1a): die Konfliktbasis muss VOR jeder
        # a/k-Wahl und jedem Zielsave-Write feststehen -- ein bekannter,
        # gerade nicht lesbarer Current darf NICHT durch den (moeglicherweise
        # veralteten) Onboarding-Stand ersetzt werden (sonst wuerde 'k'
        # echten Fortschritt zurueckrollen). Kontrollierter Abbruch VOR jeder
        # weiteren Entscheidung/jedem Write; erster Import ohne
        # veroeffentlichten Current (unresolved=False, baseline_block=None
        # oder Onboarding-Stand) bleibt unveraendert moeglich.
        baseline_block, baseline_unresolved = self._resolve_active_save(
            self.participant_id, existing_onboarding_save,
        )
        if baseline_unresolved:
            self._print(
                "Import abgebrochen: der aktuell veroeffentlichte Spielstand ist gerade nicht "
                "lesbar — keine Konfliktentscheidung ohne geklaerte Autoritaet (kein Write, "
                "spaeter erneut versuchen)."
            )
            return
        # R5a (T-Befund, UX05/UX16, Korrekturzyklus 1) -- GEPRUEFT, NICHT
        # UMGESETZT: eine echte "Vorschau -> bestaetigen/verwerfen"-Abfrage
        # genau an dieser Stelle (ALLERERSTER Import, noch kein
        # Katalogeintrag/aufloesbarer Stand) wurde versucht und wieder
        # ENTFERNT -- jede zusaetzliche Pflichteingabe HIER verschiebt die
        # Eingabezeilen ALLER bestehenden, real-subprocess-gescripteten
        # Tests, die einen fehlerfrei durchlaufenden Erstimport als
        # (impliziten) Setup-Schritt nutzen (beobachtet: `test_a23_
        # bounded_vorlauf_2026_09_30.py::test_v3_api_profile_real_tui_to_
        # lab_to_persona_journey` haengt dadurch in einem echten
        # Subprozess fest, 150s Timeout, zieht ueber `generate_existing_
        # a23_journey_inputs()` KASKADIEREND `test_a13_local_provenance_
        # 2026_09_30.py` mit). Bleibt ehrlich dokumentierter Blocker (s.
        # WORKER2-REPORT.md) statt eines UI-Nachbaus, der die bestehende
        # Testsuite bricht -- R5b (Abbruch waehrend JSON-Mehrzeilen-
        # Eingabe UND an der [w/b]-Rueckfrage, beide unten) bleibt real
        # umgesetzt.
        existing_block_for_char_id = None
        if baseline_block is not None:
            baseline_char_id = zeitriss_saves.block_char_id(baseline_block)
            if baseline_char_id is not None:
                known_char_ids.add(baseline_char_id)
                if baseline_char_id == preview.char_id:
                    existing_block_for_char_id = baseline_block
        # I4 Weg 3 (02_ABNAHME_I4, Vertrag §3 D "Importkonflikt betrifft die
        # ZIELFIGUR, auch wenn sie inaktiv ist"): ohne diesen Fallback bleibt
        # `existing_block_for_char_id` fuer eine bereits registrierte, aber
        # INAKTIVE Figur immer `None` (der obige Zweig deckt nur die
        # AKTIVE/`baseline`-Figur ab) -- ein Re-Import derselben inaktiven
        # Figur wuerde dann selbst bei byte-identischen Bytes NIE den
        # idempotenten `noop_identical`-Fall erreichen (A20: "identischer
        # Import No-op" gilt fuer JEDE bekannte Char-ID, nicht nur die
        # aktive) und ein abweichender Stand wuerde ohne echte Vorschau
        # bloss geparkt statt der bestehenden Konfliktwahl unten angeboten.
        if existing_block_for_char_id is None and preview.char_id in known_char_ids:
            existing_block_for_char_id = catalog.load_figure_save(
                self.catalog_dir, self.participant_id, preview.char_id,
            )

        # Fall 3 (11 §5): bekannte Char-ID, abweichender Stand -- braucht die
        # ausdrueckliche Konfliktwahl, die der bisherige Hinweistext bereits
        # ankuendigte. Ohne echten Konflikt (Fall 1/2/4) wird NICHT gefragt.
        explicit_choice = None
        if preview.char_id in known_char_ids and existing_block_for_char_id is not None and existing_block_for_char_id != incoming_block:
            self._print(
                "Bekannte Figur mit abweichendem Stand -- ausdrueckliche Konfliktwahl noetig: "
                "'a' importierten Stand uebernehmen, 'k' bisherigen Stand behalten."
            )
            # F02 (W18, Brief §Fachvertrag 3): dieser Prompt las vorher roh
            # (`self._readline`) -- '/hilfe' etc. landeten als ungueltige
            # Wahl im geparkten Zweig unten, OHNE jemals echten Hilfetext zu
            # zeigen. Derselbe zentrale Leser wie an jedem anderen Prompt;
            # eine Steuerzeile loest HIER explizit KEINE Konfliktwahl/Write
            # aus (0 Writes). Das JSON-/Mehrzeilen-Paste weiter oben in
            # dieser Funktion (ENDE-Marker) bleibt bewusst AUSSERHALB dieses
            # zentralen Lesers (eigene Erstzeilenpruefung, s. dort).
            answer, control = self._readline_with_controls(
                "Wahl [a/k]: ", context="Importkonflikt (abweichender Stand)",
            )
            if control in ("zurueck", "abbrechen", "pause"):
                self._print("Lokal verarbeitet -- Import bleibt geparkt (kein Write), keine Konfliktwahl getroffen.")
                return
            answer = answer.strip().lower()
            if answer == "a":
                explicit_choice = "adopt_incoming"
            elif answer == "k":
                explicit_choice = "keep_existing"
            else:
                self._print("Keine gueltige Wahl getroffen -- Import bleibt geparkt (kein Write).")
                return

        # D1/A1 (K3, PLAN-CRITIC-ABSCHLUSS.md BLOCKER): echte Lock-/
        # Bindungspruefung statt hart verdrahtetem `active_binding=False` --
        # ohne konfigurierte Laufumgebung (Offline-Default) bleibt die alte
        # konfliktfreie Semantik erhalten (kein Store zum Pruefen vorhanden).
        active_binding = False
        open_completion_order = False
        if self.run_dir is not None and preview.char_id is not None:
            from ..core import store as core_store
            active_binding = core_store.chrononaut_active_binding(self.run_dir, preview.char_id)
            open_completion_order = core_store.chrononaut_open_completion_order(self.run_dir, preview.char_id)

        # R2-Nachzug (F5 §2, independent-r1-review.md F5 "Fremdzuordnungs-
        # Konflikt VOR dem ersten unzulaessigen Zielwrite"): `known_char_ids`
        # (oben) kennt AUSSCHLIESSLICH den eigenen Katalog dieses Teilnehmers
        # -- eine char_id, die bereits bei einem ANDEREN Teilnehmer registriert
        # ist, waere fuer `resolve_import` unten faelschlich "unbekannt" und
        # liefe als `register_new` durch (eigene Save-/Registrierungs-/
        # Bindungswrites, OBWOHL die Figur schon fremd zugeordnet ist -- auch
        # OHNE aktiven Tischlock ein Konflikt, 02_NACHZUG §F5). Die bereits
        # VORHANDENE Cross-Teilnehmer-Lesefunktion `catalog.find_registration`
        # (bisher nur in der Erschaffungs-Publikation genutzt) wird HIER
        # EINMALIG, VOR jedem Write, konsultiert -- keine zweite
        # widersprechende Pruefung in der Oberflaeche, keine neue
        # Schreibsemantik. Eine WIRKLICH neue ID (kein Treffer) bleibt
        # unveraendert eine neue Figur.
        if preview.char_id is not None and preview.char_id not in known_char_ids:
            foreign_entry = catalog.find_registration(self.catalog_dir, preview.char_id)
            if foreign_entry is not None and foreign_entry.participant_id != self.participant_id:
                self._print(
                    f"Import geparkt (keine Uebernahme): char_id={preview.char_id} ist bereits "
                    f"einem anderen Teilnehmer ({foreign_entry.participant_id!r}) zugeordnet -- "
                    "Fremdzuordnungs-Konflikt, auch ohne aktiven Tischlock (kein Write)."
                )
                return

        decision = import_export.resolve_import(
            incoming_block, known_char_ids=known_char_ids,
            existing_block_for_char_id=existing_block_for_char_id,
            active_binding=active_binding, open_completion_order=open_completion_order,
            explicit_choice=explicit_choice,
        )
        if decision.action == "parked":
            self._print(f"Import geparkt (keine Uebernahme): {decision.reason}")
            return
        if decision.action == "noop_identical":
            self._print(f"Identischer Save bereits vorhanden -- kein zweiter Fortschritt: {decision.reason}")
            return
        # G02/P12 (General-Befund 'P12_FIRST_IMPORT_WRITES_WITHOUT_YES', 02
        # §C "Abbrechen vor einer expliziten Bestaetigung verwirft nur den
        # Entwurf"): ohne bereits getroffene Konfliktwahl (`explicit_choice`
        # oben, Fall 3 'a'/'k') lief JEDE tatsaechliche Uebernahme --
        # INSBESONDERE der allererste Import ohne jeden Konflikt (frischer
        # Datenroot) -- bisher sofort in den Write unten, ohne irgendeine
        # Ja-Bestaetigung. Jetzt: Vorschau ist bereits oben gezeigt: eine
        # eigene, ausdruecklich bestaetigte Zeile VOR dem ersten Write
        # (`catalog.store_figure_save` unten). Abbruch/EOF verwirft NUR
        # diesen Entwurf -- kein Write erfolgt vor dieser Stelle, bereits
        # bestehende Figuren/Registrierungen anderer frueherer Importe
        # bleiben unberuehrt. Die bereits bestehende 'a'/'k'-Konfliktwahl
        # (Fall 3) gilt selbst schon als ausdruecklicher Ja-Entscheid --
        # keine doppelte Rueckfrage fuer denselben Entwurf.
        if explicit_choice is None:
            from ..adapters.base import human_menu_decision
            try:
                confirm_raw, confirm_control = self._readline_with_controls(
                    f"Figur char_id={preview.char_id} jetzt uebernehmen und speichern? [j/n]: ",
                    context="Import bestaetigen",
                )
            except EndOfInput:
                self._print("\nImport abgebrochen (EOF) -- kein Write, Entwurf verworfen.")
                return
            if confirm_control in ("zurueck", "abbrechen", "pause"):
                self._print("Import abgebrochen -- kein Write, Entwurf verworfen.")
                return
            confirm_decision, _explanation = human_menu_decision(confirm_raw)
            if confirm_decision != "accept":
                self._print("Import abgebrochen -- kein Write, Entwurf verworfen.")
                return
        # Bei 'k' bezieht sich die Vorschau auf eine andere Fassung.
        # Die bisherige Figur bleibt bei einem Konflikt unverändert erhalten.
        if decision.action == "keep_existing" and not ZeitrissImportValidator().validate_block(
            decision.block, preview.char_id,
        ):
            self._print("Bisherige Fassung bleibt unverändert. Kein Import.")
            return
        # register_new | adopt_incoming | keep_existing -> Save wirklich
        # uebernehmen (kein Dummy-v7).
        # W4-Fix (F4, PLAN-CRITIC.md Auflage 4, Test 07 review_p2w_
        # boundaries.py): eigene, dauerhafte Savebytes JEDER registrierten
        # Figur -- UNABHAENGIG davon, ob dieser Import gleich aktiv wird
        # oder (bei bereits anderweitig aktiver/gesperrter Figur) inaktiv
        # registriert bleibt. Vorher lief `onboarding.complete_with_save`
        # hier UNBEDINGT fuer JEDEN Import und ueberschrieb den EINEN
        # Onboarding-Slot (`onboarding.py`, ein Slot pro Teilnehmer,
        # unabhaengig von der Char-ID) -- ein zweiter Import einer anderen
        # Figur loeschte damit die Bytes der ERSTEN inaktiven Figur, obwohl
        # nur eine Katalog-ID von ihr uebrig blieb (Bug). Jetzt: die
        # getrennte, per (participant_id, chrononaut_id) geschluesselte
        # Persistenz (`catalog.store_figure_save`) haelt JEDE Figur fest;
        # `onboarding.complete_with_save` (der EINE Slot) wird weiter unten
        # NUR NOCH aufgerufen, wenn diese Uebernahme tatsaechlich die
        # AKTIVE Figur wird/bleibt (Onboarding bildet damit wieder korrekt
        # NUR den aktuellen Erschaffungs-/Importkontext der aktiven Figur
        # ab, "Onboarding ≠ Mehrfigurenarchiv", WEGKARTE W4).
        # A2/R11-Restintegrationsfix (WEGKARTE §4 A2, Plan-Critic-Auflage,
        # REVIEW-P2R.md R-F, END-CRITIC-ABSCHLUSSWEGE.md BLOCKER-1): Betrifft
        # die Uebernahme eine ANDERE Char-ID als die aktuell aktive Figur,
        # darf sie NIE automatisch als Aktivwechsel durchlaufen -- UNABHAENGIG
        # davon, ob die aktive Figur GERADE gesperrt ist. Der erste Wurf
        # dieses Fixes pruefte nur den gesperrten Fall (Tisch/Abschlussauftrag
        # offen) und liess den entsperrten Alltagsfall (Mensch hat einen
        # Abschnitt bereits regulaer abgeschlossen, Lock ist laut
        # `release_chrononaut` beim Abschluss wieder weg, ist wieder in der
        # Lobby) unveraendert still durchlaufen -- exakt der urspruengliche
        # R-F-Fehler, nur ausserhalb des vom p2r-Test 11 geprueften
        # Zeitfensters (Tisch dort permanent gesperrt gehalten).
        #   - Gesperrt (offener Abschnitt/Abschlussauftrag): strukturell
        #     verbotener Wechsel (11 §6: "Offene Abschnitte zunaechst
        #     fortsetzen oder kontrolliert abbrechen, nicht durch einen
        #     Charakterwechsel umgehen") -- reine inaktive Zweitregistrierung,
        #     keine Rueckfrage moeglich (ein Wechsel waere ohnehin verboten).
        #   - Entsperrt (saubere Abschnittsgrenze): ein Wechsel verlangt eine
        #     ausdrueckliche Bestaetigung, analog zur bereits vorhandenen
        #     Konfliktabfrage 'Wahl [a/k]' oben (Fall 3) -- NICHT automatisch
        #     als 'register_new'-Aktivwechsel durchlaufen.
        # Der ALLERERSTE Import ohne jede aktive Bindung (active_elsewhere is
        # None) bleibt unveraendert ein normaler Aktivwechsel ohne Rueckfrage.
        #
        # I4-Nachzug (Vertrag §3 A/T1b): 'aktive Figur' wird HIER ueber
        # `_resolve_real_active_chrononaut_id` bestimmt (reale Current-
        # Fassung), NICHT ueber den ggf. veralteten `catalog.active_
        # chrononaut_id`-Zeiger -- sonst wuerde die Sperrpruefung gegen die
        # falsche (unlocked) alte ID statt die real gebundene Figur pruefen
        # (Bindungsumgehung ueber Import).
        active_elsewhere, active_current, unresolved = self._resolve_real_active_chrononaut_id()
        if unresolved:
            # Bei ungeklärter aktiver Figur nur die inaktive Fassung sichern.
            catalog.store_figure_save(self.catalog_dir, self.participant_id, preview.char_id, decision.block)
            catalog.register(self.catalog_dir, catalog.CatalogEntry(
                participant_id=self.participant_id, chrononaut_id=preview.char_id,
                persona_key=self.participant_id,
            ))
            self._print(
                f"Zweite Figur registriert (INAKTIV): char_id={preview.char_id}. Der Spielstand der "
                "bisherigen aktiven Figur ist gerade nicht lesbar — kein Import-Aktivwechsel, bis die "
                "tatsaechliche Autoritaet geklaert ist (spaeter erneut versuchen)."
            )
            return
        locked_elsewhere = False
        if self.run_dir is not None and active_elsewhere is not None and active_elsewhere != preview.char_id:
            from ..core import store as core_store
            locked_elsewhere = (
                core_store.chrononaut_active_binding(self.run_dir, active_elsewhere)
                or core_store.chrononaut_open_completion_order(self.run_dir, active_elsewhere)
            )
        if active_elsewhere is not None and active_elsewhere != preview.char_id:
            if locked_elsewhere:
                catalog.store_figure_save(self.catalog_dir, self.participant_id, preview.char_id, decision.block)
                catalog.register(self.catalog_dir, catalog.CatalogEntry(
                    participant_id=self.participant_id, chrononaut_id=preview.char_id,
                    persona_key=self.participant_id,
                ))
                self._print(
                    f"Zweite Figur registriert (INAKTIV): char_id={preview.char_id} — die aktive "
                    f"Figur {active_elsewhere!r} bleibt an einem offenen Abschnitt/Abschlussauftrag "
                    "gebunden, daher keine Current-/State-Aktivierung und kein Aktivwechsel "
                    "(saubere Abschnittsgrenze fuer einen spaeteren Wechsel abwarten)."
                )
                return
            self._print(
                f"Du hast bereits eine aktive Figur ({active_elsewhere!r}). Ein Wechsel zu "
                f"{preview.char_id!r} braucht eine ausdrueckliche Bestaetigung: "
                "'w' aktive Figur JETZT wechseln, 'b' bisherige aktive Figur behalten "
                "(Import bleibt als inaktive Zweitfigur registriert), '/abbrechen' den ganzen "
                "Import verwerfen (keine neue Registrierung)."
            )
            # F02 (W18, Brief §Fachvertrag 3): vormals ad-hoc-Sonderpruefung
            # NUR fuer die woertlichen Strings '/abbrechen'/'/zurueck' (W11-
            # Matrixbefund Zeile 8, "nicht ueber den zentralen Leser") --
            # '/pause'/'/hilfe'/'?'/'/stand'/'/verlauf' gingen hier bisher
            # ALS ANTWORT durch und landeten (ausser 'w') im 'b'-Zweig
            # darunter, der eine echte INAKTIV-Registrierung schreibt (ein
            # '/hilfe'-Versuch haette also einen Write ausgeloest). Jetzt
            # derselbe zentrale Leser wie an jedem anderen Prompt; JEDE der
            # fuenf Steuerzeilen bricht HIER kontrolliert ab, OHNE
            # `catalog.register` zu erreichen (0 Writes). Escaped Literal-
            # text ('\\/abbrechen') kommt als normaler Text zurueck und
            # faellt bewusst unveraendert in den 'b'-Zweig (keine versteckte
            # Sonderbedeutung fuer Text, der nur WIE eine Steuerzeile
            # aussieht).
            answer, control = self._readline_with_controls(
                "Wahl [w/b]: ", context="Importkonflikt (Aktivwechsel)",
            )
            if control in ("zurueck", "abbrechen", "pause"):
                self._print(
                    f"Lokal verarbeitet -- Import verworfen, char_id={preview.char_id} NICHT "
                    f"registriert. Aktive Figur {active_elsewhere!r} bleibt unveraendert."
                )
                return
            answer = answer.strip().lower()
            if answer != "w":
                catalog.store_figure_save(self.catalog_dir, self.participant_id, preview.char_id, decision.block)
                catalog.register(self.catalog_dir, catalog.CatalogEntry(
                    participant_id=self.participant_id, chrononaut_id=preview.char_id,
                    persona_key=self.participant_id,
                ))
                self._print(
                    f"Zweite Figur registriert (INAKTIV): char_id={preview.char_id} — aktive Figur "
                    f"{active_elsewhere!r} bleibt gewaehlt (kein Aktivwechsel ohne ausdrueckliches 'w')."
                )
                return
        if not self._can_publish_figure(preview.char_id, decision.block):
            return
        catalog.store_figure_save(self.catalog_dir, self.participant_id, preview.char_id, decision.block)
        # W4-Fix: ab hier steht fest, dass diese Uebernahme die AKTIVE
        # Figur wird/bleibt (beide INAKTIV-Zweige oben haben bereits per
        # `return` verlassen) -- der EINE Onboarding-Slot (`onboarding.
        # final_save`) wird jetzt (und NUR jetzt) auf diesen Stand gesetzt,
        # damit er weiterhin den aktuellen Erschaffungs-/Importkontext der
        # AKTIVEN Figur widerspiegelt (Fall-3-Konfliktbasis oben,
        # Fortsetzen-Karte) -- kein Verlust: die inaktiven Faelle haben ihre
        # Bytes bereits ueber `catalog.store_figure_save` erhalten.
        # I4 Luecke 1 (s. `_sync_outgoing_active_figure`): die bisherige
        # aktive Figur (falls vorhanden, z.B. beim 'w'-Aktivwechsel oben)
        # wird VOR dem Ueberschreiben von Current mit ihrem zuletzt real
        # veroeffentlichten Stand im Katalog gesichert. No-op beim ALLERERSTEN
        # Import (noch keine aktive Figur).
        self._sync_outgoing_active_figure(preview.char_id, active_elsewhere, active_current)
        onboarding.start_or_resume(self.onboarding_dir, self.participant_id)
        # Teilpaket C (J4): ein tolerierter Fremdimport (Cap-Ueberlauf-Rest,
        # bereits oben sichtbar gewarnt + namentlich bestaetigt) wuerde die
        # volle `ZeitrissHarvestValidator.validate_block`-Schemapruefung in
        # `complete_with_save` NIE bestehen (das ist exakt der Rest, den
        # `preview_import_tolerant` toleriert hat) -- Reuse des bereits
        # bestehenden Best-Effort-Konzepts (`onboarding.complete_with_save_
        # best_effort`, N2R5-BESTEFFORT) statt eines neuen Store-Schreibpfads.
        if preview.tolerated and decision.action != "keep_existing":
            onboarding.complete_with_save_best_effort(
                self.onboarding_dir, self.participant_id, decision.block,
            )
        else:
            onboarding.complete_with_save(
                self.onboarding_dir, self.participant_id, decision.block,
                ZeitrissImportValidator(), preview.char_id,
            )
        # D1/K2/K4 (PLAN-CRITIC-ABSCHLUSS.md A2/A7): Uebernahme erzeugt/
        # aktualisiert den gemeinsamen Persona-State UND publiziert die
        # Fassung als Current-Save -- NUR mit konfigurierter Laufumgebung
        # (Offline-Default bleibt reiner Onboarding-Stand, wie zuvor).
        if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            onboarding.ensure_participant_persona_state(
                ps_store, self.states_dir, self.participant_id, preview.char_id, decision.block,
            )
            core_store.publish_current_save(
                self.run_dir, self.participant_id, decision.block, ps_store, self.states_dir,
            )
        # A21 (WEGKARTE §8, 11 §6): Katalogregistrierung -- macht die Figur
        # in `catalog.list_for_participant`/`last_selected` sichtbar
        # (Fortsetzen-Karte, Mehrfiguren-Uebersicht). Bindet sie zugleich
        # als aktuell gewaehlte Figur (idempotent bei wiederholtem Import
        # derselben Char-ID).
        catalog.register(self.catalog_dir, catalog.CatalogEntry(
            participant_id=self.participant_id, chrononaut_id=preview.char_id,
            persona_key=self.participant_id,
        ))
        try:
            # END-CRITIC-ABSCHLUSSWEGE.md BLOCKER-1: `has_open_section` war
            # hier hartkodiert `False` und umging `bind_for_section`s eigene
            # interne Schutzlogik strukturell, unabhaengig vom echten
            # Sperrzustand. `locked_elsewhere` ist der oben bereits real
            # berechnete Wert (an dieser Stelle im Code immer `False`, weil
            # ein `True`-Wert oben bereits zu einem fruehen `return` gefuehrt
            # haette) -- die Weitergabe des tatsaechlichen Zustands statt
            # eines Literals ist der eigentliche Fix.
            catalog.bind_for_section(self.catalog_dir, self.participant_id, preview.char_id, has_open_section=locked_elsewhere)
        except catalog.ActiveBindingError:
            pass  # Import selbst ist kein Abschnittswechsel (D1: "Import != Spielabschnitt").
        self._print(f"Uebernahme abgeschlossen: action={decision.action} char_id={preview.char_id} ({decision.reason})")
        # A23 (WEGKARTE §8, 11 §7): "Nach hoeherem Import bleibt Direktspielen
        # ohne Levelangleichung der Standard." -- NUR bei tatsaechlicher
        # Uebernahme eines (angenommen) hoeheren Standes anbieten, nicht bei
        # keep_existing/noop_identical (kein neuer Stand uebernommen).
        if decision.action in ("register_new", "adopt_incoming"):
            self._maybe_offer_bounded_preflight(preview.level)

    def _maybe_offer_bounded_preflight(self, imported_level: int | None) -> None:
        """A23 (WEGKARTE §8, 11 §7): vereinfachte, aber ehrliche Heuristik
        fuer 'erfahrener als reguläre Stammfiguren' (Level >= 2; genaue
        Community-Baseline-Vergleiche sind ein offener Ausbau, s.
        WORKER-REPORT). Default ist WEITERSPIELEN ohne Levelangleichung
        (kein automatischer Vorlauf); der Vorlauf selbst bleibt EXPLIZIT zu
        bestaetigende Lab-Konfiguration."""
        if imported_level is None or not isinstance(imported_level, (int, float)) or imported_level < 2:
            return
        if self.run_dir is None:
            return
        self._print(
            f"Dein importierter Chrononaut ist erfahrener (Level {imported_level}) als reguläre neue Stammfiguren.\n"
            "  [w] Direkt weiterspielen -- alle Staende bleiben unveraendert\n"
            "  [v] Begrenzten KI-Vorlauf konfigurieren\n"
            "  [s] Spaeter entscheiden"
        )
        # F02 (W18, Brief §Fachvertrag 5): dies ist das ERSTE, aus dem
        # normalen Importweg (`_cmd_import`) erreichbare Gate dieser
        # Operatornahen Vorlaufkette -- synthetisch, kein Modell-/GM-Call an
        # dieser Stelle (ein echter Vorlauf braucht weiterhin die separate,
        # unveraenderte Startbestaetigung in `_cmd_bounded_ai_preflight`).
        # Derselbe zentrale Leser wie an jedem anderen Prompt; eine
        # Steuerzeile startet HIER explizit KEINEN Vorlauf. R5P03-Fix
        # (ZEITRISS TERMINAL-UX1-R6-FERTIGSTELLUNG): die TIEFEREN Profil-/
        # Personas-/Budget-Prompts (`_cmd_bounded_ai_preflight`,
        # `_bounded_preflight_select_personas`, `_bounded_preflight_
        # collect_budget`) sind jetzt EBENFALLS an diesen zentralen Leser
        # gebunden (vorher roh: ein erreichtes `/hilfe` wurde dort woertlich
        # als ungueltiges Profil/Personaliste/Budgetwert abgelehnt statt
        # Hilfe zu zeigen) -- weiterhin KEINE echte Vorlaufausfuehrung/
        # Budgetlogik-Aenderung, nur die Eingabeerkennung an diesen bereits
        # admin-nahen Prompts (W11-Matrix Zeile 15).
        choice, control = self._readline_with_controls(
            "Wahl [w/v/s]: ", context="KI-Vorlauf-Angebot",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("Kein KI-Vorlauf gestartet (lokal verarbeitet, keine Aenderung).")
            return
        choice = choice.strip().lower()
        if choice != "v":
            self._print("Kein KI-Vorlauf gestartet (Standard: direkt weiterspielen ohne Levelangleichung).")
            return
        self._cmd_bounded_ai_preflight()

    def _cmd_bounded_ai_preflight(self) -> None:
        """A23 (WEGKARTE §8, 11 §7): echte Opt-in-Konfiguration fuer den
        begrenzten KI-Vorlauf. 'KI-Vorlauf ist KEIN Levelknopf. Es ist eine
        Konfiguration des bereits beauftragten Labormodus.' Nutzt DENSELBEN
        gemeinsamen, bereits abgenommenen Lab-Dispatcher
        (`scripts/mmo_sim.py lab resume ...`, derselbe Einstieg wie
        `mmo_sim.lab.cli.main`) als kontrollierten Kindprozess -- kein
        direkter neuer `LabRunner`-Scheinlauf, keine kopierte Lobby-/
        Request-/Save-Schleife. Erst NACH der letzten ausdruecklichen
        Startbestaetigung wird dieser Kindprozess ueberhaupt gestartet; jeder
        vorherige Rueckweg (leere/ungueltige Eingabe, EOF, 'nein') erwirbt
        keine Lab-Autoritaet und schreibt keinen Status/Budget/Stop."""
        if self.run_dir is None:
            self._print(
                "KI-Vorlauf erfordert eine konfigurierte Laufumgebung (run_dir) -- hier nicht "
                "konfiguriert, keine Konfiguration moeglich."
            )
            return
        if self._lab_active_guard("KI-Vorlauf"):
            return
        lookup = self._bounded_preflight_lookup_community()
        if lookup is None:
            return
        raw_community_id, community_id, available_personas = lookup

        profile, control = self._readline_with_controls(
            "Profil [api/hybrid]: ", context="KI-Vorlauf-Profil",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("KI-Vorlauf abgebrochen (lokal verarbeitet, kein Profil uebernommen, kein Vorlauf gestartet).")
            return
        profile = profile.strip().lower()
        if profile not in ("api", "hybrid"):
            self._print(
                f"KI-Vorlauf: ungueltiges/fehlendes Profil {profile!r} (nur 'api'/'hybrid') -- "
                "kein Vorlauf gestartet."
            )
            return

        selected = self._bounded_preflight_select_personas(available_personas)
        if selected is None:
            return

        budget = self._bounded_preflight_collect_budget()
        if budget is None:
            return

        self._print(
            "Zusammenfassung KI-Vorlauf (noch KEIN Start):\n"
            f"  Community: {community_id} (roh: {raw_community_id})\n"
            f"  Profil: {profile}\n"
            f"  Ausgewaehlte freie KI-Personas: {', '.join(selected)}\n"
            f"  max-requests={budget['max_requests']} max-seconds={budget['max_seconds']} "
            f"max-usd={budget['max_usd']} max-idle-windows={budget['max_idle_windows']} "
            f"max-wall-seconds={budget['max_wall_seconds']}\n"
            "  Eigener Chrononaut bleibt ungespielt; kein Level-/Wallet-/Ausruestungswrite; "
            "Konfigurationsfehler/Hold/Limit sind kein Spielerfolg."
        )
        confirm, control = self._readline_with_controls(
            "Vorlauf jetzt wirklich starten? [ja/nein]: ", context="KI-Vorlauf-Bestaetigung",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("KI-Vorlauf nicht gestartet (lokal verarbeitet, keine Lab-Autoritaet erworben).")
            return
        confirm = confirm.strip().lower()
        if confirm != "ja":
            self._print(
                "KI-Vorlauf nicht gestartet (keine ausdrueckliche Bestaetigung) -- keine "
                "Lab-Autoritaet erworben."
            )
            return

        argv = [
            "lab", "resume",
            "--data-dir", str(self.run_dir.parent),
            "--community", raw_community_id,
            "--profile", profile,
            "--personas", ",".join(selected),
            "--max-requests", str(budget["max_requests"]),
            "--max-seconds", str(budget["max_seconds"]),
            "--max-usd", str(budget["max_usd"]),
            "--max-idle-windows", str(budget["max_idle_windows"]),
            "--max-wall-seconds", str(budget["max_wall_seconds"]),
        ]
        self._bounded_preflight_dispatch_controller(argv, budget["max_wall_seconds"])

    def _bounded_preflight_lookup_community(self) -> tuple[str, str, list[str]] | None:
        """Bestimmt die Community ausschliesslich aus dem vorhandenen,
        konsistenten Sessionpfad -- derselbe deterministische Bezug wie
        `_cmd_community` (`community-<participant_id>`), kein Raten, kein
        impliziter Bootstrap. Fehlt eine bestaetigte Community mit
        geschriebenen Personas, wird kontrolliert abgelehnt (11 §7 V2:
        'fehlende Bestaende ... kontrollierter Abbruch'; A23 §2: 'Keine neue
        Community erzeugen und keinen Bestands-Hold umgehen')."""
        from ..domain.zeitriss.community_bootstrap import peek as peek_bootstrap
        raw_community_id = self.participant_id
        community_id = f"community-{raw_community_id}"
        community_dir = self.run_dir / "community"
        bootstrap = peek_bootstrap(community_dir, community_id)
        if bootstrap is None or not bootstrap.personas_written:
            self._print(
                f"KI-Vorlauf: keine bestehende bestaetigte Spielgemeinschaft {community_id!r} "
                f"unter {community_dir} gefunden -- kein Vorlauf ohne vorhandene Community "
                "(kein automatischer Bootstrap durch diesen Dialog)."
            )
            return None
        available_personas = sorted(bootstrap.personas_written)
        self._print(
            f"Bestehende Spielgemeinschaft {community_id!r} -- verfuegbare freie KI-Personas: "
            f"{', '.join(available_personas)}"
        )
        return raw_community_id, community_id, available_personas

    def _bounded_preflight_select_personas(self, available: list[str]) -> list[str] | None:
        """Nur ausdruecklich genannte, tatsaechlich zur Community gehoerende
        Personas -- unbekannte/fremde/menschliche/leere Auswahl wird
        kontrolliert abgelehnt (11 §7 V2). `available` stammt bereits 1:1 aus
        `bootstrap.personas_written`, demselben Pool, den `lab.cli` selbst
        als gueltige Auswahl akzeptiert -- keine zweite Zuordnungslogik.

        R1-Nachzug (01_REVIEW_A23.md, 02_AUFTRAG_REST_A23.md §R1): `available`
        (`bootstrap.personas_written`) ist NUR Community-MITGLIEDSCHAFT, KEINE
        Aussage ueber frei/spielbereit -- eine gelistete Persona kann unfertig
        (Erschaffung nicht abgeschlossen), gerade nicht auflösbar (bekannter,
        aber nicht lesbarer Current) oder an einem Tisch/offenen Abschluss
        gebunden sein. Nach der reinen Mitgliedschaftspruefung (`unknown`
        oben) wird deshalb JEDE ausgewaehlte Persona zusaetzlich ueber
        DIESELBE bestehende Autoritaet wie jeder andere Spielstart aufgeloest
        (`self._resolve_member`, s. `_cmd_local_round`/`_cmd_lobby_initiative`)
        und auf bestehende Tisch-/Abschlussbindung geprueft (`core.store.
        chrononaut_active_binding`/`chrononaut_open_completion_order`,
        dieselben Leser wie `_cmd_import`). Der eigene menschliche Teilnehmer
        (`self.participant_id`) besitzt in dieser Community strukturell nie
        eine eigene KI-Stamm-Persona -- ein Treffer waere ohnehin schon durch
        `unknown` ausgeschlossen; die explizite Ablehnung hier haelt das
        trotzdem unmissverstaendlich fest, statt sich auf einen Seiteneffekt
        zu verlassen. KEINE neue Zweitautoritaet: nur vorhandene Leser, kein
        Lobby-Konstruktor mit Initialwrites, kein Ausweichen auf ein anderes
        Mitglied, keine Lock-Loeschung."""
        raw, control = self._readline_with_controls(
            f"KI-Personas (kommagetrennt, aus {', '.join(available)}): ", context="KI-Vorlauf-Personas",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("KI-Vorlauf abgebrochen (lokal verarbeitet, keine Persona-Auswahl, kein Vorlauf gestartet).")
            return None
        raw = raw.strip()
        requested = [p.strip() for p in raw.split(",") if p.strip()]
        if not requested:
            self._print("KI-Vorlauf: keine Persona ausgewaehlt -- kein Vorlauf gestartet.")
            return None
        selected = sorted(set(requested))
        unknown = [p for p in selected if p not in available]
        if unknown:
            self._print(
                f"KI-Vorlauf: unbekannte/nicht freie Personas {unknown} (verfuegbar: {available}) "
                "-- kein Vorlauf gestartet."
            )
            return None
        from ..core import store as core_store
        for pk in selected:
            if pk == self.participant_id:
                self._print(
                    f"KI-Vorlauf: {pk!r} ist der eigene menschliche Teilnehmer, keine KI-Persona -- "
                    "kein Vorlauf gestartet."
                )
                return None
            try:
                resolved = self._resolve_member(pk)
            except _ActiveSaveUnresolved:
                self._print(
                    f"KI-Vorlauf: Figur {pk!r} hat einen bekannten, gerade NICHT lesbaren Spielstand -- "
                    "nicht spielbereit, kein Vorlauf gestartet."
                )
                return None
            if resolved is None:
                self._print(
                    f"KI-Vorlauf: Figur {pk!r} ist noch nicht spielbereit (Erschaffung nicht "
                    "abgeschlossen) -- kein Vorlauf gestartet."
                )
                return None
            _active_save, chrononaut_id = resolved
            if self.run_dir is not None and (
                core_store.chrononaut_active_binding(self.run_dir, chrononaut_id)
                or core_store.chrononaut_open_completion_order(self.run_dir, chrononaut_id)
            ):
                self._print(
                    f"KI-Vorlauf: Figur {pk!r} ist an einem Tisch oder einem offenen Abschluss "
                    "gebunden -- kein Vorlauf gestartet."
                )
                return None
        return selected

    def _bounded_preflight_collect_budget(self) -> dict[str, float | int] | None:
        """Endliche Lauf-/Kosten-/Leerlauf-/Wallgrenzen -- validiert
        ausschliesslich ueber die BESTEHENDEN `lab.cli`-Typkonverter
        (`_positive_int`/`_finite_positive_float`, dieselbe NaN/Inf/0/
        negativ-Ablehnung wie der echte Controller), keine zweite
        Budgetlogik (A23 §2)."""
        import argparse
        from ..lab.cli import _finite_positive_float, _positive_int
        prompts = (
            ("max_requests", "Max. Requests (Turns) fuer diesen Vorlauf: ", _positive_int),
            ("max_seconds", "Max. Sekunden (aufsummierte Requestdauer): ", _finite_positive_float),
            ("max_usd", "Max. USD (synthetischer Tarif, beide Profile Pflicht): ", _finite_positive_float),
            ("max_idle_windows", "Max. aufeinanderfolgende Leerlauf-Fenster: ", _positive_int),
            ("max_wall_seconds", "Max. reale Wall-Sekunden (endliche Grenze): ", _finite_positive_float),
        )
        budget: dict[str, float | int] = {}
        for key, prompt, convert in prompts:
            raw, control = self._readline_with_controls(prompt, context="KI-Vorlauf-Budget")
            if control in ("zurueck", "abbrechen", "pause"):
                self._print("KI-Vorlauf abgebrochen (lokal verarbeitet, kein Budget uebernommen, kein Vorlauf gestartet).")
                return None
            raw = raw.strip()
            try:
                budget[key] = convert(raw)
            except argparse.ArgumentTypeError as e:
                self._print(f"KI-Vorlauf: ungueltige Budgetangabe fuer {key} ({e}) -- kein Vorlauf gestartet.")
                return None
        return budget

    def _bounded_preflight_dispatch_controller(self, argv: list[str], max_wall_seconds: float) -> None:
        """Ruft den EINEN vorhandenen gemeinsamen Dispatcher
        (`scripts/mmo_sim.py lab resume ...`, DERSELBE Einstieg wie
        `mmo_sim.lab.cli.main`) synchron als kontrollierten Kindprozess auf
        -- kein zweiter Controller, kein direkter `LabRunner`-Scheinlauf.
        Erbt die Umgebung des aufrufenden Prozesses unveraendert (keine
        neuen globalen Env-Werte), damit eine von aussen (Test-/Live-Setup)
        bereits konfigurierte Providerbindung fuer das Kind sichtbar bleibt.
        `max_wall_seconds` ist oben immer eine endliche Pflichtangabe -- der
        zusaetzliche Prozess-Timeout ist ein rein betriebssystemseitiges
        Sicherheitsnetz gegen einen haengenden Kindprozess, keine zweite
        Budgetautoritaet."""
        import subprocess
        import sys
        repo_root = Path(__file__).resolve().parents[2]
        script = repo_root / "scripts" / "mmo_sim.py"
        cmd = [sys.executable, "-B", str(script), *argv]
        self._print(f"KI-Vorlauf: starte gemeinsamen Lab-Controller als Kindprozess -- {' '.join(cmd)}")
        try:
            result = subprocess.run(
                cmd, cwd=str(repo_root), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=max_wall_seconds + 60.0,
            )
        except subprocess.TimeoutExpired:
            self._print(
                "KI-Vorlauf: Controller-Kindprozess ueberschritt die Wall-Zeit-Grenze deutlich und "
                "wurde beendet -- kein Spielerfolg, moeglicher haengender Kindprozess."
            )
            return
        if result.stdout:
            self._print(result.stdout.rstrip("\n"))
        if result.stderr:
            self._print(result.stderr.rstrip("\n"))
        if result.returncode == 0:
            self._print(
                "KI-Vorlauf beendet (geordneter Stop/Budget/Leerlaufgrenze ueber den gemeinsamen "
                "Controller) -- eigener Chrononaut blieb ungespielt."
            )
        else:
            self._print(
                f"KI-Vorlauf: Controller-Kindprozess beendet mit exit={result.returncode} -- kein "
                "Spielerfolg, Konfigurationsfehler/Hold/Limit s. Ausgabe oben."
            )

    def _cmd_export(self, *, participant_id: str | None = None) -> None:
        """F5/K11 (WEGKARTE §6): Export = der aktuell PUBLIZIERTE Save
        (`core.store.load_current_save_or_raise`), NICHT `onboarding.
        final_save` -- letzteres ist nur der Stand der ERSCHAFFUNG, veraltet
        sobald der Save ueber eine echte Runde weiterpubliziert wurde (Test
        10). Ohne konfigurierte Laufumgebung (run_dir/states_dir/
        schema_path) -- oder wenn (noch) gar kein Current-Save existiert --
        bleibt der Onboarding-Save der ehrliche Fallback (z.B. direkt nach
        Erschaffung, vor der ersten Runde).

        I4-Nachzug (Vertrag §3 A/B, R1c): ein BEKANNTER, gerade nicht
        lesbarer Current-Save darf NICHT heimlich durch den (moeglicherweise
        veralteten) Onboarding-Stand ersetzt und als 'Vollstaendiger Save'
        ausgegeben werden -- kontrollierter Abbruch OHNE Exportdatei statt
        einer irrefuehrenden Ausgabe.

        R5 FIX2 (01_NACHZUG.md Arbeitsblock 1 Punkt 1, F2/UX-R4-02):
        `participant_id` (optional, Default `None` -> `self.participant_id`,
        unveraendertes Verhalten fuer JEDEN bestehenden Aufrufer ohne dieses
        Argument) exportiert EXPLIZIT den Stand/die Exportdatei GENAU dieser
        Person statt pauschal der aeusseren Session -- die Abschlusskarte
        (`_print_section_completion_card`) uebergibt hier `pid`, die Person,
        fuer die die Karte tatsaechlich gelesen wurde (kann am geteilten
        Terminal von `self.participant_id` abweichen)."""
        pid = participant_id if participant_id is not None else self.participant_id
        state = onboarding.start_or_resume(self.onboarding_dir, pid)
        current_save = None
        if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            try:
                current_save = core_store.load_current_save_or_raise(
                    self.run_dir, pid, ps_store, states_dir=self.states_dir,
                )
            except core_store.CurrentSaveUnavailableError:
                self._print(
                    "Export abgebrochen: der aktuell veroeffentlichte Spielstand ist gerade nicht "
                    "lesbar — kein Export einer moeglicherweise veralteten Fassung (spaeter erneut "
                    "versuchen)."
                )
                return
        save_to_export = current_save if current_save is not None else state.final_save
        if save_to_export is None:
            self._print("Kein gueltiger Spielstand vorhanden — Verlauf ggf. gesichert, aber kein exportierbarer Save.")
            return
        text = import_export.export_save_text(save_to_export)
        self._print("Vollstaendiger Save (Text zum manuellen Kopieren):")
        self._print(text)
        # I3: "besitzt keinen verbundenen Dateiexport" -- jetzt ZUSAETZLICH
        # eine eigenstaendige Exportdatei schreiben (kein Harness-Wrapper).
        try:
            # REWORK r3 (E): `pid` (participant_id/persona_key) hat KEIN
            # Laengenlimit im Schema (`PARTICIPANT_ID_PATTERN = '^[a-z][a-
            # z0-9_]*$'`, kein `maxLength`) UND die reale CASE-Evidenz
            # zeigt bereits bis zu 34 Byte lange, offenbar komponierte
            # Werte (z.B. `oracle_community_p5911138aad08447b`) -- ein
            # struktureller Kurz-Beleg ist NICHT zweifelsfrei moeglich (s.
            # Report). Konservativ gebunden statt ausgeschlossen.
            from ..core._pathnames import bounded_filename
            self.exports_dir.mkdir(parents=True, exist_ok=True)
            export_filename = bounded_filename(
                kind="player_export", identity=(pid,), natural_stem=pid, suffix=".json",
            )
            export_path = self.exports_dir / export_filename
            export_path.write_text(text, encoding="utf-8")
            self._print(f"Zusaetzlich als Datei gespeichert: {export_path}")
        except OSError as e:
            self._print(f"Datei-Export fehlgeschlagen (Text oben bleibt gueltig): {e}")

    def _cmd_show_bogen(self, *, speaker_pid: str | None = None) -> None:
        """WP-P2-B: lokaler, READ-ONLY Charakterbogen des letzten gueltig
        angenommenen eigenen Current-Saves -- kein GM-/Modell-/Netzaufruf,
        kein neuer mmo_sim-Spielstart, repariert/importiert/adoptiert/
        speichert NICHTS.

        Quelle bewusst NUR `core.store.load_current_save_or_raise` (dieselbe
        strenge Referenzkette wie `_cmd_export`/`_resolve_active_save`) --
        NICHT `_resolve_active_save` selbst (adoptiert zusaetzlich einen
        offenen Kompatibilitaets-Umschlag, s. dort), NICHT `_resolve_real_
        active_chrononaut_id` (korrigiert nebenbei den Katalogzeiger) und
        NICHT `_cmd_export` (schreibt zusaetzlich eine Exportdatei). Eine
        reine Anzeige darf keine dieser Nebenwirkungen ausloesen.

        `speaker_pid` (Default `None` -> `self.participant_id`, dasselbe
        Muster wie `/stand` in `_readline_with_controls`): zeigt den Bogen
        der TATSAECHLICH eingebenden Person, nicht pauschal der aeusseren
        Session/des Hosts -- an einem geteilten Terminal uebergibt der
        Aufrufer hier bereits die eigene `_pid`.

        Snapshot/Freeze: `load_current_save_or_raise` liest GENAU EINMAL;
        das Ergebnis wird sofort gerendert und ausgegeben. Es gibt keinen
        Timer/keine Dateiwache -- ein spaeterer neuer Save aendert eine
        bereits ausgegebene Anzeige nicht mehr (bewusstes erneutes `/bogen`
        liest dann den neuen Stand)."""
        persona_key = speaker_pid if speaker_pid is not None else self.participant_id
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            self._print("Noch kein gespeicherter Charakterbogen vorhanden.")
            return
        from ..core.persona_state import PersonaStateStore
        from ..core import store as core_store
        ps_store = PersonaStateStore(schema_path=self.schema_path)
        try:
            current = core_store.load_current_save_or_raise(
                self.run_dir, persona_key, ps_store, states_dir=self.states_dir,
            )
        except core_store.CurrentSaveUnavailableError as e:
            self._print(
                f"Bogen nicht lesbar: der bekannte Spielstand ist gerade nicht abrufbar "
                f"({e}). Keine alte Fassung wird ersatzweise gezeigt -- bitte spaeter "
                "erneut '/bogen' versuchen."
            )
            return
        if current is None:
            self._print("Noch kein gespeicherter Charakterbogen vorhanden.")
            return
        lines = sheet_view.render_character_sheet(current, persona_key=persona_key)
        if not sheet_view.try_open_in_external_terminal(lines):
            self._print("\n".join(lines))

    def _resolve_active_save(
        self, persona_key: str, onboarding_final_save: dict | None,
        *, apply_compat_load: bool = True,
    ) -> tuple[dict | None, bool]:
        """LOAD-1-Fix (ZR-UPDATE-RESUME-REPARATUR 2026-11-23, 05 §B4/B5,
        06 §D4): `apply_compat_load=False` (NEU, Default bleibt `True` --
        KEIN Verhaltenswechsel fuer irgendeinen bestehenden Aufrufer ausser
        dem unten explizit umgestellten `_build_resume_card`) unterdrueckt
        `self._apply_pending_compat_load(persona_key)` -- jenen Aufruf, der
        bei einem passenden offenen Kompatibilitaetsumschlag TATSAECHLICH
        reparieren/uebernehmen und (host-faehig + konfigurierte SL) sogar
        einen echten GM-Transport konstruieren/aufrufen kann (s. dessen
        Docstring). Reine Anzeige-/Kartenaufbau-Aufrufer wollen NUR den
        aktuellen Stand LESEN, keine Migration/Publikation/Modellanfrage
        ausloesen (quellbestaetigter Befund: der bisherige Docstring-Satz
        'Kein Schreibzugriff beim blossen Kartenaufbau' an
        `_build_resume_card` stimmte nicht mit `_resolve_active_save`s
        TATSAECHLICH unbedingtem `_apply_pending_compat_load`-Aufruf
        zusammen). Der bewusst ausgeloeste Lade-/Reparaturweg (jeder andere
        bestehende Aufrufer: `_cmd_local_round`/`_resolve_member`/
        `_own_system_context`/Export/Import/`_cmd_new_or_switch_character`)
        bleibt UNVERAENDERT -- Migration/Gates werden nicht global
        abgeschaltet, nur fuer reine Anzeige nicht mehr automatisch
        ausgeloest.

        A7/D1 (WEGKARTE §8, Plan-Critic A7, Tests 05/06): EINHEITLICHE
        Autoritaet fuer den 'aktuellen' Save eines Teilnehmers -- IMMER
        zuerst der real veroeffentlichte Stand; NUR wenn dafuer (noch) KEINE
        Version existiert (z.B. direkt nach Erschaffung, vor der ersten
        Runde/Publikation) faellt dies auf den reinen Onboarding-Stand
        zurueck. `onboarding.final_save` ist NACH Fortschritt KEINE
        konkurrierende Current-Autoritaet mehr (Muster von `_cmd_export`
        uebernommen, nicht neu erfunden) -- `_cmd_import`s Konfliktbasis UND
        `_cmd_local_round`s Spielstart verwenden jetzt DIESELBE Funktion.

        I4-Nachzug (Vertrag §3 A/B, R1): verwendet `core.store.load_current_
        save_or_raise` statt des fehlertoleranten `load_current_save` --
        liefert `(save, unresolved)`. `unresolved=True` heisst, ein
        BEKANNTER, bereits veroeffentlichter Current-Save konnte gerade
        NICHT gelesen werden (`store.CurrentSaveUnavailableError`); der
        Aufrufer MUSS diesen Fall kontrolliert ablehnen, statt den
        (moeglicherweise veralteten) Onboarding-Stand als Ersatz zu
        verwenden -- eine anfangs fehlgeschlagene Lektuere darf keine
        Entscheidung auf Basis der alten Fassung festschreiben."""
        if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            try:
                current = core_store.load_current_save_or_raise(
                    self.run_dir, persona_key, ps_store, states_dir=self.states_dir,
                )
            except core_store.CurrentSaveUnavailableError:
                return None, True
            # R-SCF-A (02_SAVEVERTRAG.md §D "naechster Abschnitt startet
            # ueber den Kompatibilitaetsladeweg ... VOR davon abhaengigen
            # Spielaktionen"): schliesst die in GAPS.md/review/INTAKE.md
            # dokumentierte Luecke -- bisher wurde ein noch nicht
            # adoptierter Kompatibilitaetsumschlag (s. `core.save_correction.
            # _write_compat_export_on_exhaustion`) von keinem Consumer je
            # wieder aufgegriffen. Bewusst VOR dem `current`-Rueckfall
            # geprueft (nicht nur, wenn `current is None`): ein kanonischer
            # Current wird NUR beim allerersten Veroeffentlichen (Ende der
            # Erschaffung, `_finish_new_character_creation`) geschrieben und
            # bleibt danach UNVERAENDERT, solange ein SPAETERER Abschnitt am
            # Budget scheitert -- ein reiner `current is None`-Gate wuerde
            # den dabei entstandenen (neueren) Kompatibilitaetsstand nie
            # erreichen und den Spielerfortschritt dieses Abschnitts still
            # unter den Tisch fallen lassen (genau der "stille Schwund",
            # den 02_SAVEVERTRAG verbietet). Ohne vorhandenen Umschlag (der
            # ueberwiegende bestehende Fall, inkl. JEDER bestehenden
            # Regression -- `_find_latest_pending_compat_export` liefert
            # dann `None`) ist dieser Zweig ein reiner No-Op, identisches
            # Verhalten zu vorher; ein bereits ADOPTIERTER Umschlag liefert
            # idempotent denselben, laengst im Store stehenden Block
            # zurueck (kein Doppel-Publish, s. `attempt_compat_load`-
            # Restart-Sicherheit); ein (noch) nicht reparierbarer Umschlag
            # (`status="hold"`) laesst den bisherigen `current`/
            # `onboarding_final_save`-Rueckfall unten unveraendert
            # bestehen ("App bleibt benutzbar, letzter valider Stand
            # bleibt erhalten", 02.D).
            if apply_compat_load:
                compat_block = self._apply_pending_compat_load(persona_key)
                if compat_block is not None:
                    return compat_block, False
            if current is not None:
                return current, False
        return onboarding_final_save, False

    def _find_latest_pending_compat_export(self, persona_key: str) -> dict | None:
        """R-SCF-A (02_SAVEVERTRAG.md §D): reiner Lesescan von `run_dir/
        save_compat/*/<version>.json` (additive Ablage, s. `core.
        save_correction._write_compat_export_on_exhaustion`) nach dem
        NEUESTEN Umschlag fuer GENAU `persona_key` -- unabhaengig davon, ob
        der schreibende Aufrufer die Einzelfigur-Ableitung
        (`creation_repair_key`, Erschaffungsweg) oder die Gruppen-Ableitung
        (`group_repair_key`, normaler `!save`/Fuenfer-Ernte-Weg am
        Abschnittsende) verwendet hat -- BEIDE schreiben `participant_id`/
        `char_id`/`repair_key` bereits als Teil des Umschlags selbst (s.
        `domain.zeitriss.save_compatibility.build_compat_envelope`), diese
        Funktion muss daher KEINE der beiden Ableitungsformeln kennen/neu
        nachbauen. Deckt insbesondere den Fall ab, dass eine Erschaffung nie
        erfolgreich abgeschlossen wurde (`onboarding_final_save is None`,
        also auch KEIN `char_id` ueber den Onboarding-Stand verfuegbar) --
        der Umschlag selbst traegt seine eigene `char_id`. Kein Write, keine
        Rekursion (nur zwei Verzeichnisebenen), bounded durch die Anzahl
        tatsaechlich vorhandener Kompatibilitaetsexporte."""
        import json

        base = Path(self.run_dir) / "save_compat"
        if not base.is_dir():
            return None
        best: dict | None = None
        for repair_dir in sorted(base.iterdir()):
            if not repair_dir.is_dir():
                continue
            versions = sorted(
                (p for p in repair_dir.glob("*.json") if p.stem.isdigit()), key=lambda p: int(p.stem),
            )
            if not versions:
                continue
            try:
                data = json.loads(versions[-1].read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict) or data.get("participant_id") != persona_key:
                continue
            if best is None or (data.get("created_ts") or 0) >= (best.get("created_ts") or 0):
                best = data
        return best

    def _apply_pending_compat_load(self, persona_key: str) -> dict | None:
        """R-SCF-A (02_SAVEVERTRAG.md §D): treibt den bereits vorhandenen,
        bounded Kompatibilitaetsladeweg (`core.save_compatibility.
        attempt_compat_load`) fuer `persona_key` an, WENN (und nur wenn)
        `_find_latest_pending_compat_export` einen noch nicht adoptierten
        Kompatibilitaetsumschlag findet. `repair_key`/`char_id` kommen
        DIREKT aus dem gefundenen Umschlag (NIE neu berechnet) -- derselbe
        Bindungsschluessel, unter dem der jeweilige Schreiber (Einzelfigur-
        ODER Gruppenpfad) den Export tatsaechlich angelegt hat. Liefert den
        kanonisch uebernommenen Block bei Erfolg, sonst `None` (kein
        Umschlag vorhanden ODER Reparatur innerhalb des bounded Budgets
        nicht moeglich -- der Aufrufer faellt in BEIDEN Faellen unveraendert
        auf den bisherigen `onboarding_final_save`-Pfad zurueck, kein neuer
        Fehlerzustand).

        R-SCF-A (ZR-SCF-HYBRID-DURCHSTICH-20261017-R1, Fix A): die
        `repair_fn` kommt jetzt von `core.compat_load_service.
        build_compat_repair_fn` -- sie versucht ZUERST weiterhin dieselbe
        lokale, wertgleiche Wallet-Projektion (02.B, kein Modellaufruf,
        unveraendertes Verhalten fuer jede bestehende Wallet-Regression),
        erreicht bei anderen behebbaren Strukturfehlern aber zusaetzlich
        die TATSAECHLICH konfigurierte SL (`self.gm_transport_factory`,
        exakt dieselbe Konstruktion wie fuer jeden anderen echten GM-Turn
        in dieser Klasse) -- derselbe fachliche Ladevertrag fuer die
        normale TUI UND den Headless-/Hybridpfad (beide konstruieren ihren
        `gm_transport` ueber dieselbe Factory). Ohne konfigurierte
        Laufumgebung/SL-Anbindung (`gm_transport_factory is None`, z.B.
        dieses Offline-Paket ohne Env) bleibt `gm_transport=None` -- die
        Fabrik liefert dann eine Funktion, die NUR noch die Wallet-
        Projektion versucht (identisches Verhalten zur alten
        `_offline_repair`, kein stiller Versuch, eine nicht konfigurierte
        SL anzusprechen)."""
        from ..core import compat_load_service
        from ..core import save_compatibility as save_compat_core

        envelope = self._find_latest_pending_compat_export(persona_key)
        if envelope is None:
            return None
        repair_key = envelope.get("repair_key")
        char_id = envelope.get("char_id")
        if not repair_key or not char_id:
            return None

        gm_transport = None
        # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2):
        # Defense-in-depth ueber eine STILLE Bedingung statt `_require_host`
        # (das wuerfe) -- diese Methode wird UNBEDINGT bei JEDER
        # Fortsetzen-Karte/jedem Export-/Importblick aufgerufen
        # (`_resolve_active_save` <- `_build_resume_card`, `run()` ruft das
        # bei JEDEM Boot, lange VOR jedem Dispatch-try/except). Ein `raise`
        # hier wuerde JEDEN Gastboot abstuerzen lassen (uncaught ausserhalb
        # von run()s Dispatch-try). Im Gastmodus bleibt `gm_transport=None`
        # -- exakt dasselbe Verhalten wie "SL-Anbindung nicht konfiguriert"
        # (`compat_load_service.build_compat_repair_fn` faellt dann auf die
        # reine Wallet-Projektion zurueck, kein Modellaufruf, kein Absturz).
        if self._host_capable and self.gm_transport_factory is not None:
            import inspect

            accepts_arg = len(inspect.signature(self.gm_transport_factory).parameters) >= 1
            table_id = envelope.get("table_id") or f"compat-load-{persona_key}"
            gm_transport = (
                self.gm_transport_factory(table_id) if accepts_arg else self.gm_transport_factory()
            )

        repair_fn = compat_load_service.build_compat_repair_fn(
            self.run_dir, repair_key=repair_key, char_id=char_id, participant_id=persona_key,
            gm_transport=gm_transport, table_id=envelope.get("table_id"), section_id=envelope.get("section_id"),
        )

        outcome = save_compat_core.attempt_compat_load(
            self.run_dir, repair_key=repair_key, char_id=char_id, participant_id=persona_key,
            states_dir=self.states_dir, schema_path=self.schema_path, envelope=envelope,
            repair_fn=repair_fn,
        )
        if outcome.status == "adopted":
            self._print(
                f"Kompatibilitaetsladeweg: Spielstand fuer {char_id} aus dem Kompatibilitaetsstand "
                "repariert und uebernommen (02_SAVEVERTRAG.md §D)."
            )
            return outcome.block
        if outcome.status == "hold":
            self._print(
                "Kompatibilitaetsladeweg: Spielstand bleibt im gesicherten Kompatibilitaetsstand "
                f"(Grund: {outcome.reason or 'offene Pruefhinweise'}) -- App bleibt benutzbar, "
                "kein automatischer Neustart."
            )
        return None

    def _own_system_context(
        self, persona_key: str, *, resolved_active_save: tuple[dict | None, bool] | None = None,
    ) -> str:
        """D3/A7 (K7, WEGKARTE §6, PLAN-CRITIC-ABSCHLUSS.md HINWEIS):
        gemeinsamer Context-Builder -- baut den `system`-Kontext ueber die
        bereits vorhandene `PersonaStateStore.render_for_prompt` (nicht neu
        gebaut). Ohne konfigurierte Laufumgebung ODER ohne existierenden
        State (z.B. eine Persona, die noch nicht importiert hat) bleibt der
        Kontext ein leerer String -- kein Absturz, kein erfundener Inhalt.

        K3-Nachzug (01_AUFTRAG_LOBBY_KONTINUITAET.md §3 B, REVIEW-LOBBY.md
        §5): `render_for_prompt` traegt jetzt bereits das gepinnte Profil/
        den Spielstil (persona_state.py-Nachzug) -- zusaetzlich haengt
        dieser gemeinsame Builder den gueltigen VOLLSTAENDIGEN eigenen
        Current (ueber DIESELBE Autoritaet `_resolve_active_save` wie jeder
        Spielstart) an, sofern einer bereits veroeffentlicht/bekannt ist --
        ohne bekannten Current (z.B. noch nie ein Abschnitt gespielt) bleibt
        dieser Teil einfach leer, kein erfundener Platzhalter. Ein GERADE
        NICHT lesbarer bekannter Current (`_ActiveSaveUnresolved`) macht den
        Kontext NICHT unsicher-blind -- er bleibt dann ohne Current-Zeile
        (derselbe Aufrufer, der diesen Kontext fuer eine Reservierung nutzt,
        prueft Save-Lesbarkeit vor einem echten Tischstart ohnehin separat
        ueber `_resolve_member`).

        R3.1-Nachzug (REVIEW-LOBBY.md §5.1, MAIN-DATENWEGENTSCHEIDUNG.md C):
        VORHER haengte dieser Builder trotz Docstring-Versprechen NUR
        `current.get('save_id')` an -- der eigene Inventarinhalt/die
        eigenen Charakterdaten erreichten die Lobbyentscheidung NICHT (Probe
        07: nur `save_id` im tatsaechlichen API-Wire-Body, das Inventar
        fehlte). Jetzt wird der GESAMTE geladene eigene Current-Datensatz
        (dieselbe, bereits streng gelesene `current`-Struktur -- kein neuer
        I4-Storeumbau, kein zweiter Leser) als JSON angehaengt. `current`
        ist ausschliesslich der EIGENE Spielstand von `persona_key` (ueber
        `_resolve_active_save(persona_key, ...)`) -- fremde Privatreflex-
        ionen/Fremdtische/Operator-/Devdaten sind darin strukturell nicht
        enthalten (kein zusaetzlicher Filter noetig).

        L1-Nachzug (BUDGET_FLOW_REVIEW.md R2-BF-5): `resolved_active_save`,
        additiv und OPTIONAL (Default `None` -> unveraendertes Verhalten fuer
        JEDEN bestehenden Aufrufer, der diesen bereits selbst aufgeloesten
        `(current, unresolved)`-Tupel wiederverwenden will, statt einen
        ZWEITEN `_resolve_active_save`-Aufruf auszuloesen (der bei einem
        offenen Kompatibilitaetsumschlag denselben Umschlag ein zweites Mal
        bearbeiten koennte, s. `_apply_pending_compat_load`). NUR `_cmd_
        load_context_checkpoint` setzt dies bisher; jeder andere Aufrufer
        laesst es weg und bekommt bytegleich den bisherigen eigenen Resolve."""
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            return ""
        from ..core.persona_state import PersonaStateStore
        ps_store = PersonaStateStore(schema_path=self.schema_path)
        try:
            state = ps_store.load_state(persona_key, states_dir=self.states_dir)
        except FileNotFoundError:
            return ""
        text = ps_store.render_for_prompt(state)
        if resolved_active_save is not None:
            current, unresolved = resolved_active_save
        else:
            current, unresolved = self._resolve_active_save(persona_key, None)
        if not unresolved and current is not None and isinstance(current, dict):
            text = (
                f"{text}\nEigener aktueller Spielstand (Current, vollstaendig): "
                f"{json.dumps(current, ensure_ascii=False, sort_keys=True)}"
            )
        # R4-MEHRSPIELER: die fixe Terminal-Kommando-Notiz (nur `!save`/
        # `!speichern`, HQ, alleinige Nachricht) wird JEDEM Persona-Zug
        # ANGEHAENGT -- unabhaengig davon, ob/wie die SL das Kommando ancued
        # (s. `_TERMINAL_COMMAND_NOTE`). Kein Spielinhalt, reine Client-UX.
        # Bewusst ANGEHAENGT (nicht vorangestellt): der Kontext beginnt weiter
        # mit der `render_for_prompt`-Kopfzeile, und der abschliessende eigene
        # Current-JSON-Block bleibt per `raw_decode` sauber lesbar (die Notiz
        # nach dem JSON wird dort ignoriert) -- so bleibt die bestehende
        # Kontextstruktur fuer alle Leser unveraendert.
        return f"{text}\n\n{_TERMINAL_COMMAND_NOTE}"

    def _append_invitation_log(self, record: dict) -> None:
        """W1 (F..., "Angebot+Antworten VOR Tischanlage festhalten"):
        append-only Nachweislog fuer Angebote und Teilnehmerantworten,
        real auf Platte, unabhaengig vom Tischausgang. Ohne konfigurierte
        Laufumgebung (Offline-Default ohne `run_dir`) bleibt dies ein
        No-op -- kein Absturz, kein erfundenes Verzeichnis.

        01_AUFTRAG_LOBBY_INITIATIVE.md §4 A ("kleiner wiederverwendbarer
        Dienst zwischen UI und bestehenden Primitiven"): delegiert an
        `core.lobby_service.append_offer_log_record` -- IDENTISCHES
        Dateiformat/-name wie zuvor, jetzt auch von `_cmd_lobby_initiative`
        genutzt (keine zweite Offer-Log-Implementierung)."""
        from ..core import lobby_service
        lobby_service.append_offer_log_record(self.run_dir, record)

    def _resolve_member(self, pid: str) -> tuple[dict, str] | None:
        """Liefert `(active_save, chrononaut_id)` fuer einen beliebigen
        Teilnehmer (Leader ODER Gast) — dieselbe Autoritaet (A7/D1) fuer
        alle Rollen. Extrahiert aus `_cmd_local_round` (vorher lokale
        Closure) -- jetzt auch von `_cmd_lobby_initiative` genutzt (01_AUFTRAG
        §4 A: derselbe Aufloesungsweg fuer beide Lobby-Wege, keine zweite
        Kopie der Save-/Chrononaut-Autoritaet).

        I4-Nachzug (Vertrag §3 A/B, R1b): wirft `_ActiveSaveUnresolved`,
        wenn `_resolve_active_save` einen bekannten, gerade nicht
        lesbaren Current-Save meldet -- der Aufrufer MUSS den
        Spielstart dann kontrolliert ablehnen, statt den (moeglicherweise
        veralteten) `member_state.final_save` an die SL zu senden.

        ZR-R8-A1 (2026-11-22, 01_FIXAUFTRAG.md §A Teil 1): DIES ist der
        echte Admission-/Uebergangscaller fuer freien HQ-Spielzug (Shop/
        Briefing/Mission/freies Erkunden) -- `_cmd_local_round`/
        `_cmd_lobby_initiative`/Tischbeitritt admittieren NIEMALS ohne
        einen `(active_save, chrononaut_id)`-Treffer von hier. Der Gate
        `onboarding.is_regular_creation_save_committed` ist deterministisch
        (reine Statuspruefung, kein GM-Textparsing -- ein erzaehlter Satz
        wie 'Gate passiert' hat auf dieses Praedikat keinen Einfluss) und
        bytegleich zur vorherigen `final_save is None`-Pruefung (beide
        Felder werden strukturell immer gemeinsam gesetzt, s. dort)."""
        member_state = onboarding.peek(self.onboarding_dir, pid)
        if not onboarding.is_regular_creation_save_committed(member_state):
            return None
        member_active_save, unresolved = self._resolve_active_save(pid, member_state.final_save)
        if unresolved:
            raise _ActiveSaveUnresolved(pid)
        member_chrono_id = zeitriss_saves.block_char_id(member_active_save)
        if member_chrono_id is None:
            return None
        return member_active_save, member_chrono_id

    def _final_deceased_hold(
        self, chrononaut_id: str, active_save: dict, *, completing_table_id: str | None = None,
    ) -> str | None:
        """ZR-KERN-FEINSCHLIFF-K2/K3 (Schoepferentscheidung Spieler-Tod):
        haelt einen neuen Spielstart/Beitritt mit einer Figur, deren
        persoenlicher Final-Save bereits `status=="deceased"` traegt
        (`zeitriss_saves.is_final_deceased`, reine Statuslese-Pruefung,
        KEINE LP-Heuristik). Ausnahme bleibt erreichbar, aber NUR noch
        tischgebunden (K3, 02 §C): ein tatsaechlich offener Abschlussauftrag
        fuer GENAU den gerade fortgesetzten/gebundenen Tisch darf seine
        fehlende Reflexion/Finalisierung zu Ende fuehren. Der Aufrufer
        uebergibt dafuer `completing_table_id` (die Figur wird an jeder
        Resume-Stelle ohnehin aus `table.chrononaut_ids` aufgeloest, also
        ist die Teilnehmer-/Figurenbindung dort strukturell gegeben); die
        Ausnahme greift genau dann, wenn fuer DIESEN Tisch ein echter
        offener Abschluss vorliegt (`core_store.open_completion_order_for_
        table`, reine Lesefunktion, kein neuer Core-/Store-Zugriff). OHNE
        `completing_table_id` (jeder Neustart/jedes neue Angebot) gibt es
        KEINE Ausnahme -- der boolesche, tisch-agnostische
        `chrononaut_open_completion_order` ist bewusst ersetzt, damit ein
        offener Abschluss fuer Tisch A keine Pauschal-Erlaubnis fuer eine
        neue Aufnahme an Tisch B mehr ist (02 §C Zeile 37/43). Gibt `None`
        zurueck, wenn kein Hold greift, sonst einen anzeigefertigen
        Hinweistext. Reine Lesefunktion, kein Write, keine Statusmutation."""
        if not zeitriss_saves.is_final_deceased(active_save):
            return None
        if completing_table_id is not None and self.run_dir is not None:
            from ..core import store as core_store
            if core_store.open_completion_order_for_table(self.run_dir, completing_table_id) is not None:
                return None
        return (
            f"Figur '{chrononaut_id}' hat einen abgeschlossenen Legendenabschied "
            "(persoenlicher Final-Save, status=deceased) -- ansehen/exportieren bleibt "
            "jederzeit moeglich ('[charaktere] -> [3] Exportieren/ansehen', 'e', '/bogen'), "
            "aber kein neuer Spielstart und kein neues Beitritts-/Gastangebot mit genau "
            "dieser Figur. Bitte bewusst eine andere/neue Figur waehlen."
        )

    def _authoritative_final_save_for(self, participant_id: str, char_id: str) -> dict | None:
        """ZR-KERN-FEINSCHLIFF-K3-N1 (02 §A1): massgeblicher Stand GENAU
        dieser (Teilnehmer, char_id)-Kombination -- ueber dieselben
        vorhandenen Leser und in DERSELBEN Autoritaetsreihenfolge wie
        `_decide_participant_save_intake` (Current > Onboarding > Archiv,
        s. dort), char-gebunden: eine andere Figur derselben Person haelt
        diese Funktion NICHT fest, selbst wenn sie final ist. Current wird
        NUR geprueft, wenn `run_dir`/`states_dir`/`schema_path` konfiguriert
        sind; `load_current_save` ist bereits tolerant (liefert `None` bei
        fehlender/ungueltiger Ref oder I/O-/Parsefehler), eine nicht lesbare
        Stufe wird daher einfach uebersprungen, NICHT kuenstlich als Hold
        gewertet. Reine Lesefunktion, kein Write, keine Statusmutation."""
        if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            current = core_store.load_current_save(
                self.run_dir, participant_id, ps_store, states_dir=self.states_dir,
            )
            if current is not None and zeitriss_saves.block_char_id(current) == char_id:
                return current
        ob = onboarding.peek(self.onboarding_dir, participant_id)
        if ob is not None and ob.final_save is not None and zeitriss_saves.block_char_id(ob.final_save) == char_id:
            return ob.final_save
        known_char_ids = {e.chrononaut_id for e in catalog.list_for_participant(self.catalog_dir, participant_id)}
        if char_id in known_char_ids:
            return catalog.load_figure_save(self.catalog_dir, participant_id, char_id)
        return None

    def _read_current_final_status(
        self, run_dir: Path | None, states_dir: Path | None, schema_path: Path | None,
        persona_key: str, expected_char_id: str,
    ) -> str | None:
        """ZR-KERN-FEINSCHLIFF-K3-N2 (02 §N2-A/§N2-B): kleine gemeinsame
        PRIVATE reine Lesehilfe fuer die Abschlusskarte
        (`_print_section_completion_card`, liest auf `io`s eigenen Wurzeln)
        UND die Figurenliste (`_cmd_new_or_switch_character`, liest auf
        `self`s eigenen Wurzeln) -- nimmt die Wurzeln EXPLIZIT als Parameter
        entgegen statt `self.*` zu lesen, damit beide Aufrufer die jeweils
        richtige Session binden koennen.

        Nutzt NUR `core_store.load_current_save_or_raise` (strenge
        Referenzkette) + `zeitriss_saves.block_char_id`/`is_final_deceased`
        -- NIEMALS `_resolve_active_save`/`_apply_pending_compat_load` (die
        koennen ueber einen Kompatibilitaets-Umschlag schreiben/eine
        Reparaturpublikation ausloesen; fuer eine zusaetzliche reine
        Statusanzeige unzulaessig).

        Liefert `"final"`/`"alive"` NUR, wenn der gelesene Current
        TATSAECHLICH an `expected_char_id` gebunden ist
        (`block_char_id(current) == expected_char_id`) -- ein bewusst
        abweichender ALTER Onboardingstand oder ein Current einer ANDEREN
        Figur wird NICHT stattdessen massgeblich. `"unreadable"` bei
        `CurrentSaveUnavailableError` (bekannte Fassung gerade nicht lesbar
        -- NICHT als final/lebend erfunden). Sonst `None` (keine
        konfigurierte Laufumgebung, kein Current, oder Current einer
        anderen Figur) -- der Aufrufer entscheidet selbst, was `None` fuer
        sein bisheriges Default-Label bedeutet. Reine Lesefunktion, kein
        Write, keine Statusmutation, keine Reparaturpublikation."""
        if run_dir is None or states_dir is None or schema_path is None:
            return None
        from ..core.persona_state import PersonaStateStore
        from ..core import store as core_store
        ps_store = PersonaStateStore(schema_path=schema_path)
        try:
            current = core_store.load_current_save_or_raise(
                run_dir, persona_key, ps_store, states_dir=states_dir,
            )
        except core_store.CurrentSaveUnavailableError:
            return "unreadable"
        if current is None or zeitriss_saves.block_char_id(current) != expected_char_id:
            return None
        return "final" if zeitriss_saves.is_final_deceased(current) else "alive"

    def _local_round_registry_dir(self) -> Path:
        """A24 R2 (02 §Auftrag R2: 'ueber die VORHANDENE Registry
        registrieren', '... keine zweite Personen-/Katalogdatenwelt').
        `TuiSession.__init__` ist nicht im A24-SCOPE änderbar, bekommt also
        keinen eigenen `registry_dir`-Parameter -- derselbe Ableitungsstil
        wie der bestehende `exports_dir`-Default (`self.onboarding_dir.
        parent / "exports"`) liefert denselben Pfad, den bestehende
        Testfixtures (`_a24_local_support.py: register_human`) ohnehin unter
        `<data-dir>/registry` anlegen."""
        return self.onboarding_dir.parent / "registry"

    def _population_backup_roots(self) -> population_backup.PopulationRoots:
        """ZR-POPULATION-BACKUP-RESTORE-20261101-R1: dieselben sechs Rollen
        wie `delivery/preflight-inventory.md` -- `registry_dir`/`prefs_root`
        sind hier abgeleitet (derselbe Stil wie `_local_round_registry_dir`/
        `exports_dir`), da `TuiSession.__init__` dafuer keine eigenen
        Konstruktorparameter hat."""
        return population_backup.PopulationRoots(
            onboarding_dir=self.onboarding_dir, catalog_dir=self.catalog_dir,
            run_dir=self.run_dir, states_dir=self.states_dir,
            registry_dir=self._local_round_registry_dir(), prefs_root=self.onboarding_dir.parent,
        )

    def _population_backup_root_dir(self) -> Path:
        """Privates Backup-Ziel, Geschwister des Datenroots (NIE innerhalb
        von onboarding/catalog/run/states/registry -- s.
        `population_backup._assert_no_overlap`)."""
        return self.onboarding_dir.parent / "population_backups"

    def _maybe_backup_after_section(
        self, lobby, table, section_id: str,
    ) -> "population_backup.BackupHookResult | None":
        """Direkt NACH `outcome.completion.success` aufgerufen (01_AUFTRAG.md
        §2) -- `None`, wenn der Abschnitt nicht final abgeschlossen wurde."""
        return population_backup.backup_after_section_completed(
            completion_success=True, run_id=lobby.run_id, table_id=table.table_id,
            section_id=section_id, roots=self._population_backup_roots(),
            backup_root=self._population_backup_root_dir(),
            producer_code_anchor="mmo_sim/ui/tui.py:TuiSession._run_table_round",
            created_at_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        )

    def _print_backup_hook_result(
        self, backup_result: "population_backup.BackupHookResult | None",
    ) -> None:
        """01_AUFTRAG.md §4: getrennte Meldung, Primaersave bleibt davon
        unberuehrt -- kein Verdecken durch die generische Erfolgsmeldung."""
        if backup_result is None or backup_result.succeeded:
            return
        self._print(
            "Spielstand gespeichert; Zusatzsicherung (Populationsbackup) fehlgeschlagen "
            f"({backup_result.error}) — letzter guter Sicherungsstand bleibt erhalten, "
            "Wiederholung ueber 'backup retry'."
        )

    def _cmd_backup(self, extra_tokens: list[str]) -> None:
        """Bedienoberflaeche fuer Populationsbackup-Status/-Retry
        (01_AUFTRAG.md §4: 'ein begrenzter Wiederholungsweg bleibt
        erkennbar'). 'backup' allein zeigt den Status, 'backup retry'
        versucht JEDE offene/fehlgeschlagene Sicherung genau einmal erneut
        -- niemals einen neuen Spielzug/Reflexion/Ernte (die Signatur von
        `retry_population_backup` kennt ohnehin keine Spielzustaende)."""
        backup_root = self._population_backup_root_dir()
        sub = extra_tokens[0].lower() if extra_tokens else "status"
        if sub == "retry":
            status = population_backup.read_backup_status(backup_root, self._population_backup_roots())
            if not status["open_tasks"]:
                self._print("Keine offene Zusatzsicherung -- nichts zu wiederholen.")
                return
            for task in status["open_tasks"]:
                parts = str(task.get("generation_key", "")).split("|")
                if len(parts) != 3:
                    gid = task.get("generation_id")
                    self._print(f"Ungueltiger Taskdatensatz uebersprungen: {gid}")
                    continue
                run_id, table_id, section_id = parts
                key = population_backup.GenerationKey(
                    run_id=run_id, table_id=table_id, section_id=section_id,
                )
                outcome = population_backup.retry_population_backup(
                    self._population_backup_roots(), key, backup_root,
                    producer_code_anchor="mmo_sim/ui/tui.py:TuiSession._cmd_backup(retry)",
                    created_at_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
                suffix = f" ({outcome.error})" if outcome.error else ""
                self._print(f"Retry {task.get('generation_id')}: {outcome.status}{suffix}")
            return
        status = population_backup.read_backup_status(backup_root, self._population_backup_roots())
        self._print(f"Letzte gute Generation: {status['latest_generation_id'] or '(keine)'}")
        if status["open_tasks"]:
            self._print(
                f"Offene/fehlgeschlagene Sicherungen: {len(status['open_tasks'])} -- "
                "'backup retry' versucht sie erneut."
            )
        else:
            self._print("Keine offenen Sicherungsauftraege.")

    def _cmd_restore(self, extra_tokens: list[str]) -> None:
        """Bedienoberflaeche fuer den bedienbaren Restore-Weg (01_AUFTRAG.md
        §5: 'ein bedienbarer Restore-Weg bleibt erkennbar') -- duenner
        Wrapper um `population_backup.restore_population`, analog zu
        `_cmd_backup`. 'restore <ziel-root> [generation-id]': `ziel-root`
        muss ein noch NICHT existierender Ordner sein (`restore_population`
        lehnt ein bestehendes Ziel bereits selbst hart ab, keine zweite
        Pruefung hier); fehlt `generation-id`, wird die neueste Generation
        verwendet. Reiner Lesepfad auf eine bereits validierte Generation --
        kein Beenden fremder Prozesse, keine Lock-Uebernahme, keine neue
        Save-/Spielautoritaet."""
        if not extra_tokens:
            self._print(
                "Benutzung: 'restore <ziel-root> [generation-id]' -- ziel-root muss ein noch "
                "nicht existierender Ordner sein; generation-id optional (Default: neueste)."
            )
            return
        target_root = Path(extra_tokens[0])
        generation_id = extra_tokens[1] if len(extra_tokens) > 1 else None
        backup_root = self._population_backup_root_dir()
        try:
            outcome = population_backup.restore_population(backup_root, target_root, generation_id)
        except population_backup.PopulationBackupError as exc:
            self._print(f"Restore abgelehnt: {exc}")
            return
        self._print(
            f"Restore abgeschlossen: Generation {outcome.generation_id} nach "
            f"{outcome.target_root} wiederhergestellt."
        )

    # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket Wiring (design.md §4):
    # Tisch-Lifecycle-Kommandos, angedockt am bestehenden Dispatch
    # (`run()`) + Wort-Aliasen (s. dort) -- duenne Wrapper, die NUR an
    # `core.table_admission` delegieren (kein zweiter Admission-Store).
    # Host-only Transitionen rufen `self._require_host(...)` als ERSTES
    # (Methodeneintritt-Gate, design.md §2 Gate-Punkt 2) -- VOR jedem
    # Lesen von `extra_tokens`/`self.run_dir`, damit ein Gastaufruf 0
    # Tischzustand je zu sehen bekommt. Gast-Kommandos (anfragen/
    # zurueckziehen/verlassen/status) bleiben UNGEGATET (design.md §2
    # Gast-Faehigkeitsgrenze).
    def _table_key_from_args(self, args: list[str], usage: str) -> str | None:
        """Gemeinsame Argumentpruefung fuer alle Tisch-Kommandos unten --
        `None` bei fehlendem `table_key` (Aufrufer hat dann bereits die
        Benutzungszeile gedruckt, keine weitere Aktion)."""
        if not args:
            self._print(f"Benutzung: {usage}")
            return None
        return args[0]

    def _cmd_table_offer(self, args: list[str]) -> None:
        """HOST-ONLY (design.md §1 `offer_table`): legt einen neuen Tisch
        an bzw. bestaetigt den eigenen bereits offenen Tisch (idempotent)."""
        self._require_host("Tisch anbieten (offer_table)")
        if self.run_dir is None:
            self._print("Tisch anbieten erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        table_key = self._table_key_from_args(args, "'tisch-anbieten <table_key>'")
        if table_key is None:
            return
        try:
            record = table_admission.offer_table(self.run_dir, host_id=self.participant_id, table_key=table_key)
        except table_admission.TableAdmissionError as e:
            self._print(f"Tisch anbieten abgelehnt: {e}")
            return
        self._print(f"Tisch '{table_key}' offen (Host: {record['host_id']}, roster: {record['roster']}).")

    def _cmd_table_search(self, args: list[str]) -> None:
        """R2-Nachzug (F1 §1, independent-r1-review.md F1 "kein Such-/
        Listenbefehl"): Gast-erlaubt, NICHT gegatet (dieselbe Lesefreigabe
        wie `roster`/`_cmd_table_status` -- 'lokal jeder lesbar'). Zeigt
        ALLE lokal offenen Angebote (`table_admission.list_open_tables`),
        OHNE dass der Aufrufer vorher einen `table_key` kennen oder schon
        im Record stehen muss -- genau die in F1 §1 benannte Luecke
        ('ein neuer Gast muss lokale Angebote sehen ... OHNE vorher einen
        table_key zu kennen'). Reine Lesefunktion, 0 Writes, 0 Modell-/
        Providercalls.

        ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U2 "Tisch-
        Untermenue nummeriert"): zeigt jede Zeile jetzt zusaetzlich mit
        ihrem 1-basierten Anzeigeindex und merkt sich die gezeigte
        Reihenfolge in `self._last_table_search_offers` -- reine
        Anzeige-/Merkhilfe dieser Sitzung, damit `_cmd_menu_tisch`
        '[2]'/'[3]'/'[4]' eine Nummer gegen GENAU diese zuletzt gezeigte
        Liste aufloesen kann. Der bisherige Zeileninhalt (`'<table_key>'
        Host=... roster=... offene Anfragen=...`) bleibt dahinter
        unveraendert bestehen (bestehende Substring-Belege pruefen nur
        `table_key`/`host_id`, s. `test_r2_f1_f2_f3_tabledienst_2026_
        11_02.py`)."""
        if self.run_dir is None:
            self._print("Tischsuche erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        open_tables = table_admission.list_open_tables(self.run_dir)
        self._last_table_search_offers = [r["table_key"] for r in open_tables]
        if not open_tables:
            self._print("Keine offenen Tische gefunden.")
            return
        self._print(f"Offene Tische ({len(open_tables)}):")
        for idx, record in enumerate(open_tables, start=1):
            self._print(
                f"  [{idx}] '{record['table_key']}' Host={record['host_id']} "
                f"roster={record['roster']} offene Anfragen={record['requests']}"
            )

    def _cmd_table_request_join(self, args: list[str], *, acting_pid: str | None = None) -> None:
        """Gast-erlaubt, NICHT gegatet (design.md §1 `request_join`).

        R3-Nachzug (F1 §1, 02_NACHZUG.md §A, independent-r2-review.md F1
        "Anfrage/Vorschau importiert nicht still den aktiven Hostsave"):
        bindet, SOFERN der Aufrufer bereits eine EIGENE abgeschlossene
        Figur hat (`self._resolve_member(self.participant_id)`, liest
        AUSSCHLIESSLICH die eigenen `onboarding_dir`/`catalog_dir`/
        `states_dir` des Aufrufers -- NIE Hostwurzeln), die TATSAECHLICH
        gewaehlte eigene Figur/Fassung an GENAU diese Anfrage (Sidecar
        unter `run_dir/table_guest_offers/`, s. `_write_table_guest_
        offer`) -- kein stilles Importieren des aktiven Hostsaves. Ohne
        eigene abgeschlossene Figur bleibt die Anfrage eine reine
        ID-Admission-Buchung wie bisher (unveraendertes Verhalten fuer den
        reinen Suche-/Anfrage-/Status-Probe-Fall ohne eigenen Bestand,
        s. `test_f1_narrow_guest_connector_private_catalog_never_touches_
        host_catalog`).

        R6-Nachzug (GENERAL-REVIEW.md §2/G-R6-01): neuer optionaler
        `acting_pid` (Default `None` -> `self.participant_id`, bytegleich
        fuer JEDEN bestehenden Aufrufer, z.B. den Wortalias 'tisch-
        anfragen'). `_cmd_menu_tisch` uebergibt hier die tatsaechlich
        HANDELNDE Person -- die Anfrage/eigene Figur/Save gehoeren jetzt
        IMMER dieser Person, nicht pauschal der aeusseren `self.
        participant_id` (geteilter Bildschirm, zweite Person).

        ZR-KERN-FEINSCHLIFF-K3 (02 §C): bietet `acting_pid` eine EIGENE
        bereits abgeschlossene Figur an (`own_offer` != `None`), haelt
        `_final_deceased_hold` die GESAMTE Anfrage (Admission UND
        Gastangebot) VOR jeder neuen Wirkung -- `request_join` wird dann
        gar nicht erst aufgerufen. Die reine ID-Anfrage OHNE eigene Figur
        (`own_offer is None`, z.B. Betreiber ohne eigenen Bestand) bleibt
        davon unberuehrt und laeuft wie bisher durch."""
        acting_pid = self.participant_id if acting_pid is None else acting_pid
        if self.run_dir is None:
            self._print("Tisch-Anfrage erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        table_key = self._table_key_from_args(args, "'tisch-anfragen <table_key>'")
        if table_key is None:
            return
        try:
            own_offer = self._resolve_member(acting_pid)
        except _ActiveSaveUnresolved:
            self._print(
                "Tisch-Anfrage abgelehnt: dein aktuell veroeffentlichter Spielstand ist gerade "
                "nicht lesbar -- keine Anfrage ohne geklaerte eigene Figur/Fassung."
            )
            return
        if own_offer is not None:
            own_save, own_chrononaut_id = own_offer
            hold_reason = self._final_deceased_hold(own_chrononaut_id, own_save)
            if hold_reason is not None:
                self._print(f"Tisch-Anfrage abgelehnt: {hold_reason}")
                return
        try:
            record = table_admission.request_join(self.run_dir, table_key=table_key, guest_id=acting_pid)
        except table_admission.TableAdmissionError as e:
            self._print(f"Tisch-Anfrage abgelehnt: {e}")
            return
        if own_offer is not None:
            own_save, own_chrononaut_id = own_offer
            _write_table_guest_offer(
                self.run_dir, table_key, acting_pid,
                chrononaut_id=own_chrononaut_id, save=own_save,
            )
            self._print(
                f"Anfrage an Tisch '{table_key}' gestellt (offene Anfragen: {record['requests']}) -- "
                f"eigene Figur '{own_chrononaut_id}' zur Aufnahme angeboten (kein Hostsave-Import)."
            )
            return
        self._print(f"Anfrage an Tisch '{table_key}' gestellt (offene Anfragen: {record['requests']}).")

    def _cmd_table_withdraw(self, args: list[str], *, acting_pid: str | None = None) -> None:
        """Gast-erlaubt, NICHT gegatet (design.md §1 `withdraw_request`).

        R6-Nachzug (GENERAL-REVIEW.md §2/G-R6-01): neuer optionaler
        `acting_pid` (Default `None` -> `self.participant_id`, s. `_cmd_
        table_request_join`-Docstring -- dieselbe Begruendung)."""
        acting_pid = self.participant_id if acting_pid is None else acting_pid
        if self.run_dir is None:
            self._print("Anfrage-Ruecknahme erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        table_key = self._table_key_from_args(args, "'tisch-zurueckziehen <table_key>'")
        if table_key is None:
            return
        try:
            record = table_admission.withdraw_request(self.run_dir, table_key=table_key, guest_id=acting_pid)
        except table_admission.TableAdmissionError as e:
            self._print(f"Anfrage-Ruecknahme abgelehnt: {e}")
            return
        self._print(f"Anfrage an Tisch '{table_key}' zurueckgezogen (offene Anfragen: {record['requests']}).")

    def _cmd_table_request_persona(self, args: list[str]) -> None:
        """HOST-ONLY (F3 §1, independent-r1-review.md F3, R3-Nachzug
        independent-r2-review.md F3): Persona-Anfrage und Hostentscheidung
        bleiben GETRENNTE Vorgaenge -- diese Methode ist die Anfrageseite
        fuer EINE der EIGENEN bestaetigten Hostpersonas
        (`self._known_ai_overview()`, derselbe Bestand wie die Einladung
        in `_run_table_round`); `_cmd_table_accept` bleibt die
        unveraenderte Entscheidungsseite. Eine FREMDE/unbekannte
        Persona-ID wird HIER abgewiesen, BEVOR `table_admission` mutiert
        wird (0 Writes) -- 'die Persona darf nur an den Betreiber ihres
        bestaetigten Bestands anfragen' (02_NACHZUG §F3).

        R3-Nachzug (independent-r2-review.md F3 Abs. 1 "vergleicht nicht
        den Host des angefragten Tisches mit dem Betreiber dieses
        Personabestands"): der Eigenbestand-Check allein reicht NICHT --
        eine EIGENE bestaetigte Persona gehoert zu GENAU `self.
        participant_id` (die einzige Hostidentitaet, unter der
        `_known_ai_overview` je etwas liefert). Ein `table_key`, dessen
        Record einen ANDEREN `host_id` traegt, ist ein FREMDER Tisch --
        die Anfrage wird HIER (vor jedem `table_admission`-Write)
        abgelehnt, auch wenn `persona_id` die eigene bestaetigte Persona
        ist. Reine Lesefunktion (`load_record`), KEIN Write vor der
        Ablehnung; ein (noch) nicht existierender `table_key` faellt
        unveraendert auf den bestehenden `request_join`-Fehlerpfad
        zurueck (unten).

        ZR-KERN-FEINSCHLIFF-K3 (02 §C): derselbe statusbezogene Vertrag wie
        `_cmd_table_request_join` -- hat `persona_id` eine KONKRET
        angebotene eigene Figur (`self._resolve_member(persona_id)` !=
        `None`), haelt `_final_deceased_hold` die Anfrage VOR jedem
        `table_admission`-Write. Ohne eigene Figur (reine Persona-ID)
        bleibt das Verhalten unveraendert."""
        self._require_host("Persona-Anfrage stellen (eigener Bestand)")
        if self.run_dir is None:
            self._print("Persona-Anfrage erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        if len(args) < 2:
            self._print("Benutzung: 'tisch-anfragen-persona <table_key> <persona_id>'.")
            return
        table_key, persona_id = args[0], args[1]
        own_personas = {pk for pk, _label in self._known_ai_overview()}
        if persona_id not in own_personas:
            self._print(
                f"Persona-Anfrage abgelehnt: '{persona_id}' ist keine eigene bestaetigte "
                "Hostpersona (kein Modellaufruf, kein Write)."
            )
            return
        target_record = table_admission.load_record(self.run_dir, table_key)
        if target_record is not None and target_record.get("host_id") != self.participant_id:
            self._print(
                f"Persona-Anfrage abgelehnt: Tisch '{table_key}' gehoert einem fremden Betreiber "
                f"('{target_record.get('host_id')}') -- die eigene Persona '{persona_id}' darf nur "
                "am eigenen Tisch anfragen (kein Write, kein Modellaufruf)."
            )
            return
        try:
            persona_offer = self._resolve_member(persona_id)
        except _ActiveSaveUnresolved:
            self._print(
                f"Persona-Anfrage abgelehnt: der Spielstand der Persona '{persona_id}' ist gerade "
                "nicht lesbar -- keine Anfrage ohne geklaerte eigene Figur/Fassung."
            )
            return
        if persona_offer is not None:
            persona_save, persona_chrononaut_id = persona_offer
            hold_reason = self._final_deceased_hold(persona_chrononaut_id, persona_save)
            if hold_reason is not None:
                self._print(f"Persona-Anfrage abgelehnt: {hold_reason}")
                return
        try:
            record = table_admission.request_join(self.run_dir, table_key=table_key, guest_id=persona_id)
        except table_admission.TableAdmissionError as e:
            self._print(f"Persona-Anfrage abgelehnt: {e}")
            return
        self._print(f"Persona-Anfrage '{persona_id}' an Tisch '{table_key}' gestellt (offene Anfragen: {record['requests']}).")

    def _table_pause_explanation(self, table_key: str, record: dict) -> str | None:
        """R2-Nachzug (F2 §3, independent-r1-review.md F2 Abs. 3 "kein
        bloßes Löschen aus dem Admissionroster mit Erfolgsmeldung,
        waehrend der Gast im Spielabschnitt gebunden bleibt"): liefert
        eine ERKLAERENDE Zusatzzeile (kein neuer Abbruchmechanismus,
        04_BETREIBER-PLAN.md bleibt hier ausdruecklich NICHT umgesetzt),
        wenn der Admission-Record einen tatsaechlich NOCH OFFENEN
        Spielabschnitt gebunden haelt -- die Roster-Aenderung selbst
        bleibt unveraendert wirksam (reine Admission-Buchfuehrung, s.
        `table_admission.leave_table`/`remove_member`-Docstrings), nur
        die Meldung wird ehrlich: der gebundene Store-Tisch bleibt davon
        UNBERUEHRT, bis er regulaer ueber den bestehenden Spielweg
        (`/pause` am Spielzug-Prompt, oder ein echter Debrief/Abschluss)
        endet. `None`, wenn kein Abschnitt gebunden ist oder der
        gebundene Abschnitt bereits `closed` ist (kein offenes Residuum)."""
        section_id = record.get("section_id")
        if self.run_dir is None or not section_id:
            return None
        from ..core import store as core_store
        try:
            section = core_store.Table.load(self.run_dir, section_id)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return None
        if section.status == "closed":
            return None
        # R2-Nachzug F3a (ZR-BETREIBER-GASTERSCHAFFUNG, 2026-11-04,
        # STOP-BOUNDARY.md B2): der gemeinsame atomare Entscheid-Slot
        # (`admission.read_table_decision`) ist die FRISCHESTE, durable
        # Wahrheit -- ein waehrend eines noch offenen Calls bereits
        # gefallener 'stopped'-Entscheid liegt hier ggf. VOR der (erst nach
        # Rueckkehr des Calls laufenden) `table.status="closed"`-Nachfuehrung
        # bereits vor. 'Weiterhin OFFEN -- kein Rollback' waere in diesem
        # Fenster unehrlich (echter, endgueltiger Verwurf steht bereits
        # fest, keine Pause).
        from ..core import admission as core_admission
        decision = core_admission.read_table_decision(self.run_dir, section.table_id)
        if isinstance(decision, dict) and decision.get("decision") == "stopped":
            return (
                f"Hinweis: der Spielabschnitt '{section_id}' wurde durch Betreiber-Stop VOR der "
                "Entscheidung wirklich verworfen -- ENDGUELTIG, kein Fortsetzen moeglich. Diese "
                "Admission-Aenderung ist davon unabhaengig bereits wirksam."
            )
        return (
            f"Hinweis: der Spielabschnitt '{section_id}' ist am tatsaechlichen Spielkern "
            "weiterhin OFFEN -- diese Admission-Aenderung loescht KEINE Bindung dort. Sicherer "
            "Pause-/Abschlussweg: '/pause' am Spielzug-Prompt (kontrolliert pausiert, kein "
            "Rollback) oder regulaerer Debrief/Abschluss ueber den bestehenden Spielweg."
        )

    def _cmd_table_leave(self, args: list[str]) -> None:
        """Gast-erlaubt, NICHT gegatet (design.md §1 `leave_table`, J3)."""
        if self.run_dir is None:
            self._print("Tisch verlassen erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        table_key = self._table_key_from_args(args, "'tisch-verlassen <table_key>'")
        if table_key is None:
            return
        try:
            record = table_admission.leave_table(self.run_dir, table_key=table_key, guest_id=self.participant_id)
        except table_admission.TableAdmissionError as e:
            self._print(f"Tisch verlassen abgelehnt: {e}")
            return
        self._print(f"Tisch '{table_key}' verlassen (verbleibendes roster: {record['roster']}).")
        explanation = self._table_pause_explanation(table_key, record)
        if explanation:
            self._print(explanation)

    def _cmd_table_status(self, args: list[str]) -> None:
        """Read-only View, NICHT gegatet (design.md §1 `roster`: 'lokal
        jeder lesbar') -- zeigt Modus/roster/requests fuer `table_key`."""
        if self.run_dir is None:
            self._print("Tischstatus erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        table_key = self._table_key_from_args(args, "'tisch-status <table_key>'")
        if table_key is None:
            return
        try:
            record = table_admission.roster(self.run_dir, table_key)
        except table_admission.TableAdmissionError as e:
            self._print(f"Tischstatus nicht verfuegbar: {e}")
            return
        self._print(
            f"Tisch '{table_key}': state={record['state']} host={record['host_id']} "
            f"roster={record['roster']} offene Anfragen={record['requests']}."
        )

    def _print_spectator_view(self, table_id: str) -> None:
        """O4/§2 (ZR-BETREIBER-GASTERSCHAFFUNG, design.md §4): druckt den
        OEFFENTLICHEN Verlauf/Status eines Tisches auf das Betreiberterminal
        -- IMMER ueber `store.spectator_view(table)` (strikte Whitelist,
        s. dortiger Docstring), NIE `operator_view`/`persona_view` (die
        leaken `chrononaut_ids`/`operator_meta`/den vollen privaten Kanal).
        Knapp/lesbar/deutsch. Aufrufbar WAEHREND eines offenen Rundenaufrufs
        (ueber `_OperatorControlScope`s '/zuschauer') UND danach (automatischer
        Aufruf am Ende eines Betreiber-Rundenaufrufs in `_cmd_local_round`,
        ODER manuell ueber 'tisch-zuschauer <table_key>'). Fehlt der Tisch
        (z.B. noch kein erster Zug gespielt), ehrliche Meldung statt Crash."""
        if self.run_dir is None:
            self._print("Zuschauerstand erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        from ..core import store as core_store
        try:
            table = core_store.Table.load(self.run_dir, table_id)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            self._print(f"Zuschauerstand fuer '{table_id}' nicht verfuegbar (kein Tisch gefunden).")
            return
        view = core_store.spectator_view(table)
        self._print(
            f"[Zuschauer] Tisch '{view['table_id']}' (leader={view['leader']}, "
            f"mitglieder={view['members']}, status={view['status']}):"
        )
        if not view["sl_log"]:
            # U4b (R3 Stage 2, 01_NACHZUG §U4b): ruhiger Spielzustand statt
            # Leerzeile ohne Orientierung -- benennt, WARUM leer ist und den
            # EINEN realen naechsten Schritt (als Mitglied ueber das Hauptmenue
            # [l] eine Runde spielen, sonst spaeter erneut schauen). Kein
            # Fehler, kein Traceback -- ein normaler, erwartbarer Zustand.
            self._print(
                "[Zuschauer] Noch kein oeffentlicher Verlauf an diesem Tisch -- es wurde noch "
                "keine Runde gespielt. Naechster Schritt: als Mitglied ueber das Hauptmenue "
                "[l] (lokale Runde) spielen, oder spaeter erneut hier hereinschauen."
            )
            return
        # U3b (R3 Stage 2, 01_NACHZUG §U3b, Evidenz B1b_stop_race_open_call):
        # der gemeinsame atomare Entscheid-Slot (`admission.
        # read_table_decision`, dieselbe durable Quelle wie T5300/T8721) ist
        # die Wahrheit darueber, ob dieser Abschnitt ENDGUELTIG verworfen
        # wurde -- EIN nach dem Stop noch eintreffender Modellcall kann
        # trotzdem einen weiteren `sl_log`-Eintrag erzeugen (die verworfene
        # Spaetantwort), der sonst hier als ganz normaler Spielinhalt
        # erschiene. Ein verworfener Abschnitt zeigt deshalb NIE den
        # rohen Verlauf, sondern NUR eine klar als technisch/verworfen
        # markierte Zeile -- die vier Zustaende (kontrolliert unterbrochen/
        # endgueltig verworfen/offener Restabschluss/erfolgreich gespeichert)
        # duerfen hier nicht vermischt werden.
        from ..core import admission as core_admission
        decision = core_admission.read_table_decision(self.run_dir, table_id)
        if isinstance(decision, dict) and decision.get("decision") == "stopped":
            self._print(
                "[Zuschauer][verworfen -- nach Stop eingetroffen, nicht Teil des Spiels] "
                "Dieser Abschnitt wurde kontrolliert gestoppt und ENDGUELTIG verworfen -- "
                "spaeter eingetroffene SL-Antworten sind kein gueltiger Spielinhalt mehr."
            )
            return
        for entry in view["sl_log"]:
            self._print(f"[Zuschauer][SL] {self._display_sanitize_sl(entry.get('content', ''))}")

    def _display_sanitize_sl(self, content: str) -> str:
        """U4a (R3 Stage 2, 01_NACHZUG §U4a, PLAYER-UX-REVIEW.md Zeile 52/83
        "SL-Dump zeigt Save-JSON + 'SECTION-ABSCHLUSS-BESTAETIGT' ... als
        normalen Spielinhalt"): NUR fuer die LIVE-BILDSCHIRMANZEIGE (die
        beiden Aufrufer unten) -- der an das Modell gehende History-Block
        (T ~8405 `history = [f"[SL] {e.get('content', '')}" for e in
        sl_log]`) UND jeder Export/State bleiben davon komplett unberuehrt,
        weil sie NIE durch diese Methode laufen (separate Codepfade).

        Erkennt NUR real vorhandene technische Bestandteile und ersetzt
        GENAU DIESE durch eine ruhige, NEUTRALE Zustandszeile -- normaler
        Erzaehltext bleibt unveraendert:
        - ein fenced v7-Save-JSON-Block, DIESELBE Erkennungsregel (Regex +
          `v == 7`-Pruefung) wie `domain.zeitriss.saves.
          extract_all_saves_raw` (kein zweiter, abweichender Parser) ->
          `[Technischer Speicherblock ausgeblendet]` (mehrere Bloecke,
          einer je Mitglied, werden zu EINER Zeile zusammengefasst, keine
          N-fache Wiederholung).
        - die Marker-Zeile `COMPLETION_MARKER` (ggf. mit `table_id=.../
          section_id=...`-Anhang, s. Evidenz B1b) ->
          `[Technischer Abschlussmarker ausgeblendet]`.

        R4 U4 (01_NACHZUG.md U4 Punkt 1/2, PLAYER-UX-REVIEW.md F4, 02_
        ABNAHME.md D "Erkannte Savekandidaten werden nicht allein wegen
        JSON-Form als gespeichert behauptet ... Dynamic-table-Negativfall:
        falscher Marker fuehrt zu keiner neuen sichtbaren Erfolgsaussage"):
        die beiden Ersatzzeilen behaupteten VORHER bereits Erfolg
        ("[Spielstand gespeichert]"/"[Abschnitt bestaetigt]") ALLEIN aus
        der erkannten FORM -- unabhaengig davon, ob die tatsaechliche
        fachliche Autoritaet (`_run_table_round`s `outcome.completion.
        success`, s. dort) diesen Block/Marker ueberhaupt angenommen hat.
        Ein falscher `table_id`/`section_id`-Marker am Dynamic-Table-
        Negativfall (s. `test_ux1_r7_dynamic_table_binding_2026_10_06.py`
        R6P01-NEGATIV) zeigte dadurch trotz abgelehntem Abschluss (Tisch
        bleibt `active`, `"Abschnitt abgeschlossen:"` erscheint NICHT) in
        DIESER Live-Anzeige bereits "[Abschnitt bestaetigt]" -- eine reine
        Formerkennung OHNE jede Bindung an die echte Entscheidung. Die
        Ersatzzeilen sind jetzt bewusst NEUTRAL (kein 'gespeichert'/
        'bestaetigt') -- die VERBINDLICHE Aussage ueber den eigenen
        Stand/Abschluss bleibt ausschliesslich die erfolgsgebundene
        persoenliche Abschlusskarte (`_print_section_completion_card`) bzw.
        der echte `"Abschnitt abgeschlossen:"`-Text, beide direkt aus
        `outcome.completion`, NIE aus dieser reinen Anzeigefilterung.

        Offener Befund (ehrlich, nicht behauptet geloest): ein konkretes
        Request-Roster-/Host-Stack-Rohformat innerhalb von `sl_log`-Content
        wurde in Code/Evidenz NICHT gefunden (nur die zwei oben genannten
        Artefakte sind belegt) -- diese Methode filtert bewusst NUR, was
        tatsaechlich nachweisbar ist, kein Raten an zusaetzlichen Mustern."""
        import re
        from ..domain.zeitriss.policy import COMPLETION_MARKER

        def _replace_save_block(m: "re.Match[str]") -> str:
            try:
                obj = json.loads(m.group(1))
            except (json.JSONDecodeError, ValueError):
                return m.group(0)
            if isinstance(obj, dict) and obj.get("v") == 7 and "characters" in obj:
                return "[Technischer Speicherblock ausgeblendet]"
            return m.group(0)

        sanitized = re.sub(r"```(?:json)?\s*(\{.*?\})\s*```", _replace_save_block, content, flags=re.DOTALL)
        sanitized = re.sub(
            rf"^{re.escape(COMPLETION_MARKER)}.*$", "[Technischer Abschlussmarker ausgeblendet]",
            sanitized, flags=re.MULTILINE,
        )
        sanitized = re.sub(
            r"(?:\[Technischer Speicherblock ausgeblendet\]\s*){2,}",
            "[Technischer Speicherblock ausgeblendet]\n", sanitized,
        )
        return sanitized.strip()

    def _cmd_table_zuschauer(self, args: list[str]) -> None:
        """O4/§2 (design.md §4): Read-only, NICHT host-gegatet (derselbe
        oeffentliche Lesezugriff wie `_cmd_table_status`/`roster`) -- zeigt
        den aktuellen Spektator-Stand eines ueber `table_admission` gebundenen
        Tisches, jederzeit abrufbar (nicht nur innerhalb eines laufenden
        Betreiber-Rundenaufrufs)."""
        if self.run_dir is None:
            self._print("Zuschauerstand erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        table_key = self._table_key_from_args(args, "'tisch-zuschauer <table_key>'")
        if table_key is None:
            return
        record = table_admission.load_record(self.run_dir, table_key)
        if record is None:
            self._print(f"Zuschauerstand nicht verfuegbar: kein Tisch-Record fuer '{table_key}'.")
            return
        section_id = record.get("section_id")
        if not section_id:
            self._print(f"Tisch '{table_key}' hat noch keinen gebundenen Spielabschnitt -- noch kein Verlauf.")
            return
        self._print_spectator_view(section_id)

    def _cmd_table_accept(self, args: list[str]) -> None:
        """HOST-ONLY (design.md §1 `accept_request`).

        R3-Nachzug (F1 §1, 02_NACHZUG.md §A, independent-r2-review.md F1):
        hat der Gast bei seiner Anfrage die eigene Figur/Fassung gebunden
        (`_cmd_table_request_join`, Sidecar unter `run_dir/
        table_guest_offers/`), uebernimmt der HOST sie JETZT -- NACH
        ausdruecklicher Annahme, hostseitig, unter der EIGENEN
        `states_dir` (`onboarding.ensure_participant_persona_state` +
        `core_store.publish_current_save`, dieselben Produktfunktionen wie
        jeder andere Import) -- damit `_resolve_member(guest_id)` beim
        spaeteren `tisch-start` die TATSAECHLICH angebotene Fassung findet,
        statt stillschweigend den eigenen aktiven Hostsave zu verwenden.
        Fehlt der Sidecar (alter/einfacher Weg ohne eigene Anfragefigur,
        z.B. geteiltes Terminal mit gemeinsamer Datenwurzel), bleibt das
        Verhalten UNVERAENDERT (kein Publish hier, Resolve laeuft wie
        bisher ueber die gemeinsame Wurzel). Fehlt dem Host dafuer
        `states_dir`/`schema_path`, wird VOR jeder Admission-Mutation
        abgelehnt (0 Writes) -- kein halb uebernommener Gast.

        R4-Nachzug (Briefing A Punkt 1, Generalbefund F1/F5 "Annahme
        umgeht Importvertrag"): die konkrete Uebernahme der mitgebrachten
        Figur laeuft jetzt NICHT mehr direkt in den harten
        `onboarding.complete_with_save`-Pfad, sondern durch dieselbe
        GETEILTE Entscheidungs-Op wie der reguläre `_cmd_import`
        (`_decide_participant_save_intake`, s. dort) -- Fremdzuordnung
        (`catalog.find_registration`), aktive Bindung/offener
        Abschlussauftrag UND ein bekannter, abweichender Stand werden
        jetzt VOR jedem Figur-Write geprueft; ein toleranter Restfehler
        (Cap-Ueberlauf) laeuft ueber `complete_with_save_best_effort`
        statt am harten `complete_with_save` zu scheitern.

        R4-Generalnachschaerfung (Briefing A Nachtrag "keine wirksame
        halbe Aufnahme"): eine geparkte Figurenuebernahme darf NIE zu
        einem bereits angenommenen Rostermitglied OHNE uebernommene Figur
        fuehren -- die Entscheidung (`_decide_participant_save_intake`,
        REIN LESEND) laeuft deshalb JETZT VOR `table_admission.
        accept_request` (die eigentliche Roster-Mutation). Bei `parked`
        wird `accept_request` GAR NICHT aufgerufen -- die Anfrage bleibt
        ehrlich OFFEN/pending (Gast NICHT im Roster, Sidecar bleibt
        erhalten, 0 Writes). Erst wenn die Figur tatsaechlich uebernehmbar
        ist (`register_new`/`noop_identical`/`adopt_incoming`/
        `keep_existing`), wird `accept_request` aufgerufen -- der
        eigentliche Figur-Write (`_write_participant_save_intake`) erfolgt
        dann ERST NACH dessen Erfolg. Der figurlose Fall (kein Sidecar/
        geteiltes Terminal) bleibt UNVERAENDERT: `accept_request` lief dort
        schon immer ohne jede Figurenbedingung.

        R5-Nachzug (Briefing A Punkt 3, Generalbefund F5 "bewusste
        Uebernahme am Host-Annahmeweg unerreichbar"): ein `parked`, fuer
        das `conflict_choice_available` True ist (bekannte Char-ID,
        abweichender Stand, Fall 3 aus `11 §5`), kehrt NICHT mehr sofort
        zurueck -- derselbe 'a'/'k'-Konfliktdialog wie `_cmd_import`
        (`_readline_with_controls`, s. dort) wird gezeigt. Steuerzeile/
        ungueltige Wahl verwirft NUR diesen Dialog (Anfrage bleibt OFFEN,
        0 Writes, kein Roster, Sidecar bleibt erhalten -- derselbe
        Rueckzugsweg wie `_cmd_import`s Konfliktdialog). 'a' entscheidet
        NEU mit `explicit_choice="adopt_incoming"` (aktive Kopie = die neu
        angebotene Fassung), 'k' mit `explicit_choice="keep_existing"`
        (B behaelt seine bereits registrierte Fassung) -- beide Male GENAU
        EINE neue Figur, NIE eine Summierung von XP/Geld/Items. Faellt die
        Neuentscheidung TROTZ Wahl erneut auf `parked` (z.B. zwischenzeitig
        entstandene aktive Bindung), bleibt die Anfrage unveraendert offen
        (kein Roster, kein Write) -- dieselbe geschuetzte Semantik wie bei
        Fremdzuordnung/Aktivbindung oben, keine zweite Importarchitektur.
        Die NICHT-waehlbaren `parked`-Gruende (Fremdzuordnung, aktive
        Bindung/offener Abschluss, Current nicht lesbar) fragen WEITERHIN
        nicht nach -- `conflict_choice_available` bleibt dort `False`.

        ZR-KERN-FEINSCHLIFF-K3 (02 §C): liegt ein Gastangebot vor, haelt
        `_final_deceased_hold` auf GENAU der angebotenen Figur
        (`guest_offer['chrononaut_id']`/`['save']`) VOR jeder weiteren
        Intake-/Konfliktentscheidung UND vor `accept_request`. Das
        schliesst die Konflikt-'keep_existing'-Umgehung (eine aeltere,
        noch lebende hostseitige Fassung derselben endgueltigen Figur
        behalten) ab, weil der Hold schon hier -- vor jeder
        Konfliktwahl -- greift, nicht erst danach."""
        self._require_host("Tisch-Anfrage annehmen (accept_request)")
        if self.run_dir is None:
            self._print("Anfrage annehmen erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        if len(args) < 2:
            self._print("Benutzung: 'tisch-annehmen <table_key> <guest_id>'.")
            return
        table_key, guest_id = args[0], args[1]
        guest_offer = _read_table_guest_offer(self.run_dir, table_key, guest_id)
        if guest_offer is None:
            # ZR-KERN-FEINSCHLIFF-K3-N1 (02 §A2): KEIN Sidecar (reine
            # ID-Anfrage/geteiltes Terminal) heisst NICHT automatisch "kein
            # Hold" -- eine inzwischen final gewordene EIGENE Current-Figur
            # des Gasts darf nicht stillschweigend (ueber den spaeteren
            # `_resolve_member` am gemeinsamen Current) aufgenommen werden.
            # Nur pruefbar mit konfigurierter Laufumgebung; `own is None`
            # (reine ID-Anfrage ohne eigene Figur, oder Betreiber ohne
            # eigene Figur) ist KEIN Hold -- kein pauschaler Personen-/
            # Hostrollen-Hold, Aufnahme bleibt moeglich.
            if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
                from ..core.persona_state import PersonaStateStore
                from ..core.store import load_current_save_or_raise, CurrentSaveUnavailableError
                ps_store = PersonaStateStore(schema_path=self.schema_path)
                # ZR-KERN-FEINSCHLIFF-K3-N2 (02 §N2-C): der strenge
                # `load_current_save_or_raise` unterscheidet 'echte Absenz'
                # (weiterhin `None`, KEIN Hold -- zulaessige reine ID-/
                # Betreiberfaelle bleiben zulaessig) von 'bekannte Fassung
                # gerade nicht lesbar' (`CurrentSaveUnavailableError`) --
                # die tolerante `load_current_save` liess Letzteres bisher
                # STILL bis `accept_request` durchfallen und schrieb den
                # Request ins Roster, obwohl die bekannte Autoritaet
                # ungeklaert war. `CurrentSaveUnavailableError` wird NICHT
                # zu "keine Figur" umgedeutet -- kontrollierter lokaler
                # Hold VOR jeder Schreibwirkung, kein stiller Fallback,
                # kein pauschaler Personen-Hold.
                try:
                    own = load_current_save_or_raise(self.run_dir, guest_id, ps_store, states_dir=self.states_dir)
                except CurrentSaveUnavailableError as e:
                    self._print(
                        f"Anfrage von '{guest_id}' nicht angenommen: bekannte eigene Fassung ist "
                        f"gerade nicht lesbar ({e}) -- kein Rosterschreiben bei ungeklaerter "
                        "Autoritaet; bitte erneut versuchen, sobald lesbar."
                    )
                    return
                if own is not None:
                    own_char_id = zeitriss_saves.block_char_id(own)
                    hold_reason = self._final_deceased_hold(own_char_id, own)
                    if hold_reason is not None:
                        self._print(f"Anfrage von '{guest_id}' nicht angenommen: {hold_reason}")
                        return
        if guest_offer is not None:
            hold_reason = self._final_deceased_hold(guest_offer["chrononaut_id"], guest_offer["save"])
            if hold_reason is not None:
                self._print(f"Anfrage von '{guest_id}' nicht angenommen: {hold_reason}")
                return
            # ZR-KERN-FEINSCHLIFF-K3-N1 (02 §A3): zusaetzlich die
            # AUTORITATIVE finale Fassung DERSELBEN angebotenen Figur halten
            # -- VOR jedem a/k-Konfliktdialog. Ohne diesen Check koennte ein
            # aelterer, noch lebender Sidecar-Save dieselbe (inzwischen
            # final gewordene) Figur ueber 'k' (bestehenden Stand behalten)
            # oder 'a' (neu uebernehmen) am obigen, reinen Sidecar-Hold
            # vorbei erneut aufgenommen/reaktiviert werden.
            offered_char = guest_offer["chrononaut_id"]
            authoritative = self._authoritative_final_save_for(guest_id, offered_char)
            if authoritative is not None:
                hold2 = self._final_deceased_hold(offered_char, authoritative)
                if hold2 is not None:
                    self._print(f"Anfrage von '{guest_id}' nicht angenommen: {hold2}")
                    return
        if guest_offer is not None and (self.states_dir is None or self.schema_path is None):
            self._print(
                f"Anfrage von '{guest_id}' nicht angenommen: die mitgebrachte eigene Figur "
                "erfordert eine konfigurierte Laufumgebung (states_dir/schema_path) -- kein "
                "halb uebernommener Gast."
            )
            return
        intake: ParticipantSaveIntakeOutcome | None = None
        if guest_offer is not None:
            # READ-ONLY Vorabpruefung der Figuren-Uebernahmefaehigkeit --
            # VOR jeder Roster-Mutation (s. Docstring oben). Noch KEIN
            # Write; `_decide_participant_save_intake` schreibt nichts.
            try:
                intake = _decide_participant_save_intake(
                    catalog_dir=self.catalog_dir, onboarding_dir=self.onboarding_dir, run_dir=self.run_dir,
                    participant_id=guest_id, raw_save_text=json.dumps(guest_offer["save"]),
                    states_dir=self.states_dir, schema_path=self.schema_path,
                )
            except import_export.MalformedImportError as e:
                self._print(
                    f"Anfrage von '{guest_id}' nicht angenommen: die mitgebrachte Figur ist "
                    f"strukturell ungueltig (kein Write): {e}"
                )
                return
            if intake.action == "parked" and not intake.conflict_choice_available:
                # NICHT-waehlbarer parked-Grund (Fremdzuordnung, aktive
                # Bindung/offener Abschluss, Current nicht lesbar) -- KEINE
                # Roster-Mutation, die Anfrage bleibt ehrlich offen/pending
                # (Gast NICHT angenommen), Sidecar bleibt erhalten
                # (retry-faehig, falls sich Sperre/Lage spaeter loest).
                # Keine angenommene halbe Besetzung.
                self._print(
                    f"Anfrage von '{guest_id}' nicht angenommen: eigene Figur NICHT uebernehmbar "
                    f"(geparkt, kein Write) -- Anfrage bleibt OFFEN, kein Rostermitglied ohne "
                    f"uebernommene Figur: {intake.reason}"
                )
                return
            if intake.action == "parked" and intake.conflict_choice_available:
                # Fall 3 (11 §5): bekannte Char-ID, abweichender Stand --
                # derselbe ausdruckliche 'a'/'k'-Konfliktdialog wie
                # `_cmd_import` (3303 ff.), hier an der Gast-Annahmegrenze.
                self._print(
                    f"Anfrage von '{guest_id}': bekannte Figur mit abweichendem Stand -- "
                    "ausdruecklich waehlen: 'a' neu angebotenen Stand uebernehmen, "
                    "'k' bisherigen (hostseitig registrierten) Stand behalten."
                )
                answer, control = self._readline_with_controls(
                    "Wahl [a/k]: ", context="Gastannahme-Konflikt (abweichende Fassung)",
                )
                if control in ("zurueck", "abbrechen", "pause"):
                    self._print(
                        f"Anfrage von '{guest_id}' nicht angenommen: Konfliktwahl lokal verarbeitet "
                        "-- Anfrage bleibt OFFEN (kein Write), keine Wahl getroffen."
                    )
                    return
                answer = answer.strip().lower()
                if answer == "a":
                    explicit_choice = "adopt_incoming"
                elif answer == "k":
                    explicit_choice = "keep_existing"
                else:
                    self._print(
                        f"Anfrage von '{guest_id}' nicht angenommen: keine gueltige Konfliktwahl "
                        "getroffen -- Anfrage bleibt OFFEN (kein Write)."
                    )
                    return
                try:
                    intake = _decide_participant_save_intake(
                        catalog_dir=self.catalog_dir, onboarding_dir=self.onboarding_dir, run_dir=self.run_dir,
                        participant_id=guest_id, raw_save_text=json.dumps(guest_offer["save"]),
                        states_dir=self.states_dir, schema_path=self.schema_path,
                        explicit_choice=explicit_choice,
                    )
                except import_export.MalformedImportError as e:
                    self._print(
                        f"Anfrage von '{guest_id}' nicht angenommen: die mitgebrachte Figur ist "
                        f"strukturell ungueltig (kein Write): {e}"
                    )
                    return
                if intake.action == "parked":
                    # Verteidigend (z.B. zwischenzeitlich entstandene
                    # aktive Bindung) -- die Wahl loest den Konflikt NICHT,
                    # Anfrage bleibt unveraendert offen, 0 Writes.
                    self._print(
                        f"Anfrage von '{guest_id}' nicht angenommen: eigene Figur trotz Konfliktwahl "
                        f"NICHT uebernehmbar (geparkt, kein Write) -- Anfrage bleibt OFFEN: {intake.reason}"
                    )
                    return
        # ZR-KERN-FEINSCHLIFF-K3-N1 (02 §A4): Schlussguard auf den
        # RESULTIERENDEN `intake.block` (nach evtl. a/k-Konfliktwahl),
        # unmittelbar VOR der eigentlichen Roster-Mutation. Faengt u.a.
        # `keep_existing`, dessen `intake.block` die BESTEHENDE (nicht die
        # eingehende) Fassung ist -- eine zwischenzeitlich final gewordene
        # bestehende Fassung darf trotz Konfliktwahl nicht aufgenommen
        # werden.
        if intake is not None and intake.block is not None and intake.char_id is not None:
            resulting_hold = self._final_deceased_hold(intake.char_id, intake.block)
            if resulting_hold is not None:
                self._print(f"Anfrage von '{guest_id}' nicht angenommen: {resulting_hold}")
                return
        # Nur bei neuer Publikation, noch vor der Roster-Aenderung.
        if intake is not None and intake.action != "noop_identical":
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            try:
                core_store.preflight_current_save(
                    self.run_dir, guest_id, intake.block, ps_store, self.states_dir,
                )
            except core_store.CurrentSaveConflictError:
                self._print(
                    f"Anfrage von '{guest_id}' nicht angenommen: Speicherziel nicht verfuegbar. "
                    "Anfrage bleibt OFFEN."
                )
                return
        try:
            record = table_admission.accept_request(
                self.run_dir, table_key=table_key, host_id=self.participant_id, guest_id=guest_id,
            )
        except table_admission.TableAdmissionError as e:
            self._print(f"Anfrage von '{guest_id}' nicht angenommen: {e}")
            return
        if guest_offer is not None:
            # "Der Host fuehrt die erlaubten Vorgaenge an seinen EIGENEN
            # Wurzeln aus" (02_NACHZUG.md §A): die konkreten Gastbytes
            # landen (bei Erfolg) hostseitig unter `self.onboarding_dir`/
            # `self.catalog_dir`/`self.states_dir` (NICHT unter der
            # PRIVATEN Wurzel des Gasts) -- `_resolve_member(guest_id)`,
            # das spaetere `_cmd_table_start` fuer jedes Rostermitglied
            # gegen GENAU diese Hostwurzeln aufruft, braucht zuerst einen
            # Onboarding-Eintrag (`onboarding.peek`-Gate), sonst bliebe
            # der Gast trotz veroeffentlichtem Current unresolvierbar.
            assert intake is not None  # oben bereits getroffen, 'parked' hat schon via return verlassen.
            if intake.action == "noop_identical":
                # R6 B (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R6, 01_NACHZUG.md
                # §B, STOP-EVIDENCE.md §3): `noop_identical` heisst nur, dass der
                # autoritative Save bereits identisch im GEMEINSAMEN Current
                # steht. Im echten Launcher sind Gast- und Host-Onboarding/
                # Katalog aber getrennt (scripts/mmo_sim.py) -- bei einem
                # normalen Erstimport VOR der ersten Admission hat der Gast den
                # Current veroeffentlicht, die fuer `_resolve_member`/Tischstart
                # noetige HOST-Projektion (Host-Onboarding-Slot + Host-Katalog)
                # fehlt aber noch. `_resolve_member` kehrt dann sofort mit `None`
                # zurueck und der normale Tischstart scheitert.
                #
                # Diese fehlende Hostprojektion GENAU DANN herstellen, wenn sie
                # fehlt -- ueber DENSELBEN kanonischen Write-Weg wie
                # `register_new` (`_write_participant_save_intake`: Katalog +
                # Host-Onboarding), aber OHNE `publish_current_save`: der Current
                # ist bereits identisch vorhanden, es entsteht KEINE zweite
                # Version und KEIN zweiter Fortschritt. Ist die Hostaufnahme
                # schon vollstaendig (echter A20-Identisch-Retry), bleibt es beim
                # bisherigen reinen No-op. Fremde Registrierungen, aktive
                # Bindungen und Konfliktwahlen sind bereits oben
                # (`_decide_participant_save_intake`) geschuetzt.
                host_projection = onboarding.peek(self.onboarding_dir, guest_id)
                if host_projection is None or host_projection.final_save is None:
                    _write_participant_save_intake(
                        intake, catalog_dir=self.catalog_dir, onboarding_dir=self.onboarding_dir,
                        participant_id=guest_id, harvest_validator=ZeitrissImportValidator(),
                    )
                    _clear_table_guest_offer(self.run_dir, table_key, guest_id)
                    self._print(
                        f"'{guest_id}' an Tisch '{table_key}' aufgenommen (roster: {record['roster']}) -- "
                        f"eigene Figur bereits identisch im gemeinsamen Spielstand; fehlende "
                        f"Hostaufnahme (Onboarding/Katalog) vervollstaendigt, KEINE zweite Version/"
                        f"kein zweiter Fortschritt: {intake.reason}"
                    )
                    return
                # A20-Analogon: identischer Retry bei bereits vollstaendiger
                # Hostaufnahme loest KEINEN zweiten Fortschritt aus -- der Sidecar
                # gilt trotzdem als abgearbeitet (derselbe Stand liegt bereits
                # hostseitig vor), also wie beim Erfolgsfall geloescht.
                _clear_table_guest_offer(self.run_dir, table_key, guest_id)
                self._print(
                    f"'{guest_id}' an Tisch '{table_key}' aufgenommen (roster: {record['roster']}) -- "
                    f"eigene Figur bereits identisch hinterlegt, kein zweiter Fortschritt: {intake.reason}"
                )
                return
            # register_new/adopt_incoming/keep_existing: der Figur-Write
            # (bei `keep_existing` ein No-op, s. `_write_participant_
            # save_intake`) erfolgt ERST JETZT, NACH dem erfolgreichen
            # Roster-Accept oben (keine Schreibwirkung ohne wirksame
            # Annahme).
            _write_participant_save_intake(
                intake, catalog_dir=self.catalog_dir, onboarding_dir=self.onboarding_dir,
                participant_id=guest_id, harvest_validator=ZeitrissImportValidator(),
            )
            # Dieselben Publikationsschritte wie zuvor
            # (`onboarding.ensure_participant_persona_state` +
            # `core_store.publish_current_save`), nur jetzt NACH der
            # geteilten Entscheidungs-+Schreib-Op statt direkt am harten
            # Pfad. Fuer `keep_existing` ist `intake.block` die bestehende
            # (nicht die eingehende) Fassung -- B veroeffentlicht so
            # weiterhin bewusst seinen eigenen Stand als aktiv.
            onboarding.ensure_participant_persona_state(
                ps_store, self.states_dir, guest_id, intake.char_id, intake.block,
            )
            core_store.publish_current_save(self.run_dir, guest_id, intake.block, ps_store, self.states_dir)
            _clear_table_guest_offer(self.run_dir, table_key, guest_id)
            if intake.action == "adopt_incoming":
                outcome_note = "ausdruecklich uebernommen (bewusste Konfliktwahl: neuer Stand)"
            elif intake.action == "keep_existing":
                outcome_note = "bisheriger hostseitig registrierter Stand bewusst behalten (Konfliktwahl)"
            else:
                outcome_note = "hostseitig uebernommen"
            self._print(
                f"'{guest_id}' an Tisch '{table_key}' aufgenommen (roster: {record['roster']}) -- "
                f"eigene Figur '{intake.char_id}' {outcome_note}."
            )
            return
        self._print(f"'{guest_id}' an Tisch '{table_key}' aufgenommen (roster: {record['roster']}).")

    def _cmd_table_reject(self, args: list[str]) -> None:
        """HOST-ONLY (design.md §1 `reject_request`)."""
        self._require_host("Tisch-Anfrage ablehnen (reject_request)")
        if self.run_dir is None:
            self._print("Anfrage ablehnen erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        if len(args) < 2:
            self._print("Benutzung: 'tisch-ablehnen <table_key> <guest_id>'.")
            return
        table_key, guest_id = args[0], args[1]
        try:
            record = table_admission.reject_request(
                self.run_dir, table_key=table_key, host_id=self.participant_id, guest_id=guest_id,
            )
        except table_admission.TableAdmissionError as e:
            self._print(f"Anfrage von '{guest_id}' nicht abgelehnt: {e}")
            return
        self._print(f"Anfrage von '{guest_id}' an Tisch '{table_key}' abgelehnt (offene Anfragen: {record['requests']}).")

    def _cmd_table_remove(self, args: list[str]) -> None:
        """HOST-ONLY (design.md §1 `remove_member`)."""
        self._require_host("Tischmitglied entfernen (remove_member)")
        if self.run_dir is None:
            self._print("Mitglied entfernen erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        if len(args) < 2:
            self._print("Benutzung: 'tisch-entfernen <table_key> <guest_id>'.")
            return
        table_key, guest_id = args[0], args[1]
        try:
            record = table_admission.remove_member(
                self.run_dir, table_key=table_key, host_id=self.participant_id, guest_id=guest_id,
            )
        except table_admission.TableAdmissionError as e:
            self._print(f"'{guest_id}' nicht entfernt: {e}")
            return
        self._print(f"'{guest_id}' aus Tisch '{table_key}' entfernt (verbleibendes roster: {record['roster']}).")
        explanation = self._table_pause_explanation(table_key, record)
        if explanation:
            self._print(explanation)

    def _cmd_table_start(self, args: list[str]) -> None:
        """HOST-ONLY (design.md §1 `start_table`): friert roster/requests
        ein, danach UNVERAENDERTER Spielpfad (`core_store.
        create_table_from_offer_log` + `app_service.run_play_session`,
        hier via `_cmd_local_round` -- derselbe einzige Aufrufpunkt, s.
        dessen Docstring). Der eingefrorene roster MINUS Host wird als
        `guest_tokens` (reine Teilnehmer-IDs, keine `persona:`-Praefixe --
        ein table_admission-Gast ist in diesem Strang immer ein Mensch,
        dessen Figur per Export/Import gereist ist, nie eine KI-Persona)
        an den bestehenden Mehrmenschen-Weg uebergeben; JEDER Gast
        bestaetigt seinen Beitritt weiterhin ueber die dort bereits
        bestehende, UNVERAENDERTE explizite Ja/Nein-Eingabe (02 §4/A24:
        'Lokale menschliche Zustimmung wird ausdruecklich eingegeben') --
        `accept_request` oben ist die Host-/Admissionsautoritaet VOR dem
        Tischstart, keine Ersatzzusage fuer die tatsaechliche Tischrunde.

        R2-Nachzug (F2 §1, F3 §1, independent-r1-review.md F2/F3): zwei
        enge Ergaenzungen gegenueber R1:
        - `guest_tokens` behandelt ein Rostermitglied NUR NOCH dann als
          Mensch-Token, wenn es NICHT in `self._known_ai_overview()`
          (eigener bestaetigter Hostpersona-Bestand) steht -- eine EIGENE
          bestaetigte Persona bekommt das `persona:`-Praefix und wird von
          `_run_table_round` tatsaechlich ALS Persona (persona_driver_
          factory) getrieben, statt pauschal jede Teilnehmer-ID zum
          Menschen zu erklaeren.
        - die von `_cmd_local_round` real zurueckgegebene Abschnitts-
          kennung wird in den Admission-Record zurueckgebunden
          (`table_admission.bind_section`); ist der zugehoerige Store-
          Tisch danach tatsaechlich `status=="closed"`, schliesst
          `table_admission.close_table` auch den Admission-Record --
          ein erneuter `tisch-start` auf DIESELBE `table_key` trifft
          danach ehrlich auf 'geschlossen' statt blind denselben
          `state="started"` weiterzutragen (s. `start_table`-Idempotenz-
          Luecke, independent-r1-review.md F2 Abs. 1)."""
        self._require_host("Tisch starten (start_table)")
        if self.run_dir is None:
            self._print("Tischstart erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        table_key = self._table_key_from_args(args, "'tisch-start <table_key>'")
        if table_key is None:
            return
        # R3-Nachzug (F2 §1/§2, independent-r2-review.md F2): VOR jedem
        # Zustandsuebergang die bereits gebundene Abschnittsidentitaet
        # abgleichen (Reconcile) -- dieselbe Startoperation darf NIE einen
        # stillen Folgeabschnitt ('__2') erzeugen, nur weil der normale
        # Fortsetzenweg (`_cmd_menu_fortsetzen`->`_resume_bound_table`) den
        # echten Abschluss bereits erreicht, die Admission das aber nie
        # nachgefuehrt hatte. Nur fuer den TATSAECHLICHEN Host dieses
        # Records relevant -- ein Fremdaufruf faellt unveraendert auf den
        # bestehenden `start_table`-Pfad zurueck, der ihn ueber
        # `HostAuthorityError` ablehnt.
        existing_record = table_admission.load_record(self.run_dir, table_key)
        if existing_record is not None and existing_record.get("host_id") == self.participant_id:
            bound_section_id = existing_record.get("section_id")
            if bound_section_id:
                from ..core import store as core_store
                try:
                    bound_section = core_store.Table.load(self.run_dir, bound_section_id)
                except (OSError, ValueError, KeyError, json.JSONDecodeError):
                    bound_section = None
                if bound_section is not None and bound_section.status == "closed":
                    # Echter Abschluss ODER ein dauerhafter Betreiber-Stop
                    # (`_finalize_genuine_table_abort`) setzen BEIDE
                    # `status="closed"` -- Admission ehrlich nachfuehren
                    # statt blind idempotent weiterzulaufen; KEIN neuer
                    # Abschnitt, KEIN '__2'.
                    table_admission.close_table(
                        self.run_dir, table_key=table_key, host_id=self.participant_id,
                    )
                    # R4 U3 (01_NACHZUG.md U3 Punkt 5, PLAYER-UX-REVIEW.md F3
                    # "sagt weiterhin 'bereits abgeschlossen', ohne den
                    # dauerhaften Verwurf-Entscheid zu lesen"): denselben
                    # bereits bestehenden gemeinsamen Entscheid-Slot lesen
                    # wie der Outcome-Zweig in `_run_table_round` -- ein
                    # ENDGUELTIG VERWORFENER Abschnitt (`decided=="stopped"`)
                    # darf diesen Retry NICHT als Erfolg ("bereits
                    # abgeschlossen") einordnen. Reine Lesefunktion, kein
                    # neuer Entscheid, keine Rueckbuchung.
                    from ..core import admission as core_admission
                    decision = core_admission.read_table_decision(self.run_dir, bound_section_id)
                    decided = decision.get("decision") if isinstance(decision, dict) else None
                    if decided == "stopped":
                        self._print(
                            f"Tischstart abgelehnt: Tisch '{table_key}' ist geschlossen -- Abschnitt "
                            f"'{bound_section_id}' wurde per Betreiber-Stop ENDGUELTIG VERWORFEN (KEIN "
                            "Erfolg, kein Fortsetzen moeglich) -- neues Angebot noetig."
                        )
                    else:
                        self._print(
                            f"Tischstart abgelehnt: Tisch '{table_key}' ist geschlossen "
                            f"(Abschnitt '{bound_section_id}' bereits abgeschlossen) -- neues Angebot "
                            "noetig."
                        )
                    return
                if bound_section is not None and existing_record.get("state") == table_admission.STATE_STARTED:
                    # Noch real offen/aktiv: derselbe gebundene Abschnitt
                    # wird ueber den BESTEHENDEN Fortsetzen-/Recoveryweg
                    # fortgesetzt (`_resume_bound_table`, dieselbe Methode
                    # wie der normale 'Fortsetzen'-Menueweg) -- kein
                    # frischer `_cmd_local_round`-Aufruf, kein zweiter
                    # Spielkern, keine erneute Einladung/Zustimmung fuer
                    # eine bereits real zugesagte Besetzung.
                    self._print(
                        f"Tisch '{table_key}': bereits gebundener Abschnitt '{bound_section_id}' ist "
                        "noch offen -- wird ueber den bestehenden Fortsetzen-/Recoveryweg fortgesetzt "
                        "(kein neuer Abschnitt, dieselbe Besetzung)."
                    )
                    self._resume_bound_table(bound_section)
                    return
        # ZR-KERN-FEINSCHLIFF-K3 (02 §C): ein frischer Start friert ueber
        # `start_table` sofort roster/requests ein (reale Wirkung) -- die
        # bestehende Wiederoeffnung nach gescheitertem Start (R3-Nachzug
        # oben/`reopen_table` weiter unten) ist dafuer KEIN Ersatz. Vor
        # dieser Wirkung werden deshalb die wirklich spielenden Mitglieder
        # des aktuellen Rosters (JEDES davon, nicht nur der Leader) gegen
        # `_final_deceased_hold` gehalten -- derselbe Vertrag wie im
        # spaeteren `_cmd_local_round`/`_resume_bound_table`, nur schon VOR
        # `start_table`, damit kein Tisch mit einer endgueltig
        # abgeschlossenen Figur ueberhaupt erst eingefroren wird.
        if existing_record is not None:
            for member_pid in existing_record.get("roster", []):
                try:
                    resolved_member = self._resolve_member(member_pid)
                except _ActiveSaveUnresolved:
                    self._print(
                        f"Tischstart abgelehnt: der aktuell veroeffentlichte Spielstand von "
                        f"'{member_pid}' ist gerade nicht lesbar -- kein Spielstart, bis die "
                        "tatsaechliche Autoritaet geklaert ist."
                    )
                    return
                if resolved_member is None:
                    continue
                member_active_save, member_chrono_id = resolved_member
                hold_reason = self._final_deceased_hold(member_chrono_id, member_active_save)
                if hold_reason is not None:
                    self._print(f"Tischstart abgelehnt: {hold_reason}")
                    return
        try:
            record = table_admission.start_table(self.run_dir, table_key=table_key, host_id=self.participant_id)
        except table_admission.TableAdmissionError as e:
            self._print(f"Tischstart abgelehnt: {e}")
            return
        own_personas = {pk for pk, _label in self._known_ai_overview()}
        guest_tokens = [
            (f"persona:{member}" if member in own_personas else member)
            for member in record["roster"] if member != record["host_id"]
        ]
        # R2-Nachzug F1 (ZR-BETREIBER-GASTERSCHAFFUNG, 2026-11-04,
        # GENERAL-REVIEW.md B1): der NORMALE Angebots-/Annahme-/Startweg
        # muss AUCH einen Betreiber OHNE eigene Figur tragen. Bisher wurde
        # der Host hier IMMER zum Leader (`_cmd_local_round`s Default
        # `leader_id = ... else self.participant_id`), der dann mangels
        # eigener Figur beim Resolve scheiterte (tui.py `_resolve_member`
        # weiter unten in `_cmd_local_round`). Erkennung rein LESEND
        # (`_resolve_member`, dieselbe Autoritaet wie jeder andere Resolve)
        # -- hat der Betreiber eine EIGENE abgeschlossene Figur, bleibt der
        # BESTEHENDE mitspielende Hostweg (test_full_a_to_b_to_a_table_
        # journey) bytegleich UNVERAENDERT: `force_operator_mode` bleibt
        # `False`, der Host wird wie bisher Leader. Fehlt sie, kommt der
        # spielende Leader aus dem TATSAECHLICH angenommenen Roster
        # (Mensch ODER eigene Persona, KEIN Zwang zu 'lead:persona:' mehr
        # -- 02_NACHZUG F1 §2); der Betreiber bleibt dabei strukturell
        # ausserhalb von `tokens`/`members`/`chrononaut_ids` (O1, erhalten).
        round_tokens = guest_tokens
        round_initial_focus = self.participant_id
        force_operator_mode = False
        operator_leader_id: str | None = None
        # R2-Nachzug F1: `own_figure is None` ist die einzige neue
        # Abzweigung. Ein ungelesener/ambiger aktueller Save
        # (`_ActiveSaveUnresolved`) ODER ein vorhandener eigener
        # Spielstand (`own_figure` ein Tupel) faellt UNVERAENDERT auf den
        # BESTEHENDEN Weg zurueck (Host wird wie bisher Leader; der
        # bestehende `_resolve_member(leader_id)`-Fehlerpfad weiter unten
        # in `_cmd_local_round` greift danach exakt wie vor diesem
        # Nachzug) -- kein zweiter Fehlertext fuer bereits bestehende
        # Fehlerfaelle (s. `test_r3_f2_resume_admission_reconcile.py::
        # test_f2_started_but_never_bound_start_stays_serviceable`, wo der
        # Host ohne Figur UND ohne Gast ganz bewusst den BESTEHENDEN
        # "Laufumgebung fehlt"/"bleibt offen"-Pfad treffen muss).
        try:
            own_figure = self._resolve_member(self.participant_id)
        except _ActiveSaveUnresolved:
            own_figure = "unresolved"
        if own_figure is None and guest_tokens:
            force_operator_mode = True
            leader_token = guest_tokens[0]
            rest_tokens = guest_tokens[1:]
            if leader_token.startswith("persona:"):
                # Erste angenommene Rostermitglied ist eine eigene Persona
                # -- reuse des bestehenden 'lead:persona:<id>'-Wegs (echte
                # Leader-Zusage ueber denselben Einladungs-/Gate-Vertrag).
                round_tokens = [f"lead:persona:{leader_token.split(':', 1)[1]}", *rest_tokens]
            else:
                # Erstes angenommenes Rostermitglied ist ein Mensch -- wird
                # OHNE Persona-Pflicht direkt zum spielenden Leader.
                operator_leader_id = leader_token
                round_tokens = rest_tokens
                round_initial_focus = leader_token
        self._print(
            f"Tisch '{table_key}' gestartet (eingefrorenes roster: {record['roster']}) -- "
            "Uebergabe an den Spielpfad."
        )
        # O2: die aktive `table_key` fuer die FRUEHE Abschnittsbindung in
        # `_cmd_local_round` bereitstellen (vor dem ersten blockierenden
        # Play-Request), dann nach der Runde IMMER zuruecksetzen.
        self._pending_table_key = table_key
        try:
            section_id = self._cmd_local_round(
                round_tokens, guided=True, initial_focus=round_initial_focus,
                force_operator_mode=force_operator_mode, operator_leader_id=operator_leader_id,
            )
        except EndOfInput:
            self._pending_table_key = None
            # R2-Nachzug (F2 §1): eine kontrollierte Pause MITTEN im ersten
            # Zug darf die bereits reale Abschnittsbindung nicht verloren
            # gehen lassen -- `_pending_section_id` (gesetzt in
            # `_cmd_local_round`, s. dortiger Kommentar) trägt sie trotz der
            # Exception nach aussen. Die Pause selbst bleibt UNVERAENDERT
            # (re-raise), `run()`s zentraler Fangpunkt zeigt dieselbe
            # bestehende Meldung wie bisher.
            pending = self._pending_section_id
            self._pending_section_id = None
            if pending is not None:
                table_admission.bind_section(
                    self.run_dir, table_key=table_key, host_id=self.participant_id, section_id=pending,
                )
            raise
        self._pending_table_key = None
        if section_id is None:
            # R3-Nachzug (F2 §3, independent-r2-review.md F2 Abs. "zusaetzlich
            # wird 'started' bereits vor ... Pruefung gesetzt"): ein
            # gescheiterter Start (fehlende Laufumgebung/Figur/Zustimmung,
            # Groessenpolitik-Ablehnung -- JEDER fruehe `return` in
            # `_cmd_local_round` VOR `create_table_from_offer_log`) darf
            # KEINE eingefrorene 'gestartet'-Sackgasse hinterlassen.
            # `reopen_table` selbst verweigert den Rueckbau, falls doch
            # schon eine `section_id` gebunden wurde (reale Teilnahme statt
            # gescheitertem Start) -- dann bewusst NICHTS tun (idempotent
            # unveraendert, kein Fehlertext fuer den Host).
            try:
                table_admission.reopen_table(self.run_dir, table_key=table_key, host_id=self.participant_id)
                self._print(
                    f"Tischstart nicht zustande gekommen: Tisch '{table_key}' bleibt offen (kein "
                    "eingefrorener Zustand, erneuter 'tisch-start' moeglich)."
                )
            except table_admission.TableAdmissionError:
                pass
            return
        table_admission.bind_section(
            self.run_dir, table_key=table_key, host_id=self.participant_id, section_id=section_id,
        )
        from ..core import store as core_store
        try:
            section = core_store.Table.load(self.run_dir, section_id)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return
        if section.status == "closed":
            table_admission.close_table(self.run_dir, table_key=table_key, host_id=self.participant_id)
            # U3b (R3 Stage 2, 01_NACHZUG §U3b): `section.status == "closed"`
            # wird AUCH von `_finalize_genuine_table_abort` gesetzt (s.
            # dortiger Docstring) -- "closed" alleine unterscheidet NICHT
            # zwischen echtem Erfolg und endgueltigem Verwurf. Dieselbe
            # durable Quelle wie T5300/T8721 (`admission.
            # read_table_decision`) entscheidet, welche Meldung ehrlich ist.
            from ..core import admission as core_admission
            decision = core_admission.read_table_decision(self.run_dir, section_id)
            if isinstance(decision, dict) and decision.get("decision") == "stopped":
                self._print(
                    f"Tisch '{table_key}': Abschnitt '{section_id}' kontrolliert gestoppt "
                    "(nicht abgeschlossen), Admission geschlossen."
                )
            else:
                self._print(f"Tisch '{table_key}': Abschnitt '{section_id}' abgeschlossen -- Admission geschlossen.")

    def _own_table_status_lines(self) -> list[str]:
        """Briefing (Stage 5 TUI-Wiring): 'Statuskopf zeigt Modus +
        roster/requests'. Reine Lesefunktion -- scannt `run_dir/
        table_admission/*.json` (dieselbe Ablage wie `table_admission.
        _records_dir`, kein neuer Store) nach Tischen, an denen
        `self.participant_id` als Host ODER als Gast (roster/requests)
        beteiligt ist. Dieselbe Information wie 'tisch-status
        <table_key>', hier automatisch fuer JEDEN eigenen Tisch statt
        eines manuell benannten -- keine neue Autoritaet, nur Anzeige."""
        if self.run_dir is None:
            return []
        admission_dir = Path(self.run_dir) / "table_admission"
        if not admission_dir.is_dir():
            return []
        lines: list[str] = []
        for path in sorted(admission_dir.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            pid = self.participant_id
            is_host = pid == record.get("host_id")
            if not (is_host or pid in record.get("roster", []) or pid in record.get("requests", [])):
                continue
            role = "Host" if is_host else "Gast"
            lines.append(
                f"  Tisch '{record.get('table_key')}' ({role}, state={record.get('state')}): "
                f"roster={record.get('roster')} requests={record.get('requests')}"
            )
        return lines

    def _local_round_list_humans(self) -> list[tuple[str, str]]:
        """Liest die VORHANDENE `ParticipantRegistry`-Dateiablage direkt
        (keine zweite Speicherwelt, kein neuer Store) und liefert alle
        bereits registrierten menschlichen Teilnehmer sichtbar als
        (participant_id, display_name)."""
        registry_dir = self._local_round_registry_dir()
        out: list[tuple[str, str]] = []
        if registry_dir.exists():
            for p in sorted(registry_dir.glob("participant__*.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if data.get("kind") == "human":
                    out.append((data["participant_id"], data.get("display_name", data["participant_id"])))
        return out

    def _local_round_select_humans(self, current: list[str] | None = None) -> list[str] | None:
        """A24 R2 (11 §8 'mehrere Menschen an diesem Geraet'): vorhandene
        lokale menschliche Teilnehmer sichtbar auswaehlen ODER nach
        bewusster Eingabe ueber die vorhandene Registry neu registrieren.
        Liefert `None` bei Abbruch/EOF (klarer Rueckweg, keine Aenderung).

        R4 U1-Teil-B: `/zurueck` wirft `_SetupStepBack` (eine Stufe zurueck
        im Aufrufer `_cmd_local_round_setup`, statt den gesamten Aufbau zu
        beenden); eine ungueltige Nummer in der kommagetrennten Liste bleibt
        jetzt in diesem Schritt (erneute Abfrage derselben Zeile) statt die
        Einrichtung abzubrechen -- '01_NACHZUG.md' U1 Punkt 4/5.

        R4 U2 (01_NACHZUG.md U2 Punkt 1, PLAYER-UX-REVIEW.md F2 "zeigt beim
        Auswaehlen weder den zugehoerigen lesbaren Chrononauten noch
        aktuellen Stand"): jede Zeile nennt zusaetzlich (additiv, als
        Suffix NACH der bestehenden ID/Namens-Klammer -- die davor
        geschuetzten exakten Teilstring-Pruefungen bleiben dadurch gueltig)
        die bereits bestaetigte Figur dieses Menschen (`_resolve_member`,
        dieselbe reine Lesefunktion wie `_local_round_show_summary`) bzw.
        ehrlich 'noch keine Figur'/'Stand gerade nicht lesbar'. 0 neue
        Writes/Modellaufrufe.

        R5 FIX4 (01_NACHZUG.md Arbeitsblock 2 Punkt 3, UX §kleine Reste
        "Fruehere Menschen-/KI-Auswahl wird beim Zuruecklaufen nicht
        sichtbar als aktuelle Auswahl wieder angeboten"): neuer optionaler
        `current` (Default `None` -> bytegleiches Verhalten fuer JEDEN
        bestehenden Aufrufer ohne dieses Argument). Nur `_cmd_local_round_
        setup` uebergibt hier beim erneuten Eintritt in diesen Schritt
        (nach '/zurueck' aus `STEP_FIGURES`) die beim letzten Durchlauf
        TATSAECHLICH bestaetigte `human_ids`-Liste. Ist das eine ECHTE
        vorherige Auswahl (mehr als nur `self.participant_id` -- der reine
        Default-Fall ohne vorherige Eingabe bleibt UNVERAENDERT: leere neue
        Eingabe bedeutet dort weiterhin 'nur du', wie bisher), wird sie
        sichtbar wieder angezeigt UND eine leere neue Eingabe behaelt sie
        bewusst (statt sie stillschweigend auf 'nur du' zurueckzusetzen) --
        eine BEWUSST eingegebene neue Liste (auch eine andere, kuerzere)
        ersetzt sie weiterhin unveraendert vollstaendig."""
        from ..registry.participants import ParticipantRegistry

        has_prior_selection = current is not None and current != [self.participant_id]
        if has_prior_selection:
            self._print(
                "Aktuelle Auswahl (bleibt erhalten, bis bewusst geaendert): "
                + ", ".join(current)
            )

        def _figure_suffix(pid: str) -> str:
            # R5 FIX4 (01_NACHZUG.md Arbeitsblock 2 Punkt 2, UX §kleine
            # Reste "Mensch zeigt als Figur nur chrono_id"): zeigt
            # zusaetzlich (additiv NACH der bisherigen `chrono_id` -- der
            # davor geschuetzte exakte `resolved[1]`-Teilstring bleibt
            # dadurch unveraendert auffindbar) den lesbaren Namen aus
            # GENAU demselben bereits aufgeloesten `active_save` (kein
            # zweiter Lesezugriff, keine neue Autoritaet) -- macht Zuordnung
            # + vorhandenen Stand erkennbar, ohne die Chrono-ID-Pruefung
            # irgendeines bestehenden Tests zu veraendern.
            try:
                resolved = self._resolve_member(pid)
            except _ActiveSaveUnresolved:
                return "Stand gerade nicht lesbar"
            if resolved is None:
                return "noch keine Figur"
            active_save, chrono_id = resolved
            chars = active_save.get("characters") if isinstance(active_save, dict) else None
            char0 = chars[0] if isinstance(chars, list) and chars and isinstance(chars[0], dict) else {}
            name = char0.get("name")
            return f"{chrono_id} ({name})" if name else chrono_id

        known = self._local_round_list_humans()
        self._print("Vorhandene lokale Teilnehmer:")
        # R7 (T-Befund 2/4, UX02/03, Korrekturzyklus 1) -- GEPRUEFT, NICHT
        # UMGESETZT: ein Versuch, hier bei registriertem Anzeigenamen den
        # Namen VOR der ID zu zeigen, wurde wieder entfernt -- mehrere
        # Funktionen in `test_a24_local_two_humans_2026_10_01.py` pruefen
        # diese Zeile exakt mit der rohen ID an erster Stelle (abhaengig
        # vom jeweiligen Testszenario registriert/unregistriert), ein
        # einzelner Fix haette einen Teil dieser real-subprocess-Szenarien
        # bestehen lassen und einen anderen (`test_a24_guided_setup_g_path_
        # human_leader_with_handoff`) brechen. Bleibt ehrlich dokumentierter
        # Blocker (s. WORKER2-REPORT.md) statt einer riskanten Breitenaenderung
        # an einer grossen, bereits bestehenden Testdatei ausserhalb des
        # verfuegbaren Zeit-/Risikobudgets dieses Korrekturzyklus.
        self._print(
            f"  [0] {self.participant_id} (du, aufrufender Teilnehmer) -- Figur: "
            f"{_figure_suffix(self.participant_id)}"
        )
        others = [(pid, name) for pid, name in known if pid != self.participant_id]
        for idx, (pid, name) in enumerate(others, start=1):
            self._print(f"  [{idx}] {pid} ({name}) -- Figur: {_figure_suffix(pid)}")
        # G02 (02 §C "Wesentliche Unterdialoge duerfen den zentralen Helper
        # nicht umgehen"): `_readline_with_controls` statt rohem `_readline`
        # -- '?'/'/hilfe' zeigen hier Kontexthilfe, '/abbrechen'/'/pause'
        # brechen kontrolliert ab, '/zurueck' geht EINE Stufe zurueck (R4
        # U1-Teil-B, `_SetupStepBack`), ohne die vorhandene Nummern-/
        # 'neu:'-Syntax oder die oben gezeigte Teilnehmerliste zu aendern.
        registry = ParticipantRegistry(self._local_round_registry_dir())
        # R6-Nachzug (GENERAL-REVIEW.md §5/01_NACHZUG.md Arbeitsblock2
        # Punkt2c "keine weiteren"/"ohne KI" bewusst erreichbar): nur bei
        # einer ECHTEN Vorauswahl (mehr als nur `self.participant_id`) ist
        # 'leer' bereits durch 'behalten' belegt -- ein bewusstes
        # Zuruecksetzen auf 'nur du' braucht deshalb ein EIGENES, von
        # 'leer' unterscheidbares Wort. 'keine weiteren' ist die klare
        # vorhandene Konvention (die angezeigte Nummer '[0]' fuer dich
        # selbst gehoert NICHT zur Nummernliste 1..n der ANDEREN, eine
        # '0'-Eingabe bleibt deshalb unveraendert als unbekannte Auswahl
        # abgewiesen statt stillschweigend als Abwahl missverstanden zu
        # werden).
        deselect_hint = ", 'keine weiteren' = bewusst auf nur dich zuruecksetzen" if has_prior_selection else ""
        empty_hint = "leer = aktuelle Auswahl behalten (s.o.)" if has_prior_selection else "leer = nur du"
        while True:
            try:
                raw, control = self._readline_with_controls(
                    "Weitere Menschen an diesem Geraet -- vorhandene Nummern kommagetrennt "
                    f"ODER 'neu:<Anzeigename>' fuer eine bewusste Neuregistrierung, {empty_hint}"
                    f"{deselect_hint}: ",
                    context="Weitere Menschen waehlen",
                )
            except EndOfInput:
                self._print("\nEinrichtung abgebrochen (EOF) -- kein Spielstart, keine Aenderung.")
                return None
            if control == "zurueck":
                raise _SetupStepBack()
            if control in ("abbrechen", "pause"):
                self._print("Einrichtung abgebrochen -- kein Spielstart, keine Aenderung.")
                return None
            raw = raw.strip()
            if has_prior_selection and raw.casefold() in ("keine weiteren", "keine"):
                return [self.participant_id]
            selected = [self.participant_id]
            if not raw:
                return current if has_prior_selection else selected
            invalid_tok: str | None = None
            for tok in (t.strip() for t in raw.split(",") if t.strip()):
                if tok.startswith("neu:"):
                    display = tok.split(":", 1)[1].strip() or "Mensch"
                    new_p = registry.register_participant(kind="human", display_name=display)
                    self._print(f"Neu registriert: {new_p.participant_id} ({display})")
                    if new_p.participant_id not in selected:
                        selected.append(new_p.participant_id)
                    continue
                if not tok.isdigit() or not (1 <= int(tok) <= len(others)):
                    invalid_tok = tok
                    break
                pid, _name = others[int(tok) - 1]
                if pid not in selected:
                    selected.append(pid)
            if invalid_tok is not None:
                # R4 U1-Teil-B (01_NACHZUG.md U1 Punkt 4): bleibt in diesem
                # Schritt statt die gesamte Einrichtung abzubrechen --
                # unbekannte Auswahl wird erklaert, dieselbe Zeile erneut
                # gefragt; bereits registrierte 'neu:'-Personen in dieser
                # Zeile bleiben erhalten (keine Rueckbuchung einer echten
                # Registrierung).
                self._print(f"Unbekannte Auswahl {invalid_tok!r} -- bitte vorhandene Nummer(n) verwenden.")
                continue
            return selected

    def _local_round_connect_new_person_to_own_figure(self, pid: str) -> tuple[dict, str] | None:
        """Q04 (REVIEW.md R02, 05.10.2026, vormals ':2676-2774'): eine
        WAEHREND der Rundenzusammenstellung neu registrierte Person
        (`neu:<Name>` in `_local_round_select_humans`) hat noch keine
        Figur. Vorher brach `_local_round_confirm_figure` die GESAMTE
        Einrichtung hier ab und verlangte einen separaten Teilnehmer-
        durchgang samt erneuter Einrichtung (General-Repro Q04: 'registriert
        neu:Ben, bricht bei dessen fehlender Figur aber ab'). Jetzt wird
        GENAU der vorhandene Registrierungs-/Fokus-/Katalog-/Importweg
        verbunden: Fokusbestaetigung (`_local_round_handoff`, dieselbe
        Methode, die auch sonst die Terminaluebergabe bestaetigt) -> die
        bestehende Erschaffungs-/Import-/Export-Flaeche (`_cmd_menu_
        charaktere`) UNTER DER ID `pid` -> Rueckkehr zur Besetzung.

        Keine zweite Profilautoritaet, kein Liveanbieterassistent: die
        Erschaffung laeuft ueber eine ZWEITE `TuiSession`-Instanz mit
        EXAKT derselben Laufumgebung (gleicher `run_dir`/`catalog_dir`/
        `onboarding_dir`/`states_dir`/`schema_path`/`gm_transport_factory`/
        `persona_driver_factory`) und demselben Terminal (identische
        `_input`/`_print`) -- nur `participant_id` unterscheidet sich
        (`pid` statt `self.participant_id`). Exakt dasselbe Muster, mit dem
        bereits mehrere echte Menschen am selben Geraet je eine eigene
        `TuiSession` erhalten (s. `_a24_local_support.py`/die G03/P09-
        Mehrprozessbelege) -- keine neue Erschaffungs-/Katalogimplementierung.
        Lehnt die Person die Fokusuebergabe ab (Abbruch/EOF/Steuerzeile),
        bleibt dies ein klarer Rueckweg (kein KI-Ersatz, keine Dummyfigur);
        der Aufrufer behandelt `None` unveraendert als 'keine Figur'."""
        if not self._local_round_handoff(pid):
            return None
        sub_session = TuiSession(
            self.onboarding_dir, self.catalog_dir, pid,
            input_fn=self._input, print_fn=self._print,
            run_dir=self.run_dir, states_dir=self.states_dir, schema_path=self.schema_path,
            gm_transport_factory=self.gm_transport_factory,
            exports_dir=self.exports_dir, persona_driver_factory=self.persona_driver_factory,
        )
        sub_session._cmd_menu_charaktere()
        try:
            return self._resolve_member(pid)
        except _ActiveSaveUnresolved:
            return None

    def _local_round_confirm_figure(self, pid: str) -> bool:
        """A24 R2 (02 §Auftrag R2 'eigene Figur pro Mensch aus vorhandenen
        Zuordnungen zeigen und ausdruecklich bestaetigen'): nutzt dieselbe
        Autoritaet wie der eigentliche Spielstart (`_resolve_member`, kein
        zweiter Aufloesungsweg).

        Q04-Fix (REVIEW.md R02, 05.10.2026): eine fehlende Figur fuehrt
        NICHT mehr sofort zum Abbruch der gesamten Rundeneinrichtung --
        `_local_round_connect_new_person_to_own_figure` verbindet zuerst den
        vorhandenen Fokus-/Erschaffungs-/Importweg UNTER `pid`s eigener ID
        (kein KI-Ersatz, keine Dummyfigur, kein manuell editiertes JSON).
        Bleibt danach immer noch keine Figur vorhanden (abgebrochen/EOF/
        nicht fertiggestellt), bleibt der bisherige klare Rueckweg unveraendert
        bestehen."""
        try:
            resolved = self._resolve_member(pid)
        except _ActiveSaveUnresolved:
            self._print(
                f"'{pid}': der aktuell veroeffentlichte Spielstand ist gerade nicht lesbar -- "
                "kein Spielstart, bis die tatsaechliche Autoritaet geklaert ist."
            )
            return False
        if resolved is None:
            resolved = self._local_round_connect_new_person_to_own_figure(pid)
        if resolved is None:
            self._print(
                f"'{pid}' hat noch keine abgeschlossene Figur. Keine Dummyfigur und keine "
                "Uebernahme eines fremden Currents -- bitte zuerst im eigenen "
                "Teilnehmer-Durchgang ([n] neu erschaffen oder [i] importieren) eine Figur "
                "fertigstellen, danach die lokale Runde erneut einrichten (klarer Rueckweg)."
            )
            return False
        _save, chrono_id = resolved
        from ..adapters.base import human_menu_decision

        # G02 (02 §C): zentraler Helper statt rohem `_readline` -- '?'/
        # '/hilfe' zeigen Kontexthilfe, Steuerzeilen gelten hier als
        # Nicht-Bestaetigung (derselbe klare Rueckweg wie 'n').
        #
        # R5 FIX4 (01_NACHZUG.md Arbeitsblock 2 Punkt 3, UX §kleine Reste
        # "Ungueltige Figurbestaetigung wird weiterhin wie Ablehnung zum
        # vollstaendigen Setup-Abbruch"): `human_menu_decision` liefert DREI
        # Ausgaenge ('accept'/'reject'/'invalid', s. `interpret_yes_no_
        # decision`-Docstring) -- vorher behandelte `decision != "accept"`
        # BEIDE Nicht-Zustimmungsfaelle identisch als endgueltigen Abbruch
        # der GESAMTEN Einrichtung. 'invalid' (unverstandene/nicht
        # protokollgemaesse Eingabe, z.B. Tippfehler) ist aber KEINE
        # bewusste Ablehnung -- diese Schleife erklaert den Fall jetzt am
        # BETROFFENEN Schritt und fragt ERNEUT (derselbe bereits aufgeloeste
        # `chrono_id`, kein erneuter `_resolve_member`-Aufruf, kein Verlust
        # des bisherigen Aufbaus). NUR ein echtes 'reject' (z.B. 'n') bleibt
        # unveraendert der bestehende, akzeptierte Abbruch-Rueckweg.
        # '/zurueck'/'?'/'/hilfe' aendern weiterhin KEINE Zustimmung (s.
        # bestehende `control`-Zweige unten, unveraendert).
        while True:
            try:
                answer, control = self._readline_with_controls(
                    f"'{pid}' spielt '{chrono_id}' -- bestaetigen? [j/n]: ",
                    context="Figur bestaetigen",
                )
            except EndOfInput:
                self._print("\nEinrichtung abgebrochen (EOF) -- kein Spielstart, keine Aenderung.")
                return False
            if control == "zurueck":
                # R4 U1-Teil-B: eine Stufe zurueck statt Komplettabbruch -- der
                # Aufrufer (`_cmd_local_round_setup`) entscheidet, ob das die
                # vorherige Figurbestaetigung oder die Menschenauswahl ist.
                raise _SetupStepBack()
            if control in ("abbrechen", "pause"):
                self._print(f"Einrichtung abgebrochen: '{pid}' hat die Figur '{chrono_id}' nicht bestaetigt.")
                return False
            decision, _explanation = human_menu_decision(answer)
            if decision == "accept":
                return True
            if decision == "invalid":
                self._print(
                    f"'{answer}' ist keine erkannte Ja-/Nein-Antwort -- bitte mit 'j'/'ja' oder "
                    f"'n'/'nein' antworten. '{pid}' spielt weiterhin '{chrono_id}' (Aufbau bleibt "
                    "erhalten, kein Abbruch)."
                )
                continue
            self._print(f"Einrichtung abgebrochen: '{pid}' hat die Figur '{chrono_id}' nicht bestaetigt.")
            return False

    def _known_ai_overview(self) -> list[tuple[str, str]]:
        """UX10 (02 §D.4, REVIEW.md §G01: 'zeigt tatsaechlich bekannte,
        passende Bestandseintraege mit lesbaren Namen und Herkunft, statt
        eine freie Persona-ID als einzigen Weg zu verlangen'): liefert
        `(persona_key, lesbares_label)` fuer die EIGENE, bereits bestaetigte
        Spielgemeinschaft dieses Teilnehmers (`community-<participant_id>`,
        dieselbe deterministische ID wie `_cmd_community`/
        `_bounded_preflight_lookup_community` -- kein Raten, keine zweite
        Communityzuordnung).

        AUSSCHLIESSLICH reine Lesefunktionen (`community_bootstrap.peek`,
        `PersonaStateStore.load_state`, `_read_live_adoption_origin`) -- 0
        Persona-/GM-Calls, kein Bootstrap, keine neue Population (UX03/
        UX10: 'Ansehen = 0 Calls', 'Neustart = keine neue Population').
        Ohne konfigurierte Laufumgebung oder ohne bestehende Community
        bleibt die Liste leer -- KEIN impliziter Bootstrap, kein Fallback
        auf eine erfundene Population.

        R5 FIX4 (01_NACHZUG.md Arbeitsblock 2 Punkt 2, UX §kleine Reste
        "KI-Liste nur Persona/Archetyp/Herkunft, keine zugehoerige nutzbare
        Figur/Stand"): jedes Label nennt jetzt zusaetzlich (additiv, als
        weiteren Suffix NACH Archetyp+Herkunft -- der bisherige
        `f'{archetype} ({origin_label})'`-Teilstring bleibt dadurch
        unveraendert gueltig) die tatsaechlich gebundene Figur dieser
        Persona aus `state['plays_char']` (`onboarding.py` schreibt dieses
        Feld bereits bei JEDER abgeschlossenen Persona-Charakterbindung,
        dieselbe reine Lesequelle, kein neuer Schreibpfad) -- Name +
        `character_id`, wenn vorhanden, sonst ehrlich 'noch keine
        erkennbare Figur/Stand' (dasselbe Ehrlichkeitsmuster wie die
        Human-Liste in `_local_round_select_humans`). KEINE neue
        Figurenauswahlarchitektur, reine zusaetzliche Anzeige."""
        if self.run_dir is None:
            return []
        from ..domain.zeitriss.community_bootstrap import peek as peek_bootstrap

        community_id = f"community-{self.participant_id}"
        community_dir = self.run_dir / "community"
        bootstrap = peek_bootstrap(community_dir, community_id)
        if bootstrap is None or not bootstrap.personas_written:
            return []
        origin = self._read_live_adoption_origin(community_dir, community_id)
        origin_label = {
            "demo": "Herkunft: demo/SIMULIERT", "production": "Herkunft: production/PRODUKTIV",
        }.get(origin, "Herkunft: nicht gepinnt (SIMULIERT/DEMO-Standard)")
        ps_store = None
        if self.states_dir is not None and self.schema_path is not None:
            from ..core.persona_state import PersonaStateStore
            ps_store = PersonaStateStore(schema_path=self.schema_path)
        overview: list[tuple[str, str]] = []
        for pk in sorted(bootstrap.personas_written):
            archetype = None
            plays_char = None
            if ps_store is not None:
                try:
                    state = ps_store.load_state(pk, states_dir=self.states_dir)
                except (FileNotFoundError, OSError, ValueError):
                    state = None
                if isinstance(state, dict):
                    archetype = state.get("archetype") or None
                    pc = state.get("plays_char")
                    # `community_bootstrap.bootstrap_community`/`_synthetic_
                    # starter_pool` (s. dort) schreiben fuer eine noch NICHT
                    # erschaffene Persona bewusst den TECHNISCHEN Platzhalter
                    # 'NOCH_NICHT_ERSCHAFFEN' (Schema verlangt ein nicht-
                    # leeres `character_id`) -- das ist KEINE echte Figur und
                    # darf hier nicht als eine angezeigt werden.
                    plays_char = (
                        pc if isinstance(pc, dict) and pc.get("character_id")
                        and pc["character_id"] != "NOCH_NICHT_ERSCHAFFEN"
                        else None
                    )
            label = f"{archetype} ({origin_label})" if archetype else origin_label
            if plays_char:
                label += f" -- Figur: {plays_char.get('name', '?')} ({plays_char['character_id']})"
            else:
                label += " -- Figur: noch keine erkennbare Figur/Stand"
            overview.append((pk, label))
        return overview

    def _run_shared_bestand_personas(self) -> set[str]:
        """R4-Nachzug (F3-Rest, Generalklaerung): ergaenzt `_known_ai_
        overview()` fuer den Mehrmenschen-Fall (a24/ux1_r5 "mitspielender
        MENSCH am selben Geraet"/SPIELFLUSS-SPEC.md Zwei-Menschen-Fall) --
        `community_bootstrap.bootstrap_community` haelt GENAU EINE Community
        pro `run_dir` (eine ZWEITE, abweichende `community_id` im selben
        `community_dir` wird dort ausdruecklich verweigert, "keine Neuanlage
        unter fremder ID"/"Kollision, kein Ueberschreiben eines fremden
        Plans" -- echte, vom Produkt selbst gesetzte Architekturgrenze,
        keine neue Erfindung hier). Ein ZWEITER Mensch am selben `run_dir`
        (eigene Figur, aber KEINE eigene Community unter `community-<seine
        ID>`) hat dadurch bauartbedingt NIE einen eigenen `_known_ai_
        overview()`-Treffer, obwohl der EINE geteilte Bestand dieses Laufs
        real existiert und bereits bestaetigt ist -- fuer ihn ist dieser
        geteilte Bestand die einzige echte, schon vorhandene Zuordnung.

        Liest NUR die bereits von `community_bootstrap` geschriebene
        `community_id` direkt aus der vorhandenen Abschluss-/Plandatei
        (reiner Lesezugriff auf ein bereits bestehendes Feld, kein Raten,
        keine zweite Namensableitung) und delegiert die eigentliche
        Bestandspruefung an dieselbe `peek_bootstrap`-Lesefunktion wie
        `_known_ai_overview` -- 0 Calls, kein Write, KEIN impliziter
        Bootstrap, keine neue Community-/Populationserzeugung, kein neues
        Autoritaetssystem (nur die EINE bereits bestaetigte Community
        dieses Laufs, falls vorhanden; sonst leere Menge)."""
        if self.run_dir is None:
            return set()
        import json
        from ..domain.zeitriss.community_bootstrap import peek as peek_bootstrap

        community_dir = self.run_dir / "community"
        final_path = community_dir / "bootstrap__final.json"
        plan_path = community_dir / "bootstrap__plan.json"
        source_path = final_path if final_path.exists() else plan_path if plan_path.exists() else None
        if source_path is None:
            return set()
        try:
            recorded_community_id = json.loads(source_path.read_text(encoding="utf-8")).get("community_id")
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return set()
        if not recorded_community_id:
            return set()
        bootstrap = peek_bootstrap(community_dir, recorded_community_id)
        if bootstrap is None:
            return set()
        return set(bootstrap.personas_written)

    def _resolve_known_ai_tokens(self, tokens: list[str], overview: list[tuple[str, str]]) -> list[str]:
        """Q03 (REVIEW.md R02, 05.10.2026, vormals ':2782-2878'): loest die
        normale Namens-/Nummernwahl aus der angezeigten Bestandsuebersicht
        (`overview`, 1-basierter Anzeigeindex) tatsaechlich in die
        vorhandene autoritative Persona-ID (`pk`) auf -- Testeingabe '1'
        waehlt jetzt wirklich den ersten angezeigten Eintrag statt des
        rohen, bedeutungslosen Tokens '1' (General-Repro Q03: 'die
        Testeingabe 1 bleibt Token 1, nicht eine Auswahl aus dem Bestand').

        Reihenfolge je Token: (1) Anzeigeindex (`1`..`len(overview)`), (2)
        exakte technische ID (`pk`, unveraendert gueltiger Experten-/
        Kompatibilitaetsalias -- 02 §D.4: 'freie ID darf optional fuer
        Experten bleiben', kein Pflichtwissen mehr), (3) angezeigter Name
        case-insensitiv (`pk`, das in dieser Liste bereits der angezeigte
        Name ist) -- NICHT die mehrwortige Archetyp-/Herkunftsbeschreibung
        hinter dem Gedankenstrich, da das bestehende leerzeichengetrennte
        Mehrfachauswahlformat ('Persona-IDs, leerzeichengetrennt') einen
        mehrwortigen Namen ohne neue Anfuehrungszeichen-/Escapingsyntax
        nicht eindeutig von einer zweiten Auswahl trennen koennte (keine
        neue Eingabesyntax). Eine echte `pk`-Dublette ist strukturell nicht
        moeglich (eindeutiger dict-Schluessel); die Anzeige nennt den Index
        trotzdem je Zeile (s. `_local_round_select_ai`), falls zwei Zeilen
        zufaellig denselben sichtbaren Text tragen. Jedes andere Token
        (weder Index noch bekannte ID) bleibt UNVERAENDERT durchgereicht:
        keine neue Auswahlautoritaet, keine neue Sperre fuer eine freie
        Persona-ID ausserhalb der eigenen angezeigten Gemeinschaft."""
        known_ids = {pk for pk, _label in overview}
        name_hits: dict[str, list[str]] = {}
        for pk, _label in overview:
            name_hits.setdefault(pk.casefold(), []).append(pk)
        resolved: list[str] = []
        for tok in tokens:
            if tok.isdigit() and 1 <= int(tok) <= len(overview):
                resolved.append(overview[int(tok) - 1][0])
                continue
            if tok in known_ids:
                resolved.append(tok)
                continue
            matches = name_hits.get(tok.casefold())
            if matches is not None and len(matches) == 1:
                resolved.append(matches[0])
                continue
            # Jedes andere Token bleibt UNVERAENDERT durchgereicht (reine
            # Auswahl-/Anzeigeaufloesung, keine Bestands-/Spielautoritaet):
            # eine fremde registrierte Persona (ux1_r5: andere Teilnehmer, die
            # zustimmen und wirklich spielen) muss hier als freie ID
            # durchgehen, eine unbekannte freie ID (q03/g02) ebenso. Die
            # tatsaechliche Bestandsgrenze (F3 §2) wird NICHT an der Auswahl,
            # sondern am wirksamen Treiberpfad in `_cmd_local_round`
            # durchgesetzt (Betreiber-Vorpruefung ueber
            # `table_admission.find_open_host_table`, VOR jedem Write/Call --
            # eine zu treibende freie ID, die selbst fremder aktiver Betreiber
            # ist, wird dort abgelehnt).
            resolved.append(tok)
        return resolved

    def _local_round_select_ai(self, current: list[str] | None = None) -> list[str] | None:
        """A24 R2: ausgewaehlte KI-Personas fuer die lokale Runde (eigene
        Erschaffungs-/Zustimmungslogik bleibt unveraendert in
        `_cmd_local_round` -- diese Auswahl ist noch KEINE KI-Zustimmung).

        UX10-Fix (02 §D.4, REVIEW.md §G01): zeigt VOR der Eingabe die
        tatsaechlich bekannten KI-Personas der eigenen Spielgemeinschaft
        namentlich mit Herkunft (`_known_ai_overview`, reine Lesefunktion,
        0 Calls) -- die freie Persona-ID-Eingabe bleibt zusaetzlich als
        Expertenweg moeglich (02 §D.4: 'freie ID darf optional fuer
        Experten bleiben').

        Q03-Fix (REVIEW.md R02, 05.10.2026): JEDE Zeile der angezeigten
        Uebersicht nennt jetzt zusaetzlich ihren 1-basierten Auswahlindex
        ('[<i>] <pk> — <label>') -- bei gleichlautenden Namen (Dubletten)
        ist der Index damit immer eindeutig verfuegbar. Die eingegebenen
        Tokens werden ueber `_resolve_known_ai_tokens` in die tatsaechliche
        autoritative Persona-ID aufgeloest, BEVOR sie an `_cmd_local_round`
        weitergereicht werden -- 'Auswahl per ID' ist damit nicht mehr die
        einzig funktionierende Eingabeform, Index/Name funktionieren jetzt
        genauso. Unveraendertes grundlegendes Eingabeformat (leerzeichen-
        getrennte Tokens, leer = keine) -- bestehende Skripttests, die hier
        direkt eine gueltige ID liefern, bleiben unveraendert gueltig (exakte
        ID-Treffer werden 1:1 durchgereicht).

        G02 (02 §C): nutzt `_readline_with_controls`, damit '?'/'/hilfe' an
        dieser Stelle hilft statt die Einrichtung abzubrechen.

        R5 FIX4 (01_NACHZUG.md Arbeitsblock 2 Punkt 3): neuer optionaler
        `current` (Default `None` -> bytegleiches Verhalten fuer JEDEN
        bestehenden Aufrufer ohne dieses Argument -- `None` heisst hier
        'noch nie an dieser Stelle gewesen', NICHT 'keine KI gewaehlt';
        eine vorherige bewusste Leerauswahl wird als `[]` uebergeben und
        bleibt UNTERSCHEIDBAR). Nur `_cmd_local_round_setup` uebergibt beim
        erneuten Eintritt (nach '/zurueck' aus `STEP_LEADER`) die beim
        letzten Durchlauf TATSAECHLICH gewaehlten `ai_tokens`. Ist das
        gesetzt, wird sie sichtbar wieder angezeigt und eine leere neue
        Eingabe behaelt sie bewusst -- eine neu eingegebene Tokenliste
        (auch eine bewusst leere) ersetzt sie weiterhin unveraendert."""
        has_prior_selection = current is not None
        if has_prior_selection:
            self._print(
                "Aktuelle Auswahl (bleibt erhalten, bis bewusst geaendert): "
                + (", ".join(current) if current else "keine")
            )
        overview = self._known_ai_overview()
        if overview:
            self._print("Bekannte KI-Mitspieler (aus deiner Spielgemeinschaft, namensgefuehrt):")
            for idx, (pk, label) in enumerate(overview, start=1):
                self._print(f"  [{idx}] {pk} — {label}")
            self._print(
                "(Auswahl per Nummer ODER Name aus dieser Liste, leerzeichengetrennt -- die "
                "technische ID bleibt zusaetzlich als Experten-/Kompatibilitaetsweg moeglich; "
                "Ansehen allein loest keine Einladung/keinen Modellaufruf aus; eine freie "
                "Persona-ID bleibt ausserdem moeglich.)"
            )
        else:
            self._print(
                "Keine eigene KI-Spielgemeinschaft bekannt -- optional ueber 'Spielen > Meine "
                "KI-Spielgemeinschaft' anlegen; eine freie Persona-ID bleibt hier trotzdem moeglich."
            )
        # R6-Nachzug (GENERAL-REVIEW.md §5/01_NACHZUG.md Arbeitsblock2
        # Punkt2c "ohne KI" bewusst erreichbar): nur bei einer ECHTEN
        # NICHTLEEREN Vorauswahl (`current` selbst nicht leer -- eine
        # bereits vorher bewusst leere Auswahl `current == []` ist schon
        # 'ohne KI', 'leer' behaelt sie unveraendert) ist 'leer' bereits
        # durch 'behalten' belegt und braucht ein eigenes Wort fuer das
        # bewusste Zuruecksetzen.
        has_nonempty_prior = bool(current)
        deselect_ai_hint = ", 'ohne KI' = bewusst alle KI-Mitspieler abwaehlen" if has_nonempty_prior else ""
        empty_ai_hint = "leer = aktuelle Auswahl behalten (s.o.)" if has_prior_selection else "leer = keine"
        try:
            raw, control = self._readline_with_controls(
                "KI-Mitspieler (Nummer/Name aus der Liste oder Persona-ID, leerzeichengetrennt, "
                f"{empty_ai_hint}{deselect_ai_hint}): ",
                context="KI-Mitspieler waehlen",
            )
        except EndOfInput:
            self._print("\nEinrichtung abgebrochen (EOF) -- kein Spielstart, keine Aenderung.")
            return None
        if control == "zurueck":
            raise _SetupStepBack()
        if control in ("abbrechen", "pause"):
            self._print("Einrichtung abgebrochen -- kein Spielstart, keine Aenderung.")
            return None
        raw = raw.strip()
        if has_nonempty_prior and raw.casefold() in ("ohne ki", "ohne", "keine"):
            return []
        if not raw and has_prior_selection:
            return current
        tokens = [t for t in raw.split() if t]
        return self._resolve_known_ai_tokens(tokens, overview)

    def _local_round_select_leader(self, ai_tokens: list[str]) -> str | None:
        """A24 R2 (02 §Auftrag R2 'angefragten Leader (Human A oder
        angefragte tech)'): Leader ist entweder der aufrufende Mensch selbst
        oder eine der bereits ausgewaehlten KI-Personas -- kein freies
        Leaderwechselmenue, keine andere Person als Leader waehlbar.

        G02 (02 §C): nutzt `_readline_with_controls`.

        ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U2 "Leaderwahl per
        Nummer"): zeigt VOR der Eingabe die bereits zulaessigen Kandidaten
        nummeriert (`[0]` = du, `[1]..[n]` = GENAU die angefragten KI-IDs in
        `ai_tokens`, dieselbe Reihenfolge wie im Prompttext) und loest eine
        eingegebene Nummer gegen GENAU diese Liste auf -- 'nur bereits
        zulaessige Kandidaten' (keine andere Persona-ID wird dadurch
        waehlbar). Die bestehenden Eingabeformen (leer/'du'/eigene ID fuer
        dich selbst, rohe KI-ID als Expertenweg) bleiben unveraendert
        gueltig. Der Prompttext beginnt weiterhin mit 'Leader dieser Runde'
        (von mehreren Tests per `prompt.startswith(...)` erkannt, s.
        `test_ux1_r5_round_journey_group_sizes_2026_10_06.py`)."""
        if ai_tokens:
            self._print("Leaderkandidaten:")
            self._print(f"  [0] du ({self.participant_id})")
            for idx, tok in enumerate(ai_tokens, start=1):
                self._print(f"  [{idx}] {tok}")
        while True:
            try:
                raw, control = self._readline_with_controls(
                    f"Leader dieser Runde -- [du] = {self.participant_id} oder eine der "
                    f"angefragten KI-IDs {ai_tokens} (Nummer aus der Liste oben ebenfalls moeglich): ",
                    context="Leader waehlen",
                )
            except EndOfInput:
                self._print("\nEinrichtung abgebrochen (EOF) -- kein Spielstart, keine Aenderung.")
                return None
            if control == "zurueck":
                raise _SetupStepBack()
            if control in ("abbrechen", "pause"):
                self._print("Einrichtung abgebrochen -- kein Spielstart, keine Aenderung.")
                return None
            raw = raw.strip()
            if raw in ("", "du", self.participant_id, "0"):
                return self.participant_id
            if raw.isdigit() and 1 <= int(raw) <= len(ai_tokens):
                return ai_tokens[int(raw) - 1]
            if raw in ai_tokens:
                return raw
            # R4 U1-Teil-B: ungueltige Auswahl bleibt in diesem Schritt
            # (erneute Abfrage) statt die gesamte Einrichtung abzubrechen.
            self._print(f"Unbekannte Auswahl {raw!r} -- kein gueltiger Leader (weder du noch angefragte KI).")

    def _local_round_build_tokens(self, human_ids: list[str], ai_tokens: list[str], leader_choice: str) -> list[str]:
        """Baut ausschliesslich die `guest_tokens`-Parameterliste fuer den
        UNVERAENDERTEN `_cmd_local_round`-Aufruf -- keine eigene Einladungs-/
        Consent-/Tischlogik (die bleibt vollstaendig in `_cmd_local_round`)."""
        other_humans = [p for p in human_ids if p != self.participant_id]
        tokens: list[str] = []
        if leader_choice != self.participant_id:
            tokens.append(f"lead:persona:{leader_choice}")
            tokens.extend(other_humans)
            tokens.extend(f"persona:{p}" for p in ai_tokens if p != leader_choice)
        else:
            tokens.extend(other_humans)
            tokens.extend(f"persona:{p}" for p in ai_tokens)
        return tokens

    def _local_round_show_summary(self, human_ids: list[str], ai_tokens: list[str], leader_choice: str) -> bool:
        """A24 R2 (02 §Auftrag R2 'Zusammenfassung mit 1-5 Gesamtspielern
        einschliesslich Leader und letzte bewusste Startwahl ... Auswahl ist
        noch keine KI-Zustimmung und keine Tischaufnahme').

        ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U2 "Lesbare
        Zusammenfassung"): die urspruengliche, rohe Python-Listen-Dump-Zeile
        (`Menschen={human_ids} KI={ai_tokens} Leader={leader_choice}`) bleibt
        BYTEGLEICH bestehen (von `test_ux1_g01_five_humans_full_flow_2026_
        10_05.py`/`test_ux1_r5_round_journey_group_sizes_2026_10_06.py` per
        Substring auf genau diese Form gepruefte Belegzeile) -- die neue,
        lesbare Pro-Zeile-Karte darunter ist REIN ADDITIV: Nummer, lesbarer
        Name (`_local_round_list_humans`, Fallback auf die ID), Mensch/KI,
        bereits bestaetigte Figur (`_resolve_member`, dieselbe reine
        Lesefunktion wie `_local_round_handoff`, FEHLT = 'noch keine
        Figur') bzw. KI-Herkunftslabel (`_known_ai_overview`), Leader-
        Markierung. 0 neue Writes/Modellaufrufe."""
        total = len(human_ids) + len(ai_tokens)
        self._print(
            f"Zusammenfassung ({total} Spieler einschliesslich Leader): "
            f"Menschen={human_ids} KI={ai_tokens} Leader={leader_choice}. "
            "Diese Auswahl ist noch KEINE KI-Zustimmung und keine Tischaufnahme -- "
            "der bestehende Einladungs-/Consentweg folgt unveraendert danach."
        )
        display_names = dict(self._local_round_list_humans())
        ai_overview = dict(self._known_ai_overview())
        idx = 1
        for pid in human_ids:
            try:
                resolved = self._resolve_member(pid)
            except _ActiveSaveUnresolved:
                resolved = None
            figur = resolved[1] if resolved is not None else "noch keine Figur"
            leader_mark = " -- Leitung bei dieser Person" if pid == leader_choice else ""
            self._print(
                f"  [{idx}] {display_names.get(pid, pid)} ({pid}) -- Mensch -- Figur: "
                f"{figur}{leader_mark}"
            )
            idx += 1
        for tok in ai_tokens:
            leader_mark = " -- Leitung bei dieser Persona" if tok == leader_choice else ""
            self._print(f"  [{idx}] {tok} -- KI -- {ai_overview.get(tok, 'KI-Persona')}{leader_mark}")
            idx += 1
        self._print(
            f"Leitung: {leader_choice} -- Zustimmung/Tischaufnahme folgt erst nach dieser "
            "Bestaetigung fuer jede eingeladene KI/jeden eingeladenen Menschen."
        )
        from ..adapters.base import human_menu_decision

        # G02 (02 §C): zentraler Helper statt rohem `_readline`.
        try:
            answer, control = self._readline_with_controls(
                "Mit dieser Startwahl fortfahren? [j/n]: ", context="Startwahl bestaetigen",
            )
        except EndOfInput:
            self._print("\nEinrichtung abgebrochen (EOF) -- kein Spielstart, keine Aenderung.")
            return False
        if control == "zurueck":
            raise _SetupStepBack()
        if control in ("abbrechen", "pause"):
            self._print("Einrichtung abgebrochen: letzte Startwahl nicht bestaetigt.")
            return False
        decision, _explanation = human_menu_decision(answer)
        if decision != "accept":
            self._print("Einrichtung abgebrochen: letzte Startwahl nicht bestaetigt.")
            return False
        return True

    def _local_round_handoff(self, pid: str, *, in_round: bool = False) -> bool:
        """A24 R2 (02 §Auftrag R2 'Vor Uebergabe der geteilten Eingabe an
        einen anderen Menschen dessen Name/Teilnehmer-ID und eigene Figur
        eindeutig anzeigen und eine bewusste Uebernahme/Weiter-Aktion
        ermoeglichen; Abbrechen/EOF bleiben ein klarer Ruck-/Halteweg ohne
        KI-Ersatz'). Dies ist lokale Eingabezuordnung (kein OS-Login) und
        aendert WEDER `table.leader` NOCH Mitgliedschaft/Figur -- reine
        Bestaetigung VOR dem unveraenderten `_cmd_local_round`-Aufruf.

        G02 (02 §C): nutzt `_readline_with_controls` -- eine Steuerzeile an
        dieser Stelle gilt als Nicht-Uebernahme (derselbe klare Rueckweg wie
        'n'), kein KI-Ersatz, kein Datenverlust."""
        try:
            resolved = self._resolve_member(pid)
        except _ActiveSaveUnresolved:
            resolved = None
        chrono_id = resolved[1] if resolved is not None else "?"
        from ..adapters.base import human_menu_decision

        display_name = dict(self._local_round_list_humans()).get(pid, pid)
        self._print(f"Eingabe fuer: {display_name} | Teilnehmer {pid} | Figur {chrono_id}")
        try:
            answer, control = self._readline_with_controls(
                f"Geteiltes Terminal wird an '{pid}' (Figur '{chrono_id}') uebergeben -- "
                "bewusst uebernehmen? [j/n]: ",
                context="Terminaluebergabe",
            )
        except EndOfInput:
            if in_round:
                self._print("\nEingabeuebergabe beendet (EOF). Der angelegte Tisch und bisherige Daten bleiben erhalten; kein KI-Ersatz.")
            else:
                self._print("\nEinrichtung abgebrochen (EOF) -- kein Spielstart; bereits angelegte Teilnehmer-/Figurdaten bleiben erhalten.")
            return False
        if control in ("zurueck", "abbrechen", "pause"):
            decision = "reject"
        else:
            decision, _explanation = human_menu_decision(answer)
        if decision != "accept":
            if in_round:
                self._print(f"Eingabeuebergabe an '{pid}' nicht bestaetigt. Der angelegte Tisch und bisherige Daten bleiben erhalten; kein KI-Ersatz.")
            else:
                self._print(f"Einrichtung abgebrochen: Uebergabe an '{pid}' nicht bestaetigt.")
            return False
        return True

    # ZR-BETREIBER-GASTERSCHAFFUNG-20261103-R2 F4 (GENERAL-REVIEW.md §F4):
    # additiver Gast-Erschaffungs-Befehl/-Dialog -- rein additiv, berührt
    # KEINE bestehende F1/F3a-Betreiber-Tischlogik oben. Die Autorität
    # kommt ausschließlich aus `creation_grants` (domain/zeitriss/
    # creation_service.py, NEU) -- eine ID-Tischanfrage/Prompttext ist
    # KEINE Freigabe, `host_capable` ist an keiner Stelle ein Bypass.
    def _creation_authority(self, operator_id: str) -> tuple["TuiSession", Path | None]:
        """R3 G3 (GUEST-OPERATOR.md B2 "freigegebene Gast-Erschaffung laeuft
        ueber den Anbieter, nicht die Gast-eigene GM-Factory"): liefert die
        Session, deren `run_dir` (Grant-Datei, Admissiongate) und
        `gm_transport_factory` (tatsaechlicher SL-Aufruf) fuer GENAU diesen
        `operator_id` massgeblich sind. Ist ueber `register_guest_terminal`
        eine ANBIETER-Session fuer diesen `operator_id` auf dieser (Gast-)
        Session registriert, ist das GENAU DIESELBE Autoritaet, unter der
        `decide_creation_request` entscheidet (symmetrisch zum bestehenden
        Gast-Tisch-Rueckkanal) -- der Gast braucht dafuer STRUKTURELL keine
        eigene `gm_transport_factory`/`run_dir`. Ohne Registrierung
        (Rueckwaertskompatibel, z.B. geteilte Testwurzeln oder ein Gast mit
        eigenem Host-Stack) bleibt es diese Session selbst -- bytegleiches
        altes Verhalten.

        BEWUSST NICHT `onboarding_dir`: der Dialog-Scratch/Abschluss bleibt
        IMMER unter `self.onboarding_dir` (dieser Gast-Session), weil
        `creation_grants.guest_onboarding_key` fuer die erste Erschaffung
        (Generation 1) ABSICHTLICH dieselbe PLAIN-Teilnehmerkennung wie
        `self.participant_id` liefert (s. dessen Docstring: "NUR SO bleiben
        die bestehenden, an die PLAIN-Teilnehmerkennung gebundenen
        Lesewege (`_resolve_member`, `_cmd_table_request_join`,
        `_cmd_export`) fuer die EIGENE Figur eines Gastes nutzbar") -- ein
        onboarding_dir-Wechsel auf die Anbieterseite wuerde GENAU diese
        bestehende, bereits korrekte Kopplung brechen (ein frischer Leser
        auf der privaten Gastwurzel faende die Figur dann nicht mehr)."""
        provider = self._creation_provider_sessions.get(operator_id)
        if provider is not None:
            return provider, provider.run_dir
        return self, self.run_dir

    def _cmd_gast_erschaffung_anfragen(self, args: list[str]) -> None:
        """F4 §1: Gast-erlaubt, NICHT gegatet -- stellt eine KONKRETE
        Erschaffungsanfrage an EINEN benannten Betreiber. Reine Anfrage,
        bindet NOCH KEINEN Grant (das macht ausschliesslich die
        Betreiberentscheidung, s. `_cmd_gast_erschaffung_annehmen`)."""
        if not args:
            self._print("Benutzung: 'gast-erschaffung-anfragen <operator_id>'.")
            return
        operator_id = args[0]
        # R3 G3: die Anfrage bindet unter DERSELBEN `run_dir`-Autoritaet
        # (ANBIETER, wenn ueber `register_guest_terminal` registriert),
        # unter der `_cmd_gast_erschaffung_annehmen` (HOST-ONLY, laeuft
        # bereits auf der Anbieter-Session) spaeter entscheidet -- sonst
        # saehen Anfrage und Entscheid NICHT denselben Grant (GUEST-
        # OPERATOR.md B2 "fehlende Verbindung der Datengrenzen").
        _authority, run_dir = self._creation_authority(operator_id)
        if run_dir is None:
            self._print("Gast-Erschaffungsanfrage erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        record = creation_grants.request_creation(
            run_dir, self.onboarding_dir, operator_id=operator_id, guest_id=self.participant_id,
        )
        # R4 U2: merkt sich den zuletzt angefragten Betreiber fuer die
        # nummerierte "Eigenen Erschaffungsdialog fortsetzen"-Option im
        # `[charaktere]`-Menue (s. `_cmd_menu_charaktere`).
        self._last_creation_request_operator_id = operator_id
        self._print(f"Erschaffungsanfrage an Betreiber '{operator_id}' gestellt (status={record['status']}).")

    def _cmd_gast_erschaffung_anfragen_menu(self) -> None:
        """ZR-VOLLENDUNG-OHNE-LAN-20261106-R3 (01_NACHZUG.md U1 "Gast-
        Erschaffungsanfrage ueber das normale [charaktere]-Menue"):
        Menue-Vorstufe zu `_cmd_gast_erschaffung_anfragen` -- derselbe
        unveraenderte Dienst dahinter (keine neue Freigabeautoritaet),
        nur eine NUMMERIERTE Auswahl der real bekannten Betreiber statt
        der rohen `gast-erschaffung-anfragen <operator_id>`-Syntax (die
        bleibt unveraendert als Experten-/Kompatibilitaetsweg gueltig --
        eine eingegebene rohe ID, die nicht in der Liste steht, wird
        unveraendert durchgereicht).

        "Real bekannte Betreiber" = die `host_id`s der lokal sichtbaren
        offenen Tische (`table_admission.list_open_tables`, dieselbe
        Lesefunktion wie `_cmd_table_search`/'[tisch] suchen') -- kein
        neues Discovery-/Registrierungsprotokoll, nur Wiederverwendung
        einer bereits bestehenden, fuer Gaeste freigegebenen Lesequelle.

        R5 FIX3b (01_NACHZUG.md Arbeitsblock 2 Punkt 1, F3/UX-R4-04): die
        vorherige leere-Liste-Meldung bot die rohe Betreiber-ID beilaeufig
        als GLEICHWERTIGE Option an, obwohl eine leere Liste hier
        eigentlich eine fehlende Voraussetzung ist (die dokumentierte
        Erschaffung lag bisher vor dem ersten Tischangebot, s.
        `docs/koop-online-spielen.md`) -- kein Betreiber ist VOR seinem
        ersten (ggf. figurfreien) Tischangebot ueber `list_open_tables`
        sichtbar. 'Kein neues Discoveryprotokoll' heisst: denselben
        bestehenden Angebot-zuerst-Weg nutzen -- sobald der Betreiber
        EINMAL '[tisch] -> [5]'/'tisch-anbieten' ausgefuehrt hat (auch
        figurfrei moeglich), erscheint er hier automatisch, OHNE jede neue
        Codeaenderung an dieser Liste. Die Meldung nennt jetzt die
        zutreffende Voraussetzung + den erreichbaren naechsten Schritt
        (kurz mit dem Betreiber abstimmen, DANACH dieses Menue erneut
        aufrufen) -- die rohe ID bleibt WEITERHIN moeglich (kein
        Funktionsverlust fuer den bestehenden Expertenweg), wird aber nicht
        mehr als gleichwertiger Normalweg dargestellt."""
        if self.run_dir is None:
            self._print("Gast-Erschaffungsanfrage erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        known_operators = sorted({r["host_id"] for r in table_admission.list_open_tables(self.run_dir)})
        if known_operators:
            self._print("Bekannte Betreiber (aus offenen Tischen, s. '[tisch] suchen'):")
            for idx, op in enumerate(known_operators, start=1):
                self._print(f"  [{idx}] {op}")
            self._print(
                "(Nummer aus dieser Liste ODER direkt eine Betreiber-ID eingeben -- die ID bleibt "
                "als Expertenweg zusaetzlich gueltig.)"
            )
        else:
            self._print(
                "Noch kein Betreiber sichtbar -- ein Betreiber erscheint hier erst, NACHDEM er "
                "einmal '[tisch] -> [5]' (bzw. 'tisch-anbieten', auch figurfrei moeglich) "
                "ausgefuehrt hat. Naechster Schritt: kurz mit dem gewuenschten Betreiber "
                "abstimmen, dass er einen Tisch anbietet, danach dieses Menue erneut aufrufen "
                "-- die Liste zeigt ihn dann automatisch (keine Doppelerfassung). Bis dahin bleibt "
                "eine direkte Betreiber-ID als Expertenweg technisch moeglich, ist aber NICHT der "
                "empfohlene Normalweg."
            )
        try:
            raw, control = self._readline_with_controls(
                "Betreiber fuer die Erschaffungsanfrage (Nummer oder ID, leer = abbrechen): ",
                context="Gast-Erschaffungsanfrage",
            )
        except EndOfInput:
            self._print("\nErschaffungsanfrage abgebrochen (EOF) -- keine Aenderung.")
            return
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("Erschaffungsanfrage abgebrochen -- keine Aenderung.")
            return
        raw = raw.strip()
        if not raw:
            self._print("Erschaffungsanfrage abgebrochen -- keine Betreiberauswahl.")
            return
        if raw.isdigit() and 1 <= int(raw) <= len(known_operators):
            operator_id = known_operators[int(raw) - 1]
        else:
            operator_id = raw
        self._cmd_gast_erschaffung_anfragen([operator_id])

    def _cmd_gast_erschaffung_entscheiden_menu(self) -> None:
        """R4 U2 (01_NACHZUG.md U2 Punkt 2/3, PLAYER-UX-REVIEW.md F2):
        Menue-Vorstufe zu `_cmd_gast_erschaffung_annehmen`/`_ablehnen` --
        derselbe unveraenderte HOST-ONLY-Dienst (keine neue Freigabe-
        autoritaet, `_require_host` bleibt in beiden Methoden), nur eine
        nummerierte Auswahl der tatsaechlich AN DIESEN Betreiber
        gerichteten offenen Anfragen (`creation_service.
        list_requested_for_operator`, reine Lesefunktion) statt der rohen
        `gast-erschaffung-annehmen/-ablehnen <guest_id>`-Syntax (die bleibt
        unveraendert als Experten-/Kompatibilitaetsweg gueltig)."""
        if self.run_dir is None:
            self._print("Entscheidung erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        pending = creation_grants.list_requested_for_operator(self.run_dir, self.participant_id)
        if not pending:
            self._print("Keine offenen Gast-Erschaffungsanfragen an dich.")
            return
        self._print("Offene Gast-Erschaffungsanfragen an dich:")
        for idx, record in enumerate(pending, start=1):
            self._print(f"  [{idx}] {record.get('guest_id')}")
        try:
            guest_raw, guest_control = self._readline_with_controls(
                "Welcher Gast (Nummer aus der Liste oben oder guest_id, leer = abbrechen)? ",
                context="Gast-Erschaffung entscheiden",
            )
        except EndOfInput:
            self._print("\nEntscheidung abgebrochen (EOF) -- keine Aenderung.")
            return
        if guest_control in ("zurueck", "abbrechen", "pause"):
            self._print("Entscheidung abgebrochen -- keine Aenderung.")
            return
        guest_raw = guest_raw.strip()
        if not guest_raw:
            self._print("Entscheidung abgebrochen -- keine Gastauswahl.")
            return
        if guest_raw.isdigit() and 1 <= int(guest_raw) <= len(pending):
            guest_id = pending[int(guest_raw) - 1]["guest_id"]
        else:
            guest_id = guest_raw
        try:
            decision_raw, decision_control = self._readline_with_controls(
                f"'{guest_id}' -- [1] annehmen  [2] ablehnen: ",
                context="Gast-Erschaffung entscheiden",
            )
        except EndOfInput:
            self._print("\nEntscheidung abgebrochen (EOF) -- keine Aenderung.")
            return
        if decision_control in ("zurueck", "abbrechen", "pause"):
            self._print("Entscheidung abgebrochen -- keine Aenderung.")
            return
        decision_raw = decision_raw.strip()
        if decision_raw in ("1", "annehmen"):
            self._cmd_gast_erschaffung_annehmen([guest_id])
        elif decision_raw in ("2", "ablehnen"):
            self._cmd_gast_erschaffung_ablehnen([guest_id])
        else:
            self._print(f"Unbekannte Auswahl {decision_raw!r} -- keine Entscheidung getroffen.")

    def _cmd_gast_erschaffung_dialog_menu(self) -> None:
        """R4 U2 (01_NACHZUG.md U2 Punkt 3): Menue-Vorstufe zu
        `_cmd_gast_erschaffung_dialog` fuer den anfragenden Gast selbst --
        nutzt den bereits bekannten zuletzt angefragten Betreiber
        (`self._last_creation_request_operator_id`, von `_cmd_gast_
        erschaffung_anfragen` gesetzt) statt die rohe `gast-erschaffung-
        dialog <operator_id>`-Syntax zu verlangen. Derselbe unveraenderte
        Dienst dahinter (`ensure_valid_grant` entscheidet weiterhin allein
        ueber die tatsaechliche Freigabe, kein Bypass)."""
        operator_id = self._last_creation_request_operator_id
        if operator_id is None:
            self._print(
                "Keine zuletzt gestellte eigene Erschaffungsanfrage bekannt -- zuerst "
                "'[charaktere] -> Gast-Erschaffungsanfrage an Betreiber stellen'."
            )
            return
        self._cmd_gast_erschaffung_dialog([operator_id])

    def _cmd_gast_erschaffung_annehmen(self, args: list[str]) -> None:
        """HOST-ONLY (F4 §1): bindet GENAU DIESEN Gast + GENAU EINEN
        Erschaffungsvorgang (Generation) dauerhaft -- die EINZIGE
        Autoritaet, die `_cmd_gast_erschaffung_dialog` einen GM-Aufruf
        erlaubt."""
        self._require_host("Gast-Erschaffung freigeben")
        if self.run_dir is None:
            self._print("Freigabe erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        if not args:
            self._print("Benutzung: 'gast-erschaffung-annehmen <guest_id>'.")
            return
        guest_id = args[0]
        try:
            record = creation_grants.decide_creation_request(
                self.run_dir, operator_id=self.participant_id, guest_id=guest_id, approve=True,
            )
        except creation_grants.CreationGrantError as e:
            self._print(f"Freigabe abgelehnt: {e}")
            return
        self._print(f"Gast '{guest_id}' freigegeben (Generation {record['generation']}).")

    def _cmd_gast_erschaffung_ablehnen(self, args: list[str]) -> None:
        """HOST-ONLY (F4 §2 Gegenstueck zu `_cmd_gast_erschaffung_annehmen`)."""
        self._require_host("Gast-Erschaffung ablehnen")
        if self.run_dir is None:
            self._print("Ablehnung erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        if not args:
            self._print("Benutzung: 'gast-erschaffung-ablehnen <guest_id>'.")
            return
        guest_id = args[0]
        try:
            creation_grants.decide_creation_request(
                self.run_dir, operator_id=self.participant_id, guest_id=guest_id, approve=False,
            )
        except creation_grants.CreationGrantError as e:
            self._print(f"Ablehnung nicht moeglich: {e}")
            return
        self._print(f"Gast '{guest_id}' abgelehnt.")

    def _cmd_gast_erschaffung_stop(self, args: list[str]) -> None:
        """R4 FIX3 (B2/G4, GUEST-OPERATOR.md B2/STOP-BOUNDARY-Kontext):
        HOST-ONLY -- adressierter Betreiberstop fuer GENAU die bereits
        freigegebene (`status="approved"`) Generation von `guest_id`,
        erreichbar waehrend der Erschaffungsrequest noch OFFEN ist (der
        Gast kann mitten in seinem eigenen, blockierenden Dialogaufruf
        stecken -- dieser Befehl laeuft trotzdem sofort, weil er NUR den
        gemeinsamen Entscheid-Slot adressiert, nicht den laufenden
        GM-Call selbst unterbricht). Anders als `_cmd_gast_erschaffung_
        ablehnen` (nur fuer eine noch unentschiedene `requested`-Anfrage)
        wirkt dieser Befehl auf eine BEREITS angenommene Freigabe -- der
        bisher fehlende Weg, eine `approved`-Generation zu widerrufen
        (B2 "Grant-Service widerruft nur requested, nicht approved").
        Reuse des bestehenden Stop-/Entscheidmechanismus (`creation_
        service.request_creation_stop`, derselbe atomare Slot wie `try_
        commit_creation_accept` in `_finish_granted_guest_creation`) --
        gebunden an Operation/Generation statt Tischidentitaet, kein
        zweiter Erschaffungsloop."""
        self._require_host("Gast-Erschaffung stoppen")
        if self.run_dir is None:
            self._print("Stop erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        if not args:
            self._print("Benutzung: 'gast-erschaffung-stop <guest_id>'.")
            return
        guest_id = args[0]
        try:
            payload = creation_grants.request_creation_stop(
                self.run_dir, operator_id=self.participant_id, guest_id=guest_id,
            )
        except creation_grants.CreationGrantError as e:
            self._print(f"Stop nicht moeglich: {e}")
            return
        decided = payload.get("decision")
        generation = payload.get("generation")
        if decided == "stopped":
            self._print(
                f"Betreiber-Stop fuer Gast '{guest_id}' (Generation {generation}) gesetzt -- "
                "dieser Entwurf ist jetzt terminal (keine weitere Frage/Publikation)."
            )
        elif decided == "accepted":
            self._print(
                f"Betreiber-Stop fuer Gast '{guest_id}' (Generation {generation}) registriert, ABER "
                "die Fertigstellung hat den gemeinsamen Entscheid bereits VOR diesem Stop gewonnen "
                "('accepted') -- die bereits angenommene Figur wird NICHT zurueckgerollt."
            )
        else:
            self._print(
                f"Betreiber-Stop fuer Gast '{guest_id}' (Generation {generation}) registriert "
                f"(gemeinsamer Entscheid bereits auf {decided!r} gefallen) -- kein weiterer Effekt."
            )

    def _cmd_gast_erschaffung_abbrechen(self, args: list[str]) -> None:
        """F4 §4: expliziter, DURABLER Abbruch GENAU DIESES freigegebenen
        Erschaffungsvorgangs -- ein EIGENER Befehl, AUSSERHALB des
        laufenden Dialogprompts. '/abbrechen' INNERHALB des Dialogs
        (`_cmd_gast_erschaffung_dialog`s `_guest_get_reply`) bleibt
        UNVERAENDERT der dokumentierte, nur-lokale Verwurf des gerade
        offenen Schritts (s. `_control_help_text`) -- dieser Befehl hier
        ist die GEFORDERTE durable Variante: `onboarding.abandon` markiert
        den Entwurf endgueltig, eine spaetere Antwort/Recovery/Korrektur
        kann ihn danach NICHT mehr als Figur veroeffentlichen (`onboarding.
        complete_with_save`s abandoned-Guard), UND `ensure_valid_grant`
        lehnt eine erneute Wiederaufnahme derselben Generation danach
        strukturell ab (erneute Betreiberfreigabe erforderlich)."""
        if not args:
            self._print("Benutzung: 'gast-erschaffung-abbrechen <operator_id>'.")
            return
        operator_id = args[0]
        # R3 G3: dieselbe `run_dir`-Autoritaet wie bei Anfrage/Entscheid/
        # Dialog (s. `_creation_authority`) -- sonst wuerde ein hostloser,
        # ueber `register_guest_terminal` angeschlossener Gast hier seine
        # EIGENE (leere) run_dir pruefen statt der ANBIETER-Grant-Wurzel.
        # `onboarding_dir` bleibt bewusst `self.onboarding_dir` (s.
        # `_creation_authority`-Docstring).
        _authority, run_dir = self._creation_authority(operator_id)
        if run_dir is None:
            self._print("Abbruch erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        try:
            generation = creation_grants.ensure_valid_grant(
                run_dir, self.onboarding_dir, operator_id=operator_id, guest_id=self.participant_id,
            )
        except creation_grants.CreationGrantError as e:
            self._print(f"Abbruch nicht moeglich: {e}")
            return
        onboarding_key = creation_grants.guest_onboarding_key(self.participant_id, generation)
        # R3 G4/B3b (GUEST-OPERATOR.md B3b "idempotente Fertigstellung
        # dauerhaft blockiert"): VOR dem durablen `onboarding.abandon` den
        # Onboarding-State lesen (reine Lesefunktion, kein Seiteneffekt).
        # Eine bereits ANGENOMMENE Figur (`status=="completed"`, echter
        # `final_save` vorhanden) darf dieser Befehl NICHT mehr auf
        # "abandoned" setzen -- sonst lehnt `ensure_valid_grant` danach
        # jede weitere Wiederaufnahme als "veraltet" ab und der Zweig
        # `state.status=="completed" -> _finish_granted_guest_creation`
        # (oben, ~6082-6087) wird nie mehr erreicht (idempotente
        # Fertigstellung dauerhaft blockiert). Nur ein noch unverbindlicher
        # Entwurf (in_progress/kein State) wird wie bisher durabel
        # aufgegeben.
        state = onboarding.peek(self.onboarding_dir, onboarding_key)
        if state is not None and state.status == "completed":
            self._print(
                "Gast-Erschaffung nicht abbrechbar: die Ergebnisfassung wurde bereits angenommen -- "
                "ein Entwurfs-Abbruch wuerde die noch offene Fertigstellung blockieren. Mit "
                f"'gast-erschaffung-dialog {operator_id}' idempotent fertigstellen (KEIN Verwurf "
                "einer bereits angenommenen Figur)."
            )
            return
        try:
            onboarding.abandon(self.onboarding_dir, onboarding_key)
        except ValueError as e:
            self._print(f"Abbruch nicht moeglich: {e}")
            return
        self._print(
            "Gast-Erschaffung abgebrochen (durabel) -- dieser Entwurf kann NICHT mehr als Figur "
            "veroeffentlicht werden, auch nicht durch eine spaete Antwort/Wiederaufnahme."
        )

    def _cmd_gast_erschaffung_dialog(self, args: list[str]) -> None:
        """F4 §2/§3: echter Terminaldialog fuer eine Betreiber-freigegebene
        Gast-Erschaffung OHNE vorab mitgebrachtes JSON. Reuse von
        `core.creation_service.run_admitted_creation_dialog` (derselbe
        GM-Turn-/Admission-/Requestledger-/Korrekturmechanismus wie der
        Hostpfad `_cmd_new_or_switch_character`, KEIN zweiter
        Erschaffungsloop) -- GENAU EIN zusaetzlicher Unterschied: VOR jedem
        Aufruf (auch jeder Wiederaufnahme) prueft `creation_grants.ensure_
        valid_grant` einen durablen Betreiber-Grant. Fehlend/abgelehnt/
        fremd/veraltet -> kein GM-Aufruf, kein Save (F4 §2). `host_capable`
        spielt dabei STRUKTURELL keine Rolle (kein Bypass, s. F4-Report).

        R3 G3 (GUEST-OPERATOR.md B2): der Dialog laeuft mit der
        `gm_transport_factory`/`run_dir` der ANBIETER-Autoritaet aus
        `_creation_authority` -- bei einem ueber `register_guest_terminal`
        angeschlossenen hostlosen Gast ist das die registrierte Host-
        Session; ein Gast mit eigenem Host-Stack (Rueckwaertskompatibel,
        keine Registrierung) bleibt bei seiner EIGENEN Konfiguration. Die
        Ein-/Ausgabe (`self._readline_with_controls`/`self._print` in
        `_guest_get_reply` unten) UND der Dialog-Scratch/Abschluss
        (`onboarding_dir`, s. `_creation_authority`-Docstring) bleiben
        IMMER DIESE (Gast-)Session -- der Gast bedient seinen Dialog an
        seinem EIGENEN Terminal und seiner EIGENEN privaten Onboarding-
        Wurzel, nur die SL-Anbindung/Grant-Autoritaet kommt vom Anbieter."""
        if not args:
            self._print("Benutzung: 'gast-erschaffung-dialog <operator_id>'.")
            return
        operator_id = args[0]
        authority, run_dir = self._creation_authority(operator_id)
        if run_dir is None:
            self._print("Gast-Erschaffung erfordert eine konfigurierte Laufumgebung (run_dir).")
            return
        try:
            generation = creation_grants.ensure_valid_grant(
                run_dir, self.onboarding_dir, operator_id=operator_id, guest_id=self.participant_id,
            )
        except creation_grants.CreationGrantError as e:
            self._print(f"Gast-Erschaffung abgelehnt (kein gueltiger Betreiber-Grant): {e}")
            return
        onboarding_key = creation_grants.guest_onboarding_key(self.participant_id, generation)
        state = onboarding.start_or_resume(self.onboarding_dir, onboarding_key)
        if state.status == "completed":
            # F4 §5: unterbrochene Veroeffentlichung -- dieselbe, bereits
            # real erhaltene `final_save`-Fassung idempotent fertigstellen,
            # KEIN zweiter GM-Aufruf.
            self._finish_granted_guest_creation(
                state.final_save, generation, operator_id, grant_run_dir=run_dir,
            )
            return
        if authority.gm_transport_factory is None:
            self._print(
                "Gast-Erschaffung erfordert eine konfigurierte SL-Anbindung (gm_transport_factory) "
                "fuer den echten Erschaffungsdialog -- hier nicht konfiguriert (weder eigene noch "
                "ueber den Anbieter registrierte), kein Dialogstart."
            )
            return
        import inspect
        try:
            accepts_id = len(inspect.signature(authority.gm_transport_factory).parameters) >= 1
        except (TypeError, ValueError):
            accepts_id = False
        onboarding_chat_id = f"onboarding-{onboarding_key}"
        try:
            gm_transport = (
                authority.gm_transport_factory(onboarding_chat_id)
                if accepts_id else authority.gm_transport_factory()
            )
        except Exception:
            self._print(self._opaque_boundary_error("Gast-Erschaffung: SL-Anbindung nicht verfuegbar"))
            return
        self._print("Gast-Erschaffungsdialog gestartet/fortgesetzt (echter SL-Dialog, fortsetzbar, kein JSON noetig).")
        turn_idx = len(state.steps)
        initial_outgoing = state.steps[-1]["answer"] if state.steps else (
            "Ich moechte als Gast einen neuen Chrononauten erschaffen. "
            "Fuehre mich Schritt fuer Schritt durch die Erschaffung."
        )

        def _guest_get_reply(_turn_idx: int, _sl_text: str) -> ReplyResult:
            # F4 §4: derselbe zentrale Leser wie am Hostpfad
            # (`_readline_with_controls`) -- '?'/'/hilfe'/'/stand'/'/verlauf'
            # werden DORT bereits lokal beantwortet. '/zurueck'/'/abbrechen'/
            # '/pause' bleiben HIER bewusst UNVERAENDERT der dokumentierte,
            # nur-lokale Verwurf des gerade offenen Schritts (s.
            # `_control_help_text`: "/abbrechen ... verwirft NUR die gerade
            # offene, unbestaetigte Eingabe ... NIEMALS werden dabei schon
            # gespeicherte Daten geloescht") -- EXAKT dasselbe Verhalten wie
            # der bestehende Hostpfad `_human_get_reply`, keine abweichende
            # Bedeutung dieses dokumentierten Steuertokens. Der DURABLE,
            # endgueltige Abbruch GENAU dieser Operation (F4 §4) ist ein
            # EIGENER, expliziter Befehl ausserhalb dieses Prompts (s.
            # `_cmd_gast_erschaffung_abbrechen`), NICHT dieses Steuertoken.
            raw, control = self._readline_with_controls(
                "Deine Antwort: ", context="Gast-Erschaffungsantwort",
            )
            if control in ("zurueck", "abbrechen", "pause"):
                self._print(
                    "Lokal verarbeitet -- diese Steuerzeile wird NICHT als Antwort an die SL "
                    "gesendet. Fortschritt bleibt erhalten, spaeter fortsetzbar (fuer einen "
                    "durablen Abbruch dieses Vorgangs: eigener Befehl 'gast-erschaffung-abbrechen')."
                )
                return ReplyResult(kind="paused", reason=f"guest_local_{control}")
            return ReplyResult(kind="answer", text=raw)

        outcome = run_admitted_creation_dialog(
            run_dir=run_dir, onboarding_dir=self.onboarding_dir, participant_id=onboarding_key,
            turn_idx_start=turn_idx, initial_outgoing=initial_outgoing, gm_transport=gm_transport,
            get_reply=_guest_get_reply, harvest_validator=ZeitrissHarvestValidator(),
            print_fn=self._print, role="creation_dialog",
            # R5 A (01_NACHZUG.md §2): der laufende innere Dialog honoriert VOR
            # jedem weiteren Request denselben adressierten Betreiber-Stop fuer
            # GENAU diese Operation+Generation (nicht nur die einmalige
            # ensure_valid_grant-Pruefung am Dialogeintritt oben). Gewinnt der
            # Stop, endet der Dialog terminal ('stopped'), KEIN dritter Request.
            stop_check=lambda: creation_grants.creation_stop_committed(
                run_dir, operator_id=operator_id, guest_id=self.participant_id, generation=generation,
            ),
        )
        if outcome.status == "completed":
            self._finish_granted_guest_creation(
                outcome.save_block, generation, operator_id, grant_run_dir=run_dir,
            )

    def _finish_granted_guest_creation(
        self, save_block: dict, generation: int, operator_id: str | None = None,
        *, grant_run_dir: "Path | None" = None,
    ) -> None:
        """F4 §3/§5: schlanker, idempotenter Publikationsabschluss fuer
        eine Betreiber-freigegebene Gast-Erschaffung -- reuse derselben
        Domaenen-Primitiven wie der Hostpfad `_finish_new_character_
        creation` (catalog.register/store_figure_save/bind_for_section,
        onboarding.ensure_participant_persona_state, core.store.publish_
        current_save, Auftragsbindung-Claim `onboarding.record_attempt_
        claim`/`attempt_claim_matches`) -- ABSICHTLICH eine EIGENE,
        schlankere Funktion statt desselben Methodenaufrufs:
        `_finish_new_character_creation` ruft am Ende `_invite_persona_
        fresh_start()` (reine Hostaktion, `_require_host`-gegated) -- fuer
        einen Gast (`host_capable=False`) STRUKTURELL nicht erreichbar und
        ausserhalb des F4-Umfangs. Reuse der Save-Veroeffentlichung bleibt
        gewahrt (dieselben Primitiven, kein zweiter Publikationsweg) -- nur
        die host-spezifischen Aktivfiguren-Wechsel-/Sperr-/Einladungsteile
        entfallen (ein frisch freigegebener Gast hat per Definition noch
        keine andere aktive Figur zum Wechseln/Sperren).

        R3 G4/B3a (GUEST-OPERATOR.md B3a "publiziert OHNE erneute Grant-
        Pruefung"): der Grant wurde bisher nur EINMAL vor dem (unter
        Umstaenden mehrschrittigen, GM-blockierenden) Dialog geprueft.
        Wird der Grant waehrend eines offenen Dialogs/Retries vom Betreiber
        zwischenzeitlich abgebrochen (`onboarding.abandon` auf derselben
        Generation), durfte das Ergebnis trotzdem noch publiziert werden.
        Deshalb hier -- VOR jedem Katalog-/Current-Write -- `creation_
        grants.ensure_valid_grant` ERNEUT fuer genau (`operator_id`,
        `self.participant_id`) pruefen; derselbe Grantdienst wie am
        Dialogeinstieg, keine zweite Autoritaet. `operator_id` additiv mit
        Default `None` (bestehende direkte Retry-Aufrufer bytegleich, s.
        `test_zr_betreiber_r2_f4_gast_erschaffung_produktweg_2026_11_04.py`
        `_finish_granted_guest_creation(block, 1)`): nur WENN der Aufrufer
        (die beiden echten Produktaufrufstellen oben) den Betreiber kennt
        und mitgibt, wird erneut geprueft. `grant_run_dir` (R3 G3, additiv,
        Default `None` -> `self.run_dir`): die ECHTE Grant-`run_dir`-
        Autoritaet kann bei einem ueber den Anbieter laufenden Dialog
        (`_creation_authority`) von `self` abweichen (ANBIETER- statt
        Gast-Wurzel) -- die beiden Aufrufstellen in `_cmd_gast_
        erschaffung_dialog` geben sie explizit mit; der direkte Testaufruf
        oben bleibt beim alten Fallback. `onboarding_dir` fuer den
        Grant-Check bleibt dagegen IMMER `self.onboarding_dir` (dieselbe
        Begruendung wie in `_creation_authority`: `guest_onboarding_key`
        bindet Generation 1 an die PLAIN-Gastkennung in der EIGENEN
        Onboarding-Wurzel)."""
        if operator_id is not None:
            effective_grant_run_dir = grant_run_dir if grant_run_dir is not None else self.run_dir
            try:
                current_generation = creation_grants.ensure_valid_grant(
                    effective_grant_run_dir,
                    self.onboarding_dir,
                    operator_id=operator_id, guest_id=self.participant_id,
                )
            except creation_grants.CreationGrantError as e:
                self._print(
                    f"Gast-Erschaffung nicht publiziert: Grant ist zwischenzeitlich ungueltig "
                    f"geworden ({e}) -- kein Katalog-/Current-Write, Vorgang bleibt ehrlich offen."
                )
                return
            # R5 A (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R5, 01_NACHZUG.md §2,
            # GUEST-OPERATOR.md §3 "Erwartete Generation ist am Abschluss nicht
            # verglichen"): `ensure_valid_grant` liefert die Generation des
            # AKTUELLEN Grants; die hier abzuschliessende Operation laeuft aber
            # auf der beim Dialogeintritt gebundenen `generation`. Weicht der
            # aktuelle Grant (z.B. eine zwischenzeitlich neu freigegebene
            # Generation derselben Betreiber-/Gastkombination) davon ab, darf er
            # diesen ALTEN laufenden Versuch NICHT freigeben -- kein Katalog-/
            # Current-Write, Vorgang bleibt ehrlich offen. Bei identischer
            # Generation (normaler Fall, idempotenter completed-Retry) aendert
            # sich nichts. Keine kuenstliche nachtraegliche Invalidierung eines
            # bereits angenommenen 'completed'-Grants: hier wird nur die
            # Generationsbindung geprueft, kein 'accepted'-Entscheid widerrufen.
            if current_generation != generation:
                self._print(
                    f"Gast-Erschaffung nicht publiziert: der aktuell gueltige Grant bindet eine "
                    f"andere Generation ({current_generation}) als dieser laufende Vorgang "
                    f"(Generation {generation}) -- ein neuer Grant einer anderen Generation gibt "
                    "diesen alten Versuch nicht frei. Kein Katalog-/Current-Write, Vorgang offen."
                )
                return
        ps_store = None
        if self.run_dir is not None and self.states_dir is not None and self.schema_path is not None:
            from ..core.persona_state import PersonaStateStore
            from ..core import store as core_store
            ps_store = PersonaStateStore(schema_path=self.schema_path)
            # Noch vor der Annahme pruefen. Ein identischer Retry
            # schreibt nur den Persona-State, keine neue Version.
            try:
                already_current = (
                    core_store._run_id_or_raise(self.run_dir) is not None
                    and core_store._json_values_equal(
                        core_store.load_current_save(
                            self.run_dir, self.participant_id, ps_store, self.states_dir,
                        ),
                        save_block,
                    )
                )
                if already_current:
                    core_store.preflight_persona_target(self.states_dir, self.participant_id)
                else:
                    core_store.preflight_current_save(
                        self.run_dir, self.participant_id, save_block, ps_store, self.states_dir,
                    )
            except (*core_store._PREPARATION_ERRORS, core_store.CurrentSaveUnavailableError):
                self._print("Gast-Erschaffung angehalten: Speicherziel nicht verfuegbar. Vorgang bleibt offen.")
                return
        if operator_id is not None:
            # R4 FIX3 (B2/G4): Stop und verbindliche Annahme ordnen sich an
            # EINER gemeinsamen dauerhaften Entscheidung -- `ensure_valid_
            # grant` oben ist nur ein (bereits gefallenen Entscheid lesender)
            # Fast-Pfad; der eigentliche Race wird HIER atomar entschieden
            # (`try_commit_table_decision`s `O_CREAT|O_EXCL`, derselbe
            # Mechanismus wie `store.complete_section` vs. `table_admission.
            # request_table_stop`). Gewinnt ein zwischenzeitlich gesetzter
            # Betreiber-Stop (`request_creation_stop`) dieses Rennen, bleibt
            # dieser Entwurf terminal: die Antwort ist bereits durabel
            # verbucht (Onboarding-Steps/Request-Ledger, unveraendert), aber
            # KEIN Katalog-/Current-Write, kein weiterer Dialogschritt
            # (`ensure_valid_grant` lehnt danach strukturell ab). Ein bereits
            # EIGENER frueherer Gewinn ('accepted', idempotenter Retry)
            # laesst die Publikation unveraendert durch.
            _accept_won, accept_decision = creation_grants.try_commit_creation_accept(
                effective_grant_run_dir, operator_id=operator_id, guest_id=self.participant_id,
                generation=generation,
            )
            if accept_decision.get("decision") != "accepted":
                self._print(
                    f"Gast-Erschaffung nicht publiziert: ein Betreiber-Stop hat den gemeinsamen "
                    f"Entscheid fuer Generation {generation} bereits gewonnen -- dieser Entwurf ist "
                    "terminal, kein Katalog-/Current-Write, keine weitere Frage/Erschaffungsrequest."
                )
                return
        candidate_char_id = zeitriss_saves.block_char_id(save_block)
        if candidate_char_id is None:
            self._print(
                "Gast-Erschaffung nicht abschliessbar: der uebernommene Save enthaelt keine "
                "auswertbare Chrononaut-ID -- kein Katalog-/Current-Write, Vorgang bleibt offen."
            )
            return
        attempt_key = creation_grants.guest_attempt_claim_key(self.participant_id)
        existing_registration = catalog.find_registration(self.catalog_dir, candidate_char_id)
        if existing_registration is not None:
            if existing_registration.participant_id != self.participant_id:
                self._print(
                    f"Gast-Erschaffung angehalten: char_id={candidate_char_id} ist bereits einem "
                    f"anderen Teilnehmer ({existing_registration.participant_id!r}) zugeordnet -- "
                    "kontrollierter Konflikt, kein automatisches Uebernehmen/Umbenennen."
                )
                return
            if not onboarding.attempt_claim_matches(
                self.onboarding_dir, attempt_key, generation=generation, char_id=candidate_char_id,
            ):
                self._print(
                    f"Gast-Erschaffung angehalten: char_id={candidate_char_id} gehoert nicht "
                    "nachweislich zu diesem freigegebenen Erschaffungsvorgang -- kontrollierter "
                    "Konflikt, kein automatischer Erfolg."
                )
                return
        onboarding.record_attempt_claim(
            self.onboarding_dir, attempt_key, generation=generation, char_id=candidate_char_id,
        )
        own_archive_before = catalog.load_figure_save(self.catalog_dir, self.participant_id, candidate_char_id)
        if own_archive_before is not None and own_archive_before != save_block:
            self._print(
                f"Gast-Erschaffung angehalten: char_id={candidate_char_id} hat bereits ein "
                "abweichendes, eigenes Figuren-Archiv -- kontrollierter Konflikt, kein "
                "automatisches Ueberschreiben."
            )
            return
        catalog.register(self.catalog_dir, catalog.CatalogEntry(
            participant_id=self.participant_id, chrononaut_id=candidate_char_id, persona_key=self.participant_id,
        ))
        if own_archive_before is None:
            catalog.store_figure_save(self.catalog_dir, self.participant_id, candidate_char_id, save_block)
        if ps_store is not None:
            onboarding.ensure_participant_persona_state(
                ps_store, self.states_dir, self.participant_id, candidate_char_id, save_block,
            )
            if not already_current:
                core_store.publish_current_save(
                    self.run_dir, self.participant_id, save_block, ps_store, self.states_dir,
                )
        try:
            catalog.bind_for_section(self.catalog_dir, self.participant_id, candidate_char_id, has_open_section=False)
        except catalog.ActiveBindingError:
            self._print(
                f"Gast-Erschaffung abgeschlossen: char_id={candidate_char_id}. Aktive Figur hat einen "
                "offenen Abschnitt -- neue Figur bleibt INAKTIV registriert (Savebytes gesichert)."
            )
            return
        self._print(f"Gast-Erschaffung abgeschlossen: char_id={candidate_char_id}. Figur ist jetzt tischbereit.")

    def _local_round_select_mode(self) -> str | None:
        """R4 U1-Teil-B (01_NACHZUG.md U1 Punkt 4): eigener Schritt-Helfer
        fuer die Moduswahl (vorher inline in `_cmd_local_round_setup`) --
        bleibt bei ungueltiger Eingabe in diesem Schritt (erklaert, fragt
        dieselbe Zeile erneut), statt die gesamte Einrichtung abzubrechen.
        '/zurueck' bleibt hier ebenfalls im Schritt, da dies der erste
        Schritt des gefuehrten Aufbaus ist (kein Vorgaenger).

        G02/P02 (General-Befund 'P02_HELP_ABORTS_ROUND_SETUP'): nutzt den
        gemeinsamen kontextbewussten Leser (`_readline_with_controls`) --
        '?'/'/hilfe' zeigen dieselbe lokale Kontexthilfe und fragen DIESELBE
        Zeile erneut ab. Kein Zugverbrauch, kein GM-/Persona-Call."""
        while True:
            try:
                mode, control = self._readline_with_controls(
                    "Lokale Runde einrichten -- [1] Allein mit KI-Mitspielern "
                    "[2] Mehrere Menschen an diesem Geraet: ",
                    context="Runde einrichten",
                )
            except EndOfInput:
                self._print("\nEinrichtung abgebrochen (EOF) -- kein Spielstart, keine Aenderung.")
                return None
            if control == "zurueck":
                self._print("Bereits am ersten Schritt dieser Einrichtung -- keine weitere Stufe zurueck.")
                continue
            if control in ("abbrechen", "pause"):
                self._print("Einrichtung abgebrochen -- kein Spielstart, keine Aenderung.")
                return None
            mode = mode.strip()
            if mode in ("1", "2"):
                return mode
            self._print(f"Schritt nicht abgeschlossen -- unbekannte Auswahl {mode!r}. Bitte [1] oder [2] waehlen.")

    def _cmd_local_round_setup(self) -> None:
        """A24 R2 (02_AUFTRAG_A24_BEDIENGRENZE.md §R2, 11 §8): gefuehrter
        Einrichtungsweg fuer die lokale Runde -- fragt 'allein mit KI' oder
        'mehrere Menschen', laesst vorhandene lokale Teilnehmer sichtbar
        auswaehlen bzw. nach bewusster Eingabe ueber die vorhandene Registry
        registrieren, zeigt pro Mensch die eigene Figur aus vorhandenen
        Zuordnungen und laesst sie ausdruecklich bestaetigen, zeigt
        ausgewaehlte KIs + angefragten Leader + eine 1-5-Zusammenfassung
        einschliesslich Leader und laesst die letzte Startwahl bestaetigen,
        bestaetigt vor jeder Uebergabe des geteilten Terminals an einen
        WEITEREN Menschen dessen Name/Figur, und ruft danach UNVERAENDERT
        `_cmd_local_round` mit der fertigen Tokenliste auf -- der bestehende
        Einladungs-/Consentweg, die Tischanlage und die Kernrunde bleiben
        dadurch strukturell unveraendert (keine zweite Spielengine/
        Fokuspersistenz). Abbrechen/EOF an jedem Schritt ist ein klarer Halt
        ohne KI-Ersatz und ohne jede Aenderung.

        R4 U1-Teil-B (01_NACHZUG.md U1 Punkt 4, PLAYER-UX-REVIEW.md F1):
        vorher eine lineare Kette, die `/zurueck` pauschal wie `/abbrechen`
        behandelte (Komplettabbruch statt der von der Hilfe versprochenen
        'eine Ebene zurueck'). Jetzt ein Schrittindex-Zustandsautomat
        (`STEP_MODE` -> `STEP_HUMANS` (nur Modus 2) -> `STEP_FIGURES`
        (je Mensch) -> `STEP_AI` -> `STEP_LEADER` -> `STEP_SUMMARY`):
        jede Teilstufe wirft bei '/zurueck' `_SetupStepBack`, das hier
        GENAU EINE Stufe zurueckspringt und `human_ids`/`ai_tokens`/
        `leader_choice` sowie den Fortschritt je Mensch
        (`figure_idx`) unveraendert haelt -- bereits bestaetigte Figuren
        werden beim Zuruecklaufen NICHT rueckwirkend geloescht (reiner
        Lesezugriff `_resolve_member`, kein Write). '/abbrechen'/'/pause'/
        EOF beenden weiterhin den GESAMTEN Aufbau (unveraendert). Der
        `_require_host`-Gate, Consent/Save/Tischanlage und der abschliessende
        `_cmd_local_round`-Aufruf bleiben STRUKTURELL unveraendert.

        ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2, Gate-
        Punkt 2): Methodeneintritt-Gate -- Solo-mit-KI UND Anbieten/
        Personas-Einladen SIND Hostaktionen, die `_require_host` hier
        VOR jeder Eingabe/jedem Lesezugriff sperrt (Gastmodus: 0 Calls,
        0 Prompts)."""
        self._require_host("Lokale Runde einrichten (Solo mit KI / Mitspieler anbieten)")

        STEP_MODE, STEP_HUMANS, STEP_FIGURES, STEP_AI, STEP_LEADER, STEP_SUMMARY = range(6)
        step = STEP_MODE
        mode: str | None = None
        human_ids: list[str] = [self.participant_id]
        figure_idx = 0
        ai_tokens: list[str] | None = None
        leader_choice: str | None = None

        while True:
            if step == STEP_MODE:
                mode = self._local_round_select_mode()
                if mode is None:
                    return
                human_ids = [self.participant_id]
                figure_idx = 0
                step = STEP_HUMANS if mode == "2" else STEP_FIGURES
                continue

            if step == STEP_HUMANS:
                try:
                    selected = self._local_round_select_humans(current=human_ids)
                except _SetupStepBack:
                    step = STEP_MODE
                    continue
                if selected is None:
                    return
                human_ids = selected
                figure_idx = 0
                step = STEP_FIGURES
                continue

            if step == STEP_FIGURES:
                if figure_idx >= len(human_ids):
                    step = STEP_AI
                    continue
                pid = human_ids[figure_idx]
                try:
                    confirmed_figure = self._local_round_confirm_figure(pid)
                except _SetupStepBack:
                    if figure_idx > 0:
                        figure_idx -= 1
                    else:
                        step = STEP_HUMANS if mode == "2" else STEP_MODE
                    continue
                if not confirmed_figure:
                    return
                figure_idx += 1
                continue

            if step == STEP_AI:
                try:
                    selected_ai = self._local_round_select_ai(current=ai_tokens)
                except _SetupStepBack:
                    step = STEP_FIGURES
                    figure_idx = max(0, len(human_ids) - 1)
                    continue
                if selected_ai is None:
                    return
                ai_tokens = selected_ai
                step = STEP_LEADER
                continue

            if step == STEP_LEADER:
                try:
                    leader_choice = self._local_round_select_leader(ai_tokens)
                except _SetupStepBack:
                    step = STEP_AI
                    continue
                if leader_choice is None:
                    return
                step = STEP_SUMMARY
                continue

            # STEP_SUMMARY
            try:
                summary_confirmed = self._local_round_show_summary(human_ids, ai_tokens, leader_choice)
            except _SetupStepBack:
                step = STEP_LEADER
                continue
            if not summary_confirmed:
                return
            break

        confirmed_focus = self.participant_id
        for pid in human_ids:
            if pid == self.participant_id:
                continue
            if not self._local_round_handoff(pid):
                return
            confirmed_focus = pid

        guest_tokens = self._local_round_build_tokens(human_ids, ai_tokens, leader_choice)
        self._cmd_local_round(guest_tokens, guided=True, initial_focus=confirmed_focus)

    def _cmd_local_round(
        self, guest_tokens: list[str] | None = None, *, guided: bool = False,
        initial_focus: str | None = None, allow_operator_mode: bool = False,
        force_operator_mode: bool = False, operator_leader_id: str | None = None,
    ) -> None:
        """I1/I3: gemeinsam an diesem Geraet spielen. Nutzt -- sofern
        konfiguriert -- GENAU `core.app_service.run_play_session`, denselben
        Call-Pfad wie `lab/runner.LabRunner.run_section` (A4).

        F2/K5 (WEGKARTE BLOCKER 2, 02 §8 "1-5 MENSCHEN UND KI-PERSONAS"):
        `guest_tokens` (aus 'l <id> ...' in derselben Auswahlzeile, s.
        `run()`) laedt weitere Teilnehmer VOR dem Tischstart ein -- ein
        blosser Teilnehmer-Name lauft als weiterer MENSCH am selben Geraet
        mit (geteiltes Terminal, eigener Eingabeprompt je Zug); ein Token
        'persona:<id>' laedt eine KI-Persona ueber `persona_driver_factory`
        ein (ohne konfigurierten Factory ehrliche Fehlermeldung, kein
        stiller Fallback). Genau der Mechanismus (Lobby-Join je Mitglied +
        Offer/Consent-Log + mehrere `chrononaut_ids`), den vorher nur der
        E2E-Testdialog manuell um `_cmd_local_round` HERUM nachbaute, sitzt
        jetzt IM Kommando selbst. Ohne `guest_tokens` bleibt der Solo-Weg
        unveraendert (Rueckwaertskompatibel zu P2F Test 08/09/10/11).

        A24 (WEGKARTE §8, 02 §4/11 §8 "KI-Leader: eigene modellbasierte
        Konsolidierung"): ein optionales FUEHRENDES Token `lead:persona:<id>`
        macht eine eingeladene Persona zum LEADER dieses Tisches statt des
        aufrufenden Menschen -- die Runtime behandelt jeden Leader (Mensch
        ODER Persona) bereits identisch (`core/runtime.py:act`/`controller.
        collect_decision`); die Persona muss die Leaderrolle zuerst ueber
        DENSELBEN Einladungs-/Gate-/Entscheidungsvertrag wie ein Gast
        annehmen -- ohne Zusage entsteht KEIN Tisch (kein KI-Ersatzleader
        ohne echte Entscheidung). Der aufrufende Mensch wird in diesem Fall
        selbst zum Gast (eigene Freigabe bereits durch den Kommandoaufruf
        gegeben, 02 §4: 'Mensch als Leader: eigene Freigabe' gilt spiegelbildlich
        fuer 'Mensch als bewusst zustimmender Gast eines KI-Leaders').

        A24 R2 (02_AUFTRAG_R2_R3.md §R2 'tatsaechliche Eingabeuebergabe'):
        `guided` (nur von `_cmd_local_round_setup` auf `True` gesetzt, der
        unveraenderte `l`-Tokenweg in `run()` ruft weiterhin ohne dieses
        Schluesselwort auf -- Default `False`) aktiviert einen FLUECHTIGEN,
        nur fuer DIESEN Aufruf gueltigen Fokuszeiger (`current_focus_pid`
        unten, reine Closure-Variable, keine Datei/kein Attribut): vor jeder
        TATSAECHLICHEN Eingabe eines anderen Menschen als des zuletzt
        bestaetigten zeigt `_local_round_handoff` (dieselbe Methode wie im
        Setup, kein Duplikat) Name/Teilnehmer-ID/Figur und verlangt eine
        bewusste Uebernahme -- das gilt fuer JEDEN Akteurwechsel inklusive
        der Rueckuebergabe an den aufrufenden Menschen, nicht nur den ersten.
        Lehnt der angefragte Mensch ab oder bricht per EOF ab, endet die
        Eingabe an der VORHANDENEN sicheren `EndOfInput`-Grenze (run():
        catch um 'g'/'l', s. dort) -- kein KI-Ersatz, kein nachtraeglich
        gewaehlter Ersatzleader, `table.leader`/Mitgliedschaft/Figur bleiben
        unberuehrt. Der bestehende `l`-Tokenweg bleibt dadurch OHNE neue
        Pflichtzeilen kompatibel (07 'l-Skriptweg bleibt ... kompatibel') --
        bei `guided=False` ist dieser gesamte Mechanismus wirkungslos.

        R2-Nachzug (F1 §3, independent-r1-review.md F1 "direkter Soloalias
        zu spaet gegatet"): `_require_host` steht hier als ALLERERSTE
        Anweisung -- VOR jedem `run_dir`/Laufumgebungscheck UND VOR
        `core_store.create_table_from_offer_log` weiter unten (das dort
        bereits Figuren sperrt + einen Tisch persistiert, s. `store.py`
        ~362-421). Ein Gast erreicht diese Methode ueber GENAU drei Wege
        (direktes `l` in `run()`, `_cmd_menu_fortsetzen`-Sologastfallback,
        `_cmd_table_start`/`_cmd_local_round_setup` -- beide bereits VORHER
        host-only gegatet) -- die erste Pruefung HIER deckt alle drei
        gleich, OHNE jeden Aufrufer einzeln nachruesten zu muessen. Das
        bestehende `_require_host` bei `_run_table_round` (`'Lokale Runde:
        SL-Anbindung (Spielzug)'`) bleibt UNVERAENDERT als Defense-in-
        depth bestehen -- kein Entfernen einer bestehenden Pruefung, nur
        eine fruehere ZUSAETZLICHE."""
        self._require_host("Lokale Runde starten/fortsetzen (Solo oder Mitspieler einladen)")
        # Preserve the actual last confirmed setup actor through consent and play.
        # This local value expires on return/exception; it is not a stored authority.
        current_focus_pid = (initial_focus or self.participant_id) if guided else None
        if self.run_dir is None or self.states_dir is None or self.schema_path is None or self.gm_transport_factory is None:
            self._print(
                "Lokale Runde erfordert eine konfigurierte Laufumgebung (run_dir/states_dir/"
                "schema_path) und eine SL-Anbindung (gm_transport_factory) — hier nicht "
                "konfiguriert, kein Spielstart (Live-Setup, s. docs/mmo-sim.md)."
            )
            return
        # N2-Nachzug r3 (General-Befund N2, 2026-11-27): das oeffentliche
        # 'l' (`_cmd_local_round([], allow_operator_mode=True)`) ist der
        # dritte echte Resume-Wiedereinstieg -- ein bereits durabel
        # 'stopped' entschiedener eigener gebundener Solo-Tisch muss HIER,
        # VOR jeder Tischerzeugung (`create_table_from_offer_log` weiter
        # unten), idempotent abgeschlossen statt durch einen Ersatzstart
        # verschluckt werden. NUR fuer den unveraenderten Solo-Alias-Weg
        # (kein `guest_tokens`, kein erzwungener Betreibermodus, kein
        # Operator-Leader) -- jede andere Kombination bleibt bytegleich.
        #
        # R3-Fixup (test_i4_current_readpaths.py:test_local_round_leader_
        # blocks_on_known_current_version_read_error): bewusst NICHT
        # `self._build_resume_card()` -- dessen `_resolve_active_save`-Read
        # auf den Current-Versionspfad wuerde HIER VORAB laufen und eine
        # einmalige, gezielt auf GENAU EINEN spaeteren Lesezugriff
        # (`_resolve_member` in `_run_table_round`) injizierte Leseunfaehig-
        # keit bereits hier verbrauchen -- der eigentliche, bereits
        # bestehende Autoritaetscheck weiter unten saehe den Fehler dann
        # nie mehr (stiller zweiter Leseversuch). Nur die fuer DIESEN Check
        # tatsaechlich noetigen zwei reinen Lesewerte (Chrononaut-Auswahl +
        # Lock-Tisch-ID) -- dieselben Primitiven, die auch `_build_resume_
        # card` selbst dafuer nutzt, OHNE deren zusaetzlichen Save-Read.
        if not guest_tokens and not force_operator_mode and operator_leader_id is None:
            resume_chrononaut_id = catalog.last_selected(self.catalog_dir, self.participant_id)
            if resume_chrononaut_id is not None:
                from ..core import store as core_store

                try:
                    resume_open_section_id = core_store.locked_table_id(self.run_dir, resume_chrononaut_id)
                except (OSError, ValueError):
                    resume_open_section_id = None
                if resume_open_section_id is not None:
                    bound = self._resolve_bound_table_for_resume(resume_chrononaut_id, resume_open_section_id)
                    if bound is not None and self._follow_through_authorized_discard(
                        bound, resume_chrononaut_id,
                    ):
                        return
        # H-D/H06 (Headless-/Lab-Lobbydurchstich, Bau-GO 2026-09-27): ein
        # aktiver Lab-Lauf ist der alleinige Schreiber fuer dieses `run_dir`
        # -- die lokale Runde lehnt kontrolliert ab, statt heimlich zum
        # zweiten Simulationscontroller zu werden (s. `_cmd_lobby_initiative`,
        # identischer Guard).
        from ..lab.runner import active_lock_pid, process_holds_lab_lock
        pid = active_lock_pid(self.run_dir, exclude_pid=os.getpid())
        if pid is not None:
            self._print(
                f"Lokale Runde: ein aktiver Lab-Lauf (pid={pid}) kontrolliert diese Datenablage "
                "— kein zweiter schreibender Controller (H-D). Nur lesende Ansicht moeglich "
                "('python scripts/mmo_sim.py lab status/attach')."
            )
            return

        from ..core import app_service
        from ..core import store as core_store
        from ..core import lobby_service
        from ..core.controller import TableController
        from ..core.persona_state import PersonaStateStore
        from ..adapters.base import (
            ParticipantDecision,
            decision_contract_instruction,
            human_menu_decision,
            interpret_decision_contract,
        )

        def _admitted_invite_decision(driver, ctx: dict, role: str, participant: str):
            """01_AUFTRAG_LOBBY_INITIATIVE.md §4 A ("kleiner wiederverwendbarer
            Dienst zwischen UI und bestehenden Primitiven"): delegiert an
            `core.lobby_service.request_admitted_decision` -- derselbe
            reservierte+persistierte Requestweg wie jede andere Rolle
            (`core.runtime.SectionRuntime._admitted_decision`), jetzt
            zusaetzlich mit known-ID/missing-Record-Wiederaufnahme (D/L08,
            s. dortiger Docstring) -- ein frischer Interpreter, der nach
            einem Absturz dieselbe Einladungsanfrage erneut stellt,
            dupliziert keinen bereits empfangenen Request mehr.

            End-Critic-Nacharbeit (§6 END-CRITIC.md): `role`+`participant`
            allein identifizieren eine Operation NICHT eindeutig ueber die
            gesamte Laufzeit von `run_dir` hinweg -- eine SPAETERE, inhaltlich
            unabhaengige Einladung an dieselbe Person (Kernanwendungsfall,
            contract-v2 02 §3 "wiederkehrende bekannte Mitspieler sind
            erwuenscht") wuerde sonst faelschlich die laengst abgeschlossene
            Alt-Antwort ueber `find_durable_result` wiederverwenden, OHNE
            real gefragt zu werden. `round_section_id` (unten, EINMAL pro
            `_cmd_local_round`-Aufruf aus der bereits vorhandenen Logzeilen-
            zahl abgeleitet, wie `_cmd_lobby_initiative`s `window_section_id`)
            bindet die Identitaet zusaetzlich an DIESEN Rundenaufruf --
            zwei separate Aufrufe mit identischer Gruppe erhalten dadurch
            unterschiedliche `section_id`s, ein Retry INNERHALB derselben
            Runde (vor jedem eigenen Logwrite berechnet) dieselbe."""
            return lobby_service.request_admitted_decision(
                self.run_dir, driver, ctx, role=role, participant=participant,
                section_id=round_section_id,
            )

        # End-Critic-Nacharbeit (§6): EINMAL pro Rundenaufruf, VOR jedem
        # eigenen Logwrite dieser Runde berechnet -- s. Docstring oben.
        round_section_id = f"local-round-{len(lobby_service.read_offer_log(self.run_dir))}"

        tokens = list(guest_tokens or [])
        # O1 (ZR-BETREIBER-GASTERSCHAFFUNG, design.md §2): expliziter
        # Betreiber-Modus-Schalter -- ein FUEHRENDES Token 'operator' (vor
        # 'lead:persona:<id>', s. unten) markiert diese Runde als
        # Betreibertisch: der aufrufende Mensch fuehrt KEINE eigene Figur,
        # wird NICHT in `tokens`/`table.members`/`chrononaut_ids`
        # eingeschleust (s. den bestehenden Host-als-Gast-Einschub weiter
        # unten, jetzt bedingt auf `not operator_mode`) und erzeugt KEIN
        # Save/Harvest/Phantomspieler (strukturell, weil `complete_section`/
        # Harvest nur ueber `table.members` laeuft). Kommando-Oberflaeche:
        # 'l operator lead:persona:<id> [weitere Gast-Tokens]' -- z.B.
        # 'l operator lead:persona:gm_nova persona:held_anna'.
        # Der 'operator'-Sentinel wird NUR beim frei getippten 'l ...'-Kommando
        # ausgewertet (`allow_operator_mode=True`, s. Dispatch in `run()`).
        # Roster-/Setup-abgeleitete `guest_tokens` (aus `tisch-start` bzw.
        # `_cmd_local_round_setup`) duerfen ihn NIE triggern -- sonst braechte
        # ein ganz normaler menschlicher Mitspieler, der zufaellig/bewusst
        # `--community operator` heisst und als erster Gast gelistet ist, den
        # kompletten Tischstart ab (Namensraum-Kollision auf einem sonst
        # freien ID-Raum; `--community` hat keine Reserved-Word-Pruefung).
        operator_mode = False
        if allow_operator_mode and tokens and tokens[0] == "operator":
            operator_mode = True
            tokens = tokens[1:]
        # R2-Nachzug F1 (ZR-BETREIBER-GASTERSCHAFFUNG, 2026-11-04,
        # GENERAL-REVIEW.md B1): programmatischer Betreiber-Normalweg --
        # NUR von `_cmd_table_start` gesetzt (niemals vom frei getippten
        # 'l'-Dispatch, der weiterhin ausschliesslich ueber den 'operator'-
        # Sentinel oben laeuft, s. Regressionstest). Der Betreiber hat KEINE
        # eigene Figur (von `_cmd_table_start` bereits read-only geprueft);
        # `operator_mode` wird hier erzwungen, OHNE den 'operator'-Sentinel
        # zu benoetigen.
        if force_operator_mode:
            operator_mode = True
        leader_persona_id: str | None = None
        if tokens and tokens[0].startswith("lead:persona:"):
            leader_persona_id = tokens[0].split(":", 2)[2]
            tokens = tokens[1:]
        # R2-Nachzug F1: `operator_leader_id` (NUR von `_cmd_table_start`
        # gesetzt, s. oben) macht einen bereits ANGENOMMENEN MENSCHLICHEN
        # Gast zum spielenden Leader -- keine Pflicht zu 'lead:persona:<id>'
        # mehr (GENERAL-REVIEW.md B1: 'ein menschlicher Gast als spielender
        # Leader ist damit nicht vorgesehen' -- jetzt vorgesehen). Eine
        # eigene Persona bleibt via `lead:persona:` weiterhin eine
        # zulaessige Variante (Vorrang oben unveraendert).
        leader_id = leader_persona_id if leader_persona_id else (operator_leader_id or self.participant_id)
        if operator_mode and leader_id == self.participant_id:
            self._print(
                "Betreibermodus erfordert einen spielenden Leader aus dem angenommenen Roster "
                "(eigene Persona via 'lead:persona:<id>' ODER ein bereits angenommener "
                "menschlicher Gast) -- ohne spielende Figur ergibt 'Betreiber ohne eigene "
                "Figur' keinen Sinn, kein Spielstart."
            )
            return
        # R2-Nachzug F1 §5 (ZR-BETREIBER-GASTERSCHAFFUNG, 2026-11-04,
        # GUEST-OPERATOR.md "Eingaberouting"): GEGATET auf `operator_mode`,
        # VOR jedem Write/Tischanlage (`create_table_from_offer_log`
        # sperrt bereits Chrononauten, `bind_section` bindet bereits die
        # Admission) -- eine Verweigerung HIER hinterlaesst 0 Writes, der
        # bestehende 'section_id is None'-Rueckweg in `_cmd_table_start`
        # (reopen_table) greift danach normal. WAEHREND `operator_mode`
        # laeuft `_OperatorControlScope`s Kontroll-Thread NEBENLAEUFIG zum
        # blockierenden Rundenaufruf und liest standardmaessig rohes
        # Terminal-stdin (`_default_line_source`). JEDER Mensch (Leader via
        # `operator_leader_id`/Gast-Token ohne 'persona:'-Praefix), der
        # NICHT ueber `register_guest_terminal` an eine EIGENE `TuiSession`
        # (eigener `input_fn`) angeschlossen ist, teilt sich stattdessen
        # GENAU diese Terminal-Eingabe mit dem Kontroll-Thread
        # (`_HumanDriver.decide()`: `io = outer._table_guest_terminals.
        # get(self._pid, outer)` faellt auf `outer` zurueck) -- ein echter
        # Spielzug und eine Kontrollzeile koennten dieselbe Zeile lesen,
        # der Gastzug wuerde als unbekannte Steuerzeile verworfen (genau
        # der in GUEST-OPERATOR.md benannte Eingabewettlauf). Mechanismus/
        # Entscheidung (Begruendung s. F1-report.md): ein expliziter
        # separater Terminalkontrollweg ist erlaubt (kein Scheduler/LAN
        # noetig) -- entweder der Mensch bekommt einen EIGENEN Teilnehmer-
        # anschluss (`register_guest_terminal`, bereits bestehender,
        # getesteter In-Process-Mechanismus, s. `test_r3_f1_guest_table_
        # service.py`) ODER der Betreiber konfiguriert `operator_control_
        # line_source` auf eine ERKENNBAR ANDERE Quelle als das geteilte
        # Terminal. Ohne beides wird der Rundenstart kontrolliert
        # VERWEIGERT statt eine stille Eingabekollision zu riskieren.
        if operator_mode:
            shared_terminal_humans = []
            if leader_persona_id is None and leader_id not in self._table_guest_terminals:
                shared_terminal_humans.append(leader_id)
            for _tok in tokens:
                if _tok.startswith("persona:"):
                    continue
                if _tok not in self._table_guest_terminals and _tok not in shared_terminal_humans:
                    shared_terminal_humans.append(_tok)
            if shared_terminal_humans and self.operator_control_line_source is None:
                self._print(
                    "Betreiber-Rundenstart abgelehnt: der Betreiber-Kontrollthread (/stop) wuerde "
                    "dieselbe geteilte Terminal-Eingabe lesen wie "
                    f"{shared_terminal_humans} -- echte Spielantworten koennten als unbekannte "
                    "Steuerzeilen verloren gehen (Eingaberouting-Kollision). Entweder einen "
                    "eigenen Teilnehmeranschluss fuer diese Menschen registrieren "
                    "(`register_guest_terminal`) oder eine eigene Kontrollzeilen-Quelle "
                    "konfigurieren (`operator_control_line_source`) -- kein Spielstart ohne "
                    "eindeutige Zuordnung."
                )
                return

        # R3-Nachzug (F3 §2 -- independent-r2-review.md §3 F3; 02_NACHZUG §B/F3:
        # "Die gleiche Bestandsgrenze gilt fuer freie IDs ... persona: und
        # lead:persona:. Ein Alias darf eine bekannte ID auswaehlen, aber keinen
        # anderen Bestand freigeben"). Die Grenze ist SYMMETRISCH zum Zielhost-
        # Check in `_cmd_table_request_persona` (F3 §1): dort darf die eigene
        # Persona nur am EIGENEN/host-freien Tisch anfragen; HIER darf ein Alias
        # (`persona:<id>` ODER `lead:persona:<id>`, direkt eingegeben ODER ueber
        # den gefuehrten Auswahlweg -- beide Wege muenden in genau diesen
        # `_cmd_local_round`) keine freie ID als Persona treiben, die SELBST ein
        # aktiver FREMDER Betreiber ist (ein `table_admission`-Record mit
        # `host_id == <id>`, state offen/gestartet). Das ist eine echte
        # Sicherheitsgrenze (Marionettenspiel eines anderen Betreibers), nicht
        # bloss eine Namens-/Sichtbarkeitsregel. REINE Lesepruefung
        # (`find_open_host_table`) VOR jedem Audit-Logwrite, Consent- oder
        # Modellaufruf -- 0 Writes, 0 Calls bei Ablehnung.
        #
        # R4-Nachzug (F3-Rest, Generalbefund F3): der Betreiber-Check allein
        # beantwortet NICHT die eigentlich beauftragte Frage ("treibt dieser
        # Alias eine EIGENE bestaetigte Persona dieses Hosts?") -- er lehnt nur
        # ab, wenn `<id>` SELBST einen fremden Tisch betreibt. Eine fremde, real
        # existierende (aber nicht-betreibende) Persona ODER eine unbekannte
        # freie ID passierte diesen Check bisher unveraendert bis zum Admission-/
        # Modellrand. SYMMETRISCH zu `_cmd_table_request_persona` (F3 §1, dort
        # `own_personas = {pk for pk, _label in self._known_ai_overview()}`)
        # wird JEDE freie ID, die den Betreiber-Check oben passiert hat (also
        # KEIN fremder aktiver Betreiber ist) UND nicht die eigene
        # `self.participant_id` ist, ZUSAETZLICH gegen denselben eigenen
        # bestaetigten Bestand geprueft -- reine Lesefunktion
        # (`_known_ai_overview`, 0 Calls), VOR jedem Write/Modellaufruf, 0
        # Writes/0 Calls bei Ablehnung. Die Reihenfolge (Betreiber-Check
        # ZUERST) erhaelt die spezifischere "Marionettenspiel"-Meldung
        # unveraendert fuer den Fall, dass `<id>` zugleich fremder aktiver
        # Betreiber ist; die neue Bestandsgrenze greift fuer alle anderen
        # freien IDs, die KEIN eigener bestaetigter Bestand sind.
        #
        # Erhalten (Review: "eigenes Persona-Spiel ... und Leader-ohne-
        # Hostrechte erhalten"; Baseline-Sweep s2-baseline-sweep.md: KEIN legitim
        # getriebener Persona-Token ist zugleich eigener Betreiber): die
        # eigene/freie bestaetigte Persona OHNE eigenen Betreibertisch
        # (a24/ux1_r5/p1/r4/i1/g03) UND der aufrufende Teilnehmer selbst
        # (`<id> == self.participant_id` faellt nie unter die Grenze). Eine
        # fremde bekannte Persona ODER eine unbekannte freie ID bleibt jetzt am
        # Bestandsgate gehalten, erreicht NICHT mehr den unveraenderten
        # `_resolve_member`->None-Negativpfad weiter unten.
        #
        # R4-Nachzug (Generalklaerung, Mehrmenschen-Erhalt): `own_personas`
        # vereint den EIGENEN Bestand (`_known_ai_overview`) MIT dem einen
        # geteilten Laufbestand (`_run_shared_bestand_personas`, s. dortiger
        # Docstring zur Ein-Community-pro-run_dir-Architekturgrenze) -- fuer
        # einen Mehrmenschen-Lauf (a24/ux1_r5 "mitspielender MENSCH am
        # selben Geraet"/SPIELFLUSS-SPEC.md Zwei-Menschen-Fall, z.B. ein
        # ZWEITER Mensch ohne eigene Community, der eine bereits bestaetigte
        # KI-Persona des GETEILTEN Laufs treibt) ist das die einzige echte,
        # schon bestehende Zuordnung -- in jedem Solo-Lauf (EIN Mensch pro
        # run_dir, der Normalfall) ist beide Mengen identisch, kein
        # Verhaltensunterschied. Beide Quellen bleiben reine
        # Lesefunktionen, 0 Calls, kein neues Autoritaetssystem.
        own_personas = {pk for pk, _label in self._known_ai_overview()} | self._run_shared_bestand_personas()
        _persona_drive_ids = [t.split(":", 1)[1] for t in tokens if t.startswith("persona:")]
        if leader_persona_id:
            _persona_drive_ids.append(leader_persona_id)
        for _drive_id in _persona_drive_ids:
            if not _drive_id or _drive_id == self.participant_id:
                continue
            _foreign_table = table_admission.find_open_host_table(self.run_dir, _drive_id)
            if _foreign_table is not None:
                self._print(
                    f"Lokale Runde abgelehnt: '{_drive_id}' ist selbst aktiver Betreiber eines "
                    f"eigenen Tisches ('{_foreign_table}') -- ein Alias darf diesen fremden "
                    "Bestand nicht als Persona treiben (kein Write, kein Modellaufruf). Eine "
                    "eigene/freie Persona ohne eigenen Betreibertisch bleibt zulaessig."
                )
                return
            if _drive_id not in own_personas:
                self._print(
                    f"Lokale Runde abgelehnt: '{_drive_id}' ist keine eigene bestaetigte "
                    "Hostpersona (kein Modellaufruf, kein Write) -- ein Alias darf nur den "
                    "eigenen bestaetigten Bestand als Persona treiben (F3 §1, symmetrisch)."
                )
                return

        # 01_AUFTRAG §4 A: `self._resolve_member` (extrahierte Methode, s.
        # dortiger Docstring) ersetzt die vorherige lokale Closure -- auch
        # `_cmd_lobby_initiative` nutzt dieselbe Methode, keine zweite Kopie.
        _resolve_member = self._resolve_member

        try:
            resolved_leader = _resolve_member(leader_id)
        except _ActiveSaveUnresolved:
            if leader_persona_id:
                self._print(
                    f"KI-Leader '{leader_persona_id}' nicht moeglich: der aktuell veroeffentlichte "
                    "Spielstand ist gerade nicht lesbar — kein Spielstart, bis die tatsaechliche "
                    "Autoritaet geklaert ist."
                )
            else:
                self._print(
                    "Lokale Runde nicht moeglich: dein aktuell veroeffentlichter Spielstand ist "
                    "gerade nicht lesbar — kein Spielstart, bis die tatsaechliche Autoritaet "
                    "geklaert ist (Fassung bleibt ungefaehrdet, spaeter erneut versuchen)."
                )
            return
        if resolved_leader is None:
            if leader_persona_id:
                # U4b (R3 Stage 2, 01_NACHZUG §U4b): ruhiger Spielzustand mit
                # konkretem naechstem Schritt statt blosser Absage. Der Mensch
                # kann die KI-Figur nicht in seinem eigenen Durchgang
                # fertigstellen -- der reale Weg ist, eine bereits fertige Figur
                # als Leader zu waehlen und die Runde ueber [g] neu einzurichten.
                self._print(
                    f"KI-Leader '{leader_persona_id}' hat keine abgeschlossene Figur — kein Spielstart. "
                    "Naechster Schritt: eine bereits fertige Figur als Leader waehlen und die lokale "
                    "Runde ueber [g] (Runde einrichten) neu aufsetzen, oder die KI-Figur zuerst "
                    "vervollstaendigen."
                )
            else:
                self._print(
                    "Lokale Runde: noch keine abgeschlossene Figur vorhanden — zuerst [n] "
                    "abschliessen, danach die Runde ueber [g] (Runde einrichten) erneut aufsetzen."
                )
            return
        active_save, chrononaut_id = resolved_leader
        hold_reason = self._final_deceased_hold(chrononaut_id, active_save)
        if hold_reason is not None:
            self._print(f"Lokale Runde nicht moeglich: {hold_reason}")
            return

        leader_driver = None
        if leader_persona_id:
            # A24/D4 (WEGKARTE §8, D2-Entscheidungsvertrag, D4-Gate):
            # eine KI-Leaderrolle ist KEINE Annahme ohne echte, protokollierte
            # Zusage -- derselbe Vertrag wie eine Gasteinladung.
            # A (General-Nachzug 2026-12-16, Werk #1 Zielsplit): s.
            # ausfuehrlicher Kommentar an der analogen Stelle in
            # `_resume_bound_table` oben -- identischer Fallback-Vertrag.
            leader_driver_factory = self.player_driver_factory or self.persona_driver_factory
            if leader_driver_factory is None:
                self._print(
                    f"KI-Leader '{leader_persona_id}' erfordert eine konfigurierte Persona-Anbindung "
                    "(persona_driver_factory) — hier nicht konfiguriert, kein Spielstart."
                )
                return
            # W2/I2 (F..., "ein Request-/Usageweg fuer ALLE Rollen", Case
            # 05): Treiber UND Kontext VOR dem Gate-Check konstruieren, damit
            # eine ggf. konfigurierte Ausgabeobergrenze (`PersonaApiConfig.
            # max_tokens`) UND die tatsaechliche Anfragegroesse (Input) in
            # eine anfragebezogene Reservierung einfliessen koennen (statt
            # Pauschalschwelle) -- s. `admission.reservation_for_request`.
            # I1 (MAIN-ENTSCHEIDUNG: 'KI-Leader + API/Hybrid-Gaeste: derselbe
            # semantische Einladungsvertrag'): deterministische, aus den
            # Aufrufparametern ableitbare offer_id (kein Zeitstempel) --
            # IDs/Rolle erreichen den tatsaechlichen Modellprompt (nicht nur
            # nachtraeglich das Audit-Log) und werden VOR Aufnahme geprueft.
            # UX18 (OFFENE_BEDIENBEFUNDE.md Punkt 8, General-Befund G04):
            # dieser Factory-Aufruf stand vorher VOR jedem schuetzenden
            # `try` -- eine fehlende Konfiguration (`RuntimeError` aus
            # `factories.py`) konnte hier ungefangen durchschlagen (moeglicher
            # Python-Traceback statt der sonst beobachtbaren ruhigen
            # Textzeile, analog `gm_transport_factory`-Fehlern weiter unten).
            # Jetzt derselbe kontrollierte Rueckweg wie bei der SL-Anbindung:
            # kein Secret-/Traceback-Leck, kein Fallback, kein Folgecall.
            # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2):
            # Defense-in-depth -- `_cmd_local_round` selbst bleibt
            # gast-erreichbar (reiner Human-Solo-/Fortsetzen-Aufruf ohne
            # `lead:persona:`-Token erreicht diesen Zweig nie), aber EINEN
            # KI-Leader einladen/treiben IST eine Hostaktion.
            self._require_host(f"KI-Leader '{leader_persona_id}' einladen/treiben")
            try:
                leader_driver = leader_driver_factory(leader_persona_id)
            except Exception:
                self._print(self._opaque_boundary_error(f"KI-Leader '{leader_persona_id}' nicht moeglich"))
                return
            lead_offer_id = f"lead-invite-{leader_persona_id}-{self.participant_id}"
            lead_invite_ctx = {
                "system": self._own_system_context(leader_persona_id),
                "user": (
                    f"'{self.participant_id}' fragt dich, ob DU diese lokale Runde als Leader "
                    "fuehrst (du sendest die konsolidierten Nachrichten an die SL).\n"
                    + decision_contract_instruction(lead_offer_id, leader_persona_id)
                ),
                "decision_contract": {"offer_id": lead_offer_id, "participant_id": leader_persona_id},
            }
            try:
                lead_decision, block_reason = _admitted_invite_decision(
                    leader_driver, lead_invite_ctx, "lead_invite", leader_persona_id,
                )
            except Exception:
                self._print(self._opaque_boundary_error(
                    f"KI-Leader-Anfrage an '{leader_persona_id}' fehlgeschlagen", attempted=True,
                ))
                return
            if lead_decision is None:
                self._print(f"KI-Leader-Anfrage an '{leader_persona_id}' blockiert (Admission-Gate: {block_reason}) — kein Modellaufruf.")
                return
            # I1: `.decision` gilt nur, wenn es bereits accept/reject ist (vom
            # Adapter ueber genau dieselbe Kontrollform berechnet); jeder
            # andere Treiber (z.B. ein Testdouble, das `.decision` nie
            # setzt) faellt auf denselben Kontrollform-Check des Rohtexts
            # zurueck -- EIN Vertrag, unabhaengig vom Adapter.
            if lead_decision.decision in ("accept", "reject"):
                decision_kind = lead_decision.decision
            else:
                decision_kind, _explanation = interpret_decision_contract(
                    lead_decision.text, offer_id=lead_offer_id, participant_id=leader_persona_id,
                )
            self._append_invitation_log({
                "type": "response", "offer_id": lead_offer_id,
                "ts": datetime.datetime.now().isoformat(),
                "from": leader_persona_id, "decision": decision_kind,
                "origin_source": lead_decision.origin_source,
            })
            if decision_kind != "accept":
                self._print(f"'{leader_persona_id}' hat die Leaderrolle nicht angenommen (Entscheidung: {decision_kind}) — kein Spielstart.")
                return
            # Der Mensch wird selbst zum Gast dieses KI-gefuehrten Tisches --
            # eigene Freigabe liegt bereits durch den Kommandoaufruf vor.
            # O1: im Betreibermodus GERADE NICHT -- der Operator fuehrt keine
            # eigene Figur, bleibt also ausserhalb von `tokens`/`members`.
            if not operator_mode and self.participant_id not in tokens:
                tokens = [self.participant_id] + tokens

        # Weitere Teilnehmer (Mensch und/oder Persona) aufloesen, BEVOR der
        # Tisch entsteht -- jeder Gast braucht dieselbe abgeschlossene Figur
        # wie der Leader (ueber `onboarding.peek`, kein Katalog-Umweg noetig).
        #
        # D2/A1 (K5, WEGKARTE §6, PLAN-CRITIC-ABSCHLUSS.md BLOCKER):
        # Einladung != Zustimmung. Fuer eine eingeladene PERSONA wird echte,
        # protokollierte Zusage VOR jeder Tischaufnahme eingeholt (derselbe
        # `ParticipantDriver`-Vertrag, kein Auto-Fill) -- der Tisch ENTSTEHT
        # nicht, bevor diese Entscheidung vorliegt (Test 03: Mitgliedschaft
        # darf keiner Gastentscheidung vorausgehen). Scheitert die Zusage
        # (Ablehnung ODER Fehler beim Befragen -- sicherer Fehlschlag statt
        # Auto-Accept), bleibt der Gast schlicht aussen vor, der Leader kann
        # solo bzw. mit den uebrigen Gaesten weiterspielen.
        #
        # A24 (WEGKARTE §8, 11 §8 "Lokale menschliche Zustimmung wird
        # ausdruecklich eingegeben"): ein am selben Geraet mitspielender
        # MENSCH (Token ohne 'persona:'-Praefix) bestaetigt SELBST explizit
        # per eigener Eingabe -- keine automatische Zusage durch blosses
        # Erscheinen am geteilten Terminal mehr. Ausnahme: der aufrufende
        # Mensch selbst (bei KI-Leader-Modus oben in `tokens` eingefuegt)
        # hat seine Freigabe bereits durch den Kommandoaufruf gegeben.
        invited_ids: list[str] = []
        guest_specs: list[tuple[str, bool, dict, object | None]] = []
        # W1-B2-Fix (Main-Nacharbeit, End-Critic BLOCKER 2): jeder
        # zustimmungspflichtige Gast (Persona ODER zusaetzlicher Mensch)
        # wird hier als ANGEFRAGT vermerkt -- unabhaengig vom spaeteren
        # accept/reject/invalid. Der Abbruch-Guard unten prueft dann, ob
        # ALLE Angefragten zugesagt haben (kein stiller Solo-Tisch UND
        # keine still verkleinerte Restgruppe), statt fehlerhaft
        # `invited_ids` (das aus F3/table_id-Gruenden auch ablehnende
        # Personas enthaelt).
        requested_consent_guests: list[str] = []
        chrononaut_ids = {leader_id: chrononaut_id}
        # W1 (F..., "Angebot+Antworten VOR Tischanlage festhalten"): das
        # Angebot (wer wurde mit welchen Wunschteilnehmern angefragt) UND
        # jede einzelne Antwort werden real auf Platte festgehalten, BEVOR
        # ueberhaupt ein Tisch entsteht -- unabhaengig davon, ob die
        # Einladung am Ende angenommen wird. Reines Audit-/Nachweislog
        # (kein neuer Store, keine neue Architektur), append-only.
        # I1: deterministische, aus Leader+angefragten Gaesten ableitbare
        # offer_id (kein Zeitstempel) -- reproduzierbar fuer Tests UND fuer
        # eine reale Persona, die die ID im naechsten Turn korrekt
        # referenzieren koennen muss (Kontrollform-Bindung, s.
        # `decision_contract_instruction`).
        invitation_offer_id = "invite-" + leader_id + "-" + "-".join(
            sorted(t.split(":", 1)[-1] for t in tokens)
        ) if tokens else f"invite-{leader_id}-empty"
        if tokens:
            self._append_invitation_log({
                "type": "offer", "offer_id": invitation_offer_id,
                "ts": datetime.datetime.now().isoformat(),
                "from": leader_id, "wants": list(tokens),
            })
        for token in tokens:
            is_persona = token.startswith("persona:")
            guest_id = token.split(":", 1)[1] if is_persona else token
            if not guest_id or guest_id == leader_id:
                continue
            # R3-Nachzug (F3 §2): die Betreiber-Bestandsgrenze fuer `persona:`-
            # (und `lead:persona:`-) Treiber ist bereits OBERHALB dieser Schleife
            # durchgesetzt (`table_admission.find_open_host_table`, VOR dem
            # `_append_invitation_log`-Offerwrite -- 0 Writes/0 Calls bei
            # Ablehnung): ein `guest_id`, der selbst aktiver fremder Betreiber
            # ist, hat diese Runde schon dort abgebrochen. Erreicht ein
            # `persona:`-Token HIER, ist es eine eigene/freie Persona ohne
            # eigenen Betreibertisch (i1/a24: bestaetigte Persona an EIGENEN
            # Tisch; ux1_r5: zustimmende fremde Mitspieler). Die weitere
            # Autoritaetspruefung bleibt der unveraenderte Consent-Vertrag +
            # Admission-Gate (`_admitted_invite_decision`) unten.
            try:
                resolved_guest = _resolve_member(guest_id)
            except _ActiveSaveUnresolved:
                self._print(
                    f"Lokale Runde nicht moeglich: der aktuell veroeffentlichte Spielstand von "
                    f"'{guest_id}' ist gerade nicht lesbar — kein Spielstart, bis die tatsaechliche "
                    "Autoritaet geklaert ist."
                )
                return
            if resolved_guest is None:
                self._print(f"Einladung an '{guest_id}' nicht moeglich: keine abgeschlossene Figur vorhanden.")
                return
            guest_active_save, guest_chrononaut_id = resolved_guest
            hold_reason = self._final_deceased_hold(guest_chrononaut_id, guest_active_save)
            if hold_reason is not None:
                self._print(f"Einladung an '{guest_id}' nicht moeglich: {hold_reason}")
                return
            # W1-B2-Fix: der aufrufende Mensch selbst ist bereits
            # freigegeben; jeder ANDERE angefragte Teilnehmer (Persona
            # oder zusaetzlicher Mensch) ist zustimmungspflichtig.
            if guest_id != self.participant_id:
                requested_consent_guests.append(guest_id)
            # A24/R03-Restintegrationsfix (WEGKARTE §5/§8 R02/R03,
            # REVIEW-P2R.md R-B, Test 03): ein am selben Geraet mitspielender
            # MENSCH (Token ohne 'persona:'-Praefix) bestaetigt SELBST
            # explizit per eigener Eingabe, VOR jeder Tischaufnahme -- bloss
            # als Token genannt zu sein war zuvor eine automatische Zusage
            # (`accept: True` ohne jede Eingabe). Dieselbe strukturierte
            # Ja/Nein-Auswertung wie bei Persona-Einladungen
            # (`interpret_yes_no_decision`, keine Negationsliste, "invalid"
            # -> keine Aufnahme). EOF/Abbruch VOR der ersten Bestaetigung
            # verhindert damit strukturell jede Tischanlage mit diesem Gast
            # (kein Tisch existiert bereits vor einer Gastentscheidung).
            if not is_persona and guest_id != self.participant_id:
                # N1 (GENERAL-REVIEW.md, "Mehrgast-Consent/Fokus am
                # richtigen Kanal"): dieselbe io-Auswahl wie bereits in
                # `_HumanDriver.decide()` (~:7880, `io = outer.
                # _table_guest_terminals.get(self._pid, outer)`) -- ein
                # Gast MIT eigenem registriertem Terminal
                # (`register_guest_terminal`) bestaetigt den Beitritt UND
                # bekommt jede zugehoerige Ausgabe ueber SEIN EIGENES
                # Terminal, NICHT ueber die Host-Tastatur, und OHNE
                # `_local_round_handoff` (kein Fokuswechsel der Host-
                # Tastatur fuer einen Gast, der gar nicht an ihr sitzt).
                # NUR ohne registriertes Terminal (geteilter Bildschirm,
                # `guest_io is self`) bleibt der bestehende beschriftete
                # `_local_round_handoff`-Weg bytegleich erhalten.
                guest_io = self._table_guest_terminals.get(guest_id, self)
                if guest_io is self:
                    # Der aufrufende Mensch selbst hat seine Freigabe bereits
                    # durch den Kommandoaufruf gegeben (auch als Gast eines
                    # KI-Leaders, s. oben) -- nur ZUSAETZLICHE Menschen am
                    # geteilten Geraet bestaetigen per eigener Eingabe.
                    if guided and current_focus_pid != guest_id:
                        if not self._local_round_handoff(guest_id):
                            raise EndOfInput()
                        current_focus_pid = guest_id
                # R05 (UX09, 01_REVIEW_A23.md-Nachzug "2+3 .../pause nicht
                # komplett geliefert"): dieser Gastbeitritt war bisher die
                # EINZIGE Stelle, die eine rohe `_readline` statt des
                # zentralen Kontrollvertrags (`_readline_with_controls`,
                # `_CONTROL_TOKENS`) nutzte -- '/pause' erreichte hier nie
                # den Aufrufer, sondern verschwand unterschiedslos in der
                # binaeren Ja/Nein-Auswertung als 'invalid' (ununterscheidbar
                # von Kauderwelsch). Jetzt: derselbe Kontrollvertrag wie an
                # jedem anderen Menschprompt -- 'j'/'n' bleiben bytegleich
                # zur bisherigen Ja/Nein-Auswertung (kein 'control', `raw`
                # unveraendert an `human_menu_decision` weitergereicht);
                # '/zurueck'/'/abbrechen'/'/pause' werden EIGENS als
                # 'paused' protokolliert (kein 'invalid', keine
                # Falschzuordnung zu einer inhaltlichen Ablehnung) und
                # verlassen DIESEN Gast ohne Zusage -- der bestehende
                # Abbruch-Guard (alle Angefragten muessen zugesagt haben)
                # bleibt unveraendert wirksam, kein Tisch mit ungeklaerter
                # Besetzung.
                # N1: derselbe Einzelleser-Claim wie in `_HumanDriver.
                # decide()` (R4 FIX6, "Keine konkurrierenden Leser desselben
                # Eingabekanals") -- fuer ein registriertes Gastterminal
                # (`guest_io is not self`) parkt `guest_io`s eigener Menue-
                # Loop (`_readline_guest_menu`) waehrend dieses host-
                # getriebenen Reads, statt um dieselbe FIFO zu konkurrieren.
                claims_guest_terminal = guest_io is not self
                if claims_guest_terminal:
                    with guest_io._terminal_read_lock:
                        guest_io._host_terminal_claimed.set()
                        guest_io._host_terminal_claim_owner = threading.current_thread()
                try:
                    # R5 FIX1: `bypass_claim=True` -- dieser Read ist selbst
                    # der privilegierte Claim-Halter (Claim oben gesetzt,
                    # NICHT der wartende Gast-Loop); ohne Bypass wuerde er auf
                    # seinen EIGENEN soeben gesetzten Claim warten (Deadlock).
                    confirm_answer, confirm_control = guest_io._readline_with_controls(
                        f"[{guest_id}] Dieser lokalen Runde (Leader: {leader_id}) beitreten? [j/n]: ",
                        context="Rundenbeitritt", bypass_claim=True,
                    )
                finally:
                    if claims_guest_terminal:
                        guest_io._host_terminal_claimed.clear()
                        guest_io._host_terminal_claim_owner = None
                if confirm_control in ("zurueck", "abbrechen", "pause"):
                    self._append_invitation_log({
                        "type": "response", "offer_id": invitation_offer_id,
                        "ts": datetime.datetime.now().isoformat(),
                        "from": guest_id, "decision": "paused", "origin_source": "human:terminal",
                    })
                    guest_io._print(
                        f"'{guest_id}' pausiert den Rundenbeitritt (/{confirm_control}) -- keine Zusage, "
                        "kein Tisch mit dieser Besetzung."
                    )
                    continue
                # I1 (MAIN-ENTSCHEIDUNG: 'kein JSON fuer Menschen') -- die
                # eindeutig bezeichnete Menuefrage selbst stellt die Bindung
                # an offer_id/participant_id her; derselbe (decision,
                # explanation)-Vertrag wie fuer Personas, nur ueber die
                # einfache Ja/Nein-Auswertung statt der Kontrollform.
                confirm_decision, _explanation = human_menu_decision(confirm_answer)
                self._append_invitation_log({
                    "type": "response", "offer_id": invitation_offer_id,
                    "ts": datetime.datetime.now().isoformat(),
                    "from": guest_id, "decision": confirm_decision, "origin_source": "human:terminal",
                })
                if confirm_decision != "accept":
                    guest_io._print(
                        f"'{guest_id}' hat der lokalen Runde nicht zugestimmt "
                        f"(Eingabe: {confirm_answer!r}, Entscheidung: {confirm_decision})."
                    )
                    continue
            if is_persona and self.persona_driver_factory is None:
                self._print(
                    f"Einladung an Persona '{guest_id}' erfordert eine konfigurierte Persona-Anbindung "
                    "(persona_driver_factory) — hier nicht konfiguriert, kein Spielstart."
                )
                return
            invited_ids.append(guest_id)
            driver = None
            if is_persona:
                # D4/A1 (WEGKARTE §8, Test 04): Einladungen sind Modell-
                # requests hinter DERSELBEN Admission-Gate-Grenze wie Spiel/
                # Reflexion -- ein persistierter Stop verhindert bereits
                # DIESEN Request, nicht erst den naechsten Spielzug.
                # W2/I2 (F..., Test 04/05): Treiber UND Kontext VOR dem
                # Gate-Check bauen, damit eine konfigurierte Ausgabeobergrenze
                # UND die tatsaechliche Inputgroesse anfragebezogen reserviert
                # werden koennen (statt Pauschalschwelle, Case 05).
                # I1 (MAIN-ENTSCHEIDUNG I1-Kontrollform): IDs/Angebot/Rolle
                # erreichen so den tatsaechlichen Modellprompt (nicht nur
                # nachtraeglich das Audit-Log) und werden VOR Aufnahme
                # geprueft (`decision_contract`, s. `interpret_decision_
                # contract`).
                # UX18 (OFFENE_BEDIENBEFUNDE.md Punkt 8, General-Befund G04):
                # vorher stand dieser Aufruf VOR dem schuetzenden `try`
                # unten (der nur `_admitted_invite_decision` umschloss) --
                # eine fehlende Persona-Konfiguration konnte hier ungefangen
                # durchschlagen. Jetzt derselbe kontrollierte Rueckweg wie
                # beim KI-Leader: kein Secret-/Traceback-Leck, dieser EINE
                # Gast bleibt aussen vor, der Tisch kann mit den uebrigen
                # weiterlaufen (kein Abbruch der gesamten Runde).
                # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md
                # §2): Defense-in-depth -- eine Persona ALS GAST einladen
                # ist ebenfalls eine Hostaktion (Host entscheidet die
                # Tischbesetzung), bewusst mit `_require_host` statt nur
                # diesen EINEN Gast auszuschliessen: ein Gast darf diese
                # gesamte Aktion ('persona:<id>'-Token) kategorisch nicht
                # ausloesen, nicht nur "dieser eine Versuch schlug fehl".
                self._require_host(f"Persona '{guest_id}' als Mitspieler einladen")
                try:
                    driver = self.persona_driver_factory(guest_id)
                except Exception:
                    self._print(self._opaque_boundary_error(f"Einladung an Persona '{guest_id}' nicht moeglich") + " Dieser Gast bleibt aussen vor.")
                    invited_ids.remove(guest_id)
                    continue
                invite_ctx = {
                    "system": self._own_system_context(guest_id),
                    "user": (
                        f"Du wirst von '{leader_id}' eingeladen, einer lokalen Runde beizutreten.\n"
                        + decision_contract_instruction(invitation_offer_id, guest_id)
                    ),
                    "decision_contract": {"offer_id": invitation_offer_id, "participant_id": guest_id},
                }
                try:
                    invite_decision, block_reason = _admitted_invite_decision(
                        driver, invite_ctx, "guest_invite", guest_id,
                    )
                except Exception:  # Transportfehler -- kein Auto-Accept.
                    self._print(self._opaque_boundary_error(
                        f"Einladung an '{guest_id}' nicht zustande gekommen", attempted=True,
                    ))
                    continue
                if invite_decision is None:
                    self._print(f"Einladung an '{guest_id}' blockiert (Admission-Gate: {block_reason}) — kein Modellaufruf.")
                    continue
                # A4/D2 (WEGKARTE §8, Test 03): eine erfolgreich zugestellte
                # Antwort ist KEINE Zusage -- nur ein strukturell als
                # 'accept' ausgewertetes `decision`-Feld nimmt den Gast auf.
                # I1: `.decision` gilt nur als bereits berechnet, wenn der
                # Adapter selbst dieselbe Kontrollform ausgewertet hat
                # (accept/reject); jeder andere Treiber faellt auf denselben
                # Kontrollform-Check des Rohtexts zurueck -- EIN Vertrag.
                if invite_decision.decision in ("accept", "reject"):
                    decision_kind = invite_decision.decision
                else:
                    decision_kind, _explanation = interpret_decision_contract(
                        invite_decision.text, offer_id=invitation_offer_id, participant_id=guest_id,
                    )
                self._append_invitation_log({
                    "type": "response", "offer_id": invitation_offer_id,
                    "ts": datetime.datetime.now().isoformat(),
                    "from": guest_id, "decision": decision_kind,
                    "origin_source": invite_decision.origin_source,
                })
                if decision_kind != "accept":
                    self._print(f"Einladung an '{guest_id}' nicht angenommen (Entscheidung: {decision_kind}).")
                    continue
            guest_specs.append((guest_id, is_persona, guest_active_save, driver))
            chrononaut_ids[guest_id] = guest_chrononaut_id

        # W1-Fix (F..., Test 03 review_p2w_boundaries.py): eine explizit
        # angefragte Runde (`tokens` nicht leer), bei der KEIN einziger
        # angefragter Teilnehmer aufgenommen wurde (`invited_ids` leer --
        # das betrifft NUR reine Menschen-Ablehnungen: eine eingeladene
        # PERSONA reserviert ihren Platz in `invited_ids` bereits VOR ihrer
        # Entscheidung, s. oben, damit der Tisch-Namensraum F3-konform an
        # die urspruenglich eingeladenen IDs gebunden bleibt, auch wenn sie
        # ablehnt), darf NICHT still in ein Soloangebot ohne neue
        # Leaderentscheidung umgeschrieben werden -- der Abschnitt bricht
        # hier kontrolliert ab, KEIN Tisch entsteht (weder Solo- noch
        # Gruppentisch). Ein erneuter, ausdruecklicher Aufruf von 'l' (mit
        # oder ohne Teilnehmer) ist die einzige Fortsetzung.
        # W1-B2-Fix (Main-Nacharbeit, End-Critic BLOCKER 2): eine explizit
        # angefragte Runde scheitert, sobald AUCH NUR EIN zustimmungs-
        # pflichtiger Gast nicht zugesagt hat (Ablehnung/ungueltig/nicht
        # erreichbar) -- es entsteht dann WEDER ein Solo-Tisch NOCH eine
        # still verkleinerte Restgruppe. Geprueft wird gegen die tatsaechlich
        # aufgenommenen Gaeste (`guest_specs`), NICHT gegen `invited_ids`
        # (das aus F3/table_id-Gruenden auch abgelehnte Personas enthaelt und
        # den gemischten-Gruppen-Bug verursachte). `invited_ids` bleibt fuer
        # die table_id-Bindung unveraendert (F3). Nur ein erneuter
        # ausdruecklicher 'l'-Aufruf setzt die Runde fort.
        accepted_guest_ids = {g for g, _p, _s, _d in guest_specs}
        unfulfilled = [g for g in requested_consent_guests if g not in accepted_guest_ids]
        if tokens and unfulfilled:
            self._print(
                "Angefragte lokale Runde nicht zustande gekommen: nicht alle "
                "angefragten Teilnehmer haben zugesagt (offen/abgelehnt/ungueltig: "
                f"{sorted(unfulfilled)}) — kein automatischer Solo-/Restgruppen-"
                "weiterlauf ohne neue ausdrueckliche Wahl (erneut 'l' aufrufen)."
            )
            return

        ps_store = PersonaStateStore(schema_path=self.schema_path)
        lobby = core_store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
        lobby.join(leader_id)
        for guest_id, _is_persona, _save, _driver in guest_specs:
            lobby.join(guest_id)
        # Offer/Consent-Log wird ERST NACH echter Zusage gebaut (nur mit den
        # tatsaechlich zugesagten Gaesten) -- vorher (BLOCKER) stand hier
        # `accept: True` fuer jeden eingeladenen Gast, UNABHAENGIG von einer
        # Entscheidung.
        offer_events = [{
            "type": "offer", "id": "o1", "from": leader_id,
            "wants": [g for g, _p, _s, _d in guest_specs],
        }]
        offer_events += [
            {"type": "consent", "offer_id": "o1", "from": g, "accept": True} for g, _p, _s, _d in guest_specs
        ]
        # Eingeladene Gaeste bekommen einen EIGENEN Tisch-Namensraum
        # (`local-<leader>-<gast1>-...`) statt des Solo-Ids `local-<leader>` --
        # sonst wuerde ein SPAETERER Solo-Aufruf (kein guest_tokens) denselben
        # persistierten Mehrpersonen-Tisch resumen und beim naechsten Poll
        # ohne Treiber fuer die frueheren Gaeste abstuerzen (`table.members`
        # bleibt ueber Sektionsgrenzen hinweg bestehen, F5/A8-Resume). Der
        # Namensraum bleibt an die URSPRUENGLICH eingeladenen IDs gebunden
        # (nicht an das Zusage-Ergebnis) -- Test 03 laedt genau diesen
        # Tisch-Namen, auch wenn die Persona ablehnt.
        table_id = f"local-{leader_id}"
        if invited_ids:
            table_id += "-" + "-".join(sorted(invited_ids))
        # R9-Nachzug (B1, General-Review R8 §4, CALLER-STATE-REVIEW.md §17):
        # dieser reale Gruppenwriter muss sich jetzt gegen einen
        # gleichzeitigen Recovery-Reader serialisieren (dieselbe
        # `_SharedWriterExclusivity` wie `_follow_through_authorized_discard`
        # oben in dieser Methode, kein zweites Lockprotokoll) -- kein
        # ungeschuetztes Neubinden, waehrend eine Readersperre bereits haelt.
        # Platzierung bewusst HIER (am menschlichen `_cmd_local_round`-Pfad),
        # NICHT im geteilten Neuanlage-Tail von `create_table_from_offer_log`
        # selbst: der LabRunner erreicht diese Funktion ueber
        # `core/catchup.py`->`core/lobby_flow.py` DIREKT, WAEHREND er seinen
        # eigenen echten `fcntl.flock` auf GENAU derselben Datei
        # (`lab.lock.json`) haelt (`lab/runner.py:_acquire_lock`,
        # `lab/cli.py:504->652`) -- eine Acquisition DORT waere
        # verschachtelter Erwerb im selben Prozess (Deadlock/falsche
        # Ablehnung des legitimen Laufs). `_cmd_local_round` wird an KEINER
        # Stelle aus dem LabRunner-Prozessablauf heraus aufgerufen (grep
        # bestaetigt: `core/catchup.py`/`core/lobby_flow.py` rufen
        # `lobby_flow.run_lobby_window`/`create_table_from_offer_log` direkt,
        # nie ein `ui.tui`-Kommando) -- hier ist die Acquisition
        # reentrancy-frei gegenueber dem LabRunner.
        #
        # Eine einzige dokumentierte Ausnahme bleibt der SAME-PROCESS-
        # Testaufbau (`tests/mmo_sim/test_i1_i2_i3_worker_matrix.py:
        # test_i2_solo_play_blocked_when_lab_budget_exhausted`, LabRunner+
        # TuiSession absichtlich in DERSELBEN Testinstanz/demselben
        # Prozess): dort haelt DIESER Prozess selbst bereits den echten
        # Lab-flock -- eine zweite Acquisition HIER waere Selbst-
        # Verschachtelung (derselbe Prozess, andere fd), kein echter
        # Konflikt mit einem ANDEREN Schreiber.
        #
        # R9-Nacharbeit (Critic-Pruefung PID-only-Bypass, PR #3322): dieser
        # Same-Process-Fall wird NICHT mehr ueber denselben Lesecheck wie
        # der H-D-Guard oben (Zeile ~9998) ohne `exclude_pid` erkannt -- eine
        # PERSISTIERTE PID in `lab.lock.json`, verglichen gegen
        # `os.getpid()`, ist durch PID-Wiederverwendung taeuschbar (LabRunner
        # crasht hart, `release()` laeuft nie, Datei bleibt mit der alten PID
        # stehen; nach PID-Wraparound bekommt ein FREMDER TUI-Prozess
        # zufaellig dieselbe PID und wuerde sich faelschlich als Same-Process
        # erkennen -- die echte `_SharedWriterExclusivity` bliebe fail-open
        # unbetreten). Statt dessen `process_holds_lab_lock(self.run_dir)`
        # (`lab/runner.py`): ein echter In-Prozess-Besitznachweis (modul-
        # lokales Register, gepflegt von jedem erfolgreichen `_lock_fd`-
        # Erwerb/jeder Freigabe in `_acquire_lock`/`release`), der GENAU
        # den dokumentierten Same-Process-Testaufbau (LabRunner+TuiSession
        # im selben Prozess) von jedem fremden/toten Lauf unterscheidet --
        # PID-Wiederverwendung kann ihn nicht taeuschen (Besitz = offene,
        # geflockte fd dieses Prozesses, stirbt mit dem Prozess, keine
        # persistierte Datei).
        table, derivation = core_store.create_table_from_offer_log(
            lobby, table_id,
            offer_log_events=offer_events,
            chrononaut_ids=chrononaut_ids,
            require_writer_exclusivity=not process_holds_lab_lock(self.run_dir),
        )
        if table is None:
            size = len(derivation.members)
            size_policy = lobby.table_size_policy
            if derivation.members and not size_policy.validate_size(size):
                self._print(
                    f"Lokale Runde konnte nicht gestartet werden: {size} Spieler angefragt; "
                    f"zulaessig sind {size_policy.min_size} bis {size_policy.max_size} "
                    "Menschen und KI-Personas zusammen, einschliesslich Leader. "
                    "Keine automatische Kuerzung; bitte die Gruppe bewusst neu waehlen."
                )
            else:
                self._print(f"Lokale Runde konnte nicht gestartet werden: {derivation.reason}")
            return

        # G03/P09-Extraktion: die eigentliche Rundenausfuehrung (Treiber-/
        # Kontextaufbau, SL-Transport, `app_service.run_play_session`) ist
        # IDENTISCH fuer einen frisch eingeladenen Tisch (hier) UND einen
        # bereits bestehenden, gebundenen Tisch beim Fortsetzen
        # (`_resume_bound_table`, kein zweiter Dispatch-Pfad) -- eine
        # gemeinsame Methode `_run_table_round` ersetzt den vorher hier
        # inline stehenden Rumpf.
        # R2-Nachzug (F2 §1): `table` ist an dieser Stelle bereits erzeugt/
        # resumed UND persistiert (s. `create_table_from_offer_log` oben) --
        # eine `EndOfInput`-Pause MITTEN im ersten Zug (z.B. '/pause' am
        # Spielzug-Prompt) darf diese bereits reale Abschnittsidentitaet
        # nicht verschlucken. `_pending_section_id` ist ein schmaler,
        # bewusst eigener Seitenkanal (NICHT der Rueckgabewert, der bei
        # einer Exception nie erreicht wird) -- `_cmd_table_start` liest ihn
        # NUR im `except EndOfInput`-Zweig, bevor es die Pause unveraendert
        # weiterreicht (kein geschlucktes Pause-Verhalten fuer die beiden
        # ANDEREN Aufrufer `l`/`_cmd_menu_fortsetzen`, die diesen Seitenkanal
        # nie lesen).
        self._pending_section_id = table.table_id
        # O2 (ZR-BETREIBER-GASTERSCHAFFUNG): FRUEHE Abschnittsbindung. Der
        # Tisch ist hier bereits erzeugt UND persistiert (s. oben), der erste
        # blockierende Play-Request steht aber noch aus (`_run_table_round`
        # unten). Ist dieser Lauf ueber `_cmd_table_start` gestartet worden
        # (`_pending_table_key` gesetzt), wird die reale Store-`table_id`
        # JETZT -- vor dem ersten offenen Modellcall -- in den Admission-Record
        # zurueckgebunden, damit `table_admission.request_table_stop` den Tisch
        # schon WAEHREND des Calls eindeutig adressieren kann (O2: Stop nicht
        # erst nach Rueckkehr des blockierenden Calls erreichbar). Re-Bind mit
        # derselben `section_id` spaeter (`_cmd_table_start`-Normal-/Pausepfad)
        # ist idempotent. Fremde/fehlende Autoritaet faellt still weg -- die
        # bestehende Spaetbindung bleibt unveraendert der Rueckfallweg.
        if self._pending_table_key is not None and self.run_dir is not None:
            try:
                table_admission.bind_section(
                    self.run_dir, table_key=self._pending_table_key,
                    host_id=self.participant_id, section_id=table.table_id,
                )
            except table_admission.TableAdmissionError:
                pass
        # O1/O2 (ZR-BETREIBER-GASTERSCHAFFUNG, design.md §2/§1d/§1e):
        # Betreibertische entstehen oft OHNE den `tisch-anbieten`/
        # `tisch-start`-Admissionsweg (`_pending_table_key` bleibt dann
        # `None`) -- fuer den Betreiber-Stop (O2) braucht `request_table_stop`
        # trotzdem einen gebundenen Admission-Record. `operator_meta.
        # operator_id` fuehrt den Betreiber GETRENNT von `table.members`
        # (O1, store.py's `complete_section`/Harvest liest nur `members`).
        # `operator_table_key` = derselbe/analoge frueh gebundene Schluessel
        # wie in §1e oben, HIER fuer den Betreiberpfad synthetisch angelegt
        # (idempotent via `offer_table`), damit der Kontroll-Thread unten den
        # Tisch waehrend des offenen Calls eindeutig adressieren kann.
        operator_table_key: str | None = None
        if operator_mode:
            table.operator_meta["operator_id"] = self.participant_id
            table.persist()
            if self.run_dir is not None:
                operator_table_key = self._pending_table_key or table.table_id
                try:
                    table_admission.offer_table(
                        self.run_dir, host_id=self.participant_id, table_key=operator_table_key,
                    )
                    table_admission.bind_section(
                        self.run_dir, table_key=operator_table_key,
                        host_id=self.participant_id, section_id=table.table_id,
                    )
                except table_admission.TableAdmissionError:
                    operator_table_key = None
        self._run_table_round(
            table, lobby, ps_store, leader_id, leader_persona_id, leader_driver,
            active_save, guest_specs, guided=guided, current_focus_pid=current_focus_pid,
            operator_mode=operator_mode, operator_table_key=operator_table_key,
        )
        if operator_mode:
            self._print_spectator_view(table.table_id)
        # Normale (nicht-Pause) Rueckkehr: der Seitenkanal wird NICHT mehr
        # gebraucht, der reguläre Rueckgabewert unten trägt dieselbe
        # `table_id`. `_cmd_table_start` liest `_pending_section_id` NUR,
        # wenn `_run_table_round` oben tatsaechlich per `EndOfInput` verlassen
        # wurde (s. dessen `except EndOfInput`-Zweig).
        self._pending_section_id = None
        # R2-Nachzug (F2 §1): die tatsaechlich gestartete/fortgesetzte
        # Abschnittskennung (`table.table_id`, generationsbewusst, s.
        # `core_store.create_table_from_offer_log`-Docstring) an den
        # Aufrufer zurueckgeben -- `_cmd_table_start` bindet sie in den
        # Admission-Record zurueck (`table_admission.bind_section`). JEDE
        # frueher verlassene Stelle oben liefert weiterhin `None` (bare
        # `return`) -- kein Verhalten fuer bestehende Aufrufer (`l`,
        # `_cmd_local_round_setup`, `_cmd_menu_fortsetzen`-Fallback), die
        # den Rueckgabewert bisher nie auswerteten, veraendert sich.
        return table.table_id

    def _finalize_genuine_table_abort(self, lobby, table, operator_table_key: str | None) -> None:
        """R2-Nachzug F3a (ZR-BETREIBER-GASTERSCHAFFUNG, 2026-11-04,
        STOP-BOUNDARY.md B2 "der Stop wird nur zu einem dauerhaften HOLD;
        der geforderte Abbruch-Lifecycle fehlt"): wird NUR aufgerufen,
        NACHDEM der gemeinsame atomare Entscheid-Slot dieses Tisches
        bereits auf `"stopped"` gefallen ist (s. Aufrufer -- `core.
        admission.try_commit_table_decision`/`read_table_decision`, Main-
        Kern, hier nur GELESEN). Das ist der fehlende Rest des Abbruch-
        Lifecycle: ein verworfener Abschnitt darf seine Figurenbindungen
        nicht fuer immer festhalten, sonst kann der betroffene Teilnehmer
        NIE wieder an einem neuen Tisch teilnehmen.

        - `Lobby.release_chrononaut(cid, expected_table_id)` prueft selbst,
          dass NUR eine Bindung an GENAU DIESEN (jetzt toten) Tisch geloescht
          wird -- eine fremde/neuere Bindung desselben Chrononauten an einen
          ANDEREN Tisch bleibt unberuehrt (kein Loeschen fremder Locks).
        - `table.status = "closed"` markiert den Store-Tisch ehrlich als
          beendet (kein Primaersave ist je entstanden -- dies ist ein
          Abbruch, keine erfolgreiche Finalisierung, aber `status="closed"`
          ist das einzige vorhandene 'hier passiert nichts mehr'-Feld, s.
          `create_table_from_offer_log`s Resume-vs-neue-Generation-Check).
        - `table_admission.close_table` (HOST-ONLY, idempotent) schliesst
          den Admission-Record, damit ein erneuter `tisch-start` auf
          DERSELBEN `table_key` ehrlich auf 'geschlossen -- neues Angebot
          noetig' trifft, statt den toten Tisch ueber den Resume-Pfad
          wiederzubeleben (der durable Entscheid-Slot wuerde das zwar
          ohnehin blocken, aber ohne diese Nachfuehrung bliebe die Admission
          irrefuehrend 'gestartet'). Kein Effekt, wenn keine Admission-
          Bindung vorliegt (klassischer ad-hoc-Tisch ohne `table_admission`)."""
        for cid in table.chrononaut_ids.values():
            lobby.release_chrononaut(cid, table.table_id)
        if table.status != "closed":
            table.status = "closed"
            table.persist()
        if operator_table_key is not None and self.run_dir is not None:
            try:
                table_admission.close_table(
                    self.run_dir, table_key=operator_table_key, host_id=self.participant_id,
                )
            except table_admission.TableAdmissionError:
                pass

    def _completion_card_back_label(self, io) -> str:
        """R8-Nachzug (01_NACHZUG.md R8-2c, GENERAL-REVIEW.md §4 "tui.py:9124
        verspricht im Karten-Readprompt weiter pauschal 'leer/zurueck =
        Hauptmenue', ebenso der Ruecktext bei ausgeschoepften Fehlversuchen
        um 9138"): derselbe Drei-Faelle-Entscheid wie `_reprint_reachable_
        menu_for_guest` (s. dort, dieselbe Prioritaet, dieselben beiden
        Tiefenzaehler) -- EINE Quelle fuer den generischen Karten-Read-Prompt
        UND den Rueckfalltext nach ausgeschoepften Fehlversuchen, statt eines
        festen "Hauptmenue"-Texts, der der tatsaechlichen Rueckgabe
        widerspricht, sobald `io`s Thread bereits VOR der Karte in seinem
        EIGENEN `_cmd_menu_tisch()`-Lesezyklus (oder dessen tieferem
        "Welcher Tisch?"-Read) geparkt war: ist `io`s Thread konkret im
        tieferen Read geparkt (`_tisch_submenu_table_query_depth > 0`), ist
        GENAU diese Frage der wahre naechste Konsument; sonst, bei laufender
        ALLGEMEINEN Tisch-Untermenue-Auswahl (`_tisch_submenu_depth > 0`),
        ist es das Tisch-Untermenue; nur sonst wirklich das Hauptmenue.
        `self`s eigene Karte (`io is self`, z.B. die figurfreie Betreiber-
        Tischkarte) nutzt dieselben Zaehler auf `self` -- single-threaded
        reflektieren sie dort unveraendert die aktuelle Aufrufschachtelung."""
        if io._tisch_submenu_table_query_depth > 0:
            return "zur vorherigen 'Welcher Tisch?'-Frage"
        if io._tisch_submenu_depth > 0:
            return "zum Tisch-Untermenue"
        return "zum Hauptmenue"

    def _dispatch_completion_card_choice(
        self, io, actions: list[tuple[str, object]], *, speaker_pid: str | None = None,
    ) -> None:
        """R4 U3 (01_NACHZUG.md U3 Punkt 3, PLAYER-UX-REVIEW.md F3
        "DRUCKEN ... LESEN/dispatchen aber keine Auswahl"): gemeinsamer
        Lese-/Dispatch-Rumpf fuer die persoenliche UND die Betreiber-
        Abschlusskarte -- `actions` ist exakt die bereits gedruckte,
        nummerierte `(label, handler)`-Liste, GENAU EIN echter Handler pro
        sichtbarer Nummer (kein zweiter Dispatchpfad, keine Nummer ohne
        Aktion). Eine ungueltige Eingabe bleibt an dieser Karte (erneute
        Abfrage, Muster wie `_cmd_menu_charaktere`/`_cmd_menu_tisch`);
        leer/'/zurueck'/'/abbrechen'/'/pause'/EOF beenden die Karte ohne
        Aktion (natuerliche Rueckkehr zum naechsten Hauptmenue der
        aufrufenden Schleife, kein Zugverbrauch, kein Modellaufruf hier).

        Begrenzte Wiederholung (10 ungueltige Versuche): anders als die
        bestehenden `_cmd_menu_charaktere`/`_cmd_menu_tisch`-Untermenues
        wird diese Karte NACH einem bereits echt abgeschlossenen Abschnitt
        gezeigt -- ein dauerhaft falsch beantwortender Kanal (z.B. ein
        freier Spielzugtext-Generator, der an dieser Stelle nie erwartet
        wird) wuerde sonst unbegrenzt weiterfragen, OHNE dass das noch ein
        offener Spielzug/Modellaufruf waere. Nach der Obergrenze kehrt die
        Karte ohne Aktion zum naechsten Hauptmenue zurueck (derselbe klare
        Rueckweg wie bei '/zurueck').

        R5 FIX1 (01_NACHZUG.md Arbeitsblock 1 Punkt 2/3, F1/UX-R4-01):
        claimt `io`s Terminal -- EXAKT derselbe Mechanismus wie
        `_HumanDriver.decide()` (Claim UNTER dem Lock setzen, IMMER im
        `finally` wieder freigeben) -- fuer die GESAMTE Dauer dieser Karte
        EINSCHLIESSLICH der dispatchten Folgeaktion (z.B. `io._cmd_menu_
        tisch()`), nicht nur fuer den einen Auswahl-Read. Vorher erwarb
        weder der Caller noch die Karte selbst einen Claim (code-review F1/
        UX-R4-01) -- `io`s eigener Gast-Menue-Loop-Thread (`_readline_
        guest_menu`) konnte deshalb WAEHREND der Kartenanzeige/-auswahl um
        dieselbe FIFO konkurrieren. Haelt dieser (Host-)Thread den Claim
        bereits, lassen verschachtelte `_readline_with_controls`-Aufrufe
        IN der Folgeaktion (z.B. das Tisch-Untermenue) ihn automatisch
        durch (s. `_claim_aware_readline`s Thread-Owner-Erkennung) -- kein
        zweiter `bypass_claim`-Parameter an jeder verschachtelten Methode
        noetig, UND `io`s eigener Menue-Loop bleibt waehrenddessen
        zuverlaessig geparkt statt mit der Folgeaktion um dieselbe Zeile zu
        konkurrieren.

        R6-Nachzug (GENERAL-REVIEW.md §2/G-R6-01, 01_NACHZUG.md Arbeitsblock1
        Punkt1a "Der Karten-Read reicht zudem keinen `speaker_pid` an die
        /stand-Kontextsteuerung weiter"): neuer optionaler `speaker_pid`
        (Default `None` -> bytegleich zum bisherigen Verhalten fuer den
        einzigen anderen Aufrufer, die figurfreie Betreiberkarte, die hier
        `speaker_pid=None` nie setzt). `_print_section_completion_card`
        uebergibt die tatsaechliche Kartenperson `pid` -- tippt diese an
        EXAKT diesem Read '/stand' (z.B. am geteilten Bildschirm, `io is
        self`), zeigt `_readline_with_controls` jetzt IHREN eigenen Stand,
        nicht pauschal `io.participant_id` (die aeussere Person)."""
        claims_guest_terminal = io is not self
        if claims_guest_terminal:
            with io._terminal_read_lock:
                io._host_terminal_claimed.set()
                io._host_terminal_claim_owner = threading.current_thread()
        try:
            max_attempts = 10
            for _attempt in range(max_attempts):
                try:
                    # R5 FIX1: `bypass_claim=True` -- dieser Read ist selbst
                    # der privilegierte Claim-Halter (s. oben); ohne Bypass
                    # wuerde er auf seinen EIGENEN soeben gesetzten Claim
                    # warten (Deadlock).
                    raw, control = io._readline_with_controls(
                        f"Auswahl (Nummer, leer/zurueck fuehrt {self._completion_card_back_label(io)}): ",
                        context="Abschlusskarte", speaker_pid=speaker_pid, bypass_claim=True,
                    )
                except EndOfInput:
                    return
                if control in ("zurueck", "abbrechen", "pause"):
                    return
                choice = raw.strip()
                if not choice:
                    return
                if choice.isdigit() and 1 <= int(choice) <= len(actions):
                    actions[int(choice) - 1][1]()
                    return
                io._print(f"Unbekannte Auswahl {choice!r} -- bitte erneut waehlen.")
            io._print(
                f"Zu viele ungueltige Versuche ({max_attempts}) -- "
                f"zurueck {self._completion_card_back_label(io)}."
            )
        finally:
            if claims_guest_terminal:
                io._host_terminal_claimed.clear()
                io._host_terminal_claim_owner = None

    def _print_group_save_hold_status_lines(self, table, missing_pks: list[str], drivers: dict) -> None:
        """R7-01 Part D (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7 §02
        D): additive Zusatzzeilen fuer `_run_table_round`s generische "kann
        fortgesetzt werden"-Zeile (Aufrufer bleibt BYTEGLEICH, s. dort) --
        NUR wenn fuer mindestens EIN noch fehlendes Mitglied der Save-
        Korrekturdatensatz TATSAECHLICH terminal `STATE_HOLD` ist (ein
        echter, unbehobener Speicherfehler -- NICHT jeder "kann fortgesetzt
        werden"-Fall, z.B. eine noch offene SAVECOMPAT-Reparatur, ist das).

        Zeigt je betroffenem Mitglied (nur echte menschliche Treiber, s.
        `is_human_driver`, am JEWEILS EIGENEN Terminal -- dieselbe
        `_table_guest_terminals`-Zuordnung wie die Erfolgskarte):
        letzter bestaetigter Save (`_build_resume_card`, dieselbe Lese-
        autoritaet wie 'fortsetzen'/'/stand', kein zweiter Save-Pfad),
        Fehlergrund in verstaendlicher Kurzform (`public_hold_reason`, NIE
        der rohe `last_reason`-Text -- Schutz vor Secret-/Innendetail-
        Lecks) und die verfuegbare normale Wiederaufnahme. Ein GM-Satz
        "Save gesichert" darf diesen tatsaechlich fehlgeschlagenen Save
        NICHT als erfolgreich erscheinen lassen -- diese Zeile liest
        ausschliesslich den echten Korrekturdatensatz, NIE das freie
        KI-SL-Narrativ. Kein neues Menuesystem, keine generelle Story-
        Unterdrueckung -- reine Zusatzzeilen auf demselben Terminalkanal."""
        if self.run_dir is None:
            return
        from ..core import save_correction as core_save_correction
        from ..domain.zeitriss import save_correction as domain_save_correction
        hold_section_id = f"{table.table_id}-section"
        for hold_pk in missing_pks:
            hold_driver = drivers.get(hold_pk)
            if not getattr(hold_driver, "is_human_driver", False):
                continue
            hold_char_id = table.chrononaut_ids.get(hold_pk)
            if hold_char_id is None:
                continue
            hold_repair_key = domain_save_correction.group_repair_key(table.table_id, hold_section_id, hold_char_id)
            hold_record = core_save_correction.load_record(self.run_dir, hold_repair_key)
            if hold_record is None or hold_record.get("state") != core_save_correction.STATE_HOLD:
                continue
            hold_io = self._table_guest_terminals.get(hold_pk, self)
            hold_card = hold_io._build_resume_card(participant_id=hold_pk)
            hold_last_save = (
                hold_card.last_valid_save_summary
                if hold_card is not None and hold_card.last_valid_save_summary
                else "kein frueherer bestaetigter Stand bekannt"
            )
            hold_io._print(
                f"[Speicherstatus] Dieser Abschnittsabschluss ist NICHT gespeichert -- "
                f"der letzte bestaetigte Stand bleibt: {hold_last_save}. Grund: "
                f"{core_save_correction.public_hold_reason(hold_record.get('last_reason'))}. "
                "Eine normale Wiederaufnahme (z.B. erneutes Fortsetzen/Bestaetigen) kann diesen "
                "Abschnitt alternativ abschliessen, sobald dafuer ein zulaessiger Weg verfuegbar ist."
            )

    def _offer_group_save_transport_resend_menu(self, table, missing_pks: list[str]) -> None:
        """ZR-PLAYTEST-ANSCHLUSS-20261125 (Linus-Fix): der bestellte, NUR vom
        Betreiber/Tischleiter ausgeloeste Bedienweg fuer GENAU den Gruppen-
        Save-HOLD, fuer den weder ein `best_candidate_block` existiert NOCH
        `_print_group_save_hold_status_lines` oben (die NUR echte menschliche
        Treiber betrachtet -- ein betroffenes NPC-Tischmitglied hat dort
        KEINE eigene Anzeige) einen bedienbaren Weg anbietet. Aufgerufen auf
        `self` (dem Terminal des Tischleiters, der diese Runde gerade spielt)
        NACH der bestehenden, bytegleich belassenen "kann fortgesetzt
        werden"-Zeile -- unabhaengig von `is_human_driver` (NPC-Mitglieder
        betroffen `table.chrononaut_ids`, nicht `drivers`).

        Ruft AUSSCHLIESSLICH die bereits gehaertete Core-Funktion
        `core.save_correction.authorize_transport_error_fresh_resend` auf
        (keine eigene Bindungs-/Guard-Logik hier, analog `_offer_orphan_
        recovery_menu` -> `core.recovery_ops`). Macht selbst KEINEN
        Modellaufruf: die Freigabe setzt NUR `state` von `hold` auf
        `validating` zurueck, der tatsaechliche Versand passiert erst beim
        naechsten regulaeren Fortsetzen ueber denselben bestehenden
        `pursue_group_save_correction`-Aufrufer. 'nein'/'/zurueck'/
        '/abbrechen'/'/pause' bleiben wirkungslos (kein Write)."""
        if self.run_dir is None or not missing_pks:
            return
        from ..core import save_correction as core_save_correction
        from ..domain.zeitriss import save_correction as domain_save_correction
        section_id = f"{table.table_id}-section"
        eligible: list[tuple[str, str, str]] = []
        for pk in missing_pks:
            char_id = table.chrononaut_ids.get(pk)
            if char_id is None:
                continue
            repair_key = domain_save_correction.group_repair_key(table.table_id, section_id, char_id)
            record = core_save_correction.load_record(self.run_dir, repair_key)
            if record is None or record.get("state") != core_save_correction.STATE_HOLD:
                continue
            last_reason = record.get("last_reason")
            if not isinstance(last_reason, str) or not last_reason.startswith(
                core_save_correction.TRANSPORT_ERROR_REASON_PREFIX,
            ):
                continue
            if record.get("adopted_block") is not None or record.get("best_candidate_block") is not None:
                continue
            if core_save_correction.attempts_exhausted(record):
                continue
            eligible.append((pk, char_id, repair_key))
        if not eligible:
            return
        text, control = self._readline_with_controls(
            "Fuer mindestens ein Tischmitglied ist der letzte Speicher-Korrekturversand an einem "
            "Verbindungsfehler gescheitert, OHNE dass bereits eine verwendbare Antwort vorliegt. Jetzt "
            "GENAU EINEN neuen, an den urspruenglichen Vorgang gebundenen Korrekturversand autorisieren "
            "-- der bereits verbuchte fehlgeschlagene Versand bleibt davon unveraendert, es wird KEIN "
            "Ergebnis erfunden? [j/n]: ",
            context="Speicher-Verbindungsfehler-Resend",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            self._print("Abgebrochen -- keine Aenderung vorgenommen.")
            return
        if text.strip().lower() not in ("j", "ja", "y", "yes"):
            self._print("Kein neuer Versand autorisiert -- der Abschnitt bleibt unveraendert offen.")
            return
        authorized_any = False
        for pk, char_id, repair_key in eligible:
            resumed = core_save_correction.authorize_transport_error_fresh_resend(
                self.run_dir, repair_key, char_id=char_id, table_id=table.table_id, section_id=section_id,
            )
            if resumed is not None:
                authorized_any = True
        if authorized_any:
            self._print(
                "Ein neuer, gebundener Korrekturversand wurde autorisiert. Dieser Schritt selbst hat "
                "KEINEN Modellaufruf ausgeloest -- der tatsaechliche Versand erfolgt erst beim naechsten "
                "regulaeren Fortsetzen (Wortkommando 'fortsetzen' bzw. Menuepunkt Fortsetzen)."
            )
        else:
            self._print("Kein zulaessiger neuer Versand mehr verfuegbar -- der Abschnitt bleibt unveraendert offen.")

    def _print_section_completion_card(self, io, pid: str, saved_now: bool) -> None:
        """U3c (R3 Stage 2, 01_NACHZUG §U3c, docs/spielerstart.md 191-198
        "ob du weiterspielen oder zum Tisch zurueck willst" -- bisher von
        der TUI nicht eingeloest): kurze persoenliche Karte JE Terminal
        NACH einem ECHT erfolgreichen Abschnittsabschluss. Reine Anzeige/
        Navigation (kein Zug, kein Modellaufruf) -- nutzt NUR die bereits
        vorhandene Resume-Autoritaet (`_build_resume_card`, DIESELBE
        Lesefunktion wie 'fortsetzen'/`/stand`, kein zweiter Export-/Save-
        Pfad). `saved_now` kommt vom Aufrufer aus `outcome.completion.
        members_completed` -- NIE selbst erfunden, nur wenn dieser `pid`
        in dieser Runde tatsaechlich einen neuen gueltigen Save bekam.
        Platzhaltertexte (Main poliert die finale Prosa).

        WICHTIG: `io._build_resume_card(...)`, NICHT `self._build_resume_
        card(...)` -- ein ueber `register_guest_terminal` angeschlossener
        Gast hat SEIN EIGENES privates `onboarding_dir`/`catalog_dir`
        (s. dortiger Docstring), `self` (Host) wuerde unter `pid` dort
        nichts/Falsches finden. `_writeback_registered_guest_saves` (s.
        Aufrufer) hat den frischen Save bereits VOR diesem Aufruf in genau
        dieses private Verzeichnis zurueckgeschrieben.

        R4 U3 (01_NACHZUG.md U3 Punkt 3, PLAYER-UX-REVIEW.md F3 "druckt
        lediglich ... liest keine Auswahl"): die drei Nummern sind jetzt
        ECHT bedienbar -- `1` (nur wenn `has_character`) exportiert
        tatsaechlich ueber `io._cmd_export(participant_id=pid)` (bestehende
        Export-Autoritaet, s. R5 FIX2 unten), die mittlere Nummer kehrt ohne
        weitere Aktion zum naechsten Hauptmenue zurueck, die letzte Nummer
        fuehrt die tatsaechlich zulaessige Folgeaktion aus: fuer einen GAST
        `io._cmd_menu_tisch()` (zulaessige erneute Tischsuche/Beitritt --
        NICHT das fuer Gaeste gesperrte 'spielen'), fuer einen HOST-
        FAEHIGEN Teilnehmer `io._cmd_menu_fortsetzen()` (bestehender
        persoenlicher Current-Resolver, bewusstes Solo-Fortsetzen).
        Dispatcht ueber `self._dispatch_completion_card_choice` auf `io`
        (NICHT `self`), damit ein registrierter Gast seine Auswahl an
        SEINEM EIGENEN Terminal trifft.

        R5 FIX2 (01_NACHZUG.md Arbeitsblock 1 Punkt 1/4, F2/UX-R4-02,
        02_ABNAHME.md §B "derselbe Bildschirm, unterschiedliche Menschen"):
        OHNE eigenes registriertes Gastterminal (`io is self`, z.B. ein
        zweiter Mensch am GETEILTEN Terminal ohne eigene FIFO-Session) ist
        `io.participant_id` die AEUSSERE Person, nicht notwendigerweise
        `pid` (die Person, fuer die GENAU diese Karte gelesen wurde).
        Vorher exportierte `io._cmd_export()` IMMER `io.participant_id` und
        `is_guest_follow_up` entschied IMMER aus `io._host_capable` -- bei
        `pid != io.participant_id` exportierte/bot die Karte also den
        STAND/die ROLLE der FALSCHEN (aeusseren) Person an. Jetzt: Export
        bindet EXPLIZIT an `pid` (neuer `participant_id`-Parameter von
        `_cmd_export`, Default unveraendert `self.participant_id` fuer JEDEN
        bestehenden Aufrufer ohne dieses Argument); die Folgeaktion/Rolle
        richtet sich nach `pid == io.participant_id and io._host_capable`
        (NUR die tatsaechlich aeussere, wirklich host-faehige Person selbst
        bekommt Solo-Fortsetzen -- jede andere, auch am geteilten Terminal
        gelesene Person bleibt klar Gast-Folgeaktion, KEIN fremdes Solo-
        Fortsetzen, kein fremder Export). Fuer ein registriertes
        Gastterminal (`io is not self`) ist `io.participant_id` ohnehin
        immer `pid` und `io._host_capable` immer `False`
        (`register_guest_terminal`-Vertrag) -- diese Formel ist dort
        bytegleich zum bisherigen Verhalten."""
        # ZR3330-Save-Haertung: `saved_
        # now` kommt vom Aufrufer aus `members_completed` -- fuer einen
        # registrierten Gast mit EIGENEM privatem Bestand ist das allein
        # KEIN Beleg, dass `_writeback_registered_guest_saves` die private
        # Ruecknahme tatsaechlich uebernahm (der private Validator kann sie
        # -- GENAU wie der Host-Validator bei jeder anderen Ablehnung --
        # kontrolliert abgelehnt haben, s. dortiger `except ValueError`).
        # `self._last_private_writeback_rejected` ist das instanzgebundene
        # Ergebnis des LETZTEN `_writeback_registered_guest_saves`-Aufrufs
        # auf diesem Host-Objekt -- ein dort gemeldeter, abgelehnter Gast
        # darf hier NIE als "gespeichert" erscheinen, unabhaengig davon, ob
        # der Aufrufer selbst (z.B. ein direkter Testpfad ohne den vollen
        # `_run_table_round`-Orchestrierungsweg) das bereits beruecksichtigt.
        rejected = pid in getattr(self, "_last_private_writeback_rejected", frozenset())
        if saved_now and rejected:
            saved_now = False
        try:
            card = io._build_resume_card(participant_id=pid)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeDecodeError, json.JSONDecodeError):
            # Ein bereits VOR dieser Runde erkennbar defekter privater
            # Bestand (derselbe Grund, aus dem die private Uebernahme oben
            # bereits abgelehnt wurde) darf die Kartenanzeige nicht mit
            # einem ungefangenen Lesefehler abbrechen -- nur fuer einen
            # bereits abgelehnten Gast an SEINEM EIGENEN Terminal gilt diese
            # kontrollierte Ersatzanzeige; jeder andere Fall bleibt ein
            # echter, sichtbarer Fehler.
            if not rejected or io is self:
                raise
            io._print(f"-- Abschlusskarte fuer '{pid}' --")
            io._print("Privater Bestand gerade nicht lesbar -- aus dieser Runde kein neuer eigener Save.")
            return
        has_character = card is not None and card.chrononaut_id is not None
        io._print(f"-- Abschlusskarte fuer '{pid}' --")
        # BUG-R1-04 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261118-r3): der
        # KI-SL-Hinweis "neuen Chat oeffnen, Save laden" (Chargen-Save-Gate/
        # Abschnittswechsel, s. core/spieler-handbuch.md) ist fuer das
        # Chat-basierte OpenWebUI-Produkt korrekt, aber im Terminal (dieses
        # Kommando) irreleitend -- es gibt dort gar keinen "Chat" zu
        # wechseln, der naechste Abschnitt laeuft im selben Prozess weiter.
        # Bewusst HIER (an der echten, produktautoritativen Abschlusskarte)
        # korrigiert statt per Text-Mustersuche im freien KI-SL-Narrativ
        # (zu fragil/unzuverlaessig bei variabler Formulierung) UND OHNE den
        # Masterprompt/die WS-Regel selbst anzufassen (die gilt weiterhin
        # unveraendert fuer den Chat-basierten Weg).
        io._print(
            "(Hinweis: Im Terminal musst du dafuer KEINEN neuen Chat oeffnen -- "
            "der naechste Abschnitt laeuft hier im selben Fenster weiter.)"
        )
        # ZR3330-Save-Haertung (card): `saved_now`
        # (vom Aufrufer aus `members_completed`) unterscheidet NICHT
        # zwischen einem regulaeren Abschluss und einer best-effort-
        # Rettung mit verbleibenden Strukturfehlern (`store.complete_
        # section(best_effort=True)` -- `members_completed` fuehrt BEIDE
        # Faelle gleich). Unabhaengige, zusaetzliche Pruefung HIER (reiner
        # Lesezugriff, `apply_compat_load=False` wie `_build_resume_card`
        # oben -- kein Reparaturwrite): nur wenn der TATSAECHLICH aktuell
        # veroeffentlichte Stand dieser Person (auch nach Neustart) beide
        # v7-Schemas besteht, gilt die Zusage "Gueltiger neuer Spielstand
        # gespeichert". Ohne auswertbaren Stand (kein `run_dir`/`states_
        # dir`/`schema_path` konfiguriert, z.B. reine Einheitentests ohne
        # Laufumgebung) bleibt `is_structurally_invalid` `False` -- die
        # bisherige Anzeige fuer jeden bestehenden Aufrufer ohne volle
        # Laufumgebung bleibt dadurch unveraendert.
        is_structurally_invalid = False
        if saved_now and has_character:
            from ..domain.zeitriss import save_validation as _save_validation_lib
            actual_block, _unresolved_now = io._resolve_active_save(pid, None, apply_compat_load=False)
            if actual_block is not None and not _save_validation_lib.validate_structure(actual_block).valid:
                is_structurally_invalid = True
        if saved_now and has_character and not is_structurally_invalid:
            io._print(
                f"Gueltiger neuer Spielstand gespeichert ({card.last_valid_save_summary or card.chrononaut_id})."
            )
        elif saved_now and has_character:
            io._print(
                f"Abschnitt mit Einschraenkung gerettet (bestmoeglicher Stand uebernommen, "
                f"{card.last_valid_save_summary or card.chrononaut_id}) -- kein vollstaendig gueltiger "
                "Spielstand, Korrektur bleibt offen."
            )
        elif has_character:
            io._print(f"Figur: {card.chrononaut_id} (aus dieser Runde kein neuer eigener Save).")
        else:
            io._print("Keine eigene Figur -- kein persoenlicher Spielstand.")
        participant_is_host_capable = pid == io.participant_id and io._host_capable
        is_guest_follow_up = not participant_is_host_capable
        # ZR-KERN-FEINSCHLIFF-K3-N2 (02 §N2-A): Finalstatus der KARTENPERSON
        # (`pid`, char-gebunden an `card.chrononaut_id`) AUSSCHLIESSLICH auf
        # `io`s EIGENEN Wurzeln lesen (NICHT `self`s -- s. Docstring oben,
        # ein registrierter Gast hat sein eigenes `run_dir`/`states_dir`/
        # `schema_path`). `_read_current_final_status` ist eine reine
        # Lesehilfe (`core_store.load_current_save_or_raise` +
        # `zeitriss_saves.block_char_id`/`is_final_deceased`), NIE
        # `_resolve_active_save`/`_apply_pending_compat_load`. Nur
        # `"final"` unterdrueckt die Folgeaktion -- lebende Figuren,
        # figurlose Betreiber UND `CurrentSaveUnavailableError`
        # ("unreadable", keine erfundene Final-/Lebend-Behauptung) bleiben
        # am bisherigen zulaessigen Folgeweg bytegleich.
        card_person_is_final = has_character and self._read_current_final_status(
            io.run_dir, io.states_dir, io.schema_path, pid, card.chrononaut_id,
        ) == "final"
        actions: list[tuple[str, object]] = []
        if has_character:
            actions.append((
                "Export des eigenen Standes (echter Export)",
                lambda: io._cmd_export(participant_id=pid),
            ))
        # R7-Nachzug A3 (01_NACHZUG.md A3, GENERAL-REVIEW.md §4 "Zurueck
        # zum Hauptmenue"-Label trotz No-op-Handler): das Label muss zur
        # ECHTEN Rueckgabe passen. War `io`s eigener Thread VOR dieser
        # Karte bereits in SEINEM EIGENEN `_cmd_menu_tisch()`-Lesezyklus
        # geparkt (`io._tisch_submenu_depth > 0`, unten unveraendert
        # wieder abgefragt), fuehrt dieser No-op NICHT ins Hauptmenue,
        # sondern zurueck in GENAU dieses weiterhin geparkte
        # Tisch-Untermenue (s. `_reprint_reachable_menu_for_guest` unten) --
        # das G02-Testoriginal erwartet GENAU diese Rueckkehr, nur der
        # Text muss ehrlich sein. Der Handler selbst bleibt `lambda: None`
        # (kein Verhalten geaendert, nur die Beschriftung).
        return_label = (
            "Zurueck zum Tisch-Untermenue (vorheriges Menue)"
            if io._tisch_submenu_depth > 0 else
            "Zurueck zum Hauptmenue"
        )
        actions.append((return_label, lambda: None))
        if card_person_is_final:
            # ZR-KERN-FEINSCHLIFF-K3-N2 (02 §N2-A): die Kartenfigur ist
            # tatsaechlich final -- keine neue Solo-/Beitrittsaufnahme als
            # zulaessig anbieten. Export (falls `has_character`) und die
            # Rueckkehr-Aktion bleiben oben unveraendert erhalten; kein
            # neuer Button/Ersatzdialog, nur eine reine Anzeigezeile.
            io._print(
                "Diese Figur hat ihren Legendenabschied abgeschlossen -- bitte bewusst "
                "ueber [charaktere] eine andere/neue Figur waehlen."
            )
        elif is_guest_follow_up:
            actions.append((
                "Tisch suchen/beitreten (neues zulaessiges Angebot)",
                # R6-Nachzug (GENERAL-REVIEW.md §2/G-R6-01): `acting_pid=pid`
                # -- OHNE dies wuerde `_cmd_menu_tisch()` bei `io is self`
                # (geteilter Bildschirm, KEIN eigenes Gastterminal) auf
                # `self.participant_id` (die AEUSSERE Person) zurueckfallen
                # und deren Hostzeile/Figur statt `pid`s eigener binden
                # (s. `_cmd_menu_tisch`-Docstring). Fuer ein registriertes
                # Gastterminal (`io is not self`) ist `io.participant_id`
                # ohnehin bereits `pid` -- dort bytegleich zum bisherigen
                # Verhalten.
                lambda: io._cmd_menu_tisch(acting_pid=pid),
            ))
        else:
            actions.append((
                # F2 (ZR-SPIELANSCHLUSS-FEINSCHLIFF-20261205, Humanplay-Beleg
                # Rohz.1522-1532/2663-2676): reine Textergaenzung -- grenzt
                # diesen Weg (Weiterspielen mit dem eigenen aktuellen Stand --
                # die Karte erscheint NACH erfolgreichem Abschnittsabschluss,
                # daher kein 'offener Stand' mehr, N2-Nachzug #3326) sichtbar
                # gegen '[7] Laden/Kontext aufbauen' (gespeicherten Stand neu
                # laden) ab, kein neuer Dispatch, kein neuer Alias.
                "Solo-Fortsetzen (mit deinem aktuellen eigenen Stand weiterspielen)",
                lambda: io._cmd_menu_fortsetzen(),
            ))
        for i, (label, _handler) in enumerate(actions, start=1):
            io._print(f"  {i}) {label}")
        # R6-Nachzug (GENERAL-REVIEW.md §2/G-R6-01): `speaker_pid=pid`
        # reicht die Kartenperson bis zum Karten-Read selbst durch, damit
        # ein an DIESEM Read eingegebenes '/stand' `pid`s eigenen Stand
        # zeigt (s. `_dispatch_completion_card_choice`-Docstring).
        self._dispatch_completion_card_choice(io, actions, speaker_pid=pid)
        # R5 FIX1 (01_NACHZUG.md Arbeitsblock 1 Punkt 2, "Fokus kontrolliert
        # zurueckgeben und das zustaendige Menue tatsaechlich wieder
        # anzeigen"): `io`s eigener Menue-Loop-Thread (`run()`) ist fuer die
        # GESAMTE Dauer der Karte/Folgeaktion in SEINEM EIGENEN, bereits
        # laufenden `_readline_guest_menu`-Aufruf geparkt (er konsumiert
        # waehrenddessen NICHTS, s. oben) und zeigt deshalb KEIN frisches
        # Menue, sobald die Karte/Folgeaktion zurueckkehrt -- NUR fuer ein
        # registriertes Gastterminal (`io is not self`) ist das relevant;
        # `io is self` kehrt ohnehin bytegleich in densselben `run()`-Thread/
        # -Loop zurueck, der sein Menue selbst erneut druckt.
        #
        # R6-Nachzug (GENERAL-REVIEW.md §3/G-R6-02, 01_NACHZUG.md
        # Arbeitsblock1 Punkt1b "sichtbare Ebene != wirklicher Dispatcher"):
        # war `io`s EIGENER Thread (`run()`) VOR dieser Karte bereits in
        # SEINEM EIGENEN `_cmd_menu_tisch()`-Lesezyklus geparkt (`io.
        # _tisch_submenu_depth > 0`), bleibt dessen blockierender Read -- NICHT
        # `run()`s Toplevel-Read -- der tatsaechliche naechste Konsument
        # jeder hier getippten Zahl. Ein pauschal gedrucktes `render_boot_
        # menu` waere dann FALSCH ("1 Fortsetzen" sichtbar, aber "Offene
        # Tische suchen" wirklich ausgefuehrt). Druckt in diesem Fall
        # stattdessen GENAU dieselbe Kopfzeile, die `_cmd_menu_tisch` selbst
        # vor jedem ihrer Reads zeigt (`_print_tisch_submenu_header`,
        # dieselbe Quelle, kein neuer Anzeigepfad) -- sichtbare Ebene und
        # wirklicher Dispatcher stimmen damit wieder zusammen. Nur OHNE
        # diesen geparkten Zustand bleibt das bisherige `render_boot_menu`
        # (EXAKT dieselbe Quelle wie `run()`s eigener Menueausgabe) korrekt,
        # weil dort `run()`s eigener Toplevel-Read tatsaechlich der naechste
        # Konsument ist.
        if io is not self:
            self._reprint_reachable_menu_for_guest(io)

    def _reprint_reachable_menu_for_guest(self, io) -> None:
        """R6-Nachzug G-R6-02 + R7-Nachzug A3 (01_NACHZUG.md A3,
        GENERAL-REVIEW.md §4 "sichtbare Ebene != wirklicher Leser"):
        gemeinsamer Helfer fuer JEDES Ereignis, das einen registrierten
        Gast (`io is not self`, der Aufrufer prueft dies) fuer eine
        Nachricht unterbricht (Abschlusskarte, Stopmeldung) -- zeigt GENAU
        das Menue/den Dialog, der tatsaechlich der naechste Konsument der
        folgenden Zahl ist, OHNE ein geheimes vorgeschaltetes '/stand'
        (01_NACHZUG.md A1).

        Drei Faelle, in dieser Prioritaet (feinste Unterscheidung zuerst):

        1. `io._tisch_submenu_table_query_depth > 0`: `io`s eigener Thread
           ist konkret im TIEFEREN "Welcher Tisch?"-Read geparkt (Zeile
           ~2168/~2197) -- eine als naechstes getippte Zahl bedeutet dort
           eine TISCHKENNUNG/-INDEX, KEINE Submenue-Auswahl. Die allgemeine
           Untermenue-Kopfzeile waere hier irrefuehrend (sie listet [1]-[9]
           Aktionen); stattdessen wird GENAU die noch offene Frage erneut
           gezeigt (`_TISCH_WHICH_TABLE_PROMPT`, dieselbe Textquelle wie
           die beiden echten Lesestellen, kein zweiter, abweichender Text)
           plus die zuletzt gezeigte Tischliste, falls vorhanden (dieselbe
           Anzeige, die vor dem Read selbst stand).
        2. `io._tisch_submenu_depth > 0` (aber NICHT im tieferen Read):
           `io`s Thread ist in der ALLGEMEINEN Tisch-Untermenue-Auswahl
           geparkt -- unveraendertes G-R6-02-Verhalten, dieselbe Kopfzeile
           wie `_cmd_menu_tisch` selbst.
        3. Sonst: `io`s Thread ist an SEINEM EIGENEN Toplevel-Read (Boot-
           Menue) geparkt -- unveraendertes Verhalten, `render_boot_menu`."""
        if io._tisch_submenu_table_query_depth > 0:
            if io._last_table_search_offers:
                io._print(
                    "Zuletzt gezeigte Tische: "
                    + ", ".join(
                        f"[{i}] '{tk}'" for i, tk in enumerate(io._last_table_search_offers, start=1)
                    )
                )
            io._print(_TISCH_WHICH_TABLE_PROMPT.strip())
        elif io._tisch_submenu_depth > 0:
            io._print_tisch_submenu_header(io._host_capable)
        else:
            io_resume = io._build_resume_card()
            io._print(render_boot_menu(
                io_resume, host_capable=io._host_capable,
                table_status_lines=io._own_table_status_lines(),
                participant_id=io.participant_id,
            ))

    def _print_operator_table_completion_card(self, table, operator_table_key: str | None) -> None:
        """U3c (R3 Stage 2, 01_NACHZUG §U3c "Betreiber ohne eigene Figur
        ... OHNE erfundenen persoenlichen Save"): der figurfreie Betreiber
        (O1: landet NIE in `table.members`/`chrononaut_ids`, s.
        `_run_table_round` oben) bekommt KEINE persoenliche Karte, sondern
        eine passende Tisch-Abschlusskarte -- keine Figur, kein Spielstand
        behauptet, nur real verfuegbare naechste Schritte.

        R4 U3 (01_NACHZUG.md U3 Punkt 3): ebenfalls echt bedienbar und
        figurfrei -- `1` ruft `self._cmd_table_offer` (neue Admission,
        gleicher `operator_table_key` wenn bekannt), `2` ruft `self.
        _cmd_table_zuschauer` fuer GENAU diesen `operator_table_key` (NUR
        wenn bekannt -- ein `table.table_id` ist KEIN gueltiger
        `table_key` fuer die Admission-Lesefunktion, kein Rateversuch),
        `3` kehrt ohne weitere Aktion zum naechsten Hauptmenue zurueck."""
        self._print(f"-- Tisch-Abschlusskarte (Betreiber, figurfrei) fuer '{table.table_id}' --")
        self._print("Keine eigene Figur, kein persoenlicher Spielstand -- der Abschnitt ist fuer die Teilnehmer abgeschlossen.")
        key_args = [operator_table_key] if operator_table_key else []
        key_hint = operator_table_key if operator_table_key else "<table_key>"
        # R9-Nachzug (01_NACHZUG.md R9-1, GENERAL-REVIEW.md §3 UX-R8-B1):
        # dasselbe Label-Problem wie bei der persoenlichen Karte (R7-A3
        # oben) -- der No-op-Handler blieb pauschal "zurueck zum
        # Hauptmenue" beschriftet, obwohl im normalen Tischmenueweg
        # (figurfreier Betreiber ruft diese Karte aus seinem EIGENEN
        # `_cmd_menu_tisch()`-Lesezyklus) die wahre Rueckgabe das
        # Tisch-Untermenue ist. `_completion_card_back_label(self)` ist
        # dieselbe Textautoritaet, die der Karten-Readprompt (s. oben,
        # `_dispatch_completion_card_choice`) fuer GENAU diesen `self`
        # bereits nutzt -- nur Beschriftung, Verhalten (`lambda: None`)
        # unveraendert.
        actions: list[tuple[str, object]] = [
            ("Neue Admission anbieten", lambda: self._cmd_table_offer(key_args)),
            (f"Zuschauer-Ansicht dieses Tisches ('{key_hint}')", lambda: self._cmd_table_zuschauer(key_args)),
            (f"Beenden (zurueck {self._completion_card_back_label(self)})", lambda: None),
        ]
        for i, (label, _handler) in enumerate(actions, start=1):
            self._print(f"  {i}) {label}")
        self._dispatch_completion_card_choice(self, actions)

    def _offer_orphan_recovery_menu(self) -> None:
        """R2 (PR #3317-Nachzug 2026-11-23, RECOVERY_REVIEW.md R2 "Es gibt
        keinen normalen Recoveryweg fuer echte Roots"): der bestellte
        End-User-Bedienweg fuer den `request_ledger.OpenReservationExistsError`-
        HOLD oben -- ruft AUSSCHLIESSLICH die bereits gehaertete
        Anwendungsschicht `core.recovery_ops.plan_orphan_recovery`/
        `apply_orphan_recovery` auf (keine eigene Bindungslogik hier, kein
        Dubletten-Apparat in `request_ledger`).

        Ablauf: (1) kostenfreie, lesende Pruefung -- 0 Kosten, kein Versand
        (R2 Punkt 1). (2) Originalresultate (`durable_result`/`lost_
        without_text`) werden NUR angezeigt, nie erneut versucht -- sie
        loesen sich beim naechsten regulaeren Fortsetzen automatisch/gar
        nicht auf (R2 Punkt 2). (3) fuer jeden echten `unknown`-Ausgang EINE
        bewusste Ja/Nein-Wahl (R2 Punkt 3) -- 'nein' ODER
        '/zurueck'/'/abbrechen'/'/pause' bleiben wirkungslos (kein Write,
        R2 Punkt 7); 'ja' ruft `apply_orphan_recovery` auf, die SELBST
        KEINEN Modellcall macht (R2 Punkt 6) und nur einen gebundenen
        Folgeversuch autorisiert. Der tatsaechliche Versand passiert erst
        beim naechsten regulaeren 'n'/[fortsetzen] ueber denselben
        regulaeren Caller (`core.runtime.SectionRuntime._admitted_decision`/
        `submit`, bereits verdrahtet -- konsumiert den Folger via
        `request_ledger.commit_authorized_retry`, R2 Punkt 7). Keine
        technischen Fehlerdetails in dieser Ansicht (dieselbe Schutzzusage
        wie der bisherige Dead-End-Text, s. Aufrufer)."""
        from ..core import recovery_ops
        if self.run_dir is None:
            return
        run_dir = Path(self.run_dir).resolve()
        try:
            plan = recovery_ops.plan_orphan_recovery(run_dir)
        except recovery_ops.RecoveryError as exc:
            self._print(f"Kostenfreie Pruefung gerade nicht moeglich ({type(exc).__name__}) -- zurueck ins Hauptmenue.")
            return
        orphans = plan.get("orphans", [])
        if not orphans:
            self._print(
                "Kostenfreie Pruefung: keine offenen Orphan-Requestdatensaetze fuer diesen Run "
                "gefunden. Der HOLD bleibt unveraendert bestehen."
            )
            return
        self._print("Kostenfreie Pruefung offener Requestdatensaetze dieses Runs (0 Kosten, kein Versand):")
        for item in orphans:
            classification = item.get("classification")
            head = f"  - request_id={item.get('request_id')} (table={item.get('table_id')!r}, turn={item.get('turn_idx')!r}): "
            if classification == "durable_result":
                self._print(head + "Originalresultat liegt bereits durabel vor -- wird beim naechsten "
                             "Fortsetzen automatisch verwendet, KEIN neuer Versuch noetig.")
            elif classification == "lost_without_text":
                self._print(head + "bereits abgeschlossen, Text nicht rekonstruierbar -- KEIN neuer "
                             "Versuch zulaessig.")
            else:
                self._print(head + "echter unbekannter Ausgang -- eine bewusste Entscheidung folgt.")
        unknown_items = [item for item in orphans if item.get("classification") == "unknown"]
        if not unknown_items:
            self._print(
                "Fuer alle offenen Requestdatensaetze liegt bereits ein Originalresultat vor oder "
                "ein neuer Versuch ist nicht zulaessig -- einfach erneut ueber 'n'/[fortsetzen] "
                "versuchen, zurueck ins Hauptmenue."
            )
            return
        for item in unknown_items:
            request_id = item.get("request_id")
            text, control = self._readline_with_controls(
                f"Request {request_id}: echter unbekannter Ausgang (weder Erfolg noch Fehlschlag "
                "bekannt). Genau EINEN zusaetzlichen, gebundenen neuen Versuch autorisieren -- das "
                "Original bleibt dabei Unknown, es wird KEIN Ergebnis erfunden? [j/n]: ",
                context="Orphan-Recovery",
            )
            if control in ("zurueck", "abbrechen", "pause"):
                self._print("Abgebrochen -- keine Aenderung vorgenommen, zurueck ins Hauptmenue.")
                return
            if text.strip().lower() not in ("j", "ja", "y", "yes"):
                self._print("Kein neuer Versuch autorisiert -- das Original bleibt unveraendert Unknown.")
                continue
            try:
                result = recovery_ops.apply_orphan_recovery(
                    run_dir, request_id=request_id,
                    reason="end_user_tui_orphan_recovery_menu", plan=item,
                )
            except recovery_ops.RecoveryError as exc:
                self._print(
                    f"Autorisierung abgelehnt ({type(exc).__name__}) -- kein Zustand wurde "
                    "veraendert, zurueck ins Hauptmenue."
                )
                continue
            self._print(
                f"Ein einziger gebundener neuer Versuch wurde autorisiert (Folger-ID "
                f"{result.get('granted_request_id')}). Dieser Schritt selbst hat KEINEN Modellaufruf "
                "ausgeloest -- der tatsaechliche Versand erfolgt erst beim naechsten regulaeren "
                "Fortsetzen ('n'/[fortsetzen])."
            )

    def _run_table_round(
        self, table, lobby, ps_store, leader_id: str, leader_persona_id: str | None,
        leader_driver, active_save: dict | None,
        guest_specs: list[tuple[str, bool, dict, object | None]],
        *, guided: bool, current_focus_pid: str | None,
        operator_mode: bool = False, operator_table_key: str | None = None,
    ) -> None:
        """G03/P09 (ZEITRISS Terminal UX-1, Korrekturzyklus 2): aus
        `_cmd_local_round` extrahierter gemeinsamer Rumpf -- spielt einen
        BEREITS feststehenden Tisch (frisch eingeladen ODER real bestehend/
        gebunden) tatsaechlich. `_cmd_local_round` ruft dies NACH dem
        Einladungs-/Konsens-Loop + `create_table_from_offer_log` auf;
        `_resume_bound_table` (echtes Fortsetzen eines bereits gebundenen
        Mehrpersonentisches nach Neustart, P09) ruft dies DIREKT mit der aus
        der persistierten Tischdatei aufgeloesten Besetzung auf, OHNE den
        Einladungs-/Konsens-Loop erneut zu durchlaufen (die Mitgliedschaft
        ist dort bereits real zugesagt -- ein erneuter Consent-/Persona-
        Request waere ein verbotener Doppelcall/Publikation). Beide Aufrufer
        liefern dieselben Parameter (Leader-/Gast-Treiber, aufgeloeste
        aktuelle Saves, der feststehende `table`) -- kein zweiter
        Spielstart-Pfad, keine zweite Kopie der SL-/Reflexions-/Save-
        Anbindung."""
        from ..core import app_service
        from ..core.completion_marker import completion_marker_matches
        from ..core.controller import TableController
        from ..adapters.base import ParticipantDecision
        # R1 (C-M1, UX14, Korrekturzyklur 1): dieselbe Formel wie
        # `core/runtime.py:SectionRuntime.__init__`s `_guests_imported`
        # (reine Lesefunktion ueber den bereits geladenen `table.sl_log`) --
        # `_purpose_label()`/die Payload-Wahl duerfen NICHT raten
        # (Pro-Prozess-Zaehler `self._turn`), sondern muessen dieselbe
        # PERSISTENTE Autoritaet konsultieren wie die Runtime selbst. Ohne
        # diesen Abgleich zeigte ein nach einem Prozessneustart bereits
        # frueher importierter Gast faelschlich "Erstbeitrag -> SL", obwohl
        # sein Beitrag real nur noch Tischabsprache wird (`poll_guests_and_
        # consolidate` liest `save_payload` nie aus).
        _sl_log_origins = {e.get("origin_persona_key") for e in table.sl_log}
        _already_imported_guests = {
            m for m in table.members if m != table.leader and m in _sl_log_origins
        }

        outer = self
        # Shared screen: publish every previously unseen public entry, not only
        # the last entry after several consecutive AI guest-imports.
        # N2 (GENERAL-REVIEW.md, "Oeffentlicher SL-Verlauf pro
        # Ausgabekanal"): EIN Zaehler-PRO-Kanal statt eines einzigen
        # geteilten Zaehlers fuer alle Driver -- sonst setzt Gast A den
        # (vorher einzigen) Zaehler auf N, und Gast B sieht in SEINEM
        # Terminal nur noch `sl_log[N:]`, verpasst also `sl_log[0:N]`.
        # Schluessel ist `id(io)` (s. `decide()` unten): ein registriertes
        # Gastterminal hat sein EIGENES `io`-Objekt -> eigener Cursor;
        # jeder geteilte-Bildschirm-Driver benutzt dagegen IMMER dasselbe
        # `outer`-Objekt als `io` -> automatisch EIN gemeinsamer Cursor,
        # bytegleich zum bisherigen Status quo (kein doppelt gedruckter
        # Block am geteilten Bildschirm). Nur die oeffentliche SL-Anzeige
        # (`table_view.sl_log`) ist betroffen; `pending_table_messages`
        # bleiben unveraendert ungefiltert je Aufruf (keine private
        # Spiegelung).
        displayed_sl_count_by_channel: dict[int, int] = {}
        # current_focus_pid deliberately remains the actor confirmed in setup/consent.
        # The first game contribution is not an implicit reset of that actor.

        # Fix D (ZR-SPIEL-S1-FIXD) + R1+R2-Nachzug (02_ENGER_NACHZUG.md
        # R1/R2, 2026-11-11): das fruehere Save-Integritaets-Gate stuetzte
        # sich auf ein per-Lauf-Flag + einen `table.sl_log`-Baseline-Schnitt
        # (`_leader_sl_baseline_len`) -- beides WURDE HIER vorher initialisiert.
        # Beide Grundlagen waren nicht section-autoritativ: ein Prozess-
        # neustart setzte die Baseline einfach neu (R1), und am geteilten
        # Terminal verschob der Gast denselben Anzeige-Cursor vor dem
        # Leader-Scan (R2). Die Erkennung wird jetzt stattdessen bei JEDEM
        # Leader-`decide()`-Aufruf frisch section-autoritativ berechnet
        # (s. dort) -- kein Flag/keine Baseline mehr hier oben.

        class _HumanDriver:
            """F1 (K7/K8, WEGKARTE §6): zeigt die zuletzt empfangene
            oeffentliche SL-Antwort (`context['table_view']['sl_log']`) VOR
            der naechsten Eingabeaufforderung an -- vorher bekam der Mensch
            die SL-Antwort nie zu sehen (Test 08). Der erste Turn (Anker)
            haengt den aktuell ausgewaehlten v7-Save als `save_payload` an
            (wie beim Persona-Import), damit er tatsaechlich am GM-Transport
            ankommt (ueber `core/runtime.py`s Wire-Einbettung). `label`
            praefigiert den Eingabeprompt, wenn sich mehrere Menschen das
            Terminal teilen (BLOCKER 2) -- ohne Label unveraendert wie vorher.

            D2/K6 (WEGKARTE §6, Test 11): zeigt zusaetzlich eine noch nicht
            konsolidierte private Tischabsprache (`context
            ['pending_table_messages']`) VOR der Eingabeaufforderung an --
            der Mensch entscheidet mit voller Sicht, aber die Runtime haengt
            den Gastvorschlag NICHT mehr automatisch an die von ihm frei
            gewaehlte Antwort an (s. `core/runtime.py:act`)."""

            # I2-Nachzug: expliziter Marker statt Namens-/Attributraten --
            # `core/runtime.py:SectionRuntime._admitted_decision` erkennt
            # daran VOR jedem Dispatch, dass diese Entscheidung KEINE
            # Modellkosten verursacht (A1/R06) und ueberspringt Reservierung/
            # Requestledger fuer sie (Budget-neutral, wie vor diesem Umbau).
            is_human_driver = True

            def __init__(
                self, save: dict | None, pid: str, label: str | None = None, is_leader: bool = False,
                already_imported: bool = False,
            ):
                self._save = save
                self._turn = 0
                self._label = label
                self._pid = pid
                self._is_leader = is_leader
                # R1 (C-M1, UX14): die PERSISTENTE Autoritaet (aus `table.
                # sl_log`, s. `_already_imported_guests` oben), NICHT nur der
                # bei jedem Prozessneustart frisch bei 0 beginnende
                # Pro-Prozess-Zaehler `self._turn`.
                self._already_imported = already_imported

            def _purpose_label(self) -> str:
                # UX14/15 (02 §F, "Vier bestehende Faelle ausdruecklich
                # unterscheiden"): drei der vier Faelle laufen ueber diesen
                # generischen Zugprompt -- (1) Leader-Beitrag -> SL, (2) der
                # ERSTE Beitrag eines Gasts traegt den importierten Save und
                # laeuft ueber den Leader tatsaechlich bis zur SL durch,
                # (3) jeder WEITERE Gastbeitrag wird stattdessen als
                # Tischabsprache gespeichert (`poll_guests_and_consolidate`,
                # NICHT direkt an die SL). Der vierte Fall (freiwillige
                # lokale Abschlussnotiz) laeuft ebenfalls ueber DIESEN
                # `decide()`-Mechanismus (`_collect_reflections` ruft
                # denselben `controller.collect_decision`-Weg auf, s.
                # `decide()` unten) -- diese Methode hier kennt NUR die drei
                # Spielzug-Faelle und darf fuer den vierten Fall NICHT
                # aufgerufen werden (`decide()` zweigt dafuer VOR diesem
                # Aufruf ab, G04/P05: der vorherige Kommentar hier behauptete
                # faelschlich, die Notiz laufe 'nie ueber decide()' -- sie
                # tut es, nur eben mit einer eigenen Beschriftung).
                if self._is_leader:
                    return "Empfaenger: Spielleitung (SL)"
                if self._turn == 0 and not self._already_imported:
                    return "Empfaenger: ueber Leader an Spielleitung (dein Erstbeitrag, mit deinem Save)"
                return "Empfaenger: Tischabsprache (dein Tisch/Leader) — NICHT direkt an die SL"

            def decide(self, context: dict):
                nonlocal current_focus_pid
                # R3-Nachzug (F1 §1, 02_NACHZUG.md §A): ein ANGENOMMENER
                # Gast mit registriertem `register_guest_terminal` bedient
                # sich ueber die EIGENE `TuiSession` (`io`, eigenes
                # `input_fn`/`print_fn`) -- NICHT ueber `outer` (die
                # Hostsession), sonst waere das genau der verbotene
                # "Host-Fake, der alle Menschen ersetzt". Kein geteiltes
                # Terminal/keine Fokusuebergabe fuer einen so angeschlossenen
                # Gast (`guided`-Handoff ist NUR fuer das geteilte
                # Hostterminal gedacht, s. `_local_round_handoff`-Docstring).
                io = outer._table_guest_terminals.get(self._pid, outer)
                if io is outer and guided and current_focus_pid != self._pid:
                    if not outer._local_round_handoff(self._pid, in_round=True):
                        raise EndOfInput()
                    current_focus_pid = self._pid
                table_view = context.get("table_view") or {}
                sl_log = table_view.get("sl_log") or []
                # N2: Cursor PRO Ausgabekanal (`id(io)`, s. Kommentar bei
                # `displayed_sl_count_by_channel`-Deklaration oben) --
                # dasselbe `outer`-Objekt (geteilter Bildschirm) landet
                # immer auf demselben Schluessel, ein eigenes Gastterminal
                # bekommt dagegen einen eigenen, unabhaengigen Stand.
                _sl_channel_key = id(io)
                _sl_already_shown = displayed_sl_count_by_channel.get(_sl_channel_key, 0)
                _new_sl_entries = sl_log[_sl_already_shown:]
                # R1+R2-Nachzug (02_ENGER_NACHZUG.md R1/R2, LINUS-SPEC-N1.md):
                # section-autoritativ UND display-cursor-UNABHAENGIG, frisch
                # bei DIESEM Leader-`decide()`-Aufruf neu berechnet -- NICHT
                # auf `_sl_already_shown` (Anzeige-Cursor, R2: am geteilten
                # Terminal vom Gast vorgeschoben) und NICHT auf eine Pro-Lauf-
                # Baseline (R1: bei Prozessneustart/Fortsetzen neu gesetzt)
                # geschnitten. Scope bleibt der GESAMTE `sl_log` des AKTUELL
                # OFFENEN Abschnitts (`table_view`/`table.sl_log` sind
                # dieselbe Quelle). NUR die EIGENE Figur des Leaders
                # (unveraendert, R7-CI-Fix 2026-11-11): ein figurfreier
                # Betreiber ODER ein Save, der nur an eine FREMDE Tischfigur
                # bindet, loest das Gate NICHT aus (`_own_cid_to_pk` leer ->
                # Gate aus; haelt `test_ux1_r7_dynamic_table_binding_
                # 2026_10_06.py` gruen).
                _leader_unsaved_bindable_save_shown = False
                if self._is_leader:
                    _own_cid_to_pk = {
                        _cid: _pk for _cid, _pk in table.chrononaut_id_to_persona().items()
                        if _pk == self._pid
                    }
                    if _own_cid_to_pk:
                        # A2-Nachzug (02_ENGER_NACHZUG.md A2, LINUS-SPEC-N2.md):
                        # ALLE bindbaren Eigen-Save-Bloecke im GESAMTEN offenen
                        # Abschnitt (nicht nur "neue" Eintraege, NICHT nur der
                        # JUENGSTE) -- ein spaeterer blosser Recap des bereits
                        # uebernommenen Current darf einen FRUEHEREN, noch
                        # nicht uebernommenen Eigenblock nicht verdraengen.
                        # "bindbar" unveraendert dieselbe Regel wie der
                        # Fallback in `domain.zeitriss.policy.build_save_
                        # command_completion_fallback` (OHNE dessen
                        # `is_save_command`-Bedingung): ein `harvest_from_
                        # debrief`-Treffer gegen die AKTUELLEN Tisch-
                        # Chrononauten, beschraenkt auf die eigene Figur.
                        #
                        # Regressionsfund (N1-Nachzug, test_savecompat_
                        # model_backed_load_nonwallet.py): zwei bestehende,
                        # vom Gate unabhaengige Mechanismen schreiben
                        # ZUSAETZLICHE Eintraege mit demselben unveraenderten
                        # bindbaren Entwurf in `table.sl_log`, OHNE dass der
                        # Leader je eine neue eigene Aktion dazu eingegeben
                        # hat:
                        # (1) `core.save_correction.pursue_group_save_
                        #     correction`s interne Korrekturrunden (`store.
                        #     submit_to_sl` OHNE `origin_raw_input` -- anders
                        #     als `core/runtime.py:act()`s einzigem
                        #     Normalzug-Aufruf, der es IMMER mitgibt);
                        # (2) die urspruengliche Antwort, die den Korrektur-
                        #     zyklus erst ausgeloest hat -- erkennbar daran,
                        #     dass IHR Inhalt bereits selbst ein echter
                        #     Abschluss-/Korrekturversuch war (Marker-Treffer
                        #     ODER explizites eigenes `!save`), auch wenn
                        #     dieser Versuch am Ende scheiterte/erschoepfte.
                        # Beide Faelle hat die Runtime bereits VOLLSTAENDIG
                        # durch die bestehende Abschluss-/Korrekturpipeline
                        # geschleust (Erfolg ODER erschoepfender Rueckfall auf
                        # den bestehenden Kompatibilitaets-Export-/
                        # Adoptionsweg, `_apply_pending_compat_load` --
                        # dieselbe, vom `!save`-Normalweg unabhaengige, aber
                        # ebenso echte Ingest-Autoritaet) -- kein `!save`
                        # mehr noetig, keine Aenderung an `core/runtime.py`/
                        # `save_correction.py` hier. Nur ein bindbarer
                        # Eigen-Save aus einer ECHTEN `decide()`-Aktion, deren
                        # EIGENE SL-Antwort NIE einen Abschluss-/Korrektur-
                        # versuch ausgeloest hat, zaehlt daher fuer dieses
                        # Gate -- exakt Fix-Ds belegte Ursache (der GM zeigt
                        # einen Deepsave auf eine normale Aktion, OHNE dass
                        # `completion_hit` je True wurde).
                        _section_id_for_marker = f"{table.table_id}-section"
                        # "Noch nicht uebernommen" = Ingest-Abgleich gegen die
                        # bestehende Save-Autoritaet -- dieselbe Lesefunktion
                        # wie `_build_resume_card`/`_resume_bound_table`
                        # (`outer._resolve_active_save`, darunter `core.store.
                        # load_current_save_or_raise`). Dieser Helfer ist
                        # KEIN reiner Lesezugriff mehr (N2-Praezisierung,
                        # 02_ENGER_NACHZUG.md "Zwei Formulierungen
                        # praezisieren"): er ruft `_apply_pending_compat_load`
                        # auf, das einen noch nicht adoptierten
                        # Kompatibilitaetsumschlag bei Bedarf ADOPTIERT
                        # (schreibt einen neuen Current). Fuer DIESES Gate nur
                        # relevant als Lesequelle des aktuellen Currents, kein
                        # neuer Auto-Ingest hier, kein Umbau dieses Helfers.
                        _current_save, _unresolved = outer._resolve_active_save(self._pid, None)
                        for _entry in sl_log:
                            _raw_input = _entry.get("origin_raw_input")
                            if _raw_input is None:
                                continue
                            _entry_content = _entry.get("content", "")
                            if completion_marker_matches(
                                _entry_content, COMPLETION_MARKER, table.table_id, _section_id_for_marker,
                            ) or is_save_command(_raw_input):
                                continue
                            _hit = zeitriss_saves.harvest_from_debrief(
                                _entry_content, _own_cid_to_pk,
                            ).get(self._pid)
                            if _hit is None:
                                continue
                            # A1-Nachzug (02_ENGER_NACHZUG.md A1, LINUS-SPEC-
                            # N2.md): gleiche `save_id` beweist KEINE
                            # Inhaltsgleichheit/Uebernahme -- ein GM-Block mit
                            # UNVERAENDERTER save_id aber geaendertem Level/
                            # Wallet ist nicht derselbe Stand wie der
                            # tatsaechlich uebernommene Current. Voller
                            # Inhaltsvergleich (nicht nur save_id) --
                            # dieselbe Autoritaet, die der Ingest-Weg selbst
                            # fuer "unveraendert" haelt (`core.store.
                            # publish_current_save`s Idempotenz-Pruefung
                            # `newest[1] == block`; analog `save_validation.
                            # find_duplicate_save_ids`s `g != group[0]` fuer
                            # "gleiche ID, ABWEICHENDER Inhalt"). Der echte
                            # Current traegt dabei KEINE beim Ingest
                            # zusaetzlich normalisierten/ergaenzten Felder
                            # gegenueber dem rohen `harvest_from_debrief`-
                            # Treffer (`core/store.py:_resume_and_harvest`
                            # schreibt denselben, vom Aufrufer bereits
                            # geernteten Block 1:1 weiter) -- der echte
                            # d2-Positivfall (identischer Recap gleicher
                            # save_id+Level) bleibt dadurch frei.
                            # Un-ingestet/nicht lesbarer Current -> konservativ
                            # wie un-ingestet behandelt (kein stiller
                            # Freilauf, derselbe Vorsichtsgrundsatz wie der
                            # bestehende `authority_unresolved`-Stopp in
                            # `_cmd_menu_fortsetzen`).
                            #
                            # A2-Nachzug: sobald der ERSTE nicht-uebernommene
                            # Eigen-Treffer gefunden ist, bleibt das Gate
                            # armiert -- ein SPAETERER blosser Recap des
                            # alten Current (weiter unten im `sl_log`) darf
                            # diesen Fund nicht mehr zuruecknehmen.
                            if _unresolved or _current_save is None or _current_save != _hit:
                                _leader_unsaved_bindable_save_shown = True
                                break
                # R4 U4 (01_NACHZUG.md U4 Punkt 3, PLAYER-UX-REVIEW.md F4
                # "feuert NACH beendetem Warten (Nachholanzeige), nicht
                # waehrend offener Antwort"): die fruehere Zeitgedanke-Zeile
                # stand GENAU HIER -- zu diesem Zeitpunkt sind `_new_sl_
                # entries` aber bereits EMPFANGEN (die Antwort liegt vor),
                # das war also strukturell immer eine Nachholanzeige, nie
                # eine echte Wartephase. Entfernt; die echte Wartephase
                # steht jetzt unten, GENAU VOR der Rueckgabe an `core/
                # runtime.py:act` (das den Transport ERST NACH `collect_
                # decision` aufruft) -- siehe `goes_to_sl` weiter unten.
                for entry in _new_sl_entries:
                    io._print(f"[SL] {io._display_sanitize_sl(entry.get('content', ''))}")
                displayed_sl_count_by_channel[_sl_channel_key] = len(sl_log)
                for m in context.get("pending_table_messages") or []:
                    io._print(f"[Tischabsprache] {m.get('from', '?')}: {m.get('text', '')}")
                # UX14/15: Empfaenger-/Zweckzeile wird als EIGENE Zeile
                # UNMITTELBAR vor dem Prompt gedruckt (nicht in den
                # Prompttext selbst eingewoben) -- die bestehenden,
                # BYTEGLEICHEN Prompttexte "Deine Aktion:"/"[<label>] Deine
                # Aktion:" bleiben dadurch exakt erhalten (geschuetzt von
                # `test_a24_local_two_humans_2026_10_01.py`, das diese
                # exakten Teilstrings in echten Subprozess-Transkripten
                # zaehlt) -- nur zusaetzliche sichtbare Information, kein
                # veraenderter Eingabevertrag.
                #
                # G04/P05 (General-Befund 'P05_PRIVATE_NOTE_MISLABEL', W3-Hunk
                # selektiv uebernommen, s. W3-REUSE.md): `core/runtime.py:
                # _collect_reflections` ruft DENSELBEN `decide()`-Mechanismus
                # fuer den VIERTEN Eingabezweck (freiwillige lokale Notiz) auf
                # wie jeden normalen Spielzug -- `_purpose_label()` kennt
                # diesen vierten Zweck nicht und zeigte bisher IMMER die
                # Leader-/Gast-Spielzug-Beschriftung ("Spielleitung (SL)"/
                # "Tischabsprache"), obwohl die Notiz tatsaechlich NIE ueber
                # `gm_transport` laeuft, sondern (s. `_collect_reflections`-
                # Docstring) ausschliesslich lokal unter `reflections.jsonl`
                # landet (`kind=human_note`). Die bereits bedingt erlaubte
                # minimale typisierte Bruecke ist hier der vorhandene
                # `context['system'] == 'PRIVATE_REFLECTION_SENTINEL'`-Marker
                # (`_collect_reflections` setzt ihn bereits, kein neuer
                # Core-Write/-Vertrag, keine neue Produktregel) -- erkennt
                # `decide()` ihn, zeigt es die tatsaechlich zutreffende
                # lokale Beschriftung statt der Spielzug-Zweckzeile. Keine
                # Vertraulichkeitszusage bei geteiltem Bildschirm (02 §F).
                # U3a (R3 Stage 2, 01_NACHZUG §U3a): die Notiz laeuft ueber
                # DIESELBE decide()-Mechanik wie ein normaler Spielzug, soll
                # aber WEDER den Spielzug-Prompttext "Deine Aktion:" NOCH
                # den Kontextmarker "Spielzug" tragen -- beide bleiben fuer
                # den NICHT-Sentinel-Zweig exakt bytegleich (geschuetzt von
                # `test_a24_local_two_humans_2026_10_01.py`, das "Deine
                # Aktion:" in echten Transkripten zaehlt).
                is_private_note = context.get("system") == "PRIVATE_REFLECTION_SENTINEL"
                if is_private_note:
                    io._print(
                        "Empfaenger: eigene lokale Notiz (NICHT an Spielleitung/Tisch, freiwillig, "
                        "leer = keine Notiz, keine Vertraulichkeitszusage bei geteiltem Bildschirm)."
                    )
                else:
                    io._print(self._purpose_label())
                label_prefix = f"[{self._label}] " if self._label else ""
                if is_private_note:
                    prompt = f"{label_prefix}Deine persoenliche Abschlussnotiz (leer = ueberspringen): "
                else:
                    prompt = f"{label_prefix}Deine Aktion: "
                # UX04/05 (02 §C): Hilfe/Stand/Verlauf verbrauchen hier
                # KEINEN Zug -- `_readline_with_controls` beantwortet sie
                # selbst und fragt dieselbe Prompt-Zeile erneut ab, ohne
                # dass diese Methode je verlassen wird (kein `self._turn`
                # Inkrement, kein ParticipantDecision, also kein GM-/
                # Persona-Call fuer diese Zwischeneingaben).
                history = [f"[SL] {e.get('content', '')}" for e in sl_log]
                # G04/UX20 (W3-Hunk selektiv uebernommen, s. W3-REUSE.md):
                # `speaker_pid=self._pid` -- `/stand` an einem geteilten
                # Terminal zeigt den Stand DIESER gerade eingebenden Person,
                # nicht pauschal den aeusseren Sessionteilnehmer. Bei einem
                # angeschlossenen Gast (`io is not outer`) ist `io` ohnehin
                # bereits GENAU diese Person -- dieselbe Methode, derselbe
                # Vertrag.
                #
                # R4 FIX6 (ZR-BETREIBER-GASTERSCHAFFUNG-20261104-R4, "Keine
                # konkurrierenden Leser desselben Eingabekanals"): fuer einen
                # per `register_guest_terminal` angeschlossenen Gast (`io is
                # not outer`) claimt dieser host-getriebene Read `io`s
                # Terminal span-genau um den einzigen konsumierenden Aufruf
                # -- `io`s eigener Menue-Loop-Thread (`_readline_guest_menu`)
                # parkt waehrend dieses Claims und konsumiert nicht aus
                # derselben FIFO. Das `finally` claert IMMER, auch bei
                # Exception (z.B. EndOfInput/'/pause' innerhalb des
                # Readers) -- niemals ein dauerhaft haengender Claim.
                claims_guest_terminal = io is not outer
                if claims_guest_terminal:
                    # R5 C (01_NACHZUG.md §4, GUEST-OPERATOR.md §5): den Claim
                    # UNTER dem gemeinsamen Ausschluss-Lock setzen, damit er
                    # atomar gegenueber dem Check+Konsum des Gast-Menue-Loops
                    # (`_readline_guest_menu`) ist. Haelt der Gast-Loop den Lock
                    # gerade fuer seinen einen Konsum, wartet dieses Setzen bis
                    # danach; anschliessend sieht JEDER weitere Gast-Recheck den
                    # Claim gesetzt und parkt. Der Read selbst laeuft wie bisher
                    # ausserhalb des Locks -- der gesetzte Claim gated den Gast.
                    with io._terminal_read_lock:
                        io._host_terminal_claimed.set()
                        io._host_terminal_claim_owner = threading.current_thread()
                def _read_action_line() -> tuple[str, str | None]:
                    # R5 FIX1: `bypass_claim=True` -- dieser Read ist selbst
                    # der privilegierte Claim-Halter (Claim oben/im Retry
                    # gesetzt, NICHT der wartende Gast-Loop); ohne Bypass
                    # wuerde er auf seinen EIGENEN soeben gesetzten Claim
                    # warten (Deadlock).
                    if claims_guest_terminal:
                        with io._terminal_read_lock:
                            io._host_terminal_claimed.set()
                            io._host_terminal_claim_owner = threading.current_thread()
                    try:
                        return io._readline_with_controls(
                            prompt,
                            context=("Abschlussnotiz" if is_private_note else "Spielzug"),
                            history=history, speaker_pid=self._pid, bypass_claim=True,
                            is_leader=self._is_leader,
                        )
                    finally:
                        if claims_guest_terminal:
                            io._host_terminal_claimed.clear()
                            io._host_terminal_claim_owner = None

                text, control = _read_action_line()
                # Fix D (LINUS-SPEC-FIXD.md, Flo-Entscheidung HART/Option A):
                # ein bereits in DIESEM Lauf gezeigter, noch nicht gespeicherter
                # bindbarer Save sperrt JEDE normale Folgeaktion des
                # menschlichen Leaders (Praezision 5: NICHT die private Notiz,
                # NICHT Gaeste) -- nur ein echtes `!save`/`!speichern` (laeuft
                # unten normal in `completion_hit`/Ingest weiter, Praezision 4:
                # dieses Gate speichert selbst NICHTS) oder eine Meta-
                # Steuerzeile (`control` dann nicht mehr `None`, s.
                # `_readline_with_controls`-Vertrag) kommt hier vorbei. Kein
                # GM-/Modellaufruf, kein Zugverbrauch fuer die abgewiesene
                # Eingabe -- dieselbe Prompt-Zeile wird einfach erneut
                # abgefragt.
                while (
                    self._is_leader and not is_private_note
                    and _leader_unsaved_bindable_save_shown
                    and control is None and not is_save_command(text)
                ):
                    io._print(
                        # R7-CI-Fix 2026-11-11: Wortwahl bewusst OHNE die
                        # reservierten Erfolgs-/Bestaetigungswoerter
                        # ("gespeichert"/"bestaetigt") -- diese Zeile ist eine
                        # NICHT-Erfolgs-Warnung, kein Abschluss-Claim; der
                        # R6P01-Negativ-Vertrag (test_ux1_r7_dynamic_table_binding)
                        # verbietet genau jene Erfolgswoerter irgendwo in der
                        # Ausgabe. Inhalt unveraendert klar: Stand NICHT uebernommen,
                        # echter !save noetig.
                        "Dieser Abschnitt ist abschlussbereit, aber der Stand wurde noch NICHT "
                        "uebernommen. Dein Fortschritt (Level/CU/Talente) ist noch nicht gesichert. "
                        "Schreibe !save bzw. !speichern (als alleinige Nachricht), um den Abschnitt "
                        "zu sichern und zu schliessen."
                    )
                    text, control = _read_action_line()
                if control in ("pause", "zurueck"):
                    # 02 §C: '/pause'/'/zurueck' waehrend eines offenen
                    # Abschnitts bedeuten Pause/Beenden, kein fachlicher
                    # Rollback -- dieselbe bereits bestehende, getestete
                    # kontrollierte Pausemechanik wie bei EOF/einer
                    # abgelehnten Fokusuebergabe (s. `_local_round_handoff`
                    # oben). UNVERAENDERT gegenueber vor diesem Nachzug.
                    io._print(
                        "Kontrolliert pausiert (/pause) — kein weiterer Zug, kein Modellaufruf; "
                        "der zuletzt gueltige Stand bleibt erhalten."
                    )
                    raise EndOfInput()
                if control == "abbrechen":
                    # R2-Nachzug F3a (ZR-BETREIBER-GASTERSCHAFFUNG,
                    # 2026-11-04, STOP-BOUNDARY.md B2 "menschl. Abbruch
                    # bleibt Pause ... ohne Verwerfen"): '/pause'/'/zurueck'
                    # bleiben reine Pause (oben, UNVERAENDERT) -- '/abbrechen'
                    # ist der ausdrueckliche, menschlich bestaetigte Verwurf-
                    # Wunsch (02_NACHZUG F3a: 'eine menschlich verstaendliche
                    # Auswahl/Bestaetigung beendet den noch unverbindlichen
                    # Abschnitt WIRKLICH'). NUR WIRKSAM an einem Tisch MIT
                    # gebundenem Admission-Record (`operator_table_key`) --
                    # DIESELBE Autoritaet wie der dedizierte Kontroll-Thread
                    # '/stop' (`table_admission.request_table_stop`), KEINE
                    # zweite Stopautoritaet (die Entscheidung selbst faellt
                    # dort, nicht hier). Ohne Admission-Bindung (klassischer
                    # mitspielender Host ohne Betreibertisch) bleibt
                    # '/abbrechen' UNVERAENDERT eine reine Pause -- dafuer
                    # existiert keine adressierbare Stopautoritaet.
                    # N3 (GENERAL-REVIEW.md): schmaler Zustandsmarker --
                    # NUR der Zweig unten, der den echten Verwurf-
                    # Lifecycle tatsaechlich ausloest (`decided ==
                    # "stopped"`), setzt ihn auf True. Jeder andere Ausgang
                    # dieses Blocks (plan_committed/ohne Wirkung/Admission-
                    # Fehler/keine Bindung) bleibt False -- `raise
                    # EndOfInput()` unten wirft dann weiterhin OHNE Grund
                    # (bytegleich zum bisherigen Verhalten).
                    discard_confirmed = False
                    if operator_table_key is not None and outer.run_dir is not None:
                        try:
                            payload = table_admission.request_table_stop(
                                outer.run_dir, table_key=operator_table_key,
                                operator_id=outer.participant_id, table_id=table.table_id,
                                reason=(
                                    f"'{self._pid}' hat '/abbrechen' am Spielzug bestaetigt -- "
                                    "echter Verwurf VOR der Entscheidung."
                                ),
                            )
                            # R3 G2 (STOP-BOUNDARY.md §2 "ignoriert den
                            # Rueckgabewert vollstaendig"): denselben
                            # gewonnenen `decision`-Entscheid auswerten wie
                            # `_OperatorControlScope._handle_stop` (663-679)
                            # -- NUR ein tatsaechlich hier gewonnenes
                            # 'stopped' darf den echten Verwurf-Lifecycle
                            # ausloesen. Ein bereits VOR diesem Stop
                            # gewonnenes 'plan_committed' (der Abschluss hat
                            # den gemeinsamen atomaren Slot schon gewonnen)
                            # darf WEDER Locks/Store/Admission schliessen
                            # NOCH 'verworfen' melden.
                            decided = payload.get("decision")
                            if decided == "stopped":
                                discard_confirmed = True
                                outer._finalize_genuine_table_abort(lobby, table, operator_table_key)
                                io._print(
                                    "Abschnitt wirklich verworfen (/abbrechen) -- ENDGUELTIG, kein "
                                    "Fortsetzen moeglich, kein Rollback bereits angenommenen "
                                    "Fortschritts. Betroffene eigene Figurenbindung wird am sicheren "
                                    "Ende freigegeben; erneute Tischsuche/-anfrage ueber den normalen "
                                    "Produktweg moeglich."
                                )
                            elif decided == "plan_committed":
                                io._print(
                                    "Spielstand uebernommen; Abschluss noch offen -- kein Rollback; "
                                    "nur neue Spielzuege gesperrt. Der bereits angenommene Fortschritt "
                                    "wird regulaer fertiggestellt, KEIN Verwurf."
                                )
                            else:
                                io._print(
                                    f"'/abbrechen' ohne Wirkung -- der gemeinsame Entscheid ist "
                                    f"bereits auf {decided!r} gefallen, kein erneuter Verwurf."
                                )
                        except table_admission.TableAdmissionError as e:
                            io._print(
                                f"'/abbrechen' konnte den Betreiber-Stop nicht setzen ({e}) -- "
                                "kontrolliert pausiert, kein Modellaufruf."
                            )
                    else:
                        io._print(
                            "Waehrend eines laufenden Abschnitts ohne Betreiber-Admissionsbindung "
                            "bedeutet '/abbrechen' Pause/Beenden, kein Rollback (02 §C) -- "
                            "kontrolliert pausiert, kein Modellaufruf."
                        )
                    raise EndOfInput(reason="confirmed_discard" if discard_confirmed else None)
                text_out = text
                # R4 U4 (01_NACHZUG.md U4 Punkt 3): dieselbe Bedingung wie
                # `_purpose_label()` oben (VOR dem Inkrement unten) -- NUR
                # ein Beitrag, der tatsaechlich an die SL geht (Leader-Zug
                # ODER erster Gast-Importzug), loest im Anschluss an diese
                # Rueckgabe einen echten GM-Request aus (`core/runtime.py:
                # act` ruft den Transport ERST NACH `collect_decision`).
                # Ein spaeterer Gastzug wird nur noch lokale Tischabsprache
                # (KEIN GM-Call), eine freiwillige Notiz geht NIE ueber den
                # GM-Transport (s. `_collect_reflections`-Docstring) -- fuer
                # beide waere eine Zeitgedanke-Zeile hier unehrlich.
                goes_to_sl = not is_private_note and (
                    self._is_leader or (self._turn == 0 and not self._already_imported)
                )
                self._turn += 1
                # R1 (C-M1, UX14): dieselbe Autoritaet wie `_purpose_label()`
                # -- ein nach Neustart bereits frueher importierter Gast
                # haengt bei seinem (aus Prozesssicht) ersten Zug KEINEN
                # Save mehr an (sein Beitrag wird ohnehin nur noch
                # Tischabsprache, `poll_guests_and_consolidate` liest
                # `save_payload` nie aus -- die vorherige Zusicherung war
                # also irreführend, nicht nur wirkungslos).
                payload = self._save if (self._turn == 1 and not self._already_imported) else None
                # R3-Nachzug (F1 §1): `origin_source` unterscheidet den
                # tatsaechlich benutzten Eingabeweg -- ehrlich beobachtbar
                # ALS Gast-Client-Eingabe, wenn ein Gastanschluss aktiv war
                # (kein verdeckter Host-Fake).
                origin = "human:guest_client" if io is not outer else "human:terminal"
                if goes_to_sl:
                    # R4 U4: GENAU HIER, unmittelbar VOR der Rueckgabe an
                    # die Runtime -- echte, noch ausstehende Arbeit beginnt
                    # strukturell direkt im Anschluss (der GM-Request), kein
                    # Nachholtext mehr.
                    _zg = io._zeitgedanke()
                    if _zg:
                        io._print(_zg)
                return ParticipantDecision(text=text_out, origin_source=origin, save_payload=payload)

        # A24 (WEGKARTE §8): der Leader-Driver ist entweder der aufrufende
        # Mensch (`_HumanDriver`, unveraendertes Standardverhalten) ODER die
        # bereits zugesagte KI-Persona (`leader_driver`, echte modellbasierte
        # Konsolidierung ueber denselben `ParticipantDriver`-Vertrag wie
        # jeder Gast -- die Runtime unterscheidet Leader/Gast nicht am Typ).
        drivers = {leader_id: leader_driver if leader_persona_id else _HumanDriver(active_save, leader_id, is_leader=True)}
        contexts = {leader_id: {
            "system": self._own_system_context(leader_id),
            "user": "Du fuehrst diese lokale Runde als KI-Leader." if leader_persona_id else "Ich beginne die lokale Runde.",
            # D3/A7 (K7, WEGKARTE §6): deterministische Save-Bindung durch
            # die Runtime selbst (s. `core/runtime.py:act`), NICHT vom
            # Modell erzeugt/abgeschrieben. `active_save` = aktuell
            # publizierter Stand (Test 05), nicht der veraltete
            # Erschaffungsstand.
            "import_save_payload": active_save,
        }}
        for guest_id, is_persona, guest_save, driver in guest_specs:
            if is_persona:
                drivers[guest_id] = driver
            elif guest_id == self.participant_id and leader_persona_id:
                # Der aufrufende Mensch ist hier selbst Gast eines KI-Leaders.
                drivers[guest_id] = _HumanDriver(
                    guest_save, guest_id, already_imported=guest_id in _already_imported_guests,
                )
            else:
                drivers[guest_id] = _HumanDriver(
                    guest_save, guest_id, label=guest_id,
                    already_imported=guest_id in _already_imported_guests,
                )
            contexts[guest_id] = {
                "system": self._own_system_context(guest_id),
                "user": "Ich trete der lokalen Runde bei.",
                "import_save_payload": guest_save,
            }
        if guest_specs:
            self._print(f"Gruppe eingeladen: leader={leader_id} gaeste={[g for g, _p, _s, _d in guest_specs]}")

        controller = TableController(leader_id, drivers)
        # R2-Nachzug F1 §5: Defense-in-depth, dieselbe Pruefung wie der
        # FRUEHE Eingaberouting-Guard in `_cmd_local_round` (s. dortiger
        # ausfuehrlicher Kommentar) -- dort GEGATET auf `tokens`/
        # `leader_id`, VOR jedem Write, also der normale Treffpunkt. Hier
        # zusaetzlich auf den tatsaechlich instanziierten `drivers`
        # geprueft, damit ein etwaiger ANDERER Aufrufer von
        # `_run_table_round` (z.B. ein kuenftiger operator_mode-faehiger
        # Resume-Pfad) dieselbe Kollision nicht unbemerkt umgeht.
        if operator_mode:
            shared_terminal_humans = sorted(
                pid for pid, drv in drivers.items()
                if getattr(drv, "is_human_driver", False) and pid not in self._table_guest_terminals
            )
            if shared_terminal_humans and self.operator_control_line_source is None:
                self._print(
                    "Betreiber-Rundenstart abgelehnt: der Betreiber-Kontrollthread (/stop) wuerde "
                    "dieselbe geteilte Terminal-Eingabe lesen wie "
                    f"{shared_terminal_humans} -- echte Spielantworten koennten als unbekannte "
                    "Steuerzeilen verloren gehen (Eingaberouting-Kollision). Entweder einen "
                    "eigenen Teilnehmeranschluss fuer diese Menschen registrieren "
                    "(`register_guest_terminal`) oder eine eigene Kontrollzeilen-Quelle "
                    "konfigurieren (`operator_control_line_source`) -- kein Spielstart ohne "
                    "eindeutige Zuordnung."
                )
                return
        # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md §2):
        # Defense-in-depth -- VOR dem `try`, damit ein Gastaufruf nicht als
        # Transportfehler verschluckt wird. Heute (vor dem Stage-5-Wiring
        # der Tisch-Admission in den Spielpfad) erreicht ein Gast diese
        # Methode nur ueber den unveraenderten Solo-/geteilten-Terminal-Weg
        # (`_cmd_local_round`/`_resume_bound_table`) -- fuer `host_capable=
        # False` ist das strukturell "Solo spielen"/ein fremd kontrollierter
        # Hosttisch, beides fuer Gast verboten (design.md §2 Gast-
        # Faehigkeitsgrenze). Stage 5 muss beim Verdrahten des neuen,
        # table_admission-gestuetzten Gast-Spielwegs entscheiden, wie ein
        # LEGITIM admittierter Gast diesen GM-Call erreicht (Risiko, s.
        # Report).
        self._require_host("Lokale Runde: SL-Anbindung (Spielzug)")
        try:
            # A6/D3 (WEGKARTE §8, Test 10): Factories, die eine Tisch-
            # Identitaet entgegennehmen (echter Produktionsweg, s.
            # `scripts/mmo_sim.py:_default_gm_transport_factory`), bekommen
            # sie durchgereicht -- bestehende Zero-Arg-Test-Factories
            # (`lambda: gm`) bleiben unveraendert aufrufbar (Rueckwaerts-
            # kompatibel, kein Bruch bestehender Tests).
            import inspect
            try:
                accepts_table_id = len(inspect.signature(self.gm_transport_factory).parameters) >= 1
            except (TypeError, ValueError):
                accepts_table_id = False
            gm_transport = self.gm_transport_factory(table.table_id) if accepts_table_id else self.gm_transport_factory()
        except Exception:  # SL-Anbindung nicht herstellbar -- kein stiller Fallback (03 §4).
            self._print(self._opaque_boundary_error("Lokale Runde: SL-Anbindung nicht verfuegbar"))
            return

        today = datetime.date.today().isoformat()
        ts = datetime.datetime.now().isoformat()
        # W22 (Reserve-Reparatur, F05/T8 Journey 4): `request_ledger.begin`/
        # die Checkpoint-Writes innerhalb von `run_play_session` koennen bei
        # gesperrtem Storage (`OSError`/`PermissionError`) ODER bei einer
        # bereits offenen, nicht aufgeloesten Reservierung aus einem
        # frueheren Mid-Write-Crash (`request_ledger.OpenReservationExistsError`)
        # werfen -- sowohl bei einem frisch eingeladenen Tisch (Rundenturn)
        # ALS AUCH beim Fortsetzen eines gebundenen Tisches (`_resume_bound_
        # table`), da BEIDE Aufrufer ausschliesslich ueber diesen einen
        # Aufruf hierher kommen. Vorher erreichte der rohe Python-Traceback
        # ungefangen die Spieleransicht (F05-Klasse). Dieselbe request_
        # ledger-Semantik bleibt UNVERAENDERT (kein Auto-Resolve der offenen
        # Reservierung) -- der zugrunde liegende Reservierungszustand nach
        # einem Mid-Write-Crash bleibt ein bewusst hier NICHT behobenes
        # Residuum (s. W-REPORT.md). W24b: die beiden Faelle bekommen
        # GETRENNTE, ehrliche Anzeigen (s. die beiden `except`-Zweige unten)
        # statt der frueheren pauschalen "kein Datenverlust"+Retry-Zusage,
        # die fuer den offenen-Reservierung-Fall irrefuehrend war.
        from ..core import request_ledger
        # FIX5B (Review-Blocker Punkt 1, CRITIC-FIX5-REVIEW.md): dies ist
        # GENAU der eine Aufrufpunkt von `app_service.run_play_session`, den
        # sowohl ein frischer Einladungsweg (`_cmd_local_round`) ALS AUCH ein
        # gebundener Tisch-Resume (`_resume_bound_table`) durchlaufen (s.
        # Moduldocstring `run_play_session` oben) -- EIN Catch deckt also
        # Einzel- UND Gruppen-/Lobby-Spiel ab. Vorher erreichte eine echte
        # Kontingent-/Budgetpause (402/429 GM-Route, Abo-Sitzungslimit
        # Persona-Route) ungefangen den rohen Python-Traceback auf dem
        # Spielerterminal.
        from ..adapters.base import (
            ProviderQuotaPausedError, quota_pause_is_rate_limited, quota_pause_player_message,
            quota_pause_reset_hint,
        )
        # ZR3330-Save-Haertung: dieselbe
        # tatsaechliche Tisch-ID, dieselbe Abschnitts-ID muss wie beim
        # Abschluss verwendet werden -- EIN Ort fuer den tatsaechlichen Abschnitt
        # DIESES Aufrufs -- derselbe Wert geht unten sowohl an `run_play_
        # session` (der tatsaechliche Spielabschnitt) als auch an den
        # Gast-Rueckschreibkontext (`context=`) UND den Backup-Hook, keine
        # zweite, potenziell abweichende Ableitung.
        section_id = f"{table.table_id}-section"
        try:
            # O2 (ZR-BETREIBER-GASTERSCHAFFUNG, design.md §1d): der Daemon-
            # Kontroll-Thread umschliesst GENAU diesen blockierenden Aufruf
            # (nicht die `except`-Zweige darunter) -- `with`s `__exit__`
            # garantiert den Thread-Stop sowohl beim normalen Rueckgabewert
            # ALS AUCH bei jeder hier aufsteigenden Exception, bevor sie die
            # `except`-Klauseln unten erreicht. No-Op (kein Thread) ausserhalb
            # des Betreibermodus (s. `_OperatorControlScope.__init__`).
            with _OperatorControlScope(
                self, operator_mode=operator_mode, table_key=operator_table_key,
                table_id=table.table_id, run_dir=self.run_dir, operator_id=self.participant_id,
            ):
                outcome = app_service.run_play_session(
                    # D5/A6 (WEGKARTE §6 BLOCKER): `table.table_id` (nicht das
                    # urspruenglich angefragte `table_id`) -- `create_table_from_
                    # offer_log` kann bei geschlossenem Vorgaenger-Tisch eine
                    # generationsweise hochgezaehlte Kennung zurueckgeben.
                    lobby, table, gm_transport, controller, section_id,
                    contexts,
                    self.states_dir, today, ts, COMPLETION_MARKER, ZeitrissHarvestValidator(),
                    ps_store, zeitriss_saves.harvest_from_debrief,
                    # W51 (01_RESTAUFTRAG.md §3): additiv/optional -- reicht nur
                    # die bisher stummen Gruppenkorrektur-Statuszeilen (s.
                    # `core.runtime.SectionRuntime._group_correction_status_emit`)
                    # ueber denselben bestehenden Terminalkanal durch, keine neue
                    # Menuehierarchie.
                    status_fn=self._print,
                    # OPTION2-CMD (FIX-SPEC-OPTION2-CMD.md): Leader-`!save`/
                    # `!speichern` + bindbarer v7-Save schliesst den Abschnitt
                    # GLEICHWERTIG zum Top-Level-Marker -- derselbe Wiring-Punkt
                    # wie `core/lobby_flow.py:play_bound_table`.
                    completion_fallback=build_save_command_completion_fallback(table, zeitriss_saves.harvest_from_debrief),
                    harvest_conflict_detector=build_harvest_conflict_detector(),
                    # FIX2 (02-AUFTRAG.md §1 "Duo-!save-Schleife beheben"):
                    # derselbe Wiring-Punkt wie `core/lobby_flow.py:
                    # play_bound_table` -- ein explizites, eigenstaendiges
                    # Leader-`!save`/`!speichern` loest IMMER einen begrenzten
                    # Abschluss-/Korrekturversuch aus, auch ohne sofort
                    # bindbaren Export in der GM-Antwort.
                    explicit_completion_attempt=is_save_command,
                    # P3 (R4-Rundenabschluss): ein exaktes `!save`, das die
                    # SL/SaveGuard ausdruecklich ablehnt (keine HQ-Erlaubnis),
                    # darf NICHT ueber die dritte `explicit_completion_attempt`-
                    # Bedingung finalisieren bzw. in exporterzwingende
                    # Korrekturanfragen wechseln.
                    save_guard_rejection_detector=is_saveguard_rejection,
                )
        except request_ledger.OpenReservationExistsError:
            # W24b (Storage-HOLD Ehrlichkeit, BRIEF-W24b.md Punkt 1): die
            # vorherige PAUSCHALE "kein Datenverlust"+Retry-Zusage war fuer
            # DIESEN Fall falsch -- eine wieder verfuegbare Schreibberechtigung
            # loest die offene Requestreservierung aus einem frueheren Mid-
            # Write-Crash NICHT auf (`request_ledger.begin` prueft dieselbe
            # Operationsidentitaet erneut und wirft denselben Fehler wieder,
            # solange der offene Datensatz bestehen bleibt). KEINE automatische
            # Reservierungsfreigabe/Wiederanfrage/Locklöschung und KEIN
            # request_ledger-Umbau hier -- der tiefe Recoveryfall bleibt ein
            # bewusst OFFENER Befund (s. W-REPORT.md), kein falscher
            # UI-Retryrat.
            #
            # R2 (PR #3317-Nachzug 2026-11-23, RECOVERY_REVIEW.md R2): die
            # fruehere Fassung endete hier mit "keine Reparatur in dieser
            # Ansicht" -- genau das war der gemeldete Befund (kein normaler
            # Recoveryweg fuer echte Roots). `_offer_orphan_recovery_menu`
            # ersetzt NUR den Schluss (kostenfreie Pruefung + bewusste Wahl
            # fuer einen echten UNKNOWN-Ausgang ueber `core.recovery_ops`);
            # der erklaerende Text oben bleibt, Abbruch/Zurueck bleiben
            # wirkungslos (kein Write in dieser Ansicht).
            self._print(
                "Nicht aufgeloester HOLD: fuer diesen Abschnitt existiert noch eine offene, nicht "
                "abgeschlossene Requestreservierung aus einem frueheren Abbruch. Der letzte bestaetigte, "
                "gespeicherte Stand ist die verbindliche Grenze -- nicht der zuletzt versuchte Zug. "
                "Diese Reservierung wird HIER NICHT automatisch aufgehoben. Keine Fehlerdetails in "
                "dieser Ansicht (Schutz vor Secret-/Innendetail-Lecks)."
            )
            self._offer_orphan_recovery_menu()
            return
        except OSError as exc:
            # REWORK r4 (Finding 5, Nachzug PR#3329): die vorherige Fassung
            # meldete bei JEDEM OSError pauschal "Storage gesperrt/keine
            # Schreibrechte", versprach Verlustfreiheit und empfahl einen
            # Retry -- fuer einen reinen Rechte-/Sperrfehler (EACCES/EPERM,
            # bei dem der Write selbst nie begann) ist das zutreffend. Ein
            # STATUSFEHLER beim Aufloesen/Lesen (EIO, ENAMETOOLONG, jeder
            # andere unklassifizierte errno) bedeutet dagegen einen UNKLAREN
            # Zustand -- nur echte Abwesenheit (kein OSError) darf je
            # "fehlender Marker" bedeuten. Fuer diese Klasse wird WEDER
            # Verlustfreiheit zugesichert NOCH ein Retry empfohlen NOCH ein
            # weiterer Versand ausgeloest (diese `except`-Klausel kehrt in
            # JEDEM Zweig sofort zurueck, bevor irgendein Completion-/Save-
            # Code erneut laeuft). Operation/Fehlerklasse/errno bleiben fest
            # und numerisch diagnostizierbar -- NIE `exc.filename`/`str(exc)`
            # (koennte reale Pfade/Konfigurationsfragmente enthalten).
            if exc.errno in (errno.EACCES, errno.EPERM):
                # Reiner Rechte-/Sperrfehler OHNE offene Reservierung --
                # hier IST ein spaeterer Retry ueber 'n'/[fortsetzen]
                # tatsaechlich sinnvoll, sobald Storage/Anbindung wieder
                # verfuegbar sind (anders als beim OpenReservationExistsError-
                # HOLD oben UND anders als beim unklaren Statusfehler unten).
                self._print(
                    "Speichern/Anbindung gerade nicht moeglich (Storage gesperrt oder keine Schreibrechte) "
                    "-- der zuletzt gueltige, bereits gespeicherte Stand bleibt erhalten, kein Datenverlust. "
                    "Dieser Versuch wurde sicher abgebrochen, zurueck ins Hauptmenue; spaeter erneut ueber "
                    "'n'/[fortsetzen] versuchen, sobald Storage/Anbindung wieder verfuegbar sind. Keine "
                    "Fehlerdetails in dieser Ansicht (Schutz vor Secret-/Innendetail-Lecks)."
                )
            else:
                # EIO/ENAMETOOLONG/jeder andere unklassifizierte Statusfehler:
                # unklarer Zustand -- der Spieler erfaehrt "Abschluss
                # unbestaetigt", KEINE Verlustfreiheits-/Retry-Zusage, KEIN
                # weiterer Versand aus diesem unklaren Zustand.
                self._print(
                    f"Abschluss unbestaetigt: Speicherzugriff lieferte einen unklaren Statusfehler "
                    f"(Fehlerklasse {type(exc).__name__}, errno={exc.errno}) beim Aufloesen/Lesen des "
                    "Abschlussstands. Kein weiterer Versand, bis dieser Zustand geklaert ist; keine "
                    "Verlustfreiheits- oder Retry-Zusage aus unklarem Zustand. Keine Pfad-/"
                    "Konfigurationsdetails in dieser Ansicht (Schutz vor Secret-/Innendetail-Lecks)."
                )
            return
        except ProviderQuotaPausedError as exc:
            # FIX5B (Review-Blocker Punkt 1): ein NORMALES, erholbares
            # Ereignis (Abo-Sitzungslimit der Persona-Route ODER Geldlimit
            # der GM-Route) -- KEIN echter Defekt. Ruhige, nicht-technische
            # Meldung ueber den normalen Terminal-Ausgabeweg (`self._print`,
            # derselbe Kanal wie jede andere Spielermeldung hier), KEIN
            # Stacktrace/Crash-Look, keine Secrets -- dieselbe Textquelle
            # wie der private Lab-/Harness-Driver (`adapters.base.
            # quota_pause_player_message`, eine Quelle, keine Dopplung).
            # Kontrollierter Abbruch VOR jeder Completion-/Save-Logik
            # (`outcome.completion`-Zweig unten wird nicht mehr erreicht) --
            # der letzte dauerhafte Save + ein offener Completion-Plan
            # bleiben unveraendert; ein spaeterer Neustart/Fortsetzen nimmt
            # ueber die bestehenden idempotenten Resume-Pfade (offener-Plan-
            # Resume, `_resume_bound_table`/`load_current_save`) genau hier
            # wieder auf -- kein erzwungenes Finalisieren, kein Korrumpieren.
            self._print(quota_pause_player_message(
                quota_pause_reset_hint(str(exc)), rate_limited=quota_pause_is_rate_limited(str(exc)),
            ))
            return
        if outcome.completion.success:
            self._print(f"Abschnitt abgeschlossen: {outcome.completion.members_completed}")
            # R4-Nachzug (Briefing A Punkt 2): symmetrischer Rueckkanal zu
            # `register_guest_terminal` -- schreibt den soeben hostseitig
            # veroeffentlichten ABSCHLUSS-Save jedes angeschlossenen
            # Gasts in dessen EIGENEN privaten Bestand zurueck (s.
            # `_writeback_registered_guest_saves`-Docstring).
            self._writeback_registered_guest_saves(
                outcome.completion.members_completed,
                context=(table.table_id, section_id, tuple(table.members), dict(table.chrononaut_ids)),
            )
            backup_result = self._maybe_backup_after_section(
                lobby, table, section_id,
            )
            self._print_backup_hook_result(backup_result)
        else:
            # R2-Nachzug F3a/F3b (ZR-BETREIBER-GASTERSCHAFFUNG, 2026-11-04,
            # STOP-BOUNDARY.md B3 "UI unterscheidet die beiden Entscheidungen
            # nicht"): die alte pauschale 'kann fortgesetzt werden' versprach
            # einen falschen Zustand, sobald der gemeinsame atomare
            # Entscheid-Slot (`admission.read_table_decision`, Main-Kern,
            # hier nur GELESEN) bereits auf 'stopped' (ECHTER, endgueltiger
            # Verwurf -- dies ist der Weg, auf dem ein waehrend eines
            # offenen Calls per Kontroll-Thread gesetztes '/stop' hier
            # ankommt, s. `_OperatorControlScope`) ODER 'plan_committed'
            # (Fortschritt bereits angenommen, Restabschluss offen -- F3b,
            # kein Rollback) gefallen war. Nur OHNE gefallenen Entscheid ist
            # 'kann fortgesetzt werden' noch wahr (echte Pause/HOLD).
            from ..core import admission as core_admission
            decision = (
                core_admission.read_table_decision(self.run_dir, table.table_id)
                if self.run_dir is not None else None
            )
            decided = decision.get("decision") if isinstance(decision, dict) else None
            if decided == "stopped":
                self._finalize_genuine_table_abort(lobby, table, operator_table_key)
                # R7-Nachzug A1 (01_NACHZUG.md A1, GENERAL-REVIEW.md §3
                # "Admission-Gate-Sprache ... weder 'dein bisheriger
                # gueltiger Spielstand bleibt erhalten' noch 'kein neuer
                # Fortschritt uebernommen' steht darin", 02_ABNAHME.md §A):
                # die bisherige Zeile las sich wie interne Admission-Gate-
                # Prosa ("VOR der Entscheidung", "Figurenbindung
                # freigegeben" -- Begriffe, die ein Spieler nicht kennen/
                # verstehen muss). `stop_core_line` ist die gemeinsame,
                # fuer JEDEN Empfaenger OBJEKTIV identische Kernaussage
                # (Betreiber UND jeder betroffene Gast lesen DIESELBE Zeile
                # -- G-R6-03-Test `test_r6_g03_guest_stop_channel_notice_
                # 2026_11_07.py` bleibt dadurch unveraendert gueltig,
                # "ENDGUELTIG"/"Betreiber-Stop"/"nicht abgeschlossen"
                # bleiben erhalten) und benennt jetzt EXPLIZIT: Abschnitt
                # gestoppt, kein neuer Fortschritt aus diesem verworfenen
                # Abschnitt uebernommen. Reuse der bereits oben gelesenen
                # `decision`-Autoritaet -- keine zweite Stop-/Adoptions-
                # autoritaet, kein neuer Call.
                stop_core_line = (
                    "Abschnitt nicht abgeschlossen -- durch "
                    "Betreiber-Stop ENDGUELTIG beendet (verworfen): kein Fortsetzen dieses "
                    "Abschnitts moeglich, kein neuer Fortschritt aus diesem Abschnitt wird "
                    "uebernommen."
                )
                self._print(stop_core_line)
                # R7-Nachzug A1 (02_ABNAHME.md §A "Persoenlicher Gastkanal":
                # "Keine interne Admission-Gateprosa als Spielererklaerung"):
                # die gemeinsame Spieler-Kernzeile `stop_core_line` oben ist
                # JETZT frei von interner Zulassungsgatter-Prosa -- der rohe
                # `outcome.completion.reason` (von `mmo_sim/core/runtime.py`
                # `blocked_outcome` immer mit "Admission-Gate blockiert: ..."
                # praefigiert) wird NICHT mehr in die Spielerzeile
                # interpoliert. Der technische Grund bleibt ausschliesslich
                # auf dem BETREIBER-Kanal als klar abgesetzte Staff-Diagnose
                # erhalten (NUR `self._print`, NIE an einen Gastkanal) -- so
                # bleibt die bereits angenommene R5/R6-Betreiberkanal-
                # Erklaerung der geblockten Entscheidung gewahrt
                # (`drive_r5_c`/`drive_r6_c`, `test_zr_betreiber_o2`:
                # "nicht abgeschlossen" + "Admission-Gate blockiert" in EINER
                # Zeile), ohne dass ein Spieler/Gast je interne Gate-Sprache
                # liest. Enthaelt bewusst NICHT "Betreiber-Stop" (sonst
                # griffe `test_r7_a1`s "Betreiber-Stop"-Kernzeilen-Auswahl
                # daneben) und NICHT "bleibt erhalten".
                self._print(
                    f"[Betreiber-Diagnose] Abschnitt nicht abgeschlossen -- "
                    f"{outcome.completion.reason}"
                )
                for _extra_line in _stop_notice_personal_lines(self, self.participant_id):
                    self._print(_extra_line)
                # Dieselbe Kernzeile JETZT auch an jeden betroffenen
                # Gastkanal (`io is not self`) -- dieselbe Filterformel wie
                # unten bei der Erfolgskarte (`drivers.items()`, NUR
                # tatsaechliche menschliche Tischmitglieder, s. dort):
                # Betreiber/Zuschauer bleiben unveraendert ausgeschlossen,
                # `io is self` (Betreiber selbst ODER geteilter Bildschirm
                # ohne eigenes Gastterminal) sieht die Nachricht bereits
                # ueber den `self._print` oben (dasselbe physische
                # Terminal) -- kein Doppeldruck. `_stop_notice_personal_
                # lines(_stop_io, _stop_pid)` personalisiert NUR die
                # Zusatzzeilen (eigener Stand/naechster Schritt) -- dieselbe
                # Resume-Autoritaet/Formel wie `_print_section_completion_
                # card`, kein erfundener Save fuer einen figurfreien
                # Betreiber/Zuschauer.
                for _stop_pid, _stop_driver in drivers.items():
                    if not getattr(_stop_driver, "is_human_driver", False):
                        continue
                    _stop_io = self._table_guest_terminals.get(_stop_pid, self)
                    if _stop_io is self:
                        continue
                    _stop_io._print(stop_core_line)
                    for _extra_line in _stop_notice_personal_lines(_stop_io, _stop_pid):
                        _stop_io._print(_extra_line)
                    # R7-Nachzug A1 (01_NACHZUG.md A1 "naechste normale
                    # Menue-/Dialogfrage ... ohne geheimes vorgeschaltetes
                    # /stand oder Blind-Eingabe erreichbar machen"): zeigt
                    # SOFORT dasselbe erreichbare Menue/den tatsaechlich
                    # noch offenen Dialog (Reuse von `_reprint_reachable_
                    # menu_for_guest`, derselbe Helfer wie die Abschluss-
                    # karte, s. dort) -- der betroffene Gast muss NICHT
                    # mehr zuerst `/stand` tippen, um ueberhaupt wieder eine
                    # gueltige naechste Frage zu sehen.
                    self._reprint_reachable_menu_for_guest(_stop_io)
            elif decided == "plan_committed":
                self._print(
                    f"Fortschritt bereits angenommen, Restabschluss (Reflexion/Finalisierung) "
                    f"noch ausstehend ({outcome.completion.reason}) -- kein Rollback, ein Retry "
                    "fuehrt denselben Abschluss fort (kein neuer Spielzug)."
                )
            else:
                self._print(f"Abschnitt nicht abgeschlossen ({outcome.completion.reason}) — kann fortgesetzt werden.")
                # F1 (ZR-SPIELANSCHLUSS-FEINSCHLIFF-20261205, Humanplay-Beleg
                # Rohz.3541): die bisherige Zeile sagte NUR, DASS fortgesetzt
                # werden kann, nicht WIE -- additive Zusatzzeile, GENAU hier
                # (deckt sowohl den Solo-Fall, `table.members`-Einzelbesetzung,
                # als auch den echten Mehrspieler-Tisch ab, da beide ueber
                # `_run_table_round` an dieser Stelle ankommen). Verweist nur
                # auf den bestehenden Hauptmenue-Eintrag (`boot_menu_entries`
                # 'fortsetzen'/'Fortsetzen'), kein neuer Weg, kein Autoweiterlauf.
                # F1-Nachzug (#3326): die persoenliche Hauptmenue-'Fortsetzen'-
                # Wegweisung NUR, wenn sie fuer DIESEN Betreiber (self) wahr ist --
                # seine eigene gelockte Fortsetzen-Karte zeigt auf GENAU diesen
                # pausierten Tisch. Reuse derselben Resume-Autoritaet wie
                # Erfolgskarte/_stop_notice_personal_lines (`_build_resume_card`,
                # `open_section_id == locked_table_id`, s. tui.py:4059). KEINE
                # neue Resume-Autoritaet, KEIN Dispatcherumbau. Ein figurfreier
                # Betreiber (kein chrononaut) ODER ein Betreiber mit einem anderen
                # aktuellen Stand (open_section_id != table.table_id) bekommt die
                # persoenliche Zeile NICHT; die generische "kann fortgesetzt
                # werden"-Zeile oben bleibt fuer ihn stehen.
                _f1_resume_card = self._build_resume_card(participant_id=self.participant_id)
                if (
                    _f1_resume_card is not None
                    and _f1_resume_card.chrononaut_id is not None
                    and _f1_resume_card.open_section_id == table.table_id
                ):
                    self._print(
                        "Naechster Schritt: im Hauptmenue den Eintrag 'Fortsetzen' waehlen, "
                        "um an diesem offenen Stand weiterzumachen."
                    )
                self._print_group_save_hold_status_lines(table, outcome.completion.missing, drivers)
                # ZR-PLAYTEST-ANSCHLUSS-20261125 (Linus-Fix): additiv NACH der
                # bestehenden Statuszeile -- deckt GENAU den Fall ab, den
                # `_print_group_save_hold_status_lines` (nur `is_human_
                # driver`) nicht anzeigt: ein betroffenes NPC-Tischmitglied
                # ohne eigenes Terminal. Operator-initiiert (y/n), KEIN
                # automatisches Freischalten.
                self._offer_group_save_transport_resend_menu(table, outcome.completion.missing)
            # R1-TUI-Nachzug (RECOVERY_REVIEW.md §1, 02_RESTAUFTRAG.md §R R1):
            # derselbe additive Reuse wie `_cmd_catch_up_personas`s bereits
            # bestehende Pruefung (`report.recovery_pause`, tui.py ~2199) --
            # dieser direkte Tischweg (UND der darueber zurueckflie-ssende
            # Reflexions-Unknown-vor-Modellcall-Fall aus `_collect_
            # reflections`/`finalize`, der NUR ueber dieses eine
            # `outcome.recovery_pause`-Feld bis hierher durchgereicht wird)
            # erreichte das bereits bestehende kostenfreie Recoverymenue
            # bisher NIE -- nur der alte `except OpenReservationExistsError`
            # oben rief `_offer_orphan_recovery_menu()` auf. Ein gewoehnlicher
            # Budgetstop laesst `recovery_pause` auf dem Default `False`
            # (`SectionRuntime.blocked_outcome`) -- kein Menue, keine
            # Verhaltensaenderung, keine falsche Recoverywahl. GENAU EINMAL
            # hier (nicht zusaetzlich im Erfolgszweig oben, der dieses Feld
            # strukturell nie `True` liefert, s. `blocked_outcome`). `_offer_
            # orphan_recovery_menu` selbst macht 'zurueck'/'nein' bereits
            # wirkungslos (kein Write) -- keine zweite Menuehierarchie, kein
            # Text-Parsing hier.
            # Gegenfall (Gegenpruefung 2026-11-24, 02_RESTAUFTRAG.md §R
            # "gueltige Disposition nach abgeschlossenem Settlement beachten"):
            # ein bereits oben als `decided == "stopped"` gelesener,
            # BEWUSSTER Betreiber-Stop ist eine abgeschlossene Disposition --
            # `_finalize_genuine_table_abort` lief, "ENDGUELTIG beendet
            # (verworfen)" wurde gedruckt. Ein zusaetzliches Recoverymenue
            # widerspraeche dieser bewussten Endentscheidung (und koennte
            # einen auf dem verworfenen Tisch nie konsumierten Folger
            # autorisieren). `decided` wird oben (~11429) auf ALLEN Pfaden
            # gebunden; die drei R1-Pflichtfaelle (Tisch-Resume-Unknown,
            # Reflexions-Unknown) haben `decided is None` -> Menue bleibt
            # erhalten. NUR der ausdrueckliche Stop unterdrueckt es.
            if outcome.recovery_pause and decided != "stopped":
                self._offer_orphan_recovery_menu()
        # U3c (R3 Stage 2, 01_NACHZUG §U3c): rein ADDITIV NACH dem oben
        # unveraenderten Erfolg/Stop/plan_committed/Pause-Block (der
        # bleibt bytegleich, NICHT angefasst) -- liest nur das dort
        # bereits berechnete `outcome.completion.success` erneut, aendert
        # an dessen Bedeutung/Berechnung nichts. Jedes Terminal mit einer
        # echten menschlichen Figur sieht NACH echtem Erfolg seine eigene
        # Abschlusskarte; ein figurfreier Betreiber (O1) sieht stattdessen
        # die Tisch-Variante. Reine Anzeige -- kein Zug, kein Modellaufruf.
        if outcome.completion.success:
            members_completed_set = set(outcome.completion.members_completed)
            for pid, driver in drivers.items():
                if not getattr(driver, "is_human_driver", False):
                    continue
                io = self._table_guest_terminals.get(pid, self)
                self._print_section_completion_card(io, pid, pid in members_completed_set)
            if operator_mode:
                self._print_operator_table_completion_card(table, operator_table_key)

    # A10 (WEGKARTE §8, REVIEW-P2V.md §9/A01-A28-ABGLEICH A10): acht
    # konfigurierbare, DISTINKTE synthetische Start-Personas (02 §3: "Pool
    # von z.B. acht Start-Personas") -- klar als SIMULIERT/DEMO markiert,
    # kein echter Modellaufruf (Charaktererstellung durch die KI-SL bleibt
    # separate Live-Anfrage, 02 §3). Ersetzt den frueheren Ein-Personen-
    # Demopayload (Review-Befund: "Menue c erzeugt nur Demo-Payload fuer
    # einen Teilnehmer, keine reguläre neue Gemeinschaft mit Startfiguren").
    _STARTER_ARCHETYPES = (
        ("cqb", "Nahkampfspezialistin", "aggressiv-direkt"),
        ("sniper", "Weitschuss-Beobachter", "geduldig-praezise"),
        ("face", "Verhandlerin", "charismatisch-diplomatisch"),
        ("pyro", "Sprengstoffexperte", "impulsiv-risikofreudig"),
        ("tech", "Technik-Spezialistin", "analytisch-zurueckhaltend"),
        ("medic", "Feldsanitaeter", "fuersorglich-pragmatisch"),
        ("scout", "Aufklaererin", "wachsam-unabhaengig"),
        ("comms", "Kommunikationsoffizier", "kooperativ-organisiert"),
    )

    def _synthetic_starter_pool(self, community_id: str, size: int) -> dict[str, dict]:
        # Schema-konform (`^[a-z][a-z0-9_]*$`, A8-Konsistenz): community_id
        # darf Bindestriche enthalten (reine Anzeige-/Ordner-ID), persona_key
        # nicht.
        safe_suffix = community_id.replace("-", "_").lower()
        pool = {}
        for i in range(size):
            slot, archetype, play_style = self._STARTER_ARCHETYPES[i % len(self._STARTER_ARCHETYPES)]
            pk = f"{slot}_{safe_suffix}" if i < len(self._STARTER_ARCHETYPES) else f"{slot}{i}_{safe_suffix}"
            pool[pk] = {
                "_fixture_note": "SIMULIERT/DEMO -- kein echter Modellaufruf (PLAN-CRITIC.md A6)",
                "real_name": pk,
                "archetype": f"SIMULIERT: {archetype}",
                "play_style": f"SIMULIERT: {play_style}",
                "charwunsch": "SIMULIERT/DEMO -- kein Erschaffungsdialog durchlaufen (Community-Bootstrap ohne Live-Go).",
                # R04-Restintegrationsfix (WEGKARTE §4 A6, REVIEW-P2R.md
                # R-A): `plays_char={}` verletzt das reale Persona-State-
                # Schema (Pflichtfelder save_file/character_id/name/
                # callsign) und liess `c` mit ValidationError abstuerzen.
                # Technisch NEUTRALER Platzhalter (kein erfundener
                # Charakter/keine echte Chrononaut-Bindung) im selben Stil
                # wie `onboarding.ensure_participant_persona_state`s
                # "TECHNISCHER PLATZHALTER"-Konvention -- diese Start-
                # Persona ist ein Entwurf, KEINE spielbare Figur, bis sie
                # ueber denselben autoritativen Weg wie `n`/`i` real
                # erschaffen wird (Plan-Critic A5).
                "plays_char": {
                    "save_file": "NOCH_NICHT_ERSCHAFFEN",
                    "character_id": "NOCH_NICHT_ERSCHAFFEN",
                    "name": "NOCH_NICHT_ERSCHAFFEN",
                    "callsign": "NOCH_NICHT_ERSCHAFFEN",
                },
            }
        return pool

    # C4 (P2-Community-Ergebnisuebergabe 2026-09-25, 01_AUFTRAG §3 C4,
    # 02_ABNAHME 'Demo/Produkt'): getrennter, statisch DISTINKTER Pool fuer
    # eine bewusst gewaehlte produktive Neuanlage -- kein Bezug zu/keine
    # Uebernahme von `_STARTER_ARCHETYPES` (die bleiben ausschliesslich
    # SIMULIERT/DEMO). Statische unterschiedliche Profile genuegen (02 §3:
    # "keine weitere Modell-Biografiegeneration noetig") -- kein generativer
    # Modellaufruf fuer Biographien.
    _PRODUCTION_STARTER_ARCHETYPES = (
        ("vanguard", "Sturmlaeuferin", "furchtlos-vorpreschend"),
        ("shadow", "Schattenlaeufer", "verstohlen-lauernd"),
        ("oracle", "Orakel-Deuterin", "gruebelnd-weitsichtig"),
        ("forge", "Schmiedemeister", "beharrlich-handwerklich"),
        ("warden", "Waechterin", "schuetzend-wachsam"),
        ("rift", "Riftlaeufer", "ruhelos-neugierig"),
        ("anchor", "Ankerpunkt", "besonnen-verlaesslich"),
        ("spark", "Funkenwerferin", "spontan-kreativ"),
    )

    def _production_starter_pool(self, community_id: str, size: int) -> dict[str, dict]:
        """C4: bewusst GETRENNTE produktive Startpopulation -- gewaehlt, wenn
        ein Mensch bei einer NEUEN, bereits Live-konfigurierten Community
        explizit 'p' waehlt (s. `_cmd_community`). KEINE Uebernahme der
        SIMULIERT/DEMO-Profile, aber auch KEIN generativer Modellaufruf fuer
        Biographien -- statische unterschiedliche Profile sind hinreichend
        (02_PRODUKTVERTRAG §3)."""
        safe_suffix = community_id.replace("-", "_").lower()
        pool = {}
        for i in range(size):
            slot, archetype, play_style = self._PRODUCTION_STARTER_ARCHETYPES[
                i % len(self._PRODUCTION_STARTER_ARCHETYPES)
            ]
            pk = f"{slot}_{safe_suffix}" if i < len(self._PRODUCTION_STARTER_ARCHETYPES) else f"{slot}{i}_{safe_suffix}"
            pool[pk] = {
                "_fixture_note": (
                    "PRODUKTIV -- bewusst gewaehlte getrennte Startpopulation, keine "
                    "Demo-/Legacy-Uebernahme (01 §3 C4)."
                ),
                "real_name": pk,
                "archetype": archetype,
                "play_style": play_style,
                "charwunsch": (
                    "Noch kein Erschaffungsdialog gefuehrt -- eigener Chrononaut wird im "
                    "ersten echten SL-Dialog erschaffen."
                ),
                "plays_char": {
                    "save_file": "NOCH_NICHT_ERSCHAFFEN",
                    "character_id": "NOCH_NICHT_ERSCHAFFEN",
                    "name": "NOCH_NICHT_ERSCHAFFEN",
                    "callsign": "NOCH_NICHT_ERSCHAFFEN",
                },
            }
        return pool

    def _cmd_community(self) -> None:
        """F5/A7/A10 (WEGKARTE §6/§8, PLAN-CRITIC-DURCHSTICH.md HINWEIS,
        Option (i)): verdrahtet `bootstrap_community` mit einem klar
        markierten SYNTHETISCHEN Demo-Payload offline (01 §M2: 'Offline wird
        dies mit klar markierten Eingangsdaten geprueft') -- jetzt mit einem
        echten POOL distinkter Start-Personas (02 §3), nicht nur einem
        einzigen Demo-Eintrag fuer den aufrufenden Teilnehmer. Echte
        Erzeugung von Motivations-/Stil-Payloads per echtem Modellaufruf
        bleibt weiterhin EXPLIZIT ausserhalb dieser Fertigstellung
        (PLAN-CRITIC.md A6: keine erfundene Karriere) -- der Demo-Payload
        hier ist statisch, unmissverstaendlich als SIMULIERT gekennzeichnet,
        kein Live-Schritt. Der aufrufende MENSCH bekommt HIER keine eigene
        Stamm-Persona (er erschafft/importiert seine eigene Figur separat
        ueber [n]/[i], 02 §2: Person-/Persona-Identitaet bleiben getrennt)."""
        if self._lab_active_guard("Neue Spielgemeinschaft"):
            return
        if self.run_dir is None or self.states_dir is None or self.schema_path is None:
            self._print(
                "Neue Spielgemeinschaft: erfordert eine konfigurierte Laufumgebung "
                "(run_dir/states_dir/schema_path) — hier nicht konfiguriert, kein "
                "Community-Bootstrap (Live-Setup, s. docs/mmo-sim.md)."
            )
            return

        from ..core.persona_state import PersonaStateStore
        from ..domain.zeitriss.community_bootstrap import bootstrap_community
        from ..domain.zeitriss.community_bootstrap import peek as peek_bootstrap
        from ..domain.zeitriss.community_creation import advance_community_creation
        from ..domain.zeitriss.community_creation import peek_publication_readiness

        ps_store = PersonaStateStore(schema_path=self.schema_path)
        today = datetime.date.today().isoformat()
        community_id = f"community-{self.participant_id}"
        generation = 1
        community_dir = self.run_dir / "community"
        # C4 (P2-Community-Kontinuitaet 2026-09-25, 01_AUFTRAG §3A): `c`
        # unterscheidet SICHTBAR eine neue Gemeinschaft von einem
        # Fortsetzen einer vorhandenen -- `bootstrap_community` selbst ist
        # bereits idempotent (kein Doppelroster), `peek_bootstrap` liest nur
        # VORHER, ohne selbst etwas anzulegen.
        existing = peek_bootstrap(community_dir, community_id)
        # C4 (01 §3 C4, 'Beschriftung nicht gleichzeitig kein Modellaufruf
        # behaupten und danach Modelle starten'): wird VOR der Bootstrap-
        # Entscheidung gebraucht, s.u.
        live_configured = self.gm_transport_factory is not None and self.persona_driver_factory is not None
        if existing is not None:
            self._print(
                f"Fortsetzen: bestehende Spielgemeinschaft {community_id!r} "
                f"({len(existing.personas_written)} Mitglieder bereits geplant/initialisiert) "
                "-- keine neue Population, gepinnte Identitaeten bleiben unveraendert."
            )
            # `bootstrap_community` ignoriert `target_personas` vollstaendig,
            # sobald bereits ein Plan existiert (s. dessen Docstring) -- der
            # konkrete Pool hier ist bei einem Fortsetzen folgenlos.
            starter_pool = self._synthetic_starter_pool(community_id, size=8)
            # R3 (Community-Recovery 2026-09-25, REVIEW-COMMUNITY-RECOVERY.md
            # §5): eine bestehende Gemeinschaft, die (noch offline ODER als
            # bewusstes 'd') ohne je eine explizite Live-Uebernahmeentscheidung
            # entstanden ist, darf bei jetzt konfigurierter Live-Anbindung
            # NICHT still in echte, budgetpflichtige Modellerschaffung
            # uebergehen ("Modellkonfiguration allein ist keine Adoption").
            # Ein bereits gepinnter Marker (s. `_read_live_adoption_origin`)
            # macht ein GESUNDES Fortsetzen weiterhin bequem -- fragt NICHT
            # jedes Mal neu.
            if live_configured and self._read_live_adoption_origin(community_dir, community_id) is None:
                origin = self._ask_live_starter_origin_choice(
                    f"Fortsetzen der noch nicht bewusst uebernommenen Bestandsgemeinschaft "
                    f"{community_id!r} mit jetzt konfigurierter Live-Anbindung"
                )
                if origin is None:
                    self._print(
                        "Uebernahmeentscheidung ungueltig/abgebrochen -- bestehende Gemeinschaft "
                        "bleibt unveraendert, KEIN Modellaufruf fuer diesen Aufruf. Erneut 'c' "
                        "aufrufen und [d]/[p] eindeutig waehlen."
                    )
                    return
                self._write_live_adoption_origin(community_dir, community_id, origin)
                self._print(
                    f"Uebernahme bestaetigt: Herkunft={origin!r} dauerhaft gepinnt "
                    "(Bestandsgemeinschaft, 01 §3 C4)."
                )
        else:
            self._print(f"Neue Spielgemeinschaft {community_id!r} wird angelegt.")
            if live_configured:
                # C4 (P2-Community-Ergebnisuebergabe 2026-09-25, 01_AUFTRAG
                # §3A/§3C4, 02_ABNAHME 'Demo/Produkt'): eine NEUE Community
                # mit bereits konfigurierter Live-Anbindung darf die
                # SIMULIERT/DEMO-Profile NICHT still fuer das konfigurierte
                # Modellspiel uebernehmen -- genau EINE bewusste, gefuehrte
                # Entscheidung (kein Fragenkatalog): explizite Uebernahme mit
                # gepinnter Herkunft ODER getrennte produktive Neuanlage.
                origin = self._ask_live_starter_origin_choice(
                    f"Neue Spielgemeinschaft {community_id!r} mit konfigurierter Live-Anbindung"
                )
                if origin is None:
                    self._print(
                        "Startpopulation-Entscheidung ungueltig/abgebrochen -- kein Bootstrap, "
                        "KEIN Modellaufruf fuer diesen Aufruf. Erneut 'c' aufrufen und [d]/[p] "
                        "eindeutig waehlen."
                    )
                    return
                if origin == "production":
                    starter_pool = self._production_starter_pool(community_id, size=8)
                    self._print(
                        "Startpopulation: getrennte PRODUKTIVE Neuanlage bewusst gewaehlt "
                        "(keine Demo-/Legacy-Uebernahme, 01 §3 C4)."
                    )
                else:
                    starter_pool = self._synthetic_starter_pool(community_id, size=8)
                    self._print(
                        "Startpopulation: SIMULIERT/DEMO-Profile bewusst als Startpopulation "
                        "uebernommen (Herkunft bleibt gepinnt, 01 §3 C4)."
                    )
                self._write_live_adoption_origin(community_dir, community_id, origin)
            else:
                # Ohne Live-Anbindung bleibt der Erschaffungsdialog ohnehin
                # ohne jeden Modellaufruf (s.u.) -- reine Offline-Demo,
                # unveraendert wie zuvor, keine Entscheidung noetig (und
                # KEIN Adoptionsmarker -- eine spaetere Live-Konfiguration
                # fuer dieselbe Gemeinschaft braucht dann die obige
                # Fortsetzen-Entscheidung, s.o.).
                starter_pool = self._synthetic_starter_pool(community_id, size=8)
        result = bootstrap_community(
            community_dir, community_id, generation, starter_pool,
            ps_store, self.states_dir, today,
        )
        self._print(f"Bootstrap: {result.reason} (personas: {result.personas_written})")
        # P2-Community-Erstgeneration (2026-09-25, MAIN-DATENWEGENTSCHEIDUNG.md):
        # der Bootstrap oben schreibt NUR Profil-ENTWUERFE (kein Current-Save,
        # keine Chrononaut-ID -- nicht spielbereit). Jede geplante Persona wird
        # jetzt durch ihren EIGENEN, fortsetzbaren SL-Erschaffungsdialog
        # gefuehrt (Persona-Treiber statt Mensch, s. `domain/zeitriss/
        # community_creation.py`). Ohne konfigurierte gm_transport_factory/
        # persona_driver_factory ODER ohne Admission-Freigabe (kein
        # `lab.status.json`) liefert JEDE Persona sofort 'no_driver'/
        # 'blocked' ohne jeden Modellaufruf -- identisch ehrlicher
        # Teilstand wie beim menschlichen Erschaffungsdialog, KEINE
        # Verhaltensaenderung fuer eine unkonfigurierte Laufumgebung
        # (Baseline-Beobachtung `observe_community_entry.py` bleibt
        # unveraendert: 8 Entwuerfe, 0 Current-Saves, ohne Live-Setup).
        #
        # ZR-R8-B (2026-11-22, 01_FIXAUFTRAG §B / 02_REGRESSION_UND_ABNAHME
        # C3): Ansicht/`c`/Zurueck bleiben IMMER 0 Inferenz -- VORHER rief
        # dieser Zweig an dieser Stelle UNBEDINGT `advance_community_creation(
        # planned_persona_keys=ALLE geplanten)` auf, sobald `live_configured`
        # war. Da bereits `completed` Personas das `limit` nicht verbrauchen
        # (`community_creation.py`s `needs_attempt`-Zaehlung), startete das
        # automatisch die NAECHSTE offene Persona bei jedem `c` -- der native
        # Oracle-Befund (CREATION-REVIEW.md §'Warum Community-Reentry Oracle
        # startet'). Jetzt: zuerst rein lesend (`onboarding.peek`, 0 Requests)
        # klassifizieren + anzeigen, DANACH ERST eine bewusste Auswahl EINER
        # konkreten offenen Persona erfragen -- nur bei gueltiger Auswahl wird
        # `advance_community_creation` MIT GENAU dieser einen Persona
        # (`planned_persona_keys=[gewaehlte_pk]`) aufgerufen. Der bestehende
        # `planned_persona_keys`-Parameter ist bereits der richtige Selektor
        # -- keine Signaturaenderung an `community_creation.py` noetig.
        # F3-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, COMMUNITY-
        # REVIEW.md B1): `onboarding.status == "completed"` allein ist KEIN
        # Readybeleg (derselbe bestehende Vertrag wie `community_creation.
        # py:_publication_reconcile`, C1) -- `onboarding.complete_with_save`
        # setzt den Status bereits VOR Current/Katalogeintrag/Figurablage/
        # Persona-State/aktiver Bindung. Ein nur dialogseitig abgeschlossener,
        # noch unvollstaendig publizierter Auftrag muss ehrlich als
        # fortsetzbar sichtbar bleiben (ehrlich "offen"), NICHT faelschlich
        # als tischbereit aus der Auswahl aussortiert werden -- sonst bleibt
        # die bestehende kostenfreie Publikations-Nachholung ueber eine
        # bewusste Auswahl unerreichbar. `peek_publication_readiness` ist ein
        # reiner Lese-Peek (0 Requests, 0 Writes) -- Ansicht/Zurueck bleiben
        # inferenzfrei. Ein unklarer Current ("blocked") gilt bewusst NICHT
        # als tischbereit.
        planned = list(result.personas_written)
        status_by_pk: dict[str, str] = {}
        for pk in planned:
            prior = onboarding.peek(self.onboarding_dir, pk)
            if prior is not None and prior.status == "completed":
                readiness = peek_publication_readiness(
                    run_dir=self.run_dir, states_dir=self.states_dir,
                    onboarding_dir=self.onboarding_dir, catalog_dir=self.catalog_dir,
                    persona_key=pk, final_save=prior.final_save, ps_store=ps_store,
                )
                status_by_pk[pk] = "completed" if readiness == "already_ready" else "offen"
            else:
                status_by_pk[pk] = "offen"
        finished = [pk for pk in planned if status_by_pk[pk] == "completed"]
        open_ = [pk for pk in planned if status_by_pk[pk] != "completed"]
        self._print(f"Fertig/tischbereit: {finished}")
        self._print(f"Noch offen/wartend: {open_}")
        if not live_configured:
            self._print(
                "Persona-getriebene Erschaffung: keine SL-/Persona-Anbindung konfiguriert -- "
                "kein echter Modellaufruf moeglich (nur Profilentwuerfe, s. docs/mmo-sim.md)."
            )
            return
        if not open_:
            self._print(
                "Alle geplanten Personas sind bereits tischbereit -- keine Auswahl noetig, "
                "KEIN Modellaufruf fuer diesen Aufruf."
            )
            return
        # C4 ('ein begrenzter Fortschrittsschritt ... erlaubt Rueckkehr,
        # ohne erst saemtliche acht Dialoge absolvieren zu muessen'):
        # Betreiber-/Startkonfiguration ueber ENV, Default `None` = bisheriges
        # Verhalten (ein Fortsetzungsversuch fuer die gewaehlte Persona), keine
        # erzwungene Verhaltensaenderung ohne explizite Konfiguration. Die
        # Validierung laeuft bewusst VOR der Personaauswahl -- ein bereits
        # ungueltig konfigurierter Betrieb soll nicht erst eine Auswahl
        # erfragen, die ohnehin verworfen wuerde.
        step_limit, limit_rejected = self._community_step_limit()
        if limit_rejected is not None:
            # Korrektur (P2-Community-Ergebnisuebergabe 2026-09-25): ein
            # EXPLIZIT gesetztes, aber ungueltiges Limit wird kontrolliert
            # abgelehnt -- NICHT still als unbegrenzt (voller Pool)
            # ausgefuehrt. Bootstrap oben ist bereits gelaufen (idempotent,
            # kein Modellaufruf); nur die budgetpflichtige Erschaffungs-
            # Fortsetzung fuer DIESEN Aufruf entfaellt.
            self._print(
                f"Begrenzter Fortschrittsschritt abgelehnt: {limit_rejected} -- kontrolliert "
                "abgelehnt, KEIN unbegrenzter Fortschrittsschritt fuer diesen Aufruf. "
                "MMO_SIM_COMMUNITY_STEP_LIMIT auf eine gueltige positive Ganzzahl setzen "
                "oder entfernen (= unbegrenzt) und 'c' erneut aufrufen."
            )
            return
        chosen_pk = self._ask_community_persona_start_choice(open_)
        if chosen_pk is None:
            self._print(
                "Keine konkrete offene Persona ausgewaehlt (zurueck/ungueltig) -- Ansicht "
                "bleibt inferenzfrei, KEIN Modellaufruf fuer diesen Aufruf. Erneut 'c' "
                "aufrufen und eine offene Persona gezielt waehlen, um sie zu starten/"
                "fortzusetzen."
            )
            return
        self._print(
            "Persona-getriebene Erschaffung: echte SL-/Persona-Anbindung konfiguriert -- "
            f"{chosen_pk!r} erhaelt JETZT eine echte, budgetpflichtige Anfrage (nur diese "
            "EINE ausgewaehlte Persona, kein Offline-Demo mehr fuer ihren Erschaffungsdialog)."
        )
        creation_outcomes = advance_community_creation(
            run_dir=self.run_dir, states_dir=self.states_dir, schema_path=self.schema_path,
            onboarding_dir=self.onboarding_dir, catalog_dir=self.catalog_dir,
            community_id=community_id, generation=generation,
            planned_persona_keys=[chosen_pk],
            gm_transport_factory=self.gm_transport_factory,
            persona_driver_factory=self.persona_driver_factory,
            print_fn=self._print, limit=step_limit,
        )
        by_status: dict[str, int] = {}
        for oc in creation_outcomes:
            by_status[oc.status] = by_status.get(oc.status, 0) + 1
        # W22 (Reserve-Reparatur, F05/T7 §3b): vorher landete hier der
        # ROHE `dict(sorted(by_status.items()))`-Repr ("{'error': 8}") direkt
        # in der Spieleransicht -- kein echter Fehlertext, nur Python-Status-
        # Syntax. Redigiert jetzt zu einer verstaendlichen, ehrlichen Zeile
        # je Lagebild, OHNE den Live-Pfad offline lauffaehig zu machen (0
        # zusaetzliche Calls, keine Semantikaenderung an `community_creation.
        # advance_community_creation`). `no_driver` (keine Factories
        # konfiguriert) und `error` bleiben bewusst unterschiedliche,
        # jeweils ehrliche Meldungen.
        #
        # R5P02-Fix (ZEITRISS TERMINAL-UX1-R6-FERTIGSTELLUNG, General-Befund
        # 'no_call_claim_after_attempt'): die vorherige Annahme, `attempted`
        # duerfe HIER immer beim Default `False` bleiben, war UNVOLLSTAENDIG
        # -- sie stimmte nur fuer die beiden echten Fabrikbau-Faelle
        # (`gm_transport_factory`/`persona_driver_factory` wirft VOR jedem
        # Request, reason-Praefix `_PRE_REQUEST_CREATION_ERROR_PREFIXES`
        # unten) UND fuer ein fehlendes Bootstrap-Profil. Ein `error`-Outcome
        # aus `run_admitted_creation_dialog` (SL-Anfrage NACH `request_
        # ledger.begin()`+echtem `gm_transport.turn()` fehlgeschlagen) ODER
        # aus `advance_community_creation`s eigenem Batch-Catch (Fehler
        # WAEHREND eines bereits laufenden Erschaffungsversuchs) ist dagegen
        # ECHT belegt versucht -- die Sammelzeile behauptete bisher trotzdem
        # pauschal "kein Modellaufruf", obwohl `core/creation_service.py`
        # den sicheren "bereits versuchter Aufruf"-Hinweis fuer genau diese
        # Faelle bereits VORHER je Persona ueber `print_fn` ausgegeben hatte
        # (Widerspruch in derselben Ausgabe). Nur wenn ALLE `error`-Outcomes
        # dieses Aufrufs NACHWEISLICH vor-Anfrage sind (bekannte, exakte
        # Grundursachen-Praefixe, s.u.), bleibt `attempted=False` wahr.
        # Jeder andere/unbekannte `error`-Grund gilt als belegt versucht
        # (sicherer Default, keine falsche Nullkostenzusage) -- KEIN neuer
        # Statuskern, nur eine Textauswertung bereits vorhandener, von
        # `community_creation.py` zurueckgegebener `reason`-Strings; die
        # rohen `reason`-Texte selbst (koennen beliebige Exception-Nachrichten
        # enthalten) werden an dieser Stelle NIE ausgegeben, nur fuer den
        # `.startswith`-Abgleich gegen feste, bekannte Literale verwendet.
        if by_status.get("no_driver", 0):
            self._print(
                "Persona-Erschaffung nicht moeglich: benoetigt eine konfigurierte Live-Anbindung "
                "(gm_transport_factory + persona_driver_factory) -- dieser Pfad ist kein Offline-"
                "Demo. Fortschritt/Community bleibt erhalten, kein automatischer weiterer Versuch."
            )
        elif by_status.get("error", 0):
            error_reasons = [oc.reason for oc in creation_outcomes if oc.status == "error"]
            attempted = not all(self._is_confirmed_pre_request_creation_error(r) for r in error_reasons)
            self._print(
                self._opaque_boundary_error(
                    "Persona-getriebene Erstgeneration (SL-Erschaffungsdialog je Persona)",
                    attempted=attempted,
                )
            )
        else:
            self._print(
                "Persona-getriebene Erstgeneration (echter SL-Erschaffungsdialog je Persona): "
                f"{by_status.get('completed', 0) + by_status.get('already_ready', 0)} von "
                f"{len(creation_outcomes)} Personas tischbereit, {by_status.get('paused', 0)} "
                f"pausiert, {by_status.get('blocked', 0)} blockiert (Admission-Gate blocked)."
            )
        # C4 ('Bereits fertige und offene Mitglieder sichtbar'): nach dem
        # EINEN Versuch fuer `chosen_pk` den Gesamtstand (alle geplanten
        # Personas, nicht nur die gerade versuchte) erneut anzeigen.
        for oc in creation_outcomes:
            status_by_pk[oc.persona_key] = "completed" if oc.status in ("already_ready", "completed") else "offen"
        finished = [pk for pk in planned if status_by_pk[pk] == "completed"]
        open_ = [pk for pk in planned if status_by_pk[pk] != "completed"]
        self._print(f"Fertig/tischbereit: {finished}")
        self._print(f"Noch offen/wartend: {open_}")

    def _community_step_limit(self) -> tuple[int | None, str | None]:
        """C4: optionale Betreiber-/Startkonfiguration fuer einen begrenzten
        Fortschrittsschritt (01 §3 C4: 'Anzahl ist eine Betreiber-/
        Startkonfiguration, nie eine Fuenferlobbyregel'). Unveraendert
        (`None`, alle geplanten Personas in einem Aufruf) ohne explizite
        Konfiguration (`MMO_SIM_COMMUNITY_STEP_LIMIT` nicht gesetzt).

        Korrektur (P2-Community-Ergebnisuebergabe 2026-09-25,
        MAIN-DATENWEGENTSCHEIDUNG.md §4, REVIEW-COMMUNITY-ERGEBNISUEBERGABE.md
        §3): ein EXPLIZIT gesetzter, aber ungueltiger Wert (keine Ganzzahl
        ODER nicht positiv) fiel zuvor STILL auf `None` (unbegrenzt, voller
        Pool) zurueck -- ununterscheidbar vom bewusst unkonfigurierten
        Default. Das ist genau das verbotene Verhalten ('ungueltiges
        explizites Limit NICHT still als unbegrenzt ausfuehren'). Liefert
        jetzt `(limit, rejection_reason)`: `rejection_reason` ist `None` fuer
        den legitimen unkonfigurierten Default UND fuer ein gueltiges
        positives Limit; er ist GESETZT (und `limit` dann `None`) NUR fuer
        einen tatsaechlich vorhandenen, aber ungueltigen ENV-Wert -- der
        Aufrufer (`_cmd_community`) MUSS diesen Fall kontrolliert ablehnen
        (keine Erschaffungs-Fortsetzung fuer diesen Aufruf), NICHT selbst
        einen impliziten Ersatzwert waehlen."""
        raw = os.environ.get("MMO_SIM_COMMUNITY_STEP_LIMIT")
        if raw is None:
            return None, None
        try:
            value = int(raw)
        except ValueError:
            return None, (
                f"MMO_SIM_COMMUNITY_STEP_LIMIT={raw!r} ist keine gueltige Ganzzahl"
            )
        if value <= 0:
            return None, (
                f"MMO_SIM_COMMUNITY_STEP_LIMIT={value} ist nicht positiv"
            )
        return value, None

    def _ask_live_starter_origin_choice(self, prompt_context: str) -> str | None:
        """R3 (Community-Recovery 2026-09-25, REVIEW-COMMUNITY-RECOVERY.md
        §5): EIN gemeinsamer, ausdruecklicher [d/p]-Herkunftsentscheid fuer
        BEIDE Staellen, die ihn brauchen (neue Community MIT Live-Anbindung,
        Fortsetzen einer noch nicht bewusst uebernommenen Bestandsgemeinschaft
        MIT jetzt konfigurierter Live-Anbindung). Liefert `"production"`
        NUR fuer `p`/`prod`/`produktiv`, `"demo"` NUR fuer `d`/`demo` -- JEDE
        andere Eingabe (leer, ungueltig, `EndOfInput` durch den Aufrufer NICHT
        gefangen) liefert `None`. Der Aufrufer MUSS `None` kontrolliert
        ablehnen (kein Bootstrap/keine Live-Erschaffungs-Fortsetzung fuer
        diesen Aufruf) -- diese Funktion selbst bucht/pinnt nichts, sie
        beantwortet nur die Eingabe.

        F02 (W18, Brief §Fachvertrag 4): die Eingabe laeuft ueber denselben
        zentralen Leser wie jeder andere Prompt -- '?'/'/hilfe'/'/stand'/
        '/verlauf' werden DORT bereits lokal beantwortet (0 Calls, dieselbe
        Frage wird erneut gestellt). '/zurueck'/'/abbrechen'/'/pause' fallen
        auf denselben bestehenden `None`-Vertrag zurueck wie JEDE andere
        nicht passende Eingabe (keine neue Sonderbedeutung, kein
        Modell-/Provider-Call, kein echter Vorlauf) -- der Aufrufer lehnt
        kontrolliert ab, unveraendert zum bisherigen Verhalten."""
        choice, control = self._readline_with_controls(
            f"{prompt_context}: bewusste Herkunftsentscheidung vor der ersten "
            "Modellanfrage -- [d] SIMULIERT/DEMO-Profile bewusst uebernehmen "
            "(Herkunft bleibt gepinnt) oder [p] als produktiv bestaetigen/neu "
            "anlegen (kein Demo-Bezug)? [d/p]: ",
            context="Herkunftsentscheidung",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            return None
        choice = choice.strip().lower()
        if choice in ("p", "prod", "produktiv"):
            return "production"
        if choice in ("d", "demo"):
            return "demo"
        return None

    def _ask_community_persona_start_choice(self, open_keys: list[str]) -> str | None:
        """ZR-R8-B (2026-11-22, 01_FIXAUFTRAG §B / CREATION-REVIEW.md §3
        'B -- Statusnavigation und bewussten Erschaffungsstart trennen'):
        Ansicht/`c`/Zurueck bleiben inferenzfrei -- EIN bewusster Entscheid,
        WELCHE konkrete offene Persona jetzt gestartet/fortgesetzt wird,
        BEVOR der erste budgetpflichtige Request fuer sie ausgeloest wird.
        Liefert den gewaehlten `persona_key` NUR bei exakter Uebereinstimmung
        mit einem Eintrag aus `open_keys`; jede andere Eingabe (leer,
        '/zurueck'/'/abbrechen'/'/pause', unbekannter Key, EOF) liefert
        `None` -- der Aufrufer (`_cmd_community`) lehnt das kontrolliert ab
        (KEIN Modellaufruf fuer diesen Aufruf), analog `_ask_live_starter_
        origin_choice` oben. Diese Funktion selbst loest NIE einen
        Modell-/Transportaufruf aus -- reine Eingabeabfrage."""
        listing = ", ".join(open_keys)
        choice, control = self._readline_with_controls(
            f"Welche offene Persona jetzt starten/fortsetzen? [{listing}] "
            "(oder /zurueck -- 0 Inferenz): ",
            context="Community-Persona-Start",
        )
        if control in ("zurueck", "abbrechen", "pause"):
            return None
        choice = choice.strip()
        return choice if choice in open_keys else None

    def _live_adoption_path(self, community_dir: Path) -> Path:
        return community_dir / "bootstrap__live_adoption.json"

    def _read_live_adoption_origin(self, community_dir: Path, community_id: str) -> str | None:
        """R3: liest den gepinnten Herkunfts-Marker (s.
        `_write_live_adoption_origin`) -- `None` sowohl fuer 'noch nie
        gepinnt' ALS AUCH fuer einen Marker einer fremden `community_id`
        (Kollisionsschutz, analog `community_bootstrap.peek`)."""
        p = self._live_adoption_path(community_dir)
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict) or data.get("community_id") != community_id:
            return None
        origin = data.get("origin")
        return origin if origin in ("demo", "production") else None

    def _write_live_adoption_origin(self, community_dir: Path, community_id: str, origin: str) -> None:
        """R3: kleiner Sidecar-Marker (bewusst GETRENNT von
        `bootstrap__plan.json`, das `community_bootstrap.bootstrap_community`
        EINMALIG gepinnt und alleinig schreibt) -- haelt fest, dass fuer
        `community_id` bereits EINE ausdrueckliche Live-Herkunftsentscheidung
        ('demo' ODER 'production') getroffen wurde, damit ein gesundes
        Fortsetzen bequem bleibt (fragt NICHT jedes Mal neu)."""
        community_dir.mkdir(parents=True, exist_ok=True)
        self._live_adoption_path(community_dir).write_text(
            json.dumps({"community_id": community_id, "origin": origin, "pinned_ts": time.time()},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _lobby_initiative_step_limit(self) -> int:
        """01_AUFTRAG_LOBBY_INITIATIVE.md §4 A ("Betreiber-Initiativlimit =
        Betriebsbudget"): explizite Betreiber-/Startkonfiguration -- ANDERS
        als `_community_step_limit` (dort ist "unbegrenzt" der legitime
        Default) darf eine Lobbyinitiative NIE unbegrenzt laufen (kein
        leerer Inferenz-Endlosloop bei z.B. staendig neu vorschlagenden
        Personas) -- ein fehlender/ungueltiger ENV-Wert faellt deshalb auf
        einen kleinen POSITIVEN Default zurueck, nicht auf unbegrenzt."""
        raw = os.environ.get("MMO_SIM_LOBBY_INITIATIVE_LIMIT")
        if raw is None:
            return 12
        try:
            value = int(raw)
        except ValueError:
            return 12
        return value if value > 0 else 12

    def _play_bound_table(
        self, lobby, table, offer_events: list[dict],
        source_offer_id: str | None, active_saves: dict[str, dict],
    ) -> None:
        """Duenner Wrapper um `core.lobby_flow.play_bound_table` (Headless-/
        Lab-Lobbydurchstich, Bau-GO 2026-09-27, H-A) -- die eigentliche Logik
        wurde dorthin extrahiert, damit TUI UND Lab GENAU DENSELBEN Code
        aufrufen (kein zweiter Spielstart-Pfad). `self` erfuellt die
        `session`-Schnittstelle, die `lobby_flow` erwartet. TUI ruft
        weiterhin OHNE `ai_personas`-Einschraenkung auf (unveraendertes
        Verhalten, H01) -- diese Einschraenkung ist ein reines Lab-Feature."""
        from ..core import lobby_flow
        lobby_flow.play_bound_table(self, lobby, table, offer_events, source_offer_id, active_saves)

    def _resume_consistency_hold_reason(
        self, lobby, table, derivation, resolved_chrononaut_ids: dict[str, str],
    ) -> str | None:
        """Duenner Wrapper um `core.lobby_flow.resume_consistency_hold_reason`
        (s. `_play_bound_table`-Docstring -- dieselbe Extraktionsbegruendung)."""
        from ..core import lobby_flow
        return lobby_flow.resume_consistency_hold_reason(self, lobby, table, derivation, resolved_chrononaut_ids)

    def _cmd_lobby_initiative(self) -> None:
        """Duenner Wrapper um `core.lobby_flow.run_lobby_window` (Headless-/
        Lab-Lobbydurchstich, Bau-GO 2026-09-27, H-A) -- die vollstaendige
        Orchestrierung (vorher hier inline) wurde UI-neutral extrahiert, s.
        `mmo_sim/core/lobby_flow.py`-Moduldocstring fuer die volle
        Begruendung. TUI formatiert/druckt den normalen Ablauf bereits
        waehrend des Laufs (`self._print`, `session` ist hier `self`);
        das zurueckgegebene `LobbyWindowOutcome` wird hier NUR noch wegen
        EINER einzigen Zusatzinformation ausgewertet: `recovery_pause` (s.
        R1-TUI-Nachzug unten). Headless wertet das Outcome darueber hinaus
        aus, um zu entscheiden, ob ein weiteres Fenster folgt.

        H-D/H06 (EIN Writer pro Daten-/run-Bereich): ist fuer dieses
        `run_dir` gerade ein Lab-Lauf aktiv (lebender `lab.lock.json`-
        Inhaber), lehnt dieser manuelle Weg kontrolliert ab, statt heimlich
        zum zweiten Schreiber zu werden -- lesende `lab status`/`lab attach`
        bleiben davon unberuehrt."""
        if self.run_dir is not None:
            from ..lab.runner import active_lock_pid
            # F4-Fix (Critic-Nacharbeit, Bau-GO 2026-09-27): `exclude_pid`
            # konsistent zur SCHWESTER-Aufrufstelle `_cmd_local_round` setzen
            # -- sonst blockiert sich ein Prozess, der `LabRunner` UND
            # `TuiSession` fuer dasselbe `run_dir` selbst konstruiert (z.B.
            # ein Test), faelschlich selbst (H-D beschreibt zwei
            # VERSCHIEDENE Prozesse, s. `active_lock_pid`-Docstring).
            pid = active_lock_pid(self.run_dir, exclude_pid=os.getpid())
            if pid is not None:
                self._print(
                    f"Lobby-Initiative: ein aktiver Lab-Lauf (pid={pid}) kontrolliert diese "
                    "Datenablage — kein zweiter schreibender Controller (H-D). Nur lesende "
                    "Ansicht moeglich ('python scripts/mmo_sim.py lab status/attach')."
                )
                return
        from ..core import lobby_flow
        outcome = lobby_flow.run_lobby_window(self)
        # R1-TUI-Nachzug (02_RESTAUFTRAG.md §R R1 woertlich: "Dasselbe gilt
        # fuer einen Unknown in der Lobby-Initiative"; RECOVERY_REVIEW.md §1):
        # derselbe additive Reuse wie `_run_table_round` (~11541) und
        # `_cmd_catch_up_personas` (~2230) -- DIESELBE Formel, kein neuer
        # Mechanismus. Die Signalberechnung (`lobby_flow` ~884, stop_recovery_
        # pause) UND die R4-Fensterbindung sind bereits korrekt gebaut; nur
        # dieser TUI-Konsument verwarf das `LobbyWindowOutcome` bisher
        # vollstaendig, sodass ein Lobby-Unknown das vorhandene kostenfreie
        # Recoverymenue NIE erreichte. `recovery_pause` ist NUR beim orphanen-
        # den Resume `True` (sonst Default `False`, s. `LobbyWindowOutcome`) --
        # gewoehnliche Lobby-Ausgaenge/Stops/No-Consensus oeffnen kein Menue.
        if outcome.recovery_pause:
            self._offer_orphan_recovery_menu()

    # U4c (R3 Stage 2, 01_NACHZUG §U4c): finale Produktprosa (Main/Opus).
    # Ein kleiner, deterministisch durchlaufener Pool kurzer Zeit-Atmosphaere-
    # Zeilen fuer echte Wartephasen. BEWUSST epochen-NEUTRAL gehalten: eine
    # verlaessliche, am TUI-Wartepunkt tatsaechlich vorliegende Epochen-/
    # Setting-Angabe existiert im Code an diesen Stellen nicht (keine
    # `setting_lock`-Bindung erreichbar) -- sie wird daher NICHT erfunden
    # (gleiche Ehrlichkeitsregel wie beim nicht gefundenen Request-Roster in
    # `_display_sanitize_sl`). Die Zeilen tragen die ZEITRISS-Grundstimmung
    # (Zeitreise/Chrononen/Zeitlinie), ohne eine bestimmte Epoche zu behaupten.
    _ZEITGEDANKEN: tuple[str, ...] = (
        "Waehrend du wartest, summen die Chrononen in der Stille -- die Zeitlinie haelt den Atem an.",
        "Einen Herzschlag lang steht die Zeit still; irgendwo tickt eine Uhr, die es noch nicht geben duerfte.",
        "Die Sekunden dehnen sich. In der Ferne hallt ein Echo aus einer Epoche, die noch nicht geschrieben ist.",
        "Du wartest -- und die Vergangenheit wartet mit dir, geduldig wie Staub auf alten Akten.",
        "Ein kuehler Luftzug, das Flackern der Konsole: die Gegenwart ordnet sich neu, bevor sie dir antwortet.",
    )

    def _zeitgedanke(self) -> str | None:
        """U4c: liefert GENAU EINE kurze Zeit-Atmosphaere-Zeile (mit festem
        `[Zeitgedanke] `-Praefix) fuer eine echte Wartephase, oder `None`,
        wenn der Schalter aus ist. Deterministisch: der Index rueckt NUR bei
        einem echten Feuern vor (kein Zufall, keine Uhr, kein Timer, kein
        zusaetzlicher Modellaufruf). Die Praefix-/Satzform enthaelt bewusst
        WEDER `[SL] ` NOCH `Deine Aktion:` -- die substringzaehlenden
        Transkripttests bleiben dadurch unberuehrt."""
        if not getattr(self, "_zeitgedanken", False):
            return None
        pool = self._ZEITGEDANKEN
        if not pool:
            return None
        line = pool[self._zeitgedanke_index % len(pool)]
        self._zeitgedanke_index += 1
        return f"[Zeitgedanke] {line}"

    def _cmd_settings(self, args: list[str] | None = None) -> None:
        """I1/I3: Status/Einstellungen -- reale, lokal verfuegbare Angaben.

        R4 U4 (01_NACHZUG.md U4 Punkt 4, PLAYER-UX-REVIEW.md F4
        "`_cmd_settings` zeigt nur den Zustand ... kein bedienbarer
        Schalter"): optionales `args` (Default `None` -- JEDER bestehende
        Aufrufer ohne dieses Argument, insbesondere die direkten
        `_cmd_settings()`-Testaufrufe in `test_ux1_kiss_menu.py`, bleibt
        bytegleich, KEIN neuer Readline-Aufruf hier) erlaubt denselben
        Mehrwort-Zeileneinstieg wie 'l <id> ...'/'backup <ziel>' -- 'ein-
        stellungen zeitgedanken an/aus' (bzw. das Kompatibilitaets-
        Hotkeywort 's zeitgedanken an/aus') schaltet den bestehenden
        `self._zeitgedanken`-Schalter OHNE Shellwissen um. Die Umgebungs-
        variable `MMO_SIM_TUI_ZEITGEDANKEN=0` bleibt ZUSAETZLICH als
        Betreiberoption gueltig (O57: 'darf zusaetzlich bleiben')."""
        self._print(f"Teilnehmer-ID: {self.participant_id}")
        entries = catalog.list_for_participant(self.catalog_dir, self.participant_id)
        self._print(f"Katalog-Eintraege: {len(entries)}")
        if args:
            sub = args[0].strip().lower()
            if sub in ("zeitgedanken", "zeitgedanke"):
                if len(args) >= 2 and args[1].strip().lower() in ("aus", "0", "off", "nein", "n"):
                    self._zeitgedanken = False
                elif len(args) >= 2 and args[1].strip().lower() in ("an", "1", "on", "ja", "j"):
                    self._zeitgedanken = True
                else:
                    self._zeitgedanken = not getattr(self, "_zeitgedanken", False)
                self._print(
                    "Zeitgedanken jetzt " + ("an" if self._zeitgedanken else "aus")
                    + " (bedienbar ueber 'einstellungen zeitgedanken an/aus', kein Shellwissen noetig)."
                )
            elif sub == "budget":
                if self.run_dir is None:
                    self._print("Laufumgebung (run_dir): nicht konfiguriert (kein Lab-Status verfuegbar).")
                elif len(args) >= 2 and args[1].strip().lower() in ("erhoehen", "erhöhen", "raise"):
                    self._offer_operator_budget_raise(self.run_dir)
                else:
                    self._print_budget_breakdown(self.run_dir)
            else:
                self._print(
                    f"Unbekannte Einstellung {args[0]!r} -- bekannt: 'zeitgedanken [an|aus]', 'budget [erhoehen]'."
                )
        # U4c: realer, lokal verfuegbarer Schalterzustand (analog zu den
        # uebrigen echten Angaben hier). Opt-out ueber Konstruktorparameter
        # `zeitgedanken=False`, 'einstellungen zeitgedanken aus' (s. oben)
        # ODER `MMO_SIM_TUI_ZEITGEDANKEN=0`.
        self._print(
            "Zeitgedanken (Zeit-Atmosphaere in Wartephasen): "
            + ("an" if getattr(self, "_zeitgedanken", False) else "aus")
            + " -- umschaltbar ueber 'einstellungen zeitgedanken an/aus' oder MMO_SIM_TUI_ZEITGEDANKEN=0."
        )
        if self.run_dir is None:
            self._print("Laufumgebung (run_dir): nicht konfiguriert (kein Lab-Status verfuegbar).")
            return
        self._print_budget_breakdown(self.run_dir)
        self._print("(Details: 'einstellungen budget'. Grenze anheben: 'einstellungen budget erhoehen'.)")

    # R3-07 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261118-r3, Code-Teil):
    # Sicherheitsreservierung, geschaetzter/tatsaechlicher Verbrauch und
    # unbekannte Werte GETRENNT sichtbar machen, statt nur den additiv
    # verbuchten `usd_spent`-Gesamtbetrag zu zeigen -- "unbeobachtet ist
    # nicht null" (Nachzugauftrag §C). Reine Anzeige, KEIN Refund, KEIN
    # Gate-Eingriff; die Zahlen selbst (EUR/USD-Umrechnung, Zwischenbetrag)
    # berichtigt Main getrennt (R3-07-Zahlenteil) -- das hier ist nur der
    # bedienbare/ehrliche UI-Teil.
    def _print_budget_breakdown(self, run_dir: "str | Path") -> None:
        from ..core.admission import read_admission_block
        from ..lab.runner import read_status

        status_path = Path(run_dir) / "lab.status.json"
        if not status_path.exists():
            self._print("Betreiber-/Budgetfreigabe: noch keine vorhanden (s. 'neue Erschaffung').")
            return
        blocked, reason = read_admission_block(run_dir)
        try:
            status = read_status(run_dir)
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            # R6-01 fail-closed (02_NACHZUG_AUFTRAG.md A "beschaedigter Status
            # bleibt ein klarer Halt"): eine vorhandene, aber unlesbare
            # lab.status.json darf die Statusanzeige nicht crashen lassen --
            # klarer Halt statt rohem Parsefehler, kein Reset.
            self._print(
                "Betreiber-/Budgetstatus ist vorhanden, aber beschaedigt/"
                "unlesbar -- kein automatischer Reset. Bitte lab.status.json "
                "pruefen."
            )
            return
        self._print(f"Admission-Gate: {'blockiert (' + str(reason) + ')' if blocked else 'frei'}")
        if status is None:
            return
        self._print(
            f"Anfragen (Turns): {status.turns_used}" +
            (f" / max. {status.max_turns}" if status.max_turns is not None else " (keine Obergrenze gesetzt)")
        )
        self._print(
            f"Zeit: {status.seconds_elapsed:.0f}s" +
            (f" / max. {status.max_seconds:.0f}s" if status.max_seconds is not None else " (keine Obergrenze gesetzt)")
        )
        # G2b: `max_usd=None` ist beim Hybrid-Profil normal (kein erfundenes
        # Dollarbudget fuer einen Treiber ohne API-Abrechnung) -- NICHT als
        # "0 USD verbraucht" missverstehbar machen.
        if status.max_usd is not None:
            remaining = status.max_usd - status.usd_spent
            self._print(
                f"Kosten (USD, additiv verbucht -- Sicherheitsreservierung, nachgebuchte "
                f"tatsaechliche Mehrkosten; zuverlaessig bekannter Minderverbrauch wird "
                f"freigegeben, Unklares/Timeout bleibt reserviert): "
                f"{status.usd_spent:.4f} / max. {status.max_usd:.4f} "
                f"(verbleibend: {max(0.0, remaining):.4f})"
            )
        else:
            self._print(
                f"Kosten (USD, additiv verbucht, kein Dollar-Limit konfiguriert): {status.usd_spent:.4f}"
            )
        if status.usd_unknown_turns:
            self._print(
                f"  davon {status.usd_unknown_turns} Anfrage(n) mit NICHT vom Provider gemeldeten "
                "Kosten -- konservativ geschaetzt verbucht, nicht als 0 behandelt (unbeobachtet ≠ null)."
            )

    def _offer_operator_budget_raise(self, run_dir: "str | Path") -> None:
        """R3-07: 'eine interne Budgetgrenze kann konservativer als die
        Rechnung sein -- ein dafuer noetiger Betreiberentscheid muss
        Bedeutung + gueltigen Gesamtrahmen zeigen, kein heimliches
        Hochsetzen.' Zeigt die AKTUELLEN Werte zuerst, verlangt dann fuer
        JEDES Feld eine explizite neue Eingabe (kein Default-Weiterklicken
        auf einen höheren Wert) und bestaetigt den vollen neuen Rahmen
        VOR dem Schreiben.

        R4-02-Fix (01_GENERAL_REVIEW.md R4-02, 02_NACHZUG_AUFTRAG.md Block
        B): dieser Schreibweg wird ueber das allgemeine Einstellungen-
        Kommando erreicht (`_cmd_settings`, von BEIDEN Dispatch-Eintraegen
        `s`/`einstellungen` gerufen -- ein Gate hier deckt also jeden
        Alias/Dispatcher, kein zweiter Einstieg) OHNE die bestehende
        Rollengrenze (`_require_host`, s. dortiger Docstring: "JEDE
        Hostaktion ... kategorisch gesperrt"). `_cmd_settings` selbst
        bleibt fuer Gaeste LESBAR (Status/`_print_budget_breakdown`) -- NUR
        dieser konkrete Schreibpfad (Mutation von `lab.status.json`)
        bekommt jetzt denselben Gate-Aufruf wie jede andere Host-only-
        Aktion in dieser Datei (erstes Statement der Methode, identisches
        Muster zu `_cmd_table_offer`/`_cmd_new_or_switch_character` etc.) --
        `run()` faengt die resultierende `GuestCapabilityError` bereits
        zentral ab, kein neuer Fehlerpfad noetig."""
        self._require_host("Betreiber-Budgetgrenze anheben (einstellungen budget erhoehen)")
        from ..core.admission import (
            OperatorBudgetAlreadyGrantedError,
            OperatorBudgetCorruptedStatusError,
            grant_operator_budget,
        )
        from ..lab.runner import read_status

        try:
            status = read_status(run_dir)
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            # R6-01/R4-02 fail-closed (02_NACHZUG_AUFTRAG.md A "beschaedigter
            # Status bleibt ein klarer Halt"): eine VORHANDENE, aber
            # unlesbare/beschaedigte lab.status.json ist WEDER ein Erstfall
            # (nicht ueber den Setup-Dialog ueberschreiben) NOCH ein gueltiger
            # Rahmen (nicht erhoehen). Vorher propagierte der rohe
            # `read_status`-Parsefehler ungefangen und crashte den normalen
            # Einstellungsweg; jetzt ein klarer, sichtbarer Halt ohne Reset,
            # ohne Schreiben, ohne stille Null-Zaehler.
            self._print(
                "Betreiber-/Budgetstatus ist vorhanden, aber beschaedigt/"
                "unlesbar -- kein automatischer Reset, keine Ersteinrichtung "
                "darueber. Bitte lab.status.json pruefen."
            )
            return
        if status is None:
            # R6-01 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-r6,
            # 01_GENERAL_REVIEW.md R6-01): echter Erstfall (gar keine lesbare
            # lab.status.json). Bisher verwies dieser Zweig NUR auf 'neue
            # Erschaffung' -- das half einem bereits fertig IMPORTIERTEN
            # Charakter NICHT: dessen Erschaffung ist abgeschlossen und bietet
            # den Setup-Dialog nicht mehr an, sodass beide r5-Laeufe nur ueber
            # einen EXTERNEN `grant_operator_budget`-Python-Aufruf spielbar
            # wurden. Jetzt stellt die normale Einstellungsoberflaeche
            # ('einstellungen budget erhoehen') die erste endliche Freigabe
            # selbst her -- derselbe Dialog/derselbe Vertrag wie im
            # Erschaffungspfad (`_offer_operator_budget_setup`), bereits oben
            # host-gegatet (`_require_host`). KEIN zweites Budgetprofil, KEIN
            # externer Grant, KEIN `provider_free`. `_offer_operator_budget_
            # setup` schreibt ausschliesslich beim echten Erstfall (prueft
            # `status_path.exists()` selbst) -- eine vorhandene, aber nur
            # unlesbar/beschaedigte Datei existiert und wird dort NICHT
            # ueberschrieben (fail-closed, R4-02), sondern faellt hier auf den
            # Hinweis zurueck. Verbrauchszaehler/Host-Gast-Grenze unberuehrt.
            if self._offer_operator_budget_setup(
                run_dir, "einstellungen: erste Betreiber-/Budgetfreigabe"
            ):
                return
            self._print(
                "Keine Betreiberfreigabe eingerichtet -- alternativ 'neue "
                "Erschaffung' fuer den Ersteinrichtungsdialog (eine vorhandene, "
                "aber beschaedigte Freigabe wird hier NICHT ueberschrieben)."
            )
            return
        self._print(
            f"  Aktuell: max. {status.max_turns} Anfragen, {status.max_seconds}s, "
            f"{status.max_usd if status.max_usd is not None else 'kein Limit'} USD."
        )
        self._print("  Neue Obergrenze eingeben (leer = aktuellen Wert behalten):")
        raw_turns = self._readline(f"  Max. Anfragen [{status.max_turns}]: ").strip()
        raw_seconds = self._readline(f"  Max. Sekunden [{status.max_seconds}]: ").strip()
        raw_usd = self._readline(f"  Max. USD [{status.max_usd}]: ").strip()
        try:
            new_turns = int(raw_turns) if raw_turns else status.max_turns
            new_seconds = float(raw_seconds) if raw_seconds else status.max_seconds
            new_usd = float(raw_usd) if raw_usd else status.max_usd
        except ValueError:
            self._print("  Ungueltige Zahl -- nichts geaendert.")
            return
        if new_turns is None or new_seconds is None:
            self._print("  Max. Anfragen/Sekunden muessen gesetzt sein -- nichts geaendert.")
            return
        ans = self._readline(
            f"  Neuer Gesamtrahmen: max. {new_turns} Anfragen, {new_seconds}s, "
            f"{new_usd if new_usd is not None else 'kein Limit'} USD -- bestaetigen? (j/n) [n]: "
        ).strip().lower()
        if ans not in ("j", "y", "ja", "yes"):
            self._print("  Uebersprungen -- bestehende Grenze unveraendert.")
            return
        try:
            grant_operator_budget(
                run_dir, max_turns=new_turns, max_seconds=new_seconds, max_usd=new_usd, allow_overwrite=True,
            )
        except OperatorBudgetAlreadyGrantedError as e:  # pragma: no cover - sollte mit allow_overwrite nie auftreten
            self._print(f"  {e}")
            return
        except OperatorBudgetCorruptedStatusError as e:
            # R4-02-Fix: beschaedigte lab.status.json wird NICHT stillschweigend
            # als leeres Profil mit Null-Zaehlern "reparieren" -- nichts
            # geschrieben, Betreiber muss die Datei selbst pruefen.
            self._print(f"  {e}")
            return
        self._print("  ✓ Betreibergrenze aktualisiert.")

    def run(self) -> int:
        self._maybe_show_first_run_intro()
        while not self._quit:
            resume = self._build_resume_card()
            self._print(render_boot_menu(
                resume, host_capable=self._host_capable,
                table_status_lines=self._own_table_status_lines(),
                participant_id=self.participant_id,
            ))
            try:
                # R4 FIX6: Einzelleser-Koordination -- fuer ein per
                # `register_guest_terminal` angeschlossenes Gast-Terminal
                # parkt dieser Read waehrend eines aktiven host-getriebenen
                # Round-/Dialog-Claims (s. `_readline_guest_menu`-Docstring);
                # jede andere Session (Default/Solo/Operator) bleibt
                # bytegleich beim bisherigen direkten `_readline`.
                raw_choice = self._readline_guest_menu("Auswahl: ").strip()
            except EndOfInput:
                self._print("\nEingabe beendet (EOF) — sicher pausiert, kein weiterer Modellaufruf.")
                return 0
            # UX04 (02 §C): '?'/'/hilfe' an der Boot-Auswahl zeigt
            # Kontexthilfe und zeigt danach erneut dasselbe Menue -- kein
            # Zustand geht dabei verloren (es gibt an dieser Stelle noch
            # keinen offenen Teilschritt). Exakter Vergleich (nicht
            # Teilstring) — ein Fragezeichen irgendwo in einer anderen
            # Eingabe bleibt unveraendert diese andere Eingabe.
            if raw_choice.strip().lower() in ("?", "/hilfe", "/?"):
                self._print(self._control_help_text("Hauptmenue"))
                continue
            # BLOCKER 2 (WEGKARTE): 'l' erlaubt optionale weitere Tokens in
            # DERSELBEN Auswahlzeile ('l <teilnehmer-id> [...]' bzw.
            # 'l persona:<id>' fuer einen KI-Gast) -- kein zusaetzlicher
            # Eingabeschritt, damit bestehende Solo-Skripte/-Tests (nur 'l')
            # unveraendert bleiben.
            tokens = raw_choice.split()
            choice = tokens[0].lower() if tokens else ""
            extra_tokens = tokens[1:]
            # ZR-VOLLENDUNG-OHNE-LAN-NACHZUG-20261107-R4 (U1, GENERAL-REVIEW
            # F1): eine ALLEINSTEHENDE Nummer waehlt den n-ten sichtbaren
            # Hauptmenueeintrag -- exakt dieselbe geordnete Quelle
            # (`boot_menu_entries`) und derselbe `has_resume`/`host_capable`-
            # Kontext wie `render_boot_menu`, sodass Anzeige und Auswahl nie
            # auseinanderlaufen. Die Nummer wird auf denselben `choice`-key wie
            # ihr Wortalias abgebildet und faellt danach durch die
            # unveraenderte Dispatch-Kette (kein zweiter Spiel-/Dispatchpfad).
            # Nur genau ein reines Ziffern-Token steuert hier das Menue; eine
            # inzwischen ungueltige Nummer erklaert sich und zeigt das Menue
            # erneut, ohne eine fremde Aktion auszuloesen. Freie Spieltexte mit
            # Zahlen entstehen erst am Spielzug-Prompt (anderer Leser).
            if choice.isdigit() and len(tokens) == 1:
                _entries = boot_menu_entries(_boot_has_resume(resume), self._host_capable)
                _n = int(choice)
                if 1 <= _n <= len(_entries):
                    choice = _entries[_n - 1][0]
                else:
                    self._print(
                        f"Ungueltige Nummer: {_n}. Bitte eine der angezeigten Nummern "
                        f"1-{len(_entries)} waehlen (oder '?' fuer Kontexthilfe)."
                    )
                    continue
            try:
                if choice == "n":
                    self._cmd_new_or_switch_character()
                elif choice == "i":
                    self._cmd_import()
                elif choice == "e":
                    self._cmd_export()
                elif choice == "g":
                    self._cmd_local_round_setup()
                elif choice == "l":
                    self._cmd_local_round(extra_tokens, allow_operator_mode=True)
                elif choice == "c":
                    self._cmd_community()
                elif choice == "b":
                    self._cmd_lobby_initiative()
                elif choice == "s":
                    self._cmd_settings(extra_tokens)
                elif choice == "backup":
                    self._cmd_backup(extra_tokens)
                elif choice == "restore":
                    self._cmd_restore(extra_tokens)
                # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket Wiring
                # (design.md §4): Tisch-Lifecycle-Wortaliase, analog
                # 'backup'/'restore' oben -- dieselbe gegatete Methode fuer
                # Dispatch UND jeden spaeteren Aliaseinstieg (kein
                # Zweiteinstieg um `_require_host` herum).
                elif choice == "tisch-suchen":
                    self._cmd_table_search(extra_tokens)
                elif choice == "tisch-anbieten":
                    self._cmd_table_offer(extra_tokens)
                elif choice == "tisch-anfragen":
                    self._cmd_table_request_join(extra_tokens)
                elif choice == "tisch-anfragen-persona":
                    self._cmd_table_request_persona(extra_tokens)
                elif choice == "tisch-zurueckziehen":
                    self._cmd_table_withdraw(extra_tokens)
                elif choice == "tisch-annehmen":
                    self._cmd_table_accept(extra_tokens)
                elif choice == "tisch-ablehnen":
                    self._cmd_table_reject(extra_tokens)
                elif choice == "tisch-entfernen":
                    self._cmd_table_remove(extra_tokens)
                elif choice == "tisch-verlassen":
                    self._cmd_table_leave(extra_tokens)
                elif choice == "tisch-status":
                    self._cmd_table_status(extra_tokens)
                elif choice == "tisch-zuschauer":
                    self._cmd_table_zuschauer(extra_tokens)
                elif choice == "tisch-start":
                    self._cmd_table_start(extra_tokens)
                # ZR-BETREIBER-GASTERSCHAFFUNG-20261103-R2 F4: additive
                # Wortaliase fuer die Gast-Erschaffung, dieselbe gegatete
                # Methode fuer Dispatch UND jeden spaeteren Aliaseinstieg.
                elif choice == "gast-erschaffung-anfragen":
                    self._cmd_gast_erschaffung_anfragen(extra_tokens)
                elif choice == "gast-erschaffung-annehmen":
                    self._cmd_gast_erschaffung_annehmen(extra_tokens)
                elif choice == "gast-erschaffung-ablehnen":
                    self._cmd_gast_erschaffung_ablehnen(extra_tokens)
                elif choice == "gast-erschaffung-stop":
                    self._cmd_gast_erschaffung_stop(extra_tokens)
                elif choice == "gast-erschaffung-abbrechen":
                    self._cmd_gast_erschaffung_abbrechen(extra_tokens)
                elif choice == "gast-erschaffung-dialog":
                    self._cmd_gast_erschaffung_dialog(extra_tokens)
                elif choice in ("x", "q"):
                    self._quit = True
                # UX01/UX03 (02 §A, MENUE_ENTSCHEIDUNG.md): die EINE
                # KISS-Zielhierarchie als ZUSAETZLICHE Worteintraege --
                # dispatcht additiv auf dieselben, unveraenderten Methoden
                # wie die Einzelbuchstaben oben (keine zweite Spiellogik,
                # kein entfernter alter Hotkey).
                elif choice in ("spielen", "play"):
                    self._cmd_menu_spielen()
                elif choice in ("charaktere", "charaktere.", "characters"):
                    self._cmd_menu_charaktere()
                # WP-P2-B: lokaler, read-only Charakterbogen -- additiver
                # Worteintrag/Alias am Hauptmenue, dispatcht auf dieselbe
                # Methode wie '/bogen' am Spielzug-/Steuerzeilenweg
                # (`_readline_with_controls`). KEIN zweiter Dispatchpfad,
                # kein Zugverbrauch, keine Nummer aus `boot_menu_entries`
                # verbraucht (bleibt dort bewusst unnummeriert, analog
                # '/stand'/'/verlauf'/'?' -- s. `render_boot_menu`-Hinweis-
                # zeile).
                elif choice in ("bogen", "!bogen"):
                    self._cmd_show_bogen()
                elif choice == "tisch":
                    self._cmd_menu_tisch()
                elif choice in ("einstellungen", "settings"):
                    self._cmd_settings(extra_tokens)
                elif choice in ("fortsetzen", "resume"):
                    self._cmd_menu_fortsetzen()
                elif choice in ("registrieren", "register"):
                    self._cmd_register_new_person()
                elif choice in ("einfuehrung", "tutorial"):
                    self._cmd_show_intro_again()
                elif choice in ("beenden", "quit", "exit"):
                    self._quit = True
                elif choice == "":
                    continue
                # R4 (T-Befund 1, UX04/05, Korrekturzyklus 1): die Erst-
                # fuehrung bewirbt `/stand`/`/verlauf`/`/pause` "an jeder
                # Eingabe" -- im Hauptmenue fielen sie vorher auf
                # "Unbekannte Auswahl" (falsche Universalzusage). `/stand`
                # funktioniert hier ECHT (derselbe bereits geladene
                # `resume`-Stand wie die Menuezeile oben); `/verlauf`/
                # `/pause` beziehen sich auf einen laufenden Spielabschnitt,
                # den es am Hauptmenue noch nicht gibt -- ehrlicher Hinweis
                # statt falscher Zusage, kein "Unbekannte Auswahl" mehr.
                elif choice == "/stand":
                    if resume is None:
                        self._print("Kein aktueller Stand vorhanden.")
                    else:
                        detail = render_boot_menu(resume)
                        stand_lines = [ln for ln in detail.splitlines() if ln.strip().startswith("Fortsetzen:")]
                        self._print(stand_lines[0].strip() if stand_lines else "Stand vorhanden, keine Fortsetzen-Zeile.")
                elif choice == "/verlauf":
                    self._print(
                        "/verlauf zeigt den bisherigen Gespraechsverlauf nur WAEHREND eines laufenden "
                        "Spielabschnitts (am Spielzug-Prompt) -- im Hauptmenue gibt es noch keinen Verlauf."
                    )
                elif choice == "/pause":
                    self._print(
                        "/pause unterbricht kontrolliert einen laufenden Spielabschnitt (am Spielzug-"
                        "Prompt) -- im Hauptmenue gilt dafuer 'beenden' oder EOF (Strg-D)."
                    )
                else:
                    self._print(f"Unbekannte Auswahl: {choice!r}")
            except EndOfInput as _eoi:
                # N3 (GENERAL-REVIEW.md, "wahrer Stop-/Endstatus"): ein
                # bereits bestaetigter endgueltiger Verwurf (`reason ==
                # "confirmed_discard"`, gesetzt NUR am echten '/abbrechen'-
                # Stopp-Lifecycle, s. `_HumanDriver.decide()`) ist KEIN
                # EOF und KEINE Pause -- der Betreiber hat den Verwurf
                # bereits (an seinem eigenen `io`, s. dort) explizit
                # bestaetigt gesehen. Jeder andere Ausgang (echtes EOF,
                # '/pause', '/zurueck', abgelehnte Fokusuebergabe, Admission-
                # Fehler) setzt `reason` nicht (`None`) und bleibt bei der
                # unveraenderten, bytegleichen Meldung.
                if _eoi.reason == "confirmed_discard":
                    self._print(
                        "\nAbschnitt beendet -- bestaetigter Verwurf (/abbrechen), kein EOF, "
                        "kein Pause-Fortsetzen moeglich."
                    )
                else:
                    self._print("\nEingabe beendet (EOF) waehrend eines Untermenues — sicher pausiert.")
                return 0
            except GuestCapabilityError as e:
                # ZR-FIGURENREISE-TISCH-20261102-R1 Teilpaket B (design.md
                # §2, Gate-Punkt "Aliase/Hotkeys/Direktdienstaufruf"): EIN
                # zentraler Fangpunkt fuer JEDEN Dispatch-Eintrag oben
                # (Einzelbuchstabe, Wortalias, Untermenue) -- kein
                # Zweiteinstieg um `_require_host` herum, kein Traceback.
                self._print(str(e))
        return self.exit_code
