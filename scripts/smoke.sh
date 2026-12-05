#!/usr/bin/env bash
set -euo pipefail

export LANG=C.UTF-8
export LC_ALL=C.UTF-8

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
if command -v git >/dev/null 2>&1; then
  GIT_ROOT="$(git -C "${ROOT}" rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -n "${GIT_ROOT:-}" ]]; then ROOT="${GIT_ROOT}"; fi
fi

echo "Repo root: ${ROOT}"
cd "${ROOT}"
export PYTHONPATH="${ROOT}:${PYTHONPATH:-}"

mkdir -p out
node tools/test_eol_lf_watchguard.js > out/eol_lf_watchguard.log
grep eol-lf-watchguard-ok out/eol_lf_watchguard.log

node tools/test_smoke_script_sanity.js > out/smoke_script_sanity.log
grep smoke-script-sanity-ok out/smoke_script_sanity.log

# Akzeptanz-Follow-ups (Mission 5 HUD-Snapshots, Arena, Psi-Heat, Accessibility)
# Historisch nur via `npm test` gelaufen -> Schatten-Pipeline. Seit 01.05.2026
# auch im Smoke-Stack, damit Golden-File-Drift sofort sichtbar wird.
node tools/test_acceptance_followups.js > out/acceptance_followups.log
echo "acceptance-followups-ok"

node tools/test_v7_export_fieldlist_watchguard.js > out/v7_export_fieldlist_watchguard.log
grep "v7-export-fieldlist-watchguard-ok" out/v7_export_fieldlist_watchguard.log

python3 tools/lint_runtime.py
python3 tools/lint_debrief_trace.py
python3 -m scripts.lint_arena
python3 -m scripts.lint_chronopolis
python3 -m scripts.lint_save_sync
python3 -m scripts.lint_doc_links
python3 -m scripts.lint_umlauts
python3 -m scripts.validate_index
python3 -m scripts.check_lint_anchors
python3 -m unittest -q

# ZR-BETREIBER-GASTERSCHAFFUNG-20261103-R1 O1-O6 (Stage C, Linus): standalone
# Assert-Skripte (Konvention der datierten tests/mmo_sim/test_*_2026_*.py --
# python3 -m unittest -q findet sie NICHT, s. deren Docstrings), hier additiv
# direkt gestartet.
python3 tests/mmo_sim/test_zr_betreiber_o1_operator_rollenentkopplung_2026_11_03.py
python3 tests/mmo_sim/test_zr_betreiber_o2_stop_waehrend_offenem_call_2026_11_03.py
python3 tests/mmo_sim/test_zr_betreiber_o3_stop_vor_planpin_2026_11_03.py
python3 tests/mmo_sim/test_zr_betreiber_o4_stop_nach_planpin_2026_11_03.py
python3 tests/mmo_sim/test_zr_betreiber_o5_erschaffung_abandon_guard_2026_11_03.py
python3 tests/mmo_sim/test_zr_betreiber_o6_autoritaet_und_spectator_2026_11_03.py

# ZR-VOLLENDUNG-OHNE-LAN-20261106-R1 (01_AUFTRAG §2/§4, 02_ABNAHME V1/V4/V5):
# standalone Assert-Skript (python3 -m unittest -q findet die Modulfunktionen
# NICHT, s. Docstring) -- /abbrechen-Kontexthilfe (3 Faelle) + auffindbares
# Betreiber-Tischmenue, hier additiv direkt gestartet.
python3 tests/mmo_sim/test_zr_vollendung_abbrechen_help_und_host_tischmenue_2026_11_06.py

# ZR-VOLLENDUNG-R3-NACHZUG-20261106 (GENERAL-REVIEW N1/N2/N3, Linus): standalone
# Assert-Skript (python3 -m unittest -q findet die Modulfunktionen NICHT, s.
# Docstring) -- eigene Gast-Beitrittszustimmung am eigenen Kanal (N1), per-Kanal
# oeffentliche SL-Sicht (N2), EOF/Pause/Stop-Trennung am realen Weg (N3), hier
# additiv direkt gestartet.
python3 tests/mmo_sim/test_linus_n123_2026_11_06.py

# ZR-VOLLENDUNG-OHNE-LAN-NACHZUG-20261106-R3 (01_NACHZUG §U3b, 02_ABNAHME §C):
# standalone Assert-Skript (python3 -m unittest -q findet die Modulfunktionen
# NICHT, s. Docstring) -- dauerhafter Regressionswaechter fuer die
# Zuschauer-Anzeige nach kontrolliertem Stop (verworfene Spaetantwort darf
# NICHT als Spielinhalt leaken), hier additiv direkt gestartet.
python3 tests/mmo_sim/test_zr_u3b_zuschauer_verworfen_nach_stop_2026_11_06.py

# ZR-MINT-SPIELSTART-FEINSCHLIFF-20261109-F1 (03_F1_AUFTRAG.md §F1-1/F1-2/
# F1-3): standalone Assert-Skripte (python3 -m unittest -q findet die
# Modulfunktionen NICHT, s. jeweiliger Docstring) -- private Projektumgebung
# fuer den normalen Mint-Start (F1-1), verdeckte OpenRouter-Key-Eingabe
# (F1-2), konfigurierte Preset-/KB-Route bei den tatsaechlich verwendeten
# GM-Factories (F1-3), hier additiv direkt gestartet.
python3 tests/mmo_sim/test_f1_venv_bootstrap_2026_11_09.py
python3 tests/mmo_sim/test_f1_openrouter_key_hidden_input_2026_11_09.py
python3 tests/mmo_sim/test_f1_gm_route_threading_2026_11_09.py

# ZR-MINT-SPIELSTART-FEINSCHLIFF-20261109-F1-N1 (Paket A, Linus): standalone
# Assert-Skripte (python3 -m unittest -q findet die Modulfunktionen NICHT,
# s. jeweiliger Docstring) -- Zero-POST-Nachweis fuer den optionalen
# Cache-Probe-Test (WP2), kontextgenaue Docker-/LiteLLM-Statuschecks (WP1c),
# optionaler lokaler Persona-API-Default nur am Einladepfad (WP5b),
# feldweise erhaltender Env-Schreibhelfer (WP1b), Bestands-Re-Check vor
# mutierendem Setup (WP1d), Terminal-[M]-Abschlusstexte (WP1e), hier additiv
# direkt gestartet.
python3 tests/mmo_sim/test_f1_n1_cache_probe_optin_2026_11_09.py
python3 tests/mmo_sim/test_f1_n1_docker_litellm_status_2026_11_09.py
python3 tests/mmo_sim/test_f1_n1_persona_api_default_2026_11_09.py
python3 tests/mmo_sim/test_f1_n1_preserving_env_writer_2026_11_09.py
python3 tests/mmo_sim/test_f1_n1_recheck_before_mutation_2026_11_09.py
python3 tests/mmo_sim/test_f1_n1_terminal_m_completion_2026_11_09.py

# ZR-ALTAIR-UPDATER-SPIELTEST-20261118-r2 (U1-U6, 02_UPDATE_VERHALTEN_UND_
# ABNAHME.md): standalone Assert-Skript (python3 -m unittest -q findet die
# Modulfunktion NICHT, s. Docstring) -- treibt den echten Launcher-Prozess
# (scripts/zeitriss.py) gegen einen kontrollierten lokalen Git-Remote-
# Fixture: Menüintegration [4] Nach Updates suchen, echter Fast-forward,
# echter Neustart (os.execv) und sichtbar offen bleibender Sync-Status
# nach dem Neustart, hier additiv direkt gestartet.
python3 tests/mmo_sim/test_zr_updater_launcher_process_boundary_2026_11_18.py

# ZR-SPIEL-FINISH-P2 Block B Display-Vorpruefung (R-B3, Headless-Fix
# 20261205): standalone Assert-Skript (python3 -m unittest -q findet die
# Modulfunktionen NICHT, s. Docstring), hier additiv direkt gestartet.
python3 tests/mmo_sim/test_zr_spiel_p2_bogen_view_2026_11_12.py

# ZR-SPIELANSCHLUSS-FEINSCHLIFF-20261205 F1+F2 (Linus): standalone
# Assert-Skript (python3 -m unittest -q findet die Modulfunktionen NICHT,
# s. Docstring) -- konkreter naechster Schritt im genuinen Pausenfall
# (F1) + unterscheidbare Solo-Fortsetzen/Laden-Kontext-Labels (F2), hier
# additiv direkt gestartet.
python3 tests/mmo_sim/test_f1_f2_spielanschluss_feinschliff_2026_12_05.py

# Gear shop tiers deterministic
mkdir -p out
node tools/test_shop.js | tee out/shop.log
grep 'baseline: Shop-Tiers: T1:true T2:false T3:false · BP:0' out/shop.log
grep 'tier3-no-blueprint: Shop-Tiers: T1:true T2:true T3:false · BP:0' out/shop.log
grep 'tier3-with-blueprint: Shop-Tiers: T1:true T2:true T3:true · BP:1' out/shop.log
grep 'tier3-no-blueprint-cmd: Shop-Tiers: T1:true T2:true T3:false · BP:0' out/shop.log
grep 'tier3-with-blueprint-cmd: Shop-Tiers: T1:true T2:true T3:true · BP:1' out/shop.log

# Debrief rendert Belohnungen und Px-Tracker
mkdir -p out
node tools/test_debrief.js > out/debrief.log
grep 'Belohnungen · Chrono Units' out/debrief.log
grep -E 'Resonanz Px [0-5]/5' out/debrief.log
grep -E "Px .* TEMP" out/debrief.log

# HUD TTL mm:ss and Sweeps/Stress
node tools/test_hud.js > out/hud.log
grep -E "RW [0-9]{2}:[0-9]{2}" out/hud.log
head -n1 out/hud.log > out/scene_01.log
grep -m1 "Sweeps:" out/hud.log > out/scene_02.log
! grep "Sweeps:" out/scene_01.log
! grep "Stress " out/scene_01.log
grep "Sweeps:" out/scene_02.log

# FR tag only visible in scene 1
node tools/test_fr_tag.js 1 > out/scene_01.log
node tools/test_fr_tag.js 2 > out/scene_02.log
grep " · FR:" out/scene_01.log
! grep " · FR:" out/scene_02.log

# Foreshadow guard warns in precision mode
GM_STYLE=precision node tools/test_foreshadow.js | grep "Foreshadow low"

# CommsCheck message
node tools/test_comms.js | grep "CommsCheck failed"
node tools/test_comms_rx.js \
  | grep 'CommsCheck failed: require valid device/range or relay/jammer override.'

# Alias- und Squad-Radio-Logs
node tools/test_alias_trace.js | tee out/alias_trace.log
grep "Alias-Trace (2×):" out/alias_trace.log
grep "Squad-Radio (2×):" out/alias_trace.log

# Save whitelist and HQ guard
node tools/test_save.js | tee out/save.log
grep -E "SaveGuard: (Offline|HQ-only|Arena aktiv)" out/save.log
grep "save-ok" out/save.log

# Load path
node tools/test_load.js | tee out/load.log
grep "load-ok" out/load.log
node tools/test_rift_hq_flow.js | tee out/rift_hq_flow.log
grep "rift-hq-flow-ok" out/rift_hq_flow.log

# Startoptionen, Accessibility und Chronopolis-Gate
node tools/test_start.js > out/start.log
grep "start-ok" out/start.log

node tools/test_accessibility.js > out/accessibility.log
grep "accessibility-ok" out/accessibility.log

node tools/test_chronopolis_ack.js > out/chronopolis_ack.log
grep "chronopolis-ack-ok" out/chronopolis_ack.log

node tools/test_arena_schema.js > out/arena_schema.log
grep "arena-schema-ok" out/arena_schema.log


# Ruf/Alien-SSOT-Watchguard (Debrief/Tier-V/Onboarding)
node tools/test_ruf_alien_watchguard.js > out/ruf_alien_watchguard.log
grep "ruf-alien-watchguard-ok" out/ruf_alien_watchguard.log

# v7-SSOT-Driftguard (Legacy-Key-Regression)
node tools/test_v7_schema_consistency.js > out/v7_schema_consistency.log
grep "v7-schema-consistency-ok" out/v7_schema_consistency.log
# v7-Issue-Pack-Fixtures (5er/Split-Merge/OpenWebUI-Load)
node tools/test_v7_issue_pack.js > out/v7_issue_pack.log
grep "v7-issue-pack-ok" out/v7_issue_pack.log

node tools/test_wallet_economy.js > out/wallet_economy.log
grep "wallet-economy-ok" out/wallet_economy.log

# Kontinuitäts-Output-Contract (Recap/Beats/Echo-Fortwirkung)
node tools/test_continuity_output_contract.js > out/continuity_output_contract.log
grep "continuity-output-contract-ok" out/continuity_output_contract.log

# NPC-Kontinuität: SSOT-Feldanker + Fixture-Contract
node tools/test_npc_continuity_consistency.js > out/npc_continuity_consistency.log
grep "npc-continuity-consistency-ok" out/npc_continuity_consistency.log

# ITI-Hardcanon-Watchguard (Atlas/Kernpersonal/Driftbegriffe)
node tools/test_iti_hardcanon_watchguard.js > out/iti_hardcanon_watchguard.log
grep "iti-hardcanon-watchguard-ok" out/iti_hardcanon_watchguard.log

# Physicality-Watchguard (Linse/HUD vs. verankerte HQ-Projektion)
node tools/test_physicality_watchguard.js > out/physicality_watchguard.log
grep "physicality-watchguard-ok" out/physicality_watchguard.log

# Kausalabfang-Watchguard (Never happened als Cleanup-Protokoll)
node tools/test_kausalabfang_watchguard.js > out/kausalabfang_watchguard.log
grep "kausalabfang-watchguard-ok" out/kausalabfang_watchguard.log

# Start-/HQ-Onboarding-Watchguard (NLP-Startvertrag + Save->neuer-Chat)
node tools/test_onboarding_start_save_watchguard.js > out/onboarding_start_save_watchguard.log
grep "onboarding-start-save-watchguard-ok" out/onboarding_start_save_watchguard.log

# Default-Slot-Dependency-Watchguard (keine Runtime-Abhängigkeit auf optionales Modul)
node tools/test_default_slot_dependency_watchguard.js > out/default_slot_dependency_watchguard.log
grep "default-slot-dependency-watchguard-ok" out/default_slot_dependency_watchguard.log

# Director-Layer-Watchguard (Relevanzsatz + ITI-Bulletin Pflichtbeat)
node tools/test_director_layer_watchguard.js > out/director_layer_watchguard.log
grep "director-layer-watchguard-ok" out/director_layer_watchguard.log

# Hard-Final-Review-Watchguard (Split-Kanon/Einstieg/HQ-Kernbereich)
node tools/test_hard_final_review_watchguard.js > out/hard_final_review_watchguard.log
grep "hard-final-review-watchguard-ok" out/hard_final_review_watchguard.log


# LP-Terminologie-Watchguard (keine HP/Hitpoints-Restdrift in aktiven Pfaden)
node tools/test_lp_terminology_watchguard.js > out/lp_terminology_watchguard.log
grep "lp-terminology-watchguard-ok" out/lp_terminology_watchguard.log

# Upload-Snapshot-Watchguard (historische Uploads klar vom aktiven SSOT getrennt)
node tools/test_upload_snapshot_watchguard.js > out/upload_snapshot_watchguard.log
grep "upload-snapshot-watchguard-ok" out/upload_snapshot_watchguard.log


# Prozess-Kompaktheit-Watchguard (Triage-Seiten bleiben operativ schlank)
node tools/test_process_compactness_watchguard.js > out/process_compactness_watchguard.log
grep "process-compactness-watchguard-ok" out/process_compactness_watchguard.log

# Project-Bootstrap-Watchguard (Runtime-Kernel, SSOT, 8k-Budget, Textmodus)
node tools/test_project_bootstrap_watchguard.js > out/project_bootstrap_watchguard.log
grep "project-bootstrap-watchguard-ok" out/project_bootstrap_watchguard.log
node tools/test_player_feedback_watchguard.js > out/player_feedback_watchguard.log
grep "player-feedback-watchguard-ok" out/player_feedback_watchguard.log

# Creator-Bootstrap-Watchguard (Modustrennung, Visual Identity, Lizenz)
node tools/test_creator_bootstrap_watchguard.js > out/creator_bootstrap_watchguard.log
grep "creator-bootstrap-watchguard-ok" out/creator_bootstrap_watchguard.log

# Creator-Export-Watchguard (vollständiges portables Dual-Bootstrap-Paket)
node tools/test_creator_export_watchguard.js > out/creator_export_watchguard.log
grep "creator-export-watchguard-ok" out/creator_export_watchguard.log

# Watchguard-Loader-Consistency (keine lokalen Resolver-Resthelfer)
node tools/test_rift_action_horror_watchguard.js > out/rift_action_horror_watchguard.log
grep "rift-action-horror-watchguard-ok" out/rift_action_horror_watchguard.log

# Ops-XP-Scope-Watchguard (XP-Geltung Core-/Rift-Ops gleichermaßen, Chronopolis/Arena/Training keine XP)
node tools/test_ops_xp_scope_watchguard.js > out/ops_xp_scope_watchguard.log
grep "ops-xp-scope-watchguard-ok" out/ops_xp_scope_watchguard.log

node tools/test_watchguard_loader_consistency.js > out/watchguard_loader_consistency.log
grep "watchguard-loader-consistency-ok" out/watchguard_loader_consistency.log

# Watchguard-Smoke-Coverage (alle Watchguards in smoke.sh verankert)
node tools/test_watchguard_smoke_coverage.js > out/watchguard_smoke_coverage.log
grep "watchguard-smoke-coverage-ok" out/watchguard_smoke_coverage.log

# Chronopolis-Gate-Watchguard (automatisiert den früheren Manual-Check)
node tools/test_chronopolis_gate_watchguard.js > out/chronopolis_gate_watchguard.log
grep "chronopolis-gate-watchguard-ok" out/chronopolis_gate_watchguard.log

# Chronopolis-Kodex-Lockout-Watchguard (CITY-Sperrmodus gegen Restdrift abgesichert)
node tools/test_chronopolis_kodex_lockout_watchguard.js > out/chronopolis_kodex_lockout_watchguard.log
grep "chronopolis-kodex-lockout-watchguard-ok" out/chronopolis_kodex_lockout_watchguard.log


# v7 Smart-Merge 3/2 Watchguard
node tools/test_v7_smart_merge_3_2.js > out/v7_smart_merge_3_2.log
grep "v7-smart-merge-3-2-ok" out/v7_smart_merge_3_2.log

# Arena-Runden-Checkpoint Watchguard
node tools/test_arena_round_checkpoint.js > out/arena_round_checkpoint.log
grep "arena-round-checkpoint-ok" out/arena_round_checkpoint.log

# Personal-Export Watchguard
node tools/test_v7_personal_export.js > out/v7_personal_export.log
grep "v7-personal-export-ok" out/v7_personal_export.log


# v7-Charakter-Optionalfelder-Schema-Watchguard
node tools/test_v7_character_optional_fields_schema.js > out/v7_character_optional_fields_schema.log
grep "v7-character-schema-watchguard-ok" out/v7_character_optional_fields_schema.log

# Px-Sprachdrift Watchguard
node tools/test_px_language_watchguard.js > out/px_language_watchguard.log
grep "px-language-watchguard-ok" out/px_language_watchguard.log

# Save-Budget-Watchguard
node tools/test_save_budget_watchguard.js > out/save_budget_watchguard.log
grep "save-budget-watchguard-ok" out/save_budget_watchguard.log

# Research-Status-Enum-Watchguard (Start-Status in_progress, active verboten)
node tools/test_research_status_enum_watchguard.js > out/research_status_enum_watchguard.log
grep "research-status-enum-watchguard-ok" out/research_status_enum_watchguard.log

# Gruppenkasse-Sigma-Anzeige-Watchguard (Summenzeile Pflicht bei >1 Charakter)
node tools/test_gruppenkasse_anzeige_watchguard.js > out/gruppenkasse_anzeige_watchguard.log
grep "gruppenkasse-anzeige-watchguard-ok" out/gruppenkasse_anzeige_watchguard.log

echo ""
echo "All smoke checks passed."
