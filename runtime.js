const fs = require('fs');
const path = require('path');
const { version: ZR_VERSION = '4.2.6' } = require('./package.json');

const RANK_ORDER = ['Rekrut', 'Operator I', 'Operator II', 'Lead', 'Specialist', 'Chief'];

const CHRONO_CATEGORY_LIMITS = {
  'Temporal Ships': 1,
  'Never-Was Gadgets': 3,
  'Era-Skins': 4
};

const OFFLINE_HELP_TOAST = 'Kodex-Uplink getrennt – Mission läuft weiter mit HUD-Lokaldaten.';
const OFFLINE_HELP_GUIDE = [
  'Kodex Offline-FAQ (ITI↔Kodex-Uplink im Einsatz gekappt):',
  [
    '- Terminal oder Hardline suchen, Relay koppeln, Jammer-Override prüfen –',
    ' Kodex bleibt bis dahin stumm.'
  ].join(''),
  '- Mission normal fortsetzen: HUD liefert lokale Logs; Offline gilt nur im Feld.',
  [
    '  Im HQ besteht immer Kodex-Uplink; nach Offline-Ende blockt der SaveGuard,',
    ' bis der Re-Sync steht.'
  ].join(''),
  '- Ask→Suggest-Fallback nutzen: Aktionen als „Vorschlag:“ markieren und Bestätigung abwarten.'
];

const RIFT_SEED_CATALOG = {
  'R-010': {
    label: 'Echo-Train',
    seed_tier: 'early',
    hook: 'Verlorener Zug, resonante Frequenzen.'
  },
  'R-015': {
    label: 'Dam Safety',
    seed_tier: 'early',
    hook: 'Dammleck, strukturelle Flutwarnungen.'
  },
  'R-022': {
    label: 'Lost Signal',
    seed_tier: 'early',
    hook: 'Abgeschnittene Funkrelais, verschwundene Crew.'
  },
  'R-085': {
    label: 'Chrono Butcher',
    seed_tier: 'mid',
    hook: 'Serienmorde im Nullzeit-Korridor.'
  },
  'R-111': {
    label: 'Psi Bloom',
    seed_tier: 'mid',
    hook: 'Psi-Übersättigung, flackernde Neuro-Relays.'
  },
  'R-404': {
    label: 'Black Sun',
    seed_tier: 'late',
    hook: 'Verfinsterter Himmel, Grav-Wellen im Zentrum.'
  },
  'R-777': {
    label: 'Omega Spiral',
    seed_tier: 'late',
    hook: 'Spiralriss, Klang wie rückwärts laufende Stimmen.'
  },
  'R-900': {
    label: 'White Signal',
    seed_tier: 'late',
    hook: 'Blendender Radiopuls, Sensoren im Overdrive.'
  }
};


function helper_delay_text(){
  return [
    'DelayConflict(th=4, allow=[]): Konflikte ab Szene th.',
    "Setze allow='ambush|vehicle_chase' für Ausnahmen."
  ].join(' ');
}

function helper_comms_text(){
  return [
    'comms_check(device,range_m,range_km?): Pflicht vor radio_tx/rx.',
    'Akzeptiert `comlink|cable|relay|jammer_override` (Groß-/Kleinschreibung egal)',
    'und Meterwerte; optional wandelt der Guard Kilometer in Meter um.',
    'Tipp: benannte Schnittstelle (Port/Buchse/Konsole/Relais) lokalisieren, Terminal suchen / Comlink koppeln / Kabel/Relais nutzen / Jammer-Override aktivieren;',
    'Reichweite anpassen. Physicality Gate greift: Scan/Hack/Comms nennen immer ihr Gerät',
    '(Linse/Sensor/Kabel/Relay/Terminal). `!offline` zeigt das Feldprotokoll, während die Mission',
    'mit HUD-Lokaldaten weiterläuft.'
  ].join('\n');
}

function helper_boss_text(){
  return [
    'Boss-Foreshadow: Core – Szene 4/9 je zwei Hinweise, Rift – Szene 9 zwei Hinweise.',
    'Gate 2/2 ist ab Missionsstart gesetzt; Szene 10 öffnet nur bei erfülltem Zähler',
    '(FS 4/4 Core, FS 2/2 Rift). Foreshadow-Hinweise erhöhen nur das FS-Badge.',
    'HUD-Badges: `GATE 2/2 · FS x/y` (Foreshadow-Log spiegelt `scene.foreshadows`).',
    'Boss-Trace hält DR + Teamgröße (1–5, geklemmt) fest, DR skaliert nach Boss-Typ.'
  ].join('\n');
}

function helper_boss(){
  const text = helper_boss_text();
  const fsRequired = foreshadow_requirement();
  const fsCount = foreshadow_count();
  const fsBadge = `FS ${fsCount}/${fsRequired}`;
  const gateBadge = `GATE ${FORESHADOW_GATE_REQUIRED}/${FORESHADOW_GATE_REQUIRED}`;
  const missionNumber = Number(state.campaign?.mission);
  const missionType = resolve_mission_type();
  const teamSize = resolve_team_size();
  const bossType = Number.isFinite(missionNumber) && missionNumber >= 5
    ? missionNumber % 10 === 0
      ? (missionType === 'rift' ? 'rift' : 'arc')
      : missionNumber % 5 === 0
        ? 'mini'
        : null
    : null;
  const bossDr = bossType ? resolve_boss_dr(teamSize, bossType) : null;
  record_trace('helper_boss', {
    channel: 'HUD',
    mission: Number.isFinite(missionNumber) ? missionNumber : null,
    gate: {
      badge: gateBadge,
      required: FORESHADOW_GATE_REQUIRED
    },
    foreshadow: {
      badge: fsBadge,
      count: fsCount,
      required: fsRequired
    },
    boss: bossType ? { type: bossType, dr: bossDr, team_size: teamSize } : null
  });
  return text;
}

const OFFLINE_HELP_MIN_INTERVAL_MS = 60 * 1000;
const MARKET_LOG_LIMIT = 24;
const OFFLINE_LOG_LIMIT = 12;
const FR_INTERVENTION_LOG_LIMIT = 16;
const PHYSICALITY_LOG_LIMIT = 16;
const HUD_SCENE_TOAST_LIMIT = 2;
const HUD_PRIORITY_TAGS = new Set([
  'ARENA',
  'BOSS',
  'ENTRY',
  'FORESHADOW',
  'FS',
  'GATE',
  'OFFLINE',
  'SAVE',
  'SCHEMA'
]);
const HUD_EVENT_SPECS = {
  vehicle_clash: {
    numeric: ['tempo', 'stress', 'damage']
  },
  mass_conflict: {
    numeric: ['chaos', 'break_sg', 'stress']
  }
};
const HUD_EVENT_ALIASES = {
  vehicle: 'vehicle_clash',
  'vehicle-clash': 'vehicle_clash',
  'vehicle clash': 'vehicle_clash',
  'vehicle_clash': 'vehicle_clash',
  mass: 'mass_conflict',
  'mass-conflict': 'mass_conflict',
  'mass conflict': 'mass_conflict',
  'mass_conflict': 'mass_conflict'
};
const FORESHADOW_GATE_REQUIRED = 2;
const PSI_LOG_LIMIT = 16;
const ALIAS_TRACE_LIMIT = 24;
const SQUAD_RADIO_LOG_LIMIT = 24;
const WEIRDNESS_LOG_LIMIT = 12;
const ARENA_QUEUE_STATES = ['idle', 'searching', 'matched', 'staging', 'active', 'completed'];
const ARENA_ZONES = ['safe', 'combat'];
const ARENA_MATCH_POLICIES = ['sim', 'lore'];
const CHRONOPOLIS_UNLOCK_LEVEL = 10;
const DEFAULT_MODES = ['klassik', 'mission_focus', 'covert_ops_technoir'];
const DEFAULT_ACTION_MODE = 'uncut';
const ALLOWED_PHASES = ['core', 'transfer', 'rift', 'pvp'];
const ATMOSPHERE_BANNED_TERMS = [
  'cyberspace',
  'virtueller raum',
  'digitalraum',
  'matrix',
  'holodeck'
];

const CHRONO_CATALOG = [
  {
    id: 'ship_chronoglider_mk2',
    name: 'Chronoglider MK II',
    category: 'Temporal Ships',
    price: 5000,
    minRank: 'Lead',
    minResearch: 2
  },
  {
    id: 'ship_aurora_skiff',
    name: 'Aurora-Skiff „Helio“',
    category: 'Temporal Ships',
    price: 5400,
    minRank: 'Specialist',
    minResearch: 3
  },
  {
    id: 'ship_timesloop_schooner',
    name: 'Timesloop-Schooner',
    category: 'Temporal Ships',
    price: 5200,
    minRank: 'Lead',
    minResearch: 3
  },
  {
    id: 'gadget_quantum_flashbang',
    name: 'Quantum-Flashbang',
    category: 'Never-Was Gadgets',
    price: 500,
    minRank: 'Operator II',
    minResearch: 1
  },
  {
    id: 'gadget_nullgrav_tether',
    name: 'Null-Grav-Tether',
    category: 'Never-Was Gadgets',
    price: 450,
    minRank: 'Operator I',
    minResearch: 1
  },
  {
    id: 'gadget_phase_jump_capsule',
    name: 'Phase-Jump-Kapsel',
    category: 'Never-Was Gadgets',
    price: 750,
    minRank: 'Lead',
    minResearch: 2
  },
  {
    id: 'gadget_echo_distortion_field',
    name: 'Echo-Distortion-Field',
    category: 'Never-Was Gadgets',
    price: 900,
    minRank: 'Specialist',
    minResearch: 3
  },
  {
    id: 'skin_aeon_nomad',
    name: 'Era-Skin: Æon-Nomadenmantel',
    category: 'Era-Skins',
    price: 200,
    minRank: 'Rekrut',
    minResearch: 0
  },
  {
    id: 'skin_krakatoa_1883',
    name: 'Era-Skin: Krakatoa 1883 Survivor',
    category: 'Era-Skins',
    price: 200,
    minRank: 'Operator I',
    minResearch: 0
  },
  {
    id: 'skin_neon_cathedral',
    name: 'Era-Skin: Neon-Cathedral Glimmer',
    category: 'Era-Skins',
    price: 220,
    minRank: 'Lead',
    minResearch: 1
  },
  {
    id: 'skin_sable_parallax',
    name: 'Era-Skin: Sable-Parallax Cloak',
    category: 'Era-Skins',
    price: 240,
    minRank: 'Specialist',
    minResearch: 2
  }
];

const ARENA_BASE_FEE = 250;
// Arena-Vertrag A4 (gameplay/kampagnenstruktur.md §Eintritt): einzige flache
// Regel 250 + 1 % des Gruppenvermoegens - KEINE nach Vermoegenshoehe
// gestaffelte Mehrfachrate. Vorher drei Brackets (1 %/2 %/3 %), was fuer
// 6045 CU faelschlich 371 statt der beauftragten 310,45 ergab.
const ARENA_FEE_BRACKETS = [
  { limit: Infinity, rate: 0.01 }
];

const ARENA_TIER_RULES = [
  { tier: 1, minLevel: 1, maxLevel: 5, artifactLimit: 0, procBudget: 3, loadoutBudget: 5 },
  { tier: 2, minLevel: 6, maxLevel: 10, artifactLimit: 1, procBudget: 4, loadoutBudget: 6 },
  { tier: 3, minLevel: 11, maxLevel: Infinity, artifactLimit: 1, procBudget: 5, loadoutBudget: 7 }
];

const ARENA_PROC_KEYS = ['support', 'tools', 'mods', 'devices', 'gizmos'];
const ARENA_ARTIFACT_KEYS = ['artifacts', 'artifact', 'legendary', 'trophies'];
const ARENA_LOADOUT_KEYS = ['primary', 'secondary', 'gear', 'equipment', 'items'];
const GEAR_ALIAS_MAP = {};
const ARENA_SCENARIOS = [
  'Offene Wüstenruine',
  'Labyrinth-Bunker',
  'Dschungel mit dichter Vegetation',
  'Urbanes Trümmerfeld',
  'Symmetrische Trainingsarena'
];

let arenaScenarioSerial = 0;

const RUNTIME_TMP_DIR = path.join(__dirname, '.runtime-cache');
const SUSPEND_DIR = path.join(RUNTIME_TMP_DIR, 'suspend');
const SUSPEND_VERSION = 1;
const SUSPEND_TTL_MS = 24 * 60 * 60 * 1000;

let hudSequence = 0;

function pickString(...candidates){
  for (const candidate of candidates){
    if (typeof candidate !== 'string') continue;
    const trimmed = candidate.trim();
    if (trimmed){
      return trimmed;
    }
  }
  return '';
}

function pickNumber(...candidates){
  for (const candidate of candidates){
    const value = asNumber(candidate);
    if (value !== null){
      return value;
    }
  }
  return null;
}

function isoTimestamp(value){
  if (value instanceof Date && !Number.isNaN(value.getTime())){
    return value.toISOString();
  }
  if (typeof value === 'string'){
    const trimmed = value.trim();
    if (trimmed){
      const parsed = new Date(trimmed);
      if (!Number.isNaN(parsed.getTime())){
        return parsed.toISOString();
      }
    }
  }
  return null;
}

function normalize_market_entry(entry, fallbackTimestamp){
  if (!entry || typeof entry !== 'object') return null;
  const timestamp =
    isoTimestamp(entry.timestamp) || fallbackTimestamp || new Date().toISOString();
  const item = pickString(entry.item, entry.name, entry.label) || 'Unbekannter Artikel';
  const cost = pickNumber(
    entry.cost_cu,
    entry.cost,
    entry.price,
    entry.amount,
    entry.value,
    entry.cu,
    entry.credits
  );
  const quantity = pickNumber(entry.quantity, entry.qty, entry.count);
  const pxDelta = pickNumber(entry.px_delta, entry.delta_px, entry.pxDelta, entry.px);
  const pxClause = pickString(entry.px_clause, entry.pxClause, entry.px_note, entry.pxNote);
  const source = pickString(entry.source, entry.location, entry.channel);
  const note = pickString(entry.note, entry.details, entry.comment);
  const normalized = {
    timestamp,
    item,
    cost_cu: cost !== null ? Math.max(0, Math.round(cost)) : 0
  };
  if (source){
    normalized.source = source;
  }
  if (quantity !== null && quantity > 0){
    normalized.quantity = Math.max(1, Math.floor(quantity));
  }
  if (pxDelta !== null){
    const rounded = Number.isInteger(pxDelta) ? pxDelta : Math.round(pxDelta * 100) / 100;
    normalized.px_delta = rounded;
    if (!pxClause && rounded !== 0){
      const sign = rounded > 0 ? '+' : '';
      normalized.px_clause = `Px ${sign}${rounded}`;
    }
  }
  if (pxClause){
    normalized.px_clause = pxClause;
  }
  if (note){
    normalized.note = note;
  }
  const id = pickString(entry.id, entry.entry_id);
  if (id){
    normalized.id = id;
  }
  return normalized;
}

function sanitize_market_entries(entries, fallbackTimestamp){
  if (!Array.isArray(entries)) return [];
  const timestamp = fallbackTimestamp || new Date().toISOString();
  const sanitized = [];
  entries.forEach((entry) => {
    const normalized = normalize_market_entry(entry, timestamp);
    if (normalized){
      sanitized.push(normalized);
    }
  });
  if (sanitized.length > MARKET_LOG_LIMIT){
    return sanitized.slice(sanitized.length - MARKET_LOG_LIMIT);
  }
  return sanitized;
}

function normalize_offline_entry(entry, fallbackTimestamp){
  if (!entry || typeof entry !== 'object') return null;
  const timestamp = isoTimestamp(entry.timestamp) || fallbackTimestamp || new Date().toISOString();
  const reason = pickString(entry.reason, entry.cause, entry.trigger) || 'fallback';
  const status = pickString(entry.status, entry.state) || 'offline';
  const device = pickString(entry.device, entry.channel, entry.link);
  let jammed = null;
  if (typeof entry.jammed === 'boolean'){
    jammed = entry.jammed;
  } else if (typeof entry.jammed === 'string'){
    const trimmed = entry.jammed.trim().toLowerCase();
    if (['true', '1', 'yes', 'aktiv'].includes(trimmed)){
      jammed = true;
    } else if (['false', '0', 'no', 'frei'].includes(trimmed)){
      jammed = false;
    }
  } else if (entry.jammed != null){
    jammed = !!entry.jammed;
  }
  const range = pickNumber(entry.range_m, entry.range, entry.distance);
  const relays = pickNumber(entry.relays, entry.relay_count, entry.relays_count);
  const note = pickString(entry.note, entry.details, entry.message, entry.info);
  const count = pickNumber(entry.count, entry.sequence, entry.counter, entry.total);
  const sceneIndex = pickNumber(entry.scene_index, entry.sceneIndex, entry.scene);
  const sceneTotal = pickNumber(entry.scene_total, entry.sceneTotal, entry.totalScenes);
  const episode = pickNumber(entry.episode, entry.ep);
  const mission = pickNumber(entry.mission, entry.ms);
  const location = pickString(entry.location, entry.loc);
  const phase = normalize_phase_value(pickString(entry.phase));
  const gmStyle = pickString(entry.gm_style, entry.gmStyle);
  const normalized = {
    timestamp,
    reason,
    status
  };
  if (device){
    normalized.device = device;
  }
  if (jammed !== null){
    normalized.jammed = !!jammed;
  }
  if (Number.isFinite(range) && range >= 0){
    normalized.range_m = Math.max(0, Math.round(range));
  }
  if (Number.isFinite(relays) && relays >= 0){
    normalized.relays = Math.max(0, Math.floor(relays));
  }
  if (note){
    normalized.note = note;
  }
  if (Number.isFinite(count) && count > 0){
    normalized.count = Math.max(1, Math.floor(count));
  }
  if (Number.isFinite(sceneIndex) && sceneIndex >= 0){
    normalized.scene_index = Math.max(0, Math.floor(sceneIndex));
  }
  if (Number.isFinite(sceneTotal) && sceneTotal > 0){
    normalized.scene_total = Math.max(1, Math.floor(sceneTotal));
  }
  if (Number.isFinite(episode) && episode >= 0){
    normalized.episode = Math.max(0, Math.floor(episode));
  }
  if (Number.isFinite(mission) && mission >= 0){
    normalized.mission = Math.max(0, Math.floor(mission));
  }
  if (location){
    normalized.location = location;
  }
  if (phase){
    normalized.phase = phase;
  }
  if (gmStyle){
    normalized.gm_style = gmStyle;
  }
  return normalized;
}

function sanitize_offline_entries(entries, fallbackTimestamp){
  if (!Array.isArray(entries)) return [];
  const timestamp = fallbackTimestamp || new Date().toISOString();
  const sanitized = [];
  entries.forEach((entry) => {
    const normalized = normalize_offline_entry(entry, timestamp);
    if (normalized){
      sanitized.push(normalized);
    }
  });
  if (sanitized.length > OFFLINE_LOG_LIMIT){
    return sanitized.slice(sanitized.length - OFFLINE_LOG_LIMIT);
  }
  return sanitized;
}

function normalize_intervention_entry(entry, fallbackTimestamp, options = {}){
  if (entry === undefined || entry === null) return null;
  const fillDefaults = options.fillDefaults !== false;
  let payload;
  if (typeof entry === 'string'){
    payload = { result: entry };
  } else if (typeof entry === 'object'){
    payload = { ...entry };
  } else {
    return null;
  }
  const timestamp =
    isoTimestamp(payload.timestamp) || fallbackTimestamp || new Date().toISOString();
  const result = pickString(
    payload.result,
    payload.status,
    payload.outcome,
    payload.message,
    payload.note
  );
  if (!result){
    return null;
  }
  let faction = pickString(
    payload.faction,
    payload.faction_id,
    payload.faction_name,
    payload.faction_tag,
    payload.name
  );
  if (!faction && fillDefaults && typeof state.campaign?.faction === 'string'){
    faction = state.campaign.faction;
  }
  let impact = pickString(payload.impact, payload.effect, payload.delta, payload.summary);
  const note = pickString(payload.note, payload.details, payload.comment, payload.description);
  let location = pickString(payload.location, payload.place);
  if (!location && fillDefaults && typeof state.location === 'string'){
    location = state.location;
  }
  let phase = normalize_phase_value(pickString(payload.phase));
  if (!phase && fillDefaults && typeof state.phase === 'string'){
    phase = normalize_phase_value(state.phase);
  }
  let gmStyle = pickString(payload.gm_style);
  if (!gmStyle && fillDefaults){
    gmStyle = ensure_ui().gm_style;
  }
  let mission = Number.isFinite(payload.mission) ? Math.max(0, Math.floor(payload.mission)) : null;
  if (mission === null && fillDefaults && Number.isFinite(state.campaign?.mission)){
    mission = Math.max(0, Math.floor(state.campaign.mission));
  }
  let episode = Number.isFinite(payload.episode) ? Math.max(0, Math.floor(payload.episode)) : null;
  if (episode === null && fillDefaults && Number.isFinite(state.campaign?.episode)){
    episode = Math.max(0, Math.floor(state.campaign.episode));
  }
  const sceneIndex = Number.isFinite(payload.scene_index)
    ? Math.max(0, Math.floor(payload.scene_index))
    : (fillDefaults && Number.isFinite(state.scene?.index))
    ? Math.max(0, Math.floor(state.scene.index))
    : null;
  const sceneTotal = Number.isFinite(payload.scene_total)
    ? Math.max(1, Math.floor(payload.scene_total))
    : (fillDefaults && Number.isFinite(state.scene?.total))
    ? Math.max(1, Math.floor(state.scene.total))
    : null;
  const observer = typeof payload.observer === 'boolean'
    ? payload.observer
    : (payload.is_observer === true || payload.observer === 'true');
  const escalated = typeof payload.escalated === 'boolean'
    ? payload.escalated
    : (payload.escalation === true || payload.escalated === 'true');
  const severity = pickString(payload.severity, payload.tier);
  const arc = pickString(payload.arc, payload.arc_id, payload.story_arc);
  const normalized = { timestamp, result: result.trim() };
  if (faction){
    normalized.faction = faction;
  }
  if (impact){
    normalized.impact = impact;
  }
  if (note){
    normalized.note = note;
  }
  if (location){
    normalized.location = location;
  }
  if (phase){
    normalized.phase = phase;
  }
  if (gmStyle){
    normalized.gm_style = gmStyle;
  }
  if (mission !== null){
    normalized.mission = mission;
  }
  if (episode !== null){
    normalized.episode = episode;
  }
  if (sceneIndex !== null){
    normalized.scene_index = sceneIndex;
  }
  if (sceneTotal !== null){
    normalized.scene_total = sceneTotal;
  }
  if (arc){
    normalized.arc = arc;
  }
  if (severity){
    normalized.severity = severity;
  }
  if (observer !== undefined){
    normalized.observer = !!observer;
  }
  if (escalated !== undefined){
    normalized.escalated = !!escalated;
  }
  return normalized;
}

function sanitize_intervention_entries(entries){
  if (!Array.isArray(entries)) return [];
  const fallback = new Date().toISOString();
  const sanitized = [];
  entries.forEach((entry) => {
    const normalized = normalize_intervention_entry(entry, fallback, { fillDefaults: false });
    if (normalized){
      sanitized.push(normalized);
    }
  });
  if (sanitized.length > FR_INTERVENTION_LOG_LIMIT){
    return sanitized.slice(sanitized.length - FR_INTERVENTION_LOG_LIMIT);
  }
  return sanitized;
}

function sanitize_psi_entries(entries){
  if (!Array.isArray(entries)) return [];
  const fallback = new Date().toISOString();
  const sanitized = [];
  entries.forEach((entry) => {
    if (!entry || typeof entry !== 'object') return;
    const category = pickString(entry.category);
    const timestamp = isoTimestamp(entry.timestamp) || fallback;
    const location = pickString(entry.location) || state.location || null;
    const mission = Number.isFinite(entry.mission)
      ? Math.floor(entry.mission)
      : state.campaign?.mission ?? null;
    const episode = Number.isFinite(entry.episode)
      ? Math.floor(entry.episode)
      : state.campaign?.episode ?? null;
    const sceneIndex = Number.isFinite(entry.scene_index)
      ? Math.max(0, Math.floor(entry.scene_index))
      : null;
    const sceneTotal = Number.isFinite(entry.scene_total)
      ? Math.max(1, Math.floor(entry.scene_total))
      : (Number.isFinite(state.scene?.total) ? state.scene.total : null);
    if (category === 'psi_heat_inc' || category === 'psi_heat_reset'){
      const trigger = pickString(entry.trigger);
      const triggers = Array.isArray(entry.triggers)
        ? entry.triggers
            .map((token) => (typeof token === 'string' ? token.trim() : ''))
            .filter(Boolean)
        : [];
      const uniqueTriggers = [];
      const seen = new Set();
      [trigger, ...triggers].forEach((token) => {
        if (!token || seen.has(token)) return;
        seen.add(token);
        uniqueTriggers.push(token);
      });
      const record = {
        category,
        timestamp,
        delta: asNumber(entry.delta),
        trigger: trigger || null,
        triggers: uniqueTriggers,
        scene_index: sceneIndex,
        scene_total: sceneTotal,
        mission,
        episode,
        phase: pickString(entry.phase) || state.phase || state.campaign?.phase || null,
        location
      };
      if (Number.isFinite(entry.before)) record.before = Math.floor(entry.before);
      if (Number.isFinite(entry.after)) record.after = Math.floor(entry.after);
      if (typeof entry.note === 'string' && entry.note.trim()){
        record.note = entry.note.trim();
      }
      sanitized.push(record);
      return;
    }
    const ability = pickString(entry.ability, entry.power, entry.name) || 'phase_strike';
    const baseCost = pickNumber(entry.base_cost, entry.base, entry.base_cost_sys, entry.baseCost);
    const tax = pickNumber(entry.tax, entry.tax_sys, entry.delta, entry.addition);
    const total = pickNumber(entry.total_cost, entry.total, entry.cost_total, entry.cost);
    const mode = pickString(entry.mode) || campaign_mode();
    const arenaActive =
      entry.arena_active !== undefined ? !!entry.arena_active : !!state.arena?.active;
    const gmStyle = pickString(entry.gm_style, entry.gmStyle);
    const reason = pickString(entry.reason, entry.note);
    const record = {
      ability,
      timestamp,
      base_cost: Number.isFinite(baseCost) ? baseCost : 0,
      tax: Number.isFinite(tax) ? tax : 0,
      total_cost: Number.isFinite(total)
        ? total
        : ((Number.isFinite(baseCost) ? baseCost : 0) + (Number.isFinite(tax) ? tax : 0)),
      mode,
      arena_active: arenaActive
    };
    if (location){
      record.location = location;
    }
    if (gmStyle){
      record.gm_style = gmStyle;
    }
    if (reason){
      record.reason = reason;
    }
    sanitized.push(record);
  });
  if (sanitized.length > PSI_LOG_LIMIT){
    return sanitized.slice(sanitized.length - PSI_LOG_LIMIT);
  }
  return sanitized;
}

function sanitize_arena_psi_entries(entries){
  if (!Array.isArray(entries)) return [];
  const fallback = new Date().toISOString();
  const sanitized = [];
  entries.forEach((entry) => {
    if (!entry || typeof entry !== 'object') return;
    const ability = pickString(entry.ability, entry.power, entry.name) || 'phase_strike';
    const timestamp = isoTimestamp(entry.timestamp) || fallback;
    const baseCost = pickNumber(entry.base_cost, entry.base, entry.base_cost_sys, entry.baseCost);
    const tax = pickNumber(entry.tax, entry.tax_sys, entry.delta, entry.addition);
    const total = pickNumber(entry.total_cost, entry.total, entry.cost_total, entry.cost);
    const mode = pickString(entry.mode) || campaign_mode();
    const location = pickString(entry.location) || state.location || null;
    const arenaActive = entry.arena_active !== undefined
      ? !!entry.arena_active
      : !!state.arena?.active;
    const gmStyle = pickString(entry.gm_style, entry.gmStyle);
    const reason = pickString(entry.reason, entry.note);
    const category = pickString(entry.category) || 'arena_phase_strike';
    const record = {
      ability,
      timestamp,
      base_cost: Number.isFinite(baseCost) ? baseCost : 0,
      tax: Number.isFinite(tax) ? tax : 0,
      total_cost: Number.isFinite(total)
        ? total
        : ((Number.isFinite(baseCost) ? baseCost : 0) + (Number.isFinite(tax) ? tax : 0)),
      mode,
      arena_active: arenaActive,
      category
    };
    if (location){
      record.location = location;
    }
    if (gmStyle){
      record.gm_style = gmStyle;
    }
    if (reason){
      record.reason = reason;
    }
    sanitized.push(record);
  });
  if (sanitized.length > PSI_LOG_LIMIT){
    return sanitized.slice(sanitized.length - PSI_LOG_LIMIT);
  }
  return sanitized;
}

const MERGE_CONFLICT_ALLOWLIST = new Set([
  'wallet',
  'rift_merge',
  'arena_resume',
  'campaign_mode',
  'phase_bridge',
  'location_bridge'
]);

function stringify_merge_value(value){
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value.trim();
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)){
    return value.map(stringify_merge_value).filter(Boolean).join(', ');
  }
  if (typeof value === 'object') return JSON.stringify(value);
  return '';
}

function sanitize_merge_conflicts(entries){
  if (!Array.isArray(entries)) return [];
  const sanitized = [];
  const limit = 50;
  entries.forEach((entry) => {
    if (!entry || typeof entry !== 'object') return;
    const rawField = pickString(entry.field, entry.key, entry.path);
    const field = rawField ? rawField.trim().toLowerCase() : '';
    if (!field || !MERGE_CONFLICT_ALLOWLIST.has(field)) return;
    const source = stringify_merge_value(entry.source ?? entry.source_value ?? entry.incoming);
    const target = stringify_merge_value(entry.target ?? entry.target_value ?? entry.existing);
    if (!source || !target) return;
    const mode = pickString(entry.mode, entry.context);
    const note = pickString(entry.note, entry.reason, entry.description);
    const timestamp = isoTimestamp(entry.timestamp);
    const resolved = entry.resolved === true;
    const kept = Array.isArray(entry.kept)
      ? entry.kept.map((seed) => pickString(seed, seed?.id)).filter(Boolean)
      : [];
    const overflow = Array.isArray(entry.overflow)
      ? entry.overflow.map((seed) => pickString(seed, seed?.id)).filter(Boolean)
      : [];
    const handoffTo = pickString(entry.handoff_to, entry.handoff);
    const record = { field, source, target };
    if (mode){
      record.mode = mode;
    }
    if (timestamp){
      record.timestamp = timestamp;
    }
    if (note){
      record.note = note;
    }
    if (kept.length){
      record.kept = kept;
    }
    if (overflow.length){
      record.overflow = overflow;
    }
    if (handoffTo){
      record.handoff_to = handoffTo;
    }
    record.resolved = resolved;
    sanitized.push(record);
  });
  if (sanitized.length > limit){
    return sanitized.slice(sanitized.length - limit);
  }
  return sanitized;
}

function push_merge_conflict(list, { field, source, target, mode, note, kept, overflow, handoff_to, resolved=false }){
  if (!Array.isArray(list)) return [];
  const fieldKey = typeof field === 'string' ? field.trim().toLowerCase() : '';
  if (!fieldKey || !MERGE_CONFLICT_ALLOWLIST.has(fieldKey)) return list;
  const src = stringify_merge_value(source);
  const tgt = stringify_merge_value(target);
  const ctx = stringify_merge_value(mode);
  const description = stringify_merge_value(note);
  const ctxValue = ctx || undefined;
  const descriptionValue = description || undefined;
  if (!src || !tgt) return list;
  const record = { field: fieldKey, source: src, target: tgt };
  const canonList = (value) =>
    Array.isArray(value) ? value.map((entry) => String(entry)).filter(Boolean) : [];
  const keptList = canonList(kept);
  const overflowList = canonList(overflow);
  const handoff = stringify_merge_value(handoff_to);
  const exists = list.some((entry) =>
    entry
    && typeof entry === 'object'
    && entry.field === record.field
    && entry.source === src
    && entry.target === tgt
    && entry.mode === ctxValue
    && entry.note === descriptionValue
    && entry.resolved === (resolved === true)
    && JSON.stringify(canonList(entry.kept)) === JSON.stringify(keptList)
    && JSON.stringify(canonList(entry.overflow)) === JSON.stringify(overflowList)
    && (entry.handoff_to || '') === (handoff || '')
  );
  if (exists){
    return list;
  }
  if (src){ record.source = src; }
  if (tgt){ record.target = tgt; }
  if (ctxValue){ record.mode = ctxValue; }
  if (descriptionValue){ record.note = descriptionValue; }
  if (keptList.length){
    record.kept = keptList;
  }
  if (overflowList.length){
    record.overflow = overflowList;
  }
  if (handoff){
    record.handoff_to = handoff;
  }
  record.resolved = resolved === true;
  list.push(record);
  return sanitize_merge_conflicts(list);
}

function normalize_alias_entry(entry, fallbackTimestamp){
  if (!entry || typeof entry !== 'object') return null;
  const timestamp = isoTimestamp(entry.timestamp) || fallbackTimestamp || new Date().toISOString();
  const persona = pickString(entry.persona, entry.identity, entry.agent, entry.profile);
  const cover = pickString(entry.cover, entry.alias, entry.mask, entry.role, entry.legend);
  const status = pickString(entry.status, entry.state, entry.result);
  const mission = pickString(entry.mission, entry.job, entry.op, entry.operation);
  const location = pickString(entry.location, entry.site, entry.zone);
  const note = pickString(entry.note, entry.notes, entry.detail, entry.details, entry.comment);
  const window = pickString(entry.window, entry.stage);
  const sceneIndex = pickNumber(entry.scene_index, entry.scene, entry.sceneIndex);
  const sceneTotal = pickNumber(entry.scene_total, entry.scenes, entry.sceneTotal);
  if (!persona && !cover && !note){
    return null;
  }
  const normalized = { timestamp };
  if (persona){
    normalized.persona = persona;
  }
  if (cover){
    normalized.cover = cover;
  }
  if (status){
    normalized.status = status;
  }
  if (mission){
    normalized.mission = mission;
  }
  if (location){
    normalized.location = location;
  }
  if (window){
    normalized.window = window;
  }
  if (note){
    normalized.note = note;
  }
  if (Number.isFinite(sceneIndex)){
    normalized.scene_index = Math.max(0, Math.floor(sceneIndex));
  }
  if (Number.isFinite(sceneTotal)){
    normalized.scene_total = Math.max(0, Math.floor(sceneTotal));
  }
  return normalized;
}

function sanitize_alias_entries(entries){
  if (!Array.isArray(entries)) return [];
  const fallback = new Date().toISOString();
  const sanitized = [];
  entries.forEach((entry) => {
    const normalized = normalize_alias_entry(entry, fallback);
    if (normalized){
      sanitized.push(normalized);
    }
  });
  if (sanitized.length > ALIAS_TRACE_LIMIT){
    return sanitized.slice(sanitized.length - ALIAS_TRACE_LIMIT);
  }
  return sanitized;
}

function normalize_radio_entry(entry, fallbackTimestamp){
  if (!entry || typeof entry !== 'object') return null;
  const timestamp = isoTimestamp(entry.timestamp) || fallbackTimestamp || new Date().toISOString();
  const message = pickString(entry.message, entry.text, entry.content, entry.call);
  if (!message){
    return null;
  }
  const speaker = pickString(entry.speaker, entry.from, entry.agent, entry.voice, entry.callsign);
  const channel = pickString(entry.channel, entry.band, entry.freq, entry.frequency);
  const status = pickString(entry.status, entry.state, entry.tag);
  const severity = pickString(entry.severity, entry.priority, entry.level);
  const note = pickString(entry.note, entry.notes, entry.detail, entry.details, entry.comment);
  const location = pickString(entry.location, entry.zone, entry.site);
  const sceneIndex = pickNumber(entry.scene_index, entry.scene, entry.sceneIndex);
  const normalized = { timestamp, message };
  if (speaker){
    normalized.speaker = speaker;
  }
  if (channel){
    normalized.channel = channel;
  }
  if (status){
    normalized.status = status;
  }
  if (severity){
    normalized.severity = severity;
  }
  if (note){
    normalized.note = note;
  }
  if (location){
    normalized.location = location;
  }
  if (Number.isFinite(sceneIndex)){
    normalized.scene_index = Math.max(0, Math.floor(sceneIndex));
  }
  return normalized;
}

function sanitize_radio_entries(entries){
  if (!Array.isArray(entries)) return [];
  const fallback = new Date().toISOString();
  const sanitized = [];
  entries.forEach((entry) => {
    const normalized = normalize_radio_entry(entry, fallback);
    if (normalized){
      sanitized.push(normalized);
    }
  });
  if (sanitized.length > SQUAD_RADIO_LOG_LIMIT){
    return sanitized.slice(sanitized.length - SQUAD_RADIO_LOG_LIMIT);
  }
  return sanitized;
}

function normalize_hud_event_entry(entry, fallbackTimestamp){
  if (!entry || typeof entry !== 'object') return null;
  const rawEvent = pickString(entry.event, entry.type);
  if (!rawEvent){
    return null;
  }
  const normalizedEvent = rawEvent.toLowerCase().replace(/\s+/g, '_');
  const canonicalEvent = HUD_EVENT_ALIASES[normalizedEvent] || normalizedEvent;
  const spec = HUD_EVENT_SPECS[canonicalEvent];
  const timestamp = isoTimestamp(entry.at)
    || isoTimestamp(entry.timestamp)
    || fallbackTimestamp
    || new Date().toISOString();
  const sceneIndex = Number.isFinite(entry.scene)
    ? Math.floor(entry.scene)
    : (Number.isFinite(state.scene?.index) ? Math.floor(state.scene.index) : null);
  if (!spec){
    return {
      event: canonicalEvent,
      tag: 'HUD',
      message: `HUD-Event (${canonicalEvent})`,
      at: timestamp,
      fallback: true,
      ...(sceneIndex !== null ? { scene: sceneIndex } : {})
    };
  }
  const record = { event: canonicalEvent, at: timestamp };
  if (sceneIndex !== null){
    record.scene = sceneIndex;
  }
  const details = typeof entry.details === 'object' && entry.details !== null && !Array.isArray(entry.details)
    ? { ...entry.details }
    : {};
  spec.numeric.forEach((key) => {
    const value = pickNumber(entry[key], details[key]);
    if (value !== null){
      const rounded = Number.isInteger(value) ? value : Math.round(value * 100) / 100;
      details[key] = rounded;
      record[key] = rounded;
    }
  });
  record.details = details;
  return record;
}

function sanitize_hud_entries(entries){
  if (!Array.isArray(entries)) return [];
  const fallback = new Date().toISOString();
  const sanitized = [];
  for (const entry of entries){
    if (entry && typeof entry === 'object'){
      const normalizedEvent = normalize_hud_event_entry(entry, fallback);
      if (normalizedEvent){
        sanitized.push(normalizedEvent);
        continue;
      }
      const tag = pickString(entry.tag);
      const message = pickString(entry.message, entry.msg, entry.text);
      if (tag || message){
        const record = { tag: tag || 'HUD', message };
        const id = pickString(entry.id, entry.entry_id);
        if (id){
          record.id = id;
        }
        if (entry.suppressed === true){
          record.suppressed = true;
        }
        const action = pickString(entry.action);
        if (action){
          record.action = action;
        }
        const reason = pickString(entry.reason);
        if (reason){
          record.reason = reason;
        }
        sanitized.push(record);
        continue;
      }
    }
    if (typeof entry === 'string'){
      const trimmed = entry.trim();
      if (trimmed){
        sanitized.push(trimmed);
      }
    }
  }
  if (sanitized.length > 64){
    return sanitized.slice(sanitized.length - 64);
  }
  return sanitized;
}

const HQ_CLASSIC_INTRO_LINES = [
  'Nullzeit-Labor (klassisch): Dein letzter Einsatz endete tödlich; das ITI rekonstruierte dein Bewusstsein aus dem Absolut.',
  'Du schwebst im Nullzeit-Puffer, Holo-Konsolen blenden Erinnerungen ein: Hier definierst du, wer du warst und wer du sein willst.',
  'Hinter Panzerverglasung stabilisiert sich ein neuer Körperanker; Bio-/Cyberware und Ausrüstung warten auf Freigabe.',
  'Während du Attribute und Rolle festlegst, koppelt das HUD die Slots für Waffen, Bioware, Cyberware und Gear.',
  'Sobald Rolle, Waffen und Implantate fix sind, finalisiert das ITI die Hülle – erst dann koppelt es dein Bewusstsein an.',
  'Wenn die Drucktanks verstummen, entlädt sich der Transferblitz; Sensoren flackern, dein Bewusstsein fährt in den Körper.',
  'Die Schleusen öffnen sich; du trittst ins Quarzatrium. Das Nullzeit-HQ ist der gigantische ITI-Kern; Chronopolis bleibt bis zum Stadtschlüssel (Level 10+) versiegelt.',
  'Ein Duty-Officer bietet HQ-Rundgang (Quarzatrium → Med-Lab → Chrono-Portal) oder direktes Briefing an.',
  'Die Nullzeit kennt keinen Countdown. Das ITI schon.'
];

const HQ_QUICK_INTRO_LINES = [
  'HQ-Kurzintro – Nullzeit-Puffer koppelt dich an deine Hülle.',
  'Die Kodex-Stimme gleitet wie Regenlicht über die Decks.',
  'Duty-Officer: „Briefingraum in drei Minuten. Rollen wählen, Fokus halten.“',
  'Die Nullzeit kennt keinen Countdown. Das ITI schon.'
];

const state = {
  location: 'HQ',
  phase: 'core', // mission phase: core, transfer, rift
  campaign: {},
  character: {},
  team: { members: [] },
  party: { characters: [] },
  loadout: {},
  economy: {},
  logs: {},
  ui: {
    gm_style: 'verbose',
    intro_seen: false,
    suggest_mode: false,
    action_mode: DEFAULT_ACTION_MODE
  },
  arc_dashboard: { offene_seeds: [], fraktionen: {}, fragen: [], timeline: [] },
  initiative: { order: [], active_id: null },
  hud: { timers: [] },
  exfil: null,
  fr_intervention: null,
  scene: { index: 0, foreshadows: 0, total: 12 },
  comms: { jammed: false, relays: 0, rangeMod: 1.0 },
  mission: { id: null, objective: null, clock: {}, timers: [] },
  flags: { runtime: {} },
  roll: { open: false },
  suspend_snapshot: null,
  arena: {
    active: false,
    wins_player: 0,
    wins_opponent: 0,
    last_reward_episode: null,
    tier: 1,
    proc_budget: 0,
    artifact_limit: 0,
    loadout_budget: 0,
    audit: [],
    fee: 0,
    scenario: null,
    damage_dampener: true,
    team_size: 1,
    mode: 'single',
    phase_strike_tax: 0
  }
};

function ensure_logs(){
  state.logs ||= {};
  state.logs.flags ||= {};
  state.logs.flags.hud_scene_usage ||= {};
  const qaFlags = normalize_qa_flags(state.logs.flags);
  state.logs.flags.qa_mode = qaFlags.qa_mode;
  state.logs.flags.qa_addressing = qaFlags.qa_addressing;
  state.logs.flags.qa_player_count = qaFlags.qa_player_count;
  state.logs.flags.qa_dispatch_seen = qaFlags.qa_dispatch_seen;
  state.logs.flags.qa_debrief = qaFlags.qa_debrief;
  state.logs.flags.dispatch_syntax_hint_seen = !!state.logs.flags.dispatch_syntax_hint_seen;
  if (!Array.isArray(state.logs.hud)){
    state.logs.hud = [];
  } else {
    state.logs.hud = sanitize_hud_entries(state.logs.hud);
  }
  if (!Array.isArray(state.logs.trace)){
    state.logs.trace = [];
  } else if (state.logs.trace.length > 64){
    state.logs.trace = state.logs.trace.slice(-64);
  }
  if (!Array.isArray(state.logs.foreshadow)){
    state.logs.foreshadow = [];
  } else {
    const deduped = [];
    const byToken = new Map();
    for (const entry of state.logs.foreshadow){
      if (!entry || typeof entry !== 'object' || typeof entry.token !== 'string') continue;
      const rawToken = entry.token.trim();
      if (!rawToken) continue;
      const token = rawToken.toLowerCase();
      const tag = typeof entry.tag === 'string' && entry.tag.trim()
        ? entry.tag.trim()
        : 'Foreshadow';
      const message = typeof entry.message === 'string' ? entry.message.trim() : '';
      const sceneIndex = Number(entry.scene);
      const scene = Number.isFinite(sceneIndex) ? sceneIndex : null;
      const firstSeen = typeof entry.first_seen === 'string' ? entry.first_seen : null;
      const lastSeen = typeof entry.last_seen === 'string' ? entry.last_seen : null;
      if (byToken.has(token)){
        const existing = byToken.get(token);
        if (!existing.message && message){
          existing.message = message;
        }
        if (!existing.tag && tag){
          existing.tag = tag;
        }
        if (!Number.isFinite(existing.scene) && Number.isFinite(scene)){
          existing.scene = scene;
        }
        if (!existing.last_seen && lastSeen){
          existing.last_seen = lastSeen;
        }
        continue;
      }
      const record = {
        token,
        tag,
        message,
        scene,
        first_seen: firstSeen,
        last_seen: lastSeen || firstSeen
      };
      deduped.push(record);
      byToken.set(token, record);
    }
    state.logs.foreshadow = deduped;
  }
  if (!Array.isArray(state.logs.artifact_log)){
    state.logs.artifact_log = [];
  }
  if (!Array.isArray(state.logs.kodex)){
    state.logs.kodex = [];
  }
  if (!Array.isArray(state.logs.market)){
    state.logs.market = [];
  } else {
    state.logs.market = sanitize_market_entries(state.logs.market);
  }
  if (!Array.isArray(state.logs.offline)){
    state.logs.offline = [];
  } else {
    state.logs.offline = sanitize_offline_entries(state.logs.offline);
  }
  if (!Array.isArray(state.logs.fr_interventions)){
    state.logs.fr_interventions = [];
  } else {
    state.logs.fr_interventions = sanitize_intervention_entries(state.logs.fr_interventions);
  }
  if (!Array.isArray(state.logs.psi)){
    state.logs.psi = [];
  } else {
    state.logs.psi = sanitize_psi_entries(state.logs.psi);
  }
  if (!Array.isArray(state.logs.arena_psi)){
    state.logs.arena_psi = [];
  } else {
    state.logs.arena_psi = sanitize_arena_psi_entries(state.logs.arena_psi);
  }
  if (!Array.isArray(state.logs.alias_trace)){
    state.logs.alias_trace = [];
  } else {
    state.logs.alias_trace = sanitize_alias_entries(state.logs.alias_trace);
  }
  if (!Array.isArray(state.logs.squad_radio)){
    state.logs.squad_radio = [];
  } else {
    state.logs.squad_radio = sanitize_radio_entries(state.logs.squad_radio);
  }
  if (!Array.isArray(state.logs.physicality)){
    state.logs.physicality = [];
  } else if (state.logs.physicality.length > PHYSICALITY_LOG_LIMIT){
    state.logs.physicality = state.logs.physicality.slice(-PHYSICALITY_LOG_LIMIT);
  }
  if (!Array.isArray(state.logs.weirdness)){
    state.logs.weirdness = [];
  } else if (state.logs.weirdness.length > WEIRDNESS_LOG_LIMIT){
    state.logs.weirdness = state.logs.weirdness.slice(-WEIRDNESS_LOG_LIMIT);
  }
  if (!Array.isArray(state.logs.casefile)){
    state.logs.casefile = [];
  } else if (state.logs.casefile.length > 12){
    state.logs.casefile = state.logs.casefile.slice(-12);
  }
  if (!state.logs.flags || typeof state.logs.flags !== 'object'){
    state.logs.flags = {};
  }
  const flags = state.logs.flags;
  if (!flags.runtime_version){
    flags.runtime_version = ZR_VERSION;
  }
  if (typeof flags.compliance_shown_today !== 'boolean'){
    flags.compliance_shown_today = !!state.campaign?.compliance_shown_today;
  } else {
    flags.compliance_shown_today = !!flags.compliance_shown_today;
  }
  if (typeof flags.chronopolis_warn_seen !== 'boolean'){
    flags.chronopolis_warn_seen = false;
  } else {
    flags.chronopolis_warn_seen = !!flags.chronopolis_warn_seen;
  }
  const unlockLevel = Number.isFinite(flags.chronopolis_unlock_level)
    ? Math.max(1, Math.floor(flags.chronopolis_unlock_level))
    : CHRONOPOLIS_UNLOCK_LEVEL;
  flags.chronopolis_unlock_level = unlockLevel;
  flags.chronopolis_unlocked = !!flags.chronopolis_unlocked;
  const legacyOfflineLast = typeof flags.offline_help_last === 'string'
    ? flags.offline_help_last
    : null;
  const offlineScene = typeof flags.offline_help_last_scene === 'string'
    ? flags.offline_help_last_scene
    : null;
  const normalizedOfflineScene = offlineScene || legacyOfflineLast;
  flags.offline_help_last_scene = normalizedOfflineScene || null;
  flags.offline_help_last = normalizedOfflineScene || null;
  if (!Number.isFinite(flags.offline_help_count)){
    flags.offline_help_count = 0;
  } else {
    flags.offline_help_count = Math.max(0, Math.floor(flags.offline_help_count));
  }
  if (!Array.isArray(flags.merge_conflicts)){
    flags.merge_conflicts = [];
  } else {
    flags.merge_conflicts = sanitize_merge_conflicts(flags.merge_conflicts);
  }
  flags.psi_heat_buffer = normalize_psi_heat_buffer(flags.psi_heat_buffer);
  const charSelfReflection =
    state.character && typeof state.character.self_reflection === 'boolean'
      ? state.character.self_reflection
      : null;
  if (charSelfReflection !== null){
    flags.self_reflection = !!charSelfReflection;
  } else if (typeof flags.self_reflection !== 'boolean'){
    flags.self_reflection = true;
  } else {
    flags.self_reflection = !!flags.self_reflection;
  }
  const gateProgress = Number(flags.foreshadow_gate_progress);
  flags.foreshadow_gate_progress = Number.isFinite(gateProgress) && gateProgress > 0
    ? Math.min(FORESHADOW_GATE_REQUIRED, Math.max(0, Math.floor(gateProgress)))
    : 0;
  const gateSnapshot = Number(flags.foreshadow_gate_snapshot);
  flags.foreshadow_gate_snapshot = Number.isFinite(gateSnapshot) && gateSnapshot > 0
    ? Math.min(FORESHADOW_GATE_REQUIRED, Math.max(0, Math.floor(gateSnapshot)))
    : 0;
  flags.foreshadow_gate_expected = !!flags.foreshadow_gate_expected
    || flags.foreshadow_gate_progress > 0
    || flags.foreshadow_gate_snapshot > 0;
  flags.foreshadow_gate_m5_seen = !!flags.foreshadow_gate_m5_seen;
  flags.foreshadow_gate_m10_seen = !!flags.foreshadow_gate_m10_seen;
  flags.self_reflection_off = (!flags.self_reflection && flags.self_reflection_off !== false)
    || (flags.self_reflection_off === true && !flags.self_reflection);
  if (typeof flags.self_reflection_changed_at !== 'string'){
    flags.self_reflection_changed_at = null;
  }
  if (typeof flags.self_reflection_last_change_reason !== 'string'){
    flags.self_reflection_last_change_reason = null;
  } else {
    const trimmed = flags.self_reflection_last_change_reason.trim();
    flags.self_reflection_last_change_reason = trimmed ? trimmed : null;
  }
  if (typeof flags.self_reflection_auto_reset_at !== 'string'){
    flags.self_reflection_auto_reset_at = null;
  }
  if (typeof flags.self_reflection_auto_reset_reason !== 'string'){
    flags.self_reflection_auto_reset_reason = null;
  } else {
    const resetReason = flags.self_reflection_auto_reset_reason.trim();
    flags.self_reflection_auto_reset_reason = resetReason ? resetReason : null;
  }
  flags.acceptance_12_missing_sf_off = !!flags.acceptance_12_missing_sf_off;
  if (typeof flags.last_mission_end_reason !== 'string'){
    flags.last_mission_end_reason = null;
  } else {
    const lastReason = flags.last_mission_end_reason.trim();
    flags.last_mission_end_reason = lastReason ? lastReason : null;
  }
    if (
      state.campaign &&
      typeof state.campaign === 'object' &&
      typeof state.campaign.compliance_shown_today !== 'boolean'
    ){
    state.campaign.compliance_shown_today = flags.compliance_shown_today;
  }
  if (state.character && typeof state.character === 'object'){
    state.character.self_reflection = flags.self_reflection;
  }
  return state.logs.hud;
}

function ensure_market_log(){
  ensure_logs();
  if (!Array.isArray(state.logs.market)){
    state.logs.market = [];
  }
  state.logs.market = sanitize_market_entries(state.logs.market);
  return state.logs.market;
}

function ensure_offline_log(){
  ensure_logs();
  if (!Array.isArray(state.logs.offline)){
    state.logs.offline = [];
  }
  state.logs.offline = sanitize_offline_entries(state.logs.offline);
  return state.logs.offline;
}

function ensure_intervention_log(){
  ensure_logs();
  if (!Array.isArray(state.logs.fr_interventions)){
    state.logs.fr_interventions = [];
  }
  state.logs.fr_interventions = sanitize_intervention_entries(state.logs.fr_interventions);
  return state.logs.fr_interventions;
}

function reset_intervention_stage_flags(){
  ensure_logs();
  const flags = state.logs.flags;
  flags.fr_intervention_briefing_logged = false;
  flags.fr_intervention_mid_logged = false;
  flags.fr_intervention_debrief_logged = false;
}

function log_fr_intervention(stage='mid', note=null){
  const result = state.fr_intervention || null;
  if (!result || result === 'none') return null;
  const timestamp = new Date().toISOString();
  const sceneTotal = Number.isFinite(state.scene?.total)
    ? state.scene.total
    : resolve_scene_total();
  const payload = normalize_intervention_entry({
    timestamp,
    result,
    impact: stage,
    note: note || `Fraktionsintervention (${stage})`,
    scene_index: Number.isFinite(state.scene?.index) ? state.scene.index : null,
    scene_total: sceneTotal,
    mission: state.campaign?.mission,
    episode: state.campaign?.episode,
    phase: state.phase || state.campaign?.phase,
    gm_style: ensure_ui().gm_style
  }, timestamp, { fillDefaults: true });
  if (!payload) return null;
  const log = ensure_intervention_log();
  log.push(payload);
  if (log.length > FR_INTERVENTION_LOG_LIMIT){
    log.splice(0, log.length - FR_INTERVENTION_LOG_LIMIT);
  }
  return payload;
}

function maybe_log_intervention_stage(sceneIndex, sceneTotal){
  if (!state.fr_intervention || state.fr_intervention === 'none') return null;
  ensure_logs();
  const flags = state.logs.flags;
  const total = Number.isFinite(sceneTotal) ? sceneTotal : resolve_scene_total();
  let logged = null;
  if (sceneIndex === 0 && !flags.fr_intervention_briefing_logged){
    logged = log_fr_intervention('briefing', 'Fraktion beobachtet den Einstieg.');
    flags.fr_intervention_briefing_logged = !!logged;
  }
  const midTrigger = Math.max(1, Math.ceil(total / 2));
  if (sceneIndex >= midTrigger && !flags.fr_intervention_mid_logged){
    logged = log_fr_intervention('mid', 'Fraktion greift während der Mission ein.');
    flags.fr_intervention_mid_logged = !!logged;
  }
  return logged;
}

function ensure_psi_log(){
  ensure_logs();
  if (!Array.isArray(state.logs.psi)){
    state.logs.psi = [];
  }
  state.logs.psi = sanitize_psi_entries(state.logs.psi);
  return state.logs.psi;
}

function ensure_arena_psi_log(){
  ensure_logs();
  if (!Array.isArray(state.logs.arena_psi)){
    state.logs.arena_psi = [];
  }
  state.logs.arena_psi = sanitize_arena_psi_entries(state.logs.arena_psi);
  return state.logs.arena_psi;
}

function ensure_psi_heat_buffer(){
  ensure_logs();
  const flags = state.logs.flags;
  const normalized = normalize_psi_heat_buffer(flags.psi_heat_buffer);
  if (
    flags.psi_heat_buffer &&
    typeof flags.psi_heat_buffer === 'object' &&
    !Array.isArray(flags.psi_heat_buffer)
  ){
    flags.psi_heat_buffer.scene_index = normalized.scene_index;
    flags.psi_heat_buffer.total = normalized.total;
    flags.psi_heat_buffer.triggers = normalized.triggers;
    return flags.psi_heat_buffer;
  }
  flags.psi_heat_buffer = normalized;
  return flags.psi_heat_buffer;
}

function flush_psi_heat_buffer(options = {}, bufferRef = null){
  const buffer = bufferRef && typeof bufferRef === 'object' ? bufferRef : ensure_psi_heat_buffer();
  if (!buffer.total){
    if (Number.isFinite(options.scene_index)){
      buffer.scene_index = Math.max(0, Math.floor(options.scene_index));
    }
    return null;
  }
  const log = ensure_psi_log();
  const now = new Date().toISOString();
  const sceneIndex = Number.isFinite(options.scene_index)
    ? Math.max(0, Math.floor(options.scene_index))
    : Number.isFinite(buffer.scene_index)
      ? buffer.scene_index
      : (Number.isFinite(state.scene?.index) ? Math.max(0, Math.floor(state.scene.index)) : null);
  const sceneTotal = Number.isFinite(options.scene_total)
    ? Math.max(1, Math.floor(options.scene_total))
    : Number.isFinite(state.scene?.total)
      ? Math.max(1, Math.floor(state.scene.total))
      : null;
  const entry = {
    category: 'psi_heat_inc',
    timestamp: now,
    delta: buffer.total,
    triggers: buffer.triggers.slice(),
    scene_index: sceneIndex,
    scene_total: sceneTotal,
    mission: state.campaign?.mission ?? null,
    episode: state.campaign?.episode ?? null,
    phase: state.phase || state.campaign?.phase || null,
    location: state.location || null
  };
  log.push(entry);
  if (log.length > PSI_LOG_LIMIT){
    log.splice(0, log.length - PSI_LOG_LIMIT);
  }
  buffer.total = 0;
  buffer.triggers = [];
  buffer.scene_index = sceneIndex;
  state.logs.flags.psi_heat_buffer = buffer;
  return entry;
}

function log_psi_event(event = {}){
  const payload = typeof event === 'string' ? { trigger: event } : (event || {});
  const categoryRaw = typeof payload.category === 'string' ? payload.category.trim() : '';
  const category = categoryRaw || 'psi_event';
  const trigger = typeof payload.trigger === 'string' && payload.trigger.trim()
    ? payload.trigger.trim()
    : null;
  const delta = Number.isFinite(payload.delta) ? Math.floor(payload.delta) : null;
  const sceneIndex = Number.isFinite(payload.scene_index)
    ? Math.max(0, Math.floor(payload.scene_index))
    : Number.isFinite(state.scene?.index)
      ? Math.max(0, Math.floor(state.scene.index))
      : null;
  const sceneTotal = Number.isFinite(payload.scene_total)
    ? Math.max(1, Math.floor(payload.scene_total))
    : Number.isFinite(state.scene?.total)
      ? Math.max(1, Math.floor(state.scene.total))
      : null;

    if (category === 'psi_heat_inc'){
      const buffer = ensure_psi_heat_buffer();
      if (
        buffer.total > 0 &&
        buffer.scene_index !== null &&
        sceneIndex !== null &&
        buffer.scene_index !== sceneIndex
      ){
        flush_psi_heat_buffer(
          { scene_index: sceneIndex, scene_total: sceneTotal },
          buffer
        );
      }
    if (sceneIndex !== null){
      buffer.scene_index = sceneIndex;
    }
    const amount = Number.isFinite(delta)
      ? Math.max(0, Math.floor(delta))
      : Number.isFinite(payload.amount)
        ? Math.max(0, Math.floor(payload.amount))
        : 1;
    buffer.total += amount;
    if (trigger && !buffer.triggers.includes(trigger)){
      buffer.triggers.push(trigger);
      if (buffer.triggers.length > 8){
        buffer.triggers = buffer.triggers.slice(buffer.triggers.length - 8);
      }
    }
    if (payload.flush === true){
      const entry = flush_psi_heat_buffer(
        { scene_index: sceneIndex, scene_total: sceneTotal },
        buffer
      );
      state.logs.flags.psi_heat_buffer = buffer;
      return entry;
    }
    state.logs.flags.psi_heat_buffer = buffer;
    return buffer;
  }

  const log = ensure_psi_log();
  if (category === 'psi_heat_reset'){
    flush_psi_heat_buffer({ scene_index: sceneIndex, scene_total: sceneTotal });
  }
  const now = new Date().toISOString();
  const entry = {
    category,
    timestamp: now,
    scene_index: sceneIndex,
    scene_total: sceneTotal,
    mission: state.campaign?.mission ?? null,
    episode: state.campaign?.episode ?? null,
    phase: state.phase || state.campaign?.phase || null,
    location: state.location || null
  };
  if (trigger) entry.trigger = trigger;
  if (delta !== null) entry.delta = delta;
  if (Number.isFinite(payload.before)) entry.before = Math.floor(payload.before);
  if (Number.isFinite(payload.after)) entry.after = Math.floor(payload.after);
  if (typeof payload.note === 'string' && payload.note.trim()){
    entry.note = payload.note.trim();
  }
  log.push(entry);
  if (log.length > PSI_LOG_LIMIT){
    log.splice(0, log.length - PSI_LOG_LIMIT);
  }
  state.logs.psi = sanitize_psi_entries(log);
  return entry;
}

function reset_psi_heat(trigger = 'hq_transfer', options = {}){
  const character = ensure_character();
  const team = ensure_team();
  const beforeCharacter = Number.isFinite(character.psi_heat) ? character.psi_heat : 0;
  const beforeTeam = Number.isFinite(team.psi_heat) ? team.psi_heat : 0;
  character.psi_heat = 0;
  team.psi_heat = 0;
  const sceneIndex = Number.isFinite(options.scene_index)
    ? Math.max(0, Math.floor(options.scene_index))
    : Number.isFinite(state.scene?.index)
      ? Math.max(0, Math.floor(state.scene.index))
      : null;
  const sceneTotal = Number.isFinite(options.scene_total)
    ? Math.max(1, Math.floor(options.scene_total))
    : Number.isFinite(state.scene?.total)
      ? Math.max(1, Math.floor(state.scene.total))
      : null;
  flush_psi_heat_buffer({ scene_index: sceneIndex, scene_total: sceneTotal });
  return log_psi_event({
    category: 'psi_heat_reset',
    trigger,
    before: Math.max(beforeCharacter, beforeTeam),
    after: 0,
    note: typeof options.note === 'string' ? options.note : null,
    scene_index: sceneIndex,
    scene_total: sceneTotal
  });
}

function ensure_alias_trace(){
  ensure_logs();
  if (!Array.isArray(state.logs.alias_trace)){
    state.logs.alias_trace = [];
  }
  state.logs.alias_trace = sanitize_alias_entries(state.logs.alias_trace);
  return state.logs.alias_trace;
}

function ensure_squad_radio_log(){
  ensure_logs();
  if (!Array.isArray(state.logs.squad_radio)){
    state.logs.squad_radio = [];
  }
  state.logs.squad_radio = sanitize_radio_entries(state.logs.squad_radio);
  return state.logs.squad_radio;
}

function log_market_purchase(item, cost, options = {}){
  const payload = {
    ...options,
    item,
    cost_cu: cost
  };
  if (options.timestamp){
    const iso = isoTimestamp(options.timestamp);
    if (iso){
      payload.timestamp = iso;
    }
  }
  const marketLog = ensure_market_log();
  const normalized = normalize_market_entry(payload, new Date().toISOString());
  if (!normalized){
    throw new Error('MarketLog: Ungültiger Eintrag.');
  }
  const costValue = normalize_primary_currency(normalized.cost_cu);
  if (costValue !== null && costValue > 0){
    const economy = ensure_economy();
    // Kaeufer bestimmen: explizit (options.buyer_id/character_id) oder Anker (Index 0).
    const rosterInfo = build_wallet_roster();
    const buyerId = (typeof options.buyer_id === 'string' && options.buyer_id.trim())
      || (typeof options.character_id === 'string' && options.character_id.trim())
      || (rosterInfo.roster[0] && rosterInfo.roster[0].id);
    if (!buyerId){
      throw new Error('Markt-Kauf: Kein Kaeufer-Wallet bestimmbar.');
    }
    const buyerLabel = rosterInfo.indexById.has(buyerId)
      ? rosterInfo.roster[rosterInfo.indexById.get(buyerId)].label
      : null;
    const record = get_wallet_record(buyerId, buyerLabel);
    const balance = Math.max(0, Math.round(record.balance || 0));
    if (balance < costValue){
      // KEIN Mitfinanzieren, KEIN Topf - der Kauf scheitert.
      throw new Error(
        `Kauf gescheitert: ${normalized.item || 'Artikel'} kostet ${costValue} CU, ` +
        `Wallet ${record.name || buyerId} hat nur ${balance} CU.`);
    }
    record.balance = balance - costValue;
    sync_primary_currency(
      economy,
      undefined,
      { reason: 'market_purchase', note: normalized.item || null }
    );
  }
  marketLog.push(normalized);
  state.logs.market = marketLog;
  if (marketLog.length > MARKET_LOG_LIMIT){
    marketLog.splice(0, marketLog.length - MARKET_LOG_LIMIT);
  }
  return normalized;
}

function log_phase_strike_event(ctx = state, details = {}){
  const arenaPsiLog = ensure_arena_psi_log();
  const now = new Date().toISOString();
  const base = Number.isFinite(details.base) ? Number(details.base) : 0;
  const tax = Number.isFinite(details.tax) ? Number(details.tax) : 0;
  const total = Number.isFinite(details.total) ? Number(details.total) : base + tax;
  const mode = campaign_mode(ctx);
  const arenaActive = !!(ctx?.arena?.active);
  const previousMode = typeof ctx?.arena?.previous_mode === 'string' &&
    ctx.arena.previous_mode.trim()
      ? ctx.arena.previous_mode.trim()
      : null;
  const entry = {
    ability: 'phase_strike',
    timestamp: now,
    base_cost: base,
    tax,
    total_cost: total,
    mode,
    arena_active: arenaActive,
    category: 'arena_phase_strike'
  };
  if (previousMode){
    entry.mode_previous = previousMode;
  }
  const location = typeof ctx?.location === 'string' && ctx.location.trim()
    ? ctx.location.trim()
    : (typeof state.location === 'string' && state.location.trim() ? state.location.trim() : null);
  if (location){
    entry.location = location;
  }
  const ui = ensure_ui();
  const gmStyle = typeof ui?.gm_style === 'string' ? ui.gm_style.trim() : '';
  if (gmStyle){
    entry.gm_style = gmStyle;
  }
  if (typeof details.reason === 'string' && details.reason.trim()){
    entry.reason = details.reason.trim();
  }
  arenaPsiLog.push(entry);
  if (arenaPsiLog.length > PSI_LOG_LIMIT){
    arenaPsiLog.splice(0, arenaPsiLog.length - PSI_LOG_LIMIT);
  }
  return entry;
}

function log_alias_event(details = {}){
  const trace = ensure_alias_trace();
  const fallback = new Date().toISOString();
  const payload = { ...details };
  if (!payload.timestamp){
    payload.timestamp = fallback;
  }
  const normalized = normalize_alias_entry(payload, fallback);
  if (!normalized){
    throw new Error('AliasTrace: Alias oder Persona fehlen.');
  }
  trace.push(normalized);
  if (trace.length > ALIAS_TRACE_LIMIT){
    trace.splice(0, trace.length - ALIAS_TRACE_LIMIT);
  }
  return normalized;
}

function log_squad_radio(details = {}){
  const radioLog = ensure_squad_radio_log();
  const fallback = new Date().toISOString();
  const payload = { ...details };
  if (!payload.timestamp){
    payload.timestamp = fallback;
  }
  const normalized = normalize_radio_entry(payload, fallback);
  if (!normalized){
    throw new Error('SquadRadio: Nachricht fehlt.');
  }
  radioLog.push(normalized);
  if (radioLog.length > SQUAD_RADIO_LOG_LIMIT){
    radioLog.splice(0, radioLog.length - SQUAD_RADIO_LOG_LIMIT);
  }
  return normalized;
}

function record_npc_autoradio(size, mode){
  const normalizedSize = Number.isFinite(size) ? Math.max(0, Math.floor(size)) : 0;
  const presetParts = [`NPC-Autoradio aktiv (${normalizedSize}× Squad)`];
  const normalizedMode = typeof mode === 'string' ? mode.trim().toLowerCase() : 'mixed';
  if (normalizedMode === 'trigger'){
    presetParts.push('Trigger-Seeds bereit');
  } else if (normalizedMode === 'mixed'){
    presetParts.push('Mixed-Seeds bereit');
  }
  log_squad_radio({
    speaker: 'Kodex',
    channel: 'npc-team',
    message: presetParts.join(' · '),
    status: 'preset'
  });
}

function format_alias_trace_entry(entry){
  if (!entry) return '';
  const parts = [];
  let label = '';
  if (entry.persona && entry.cover){
    label = `${entry.persona} → ${entry.cover}`;
  } else if (entry.cover){
    label = entry.cover;
  } else if (entry.persona){
    label = entry.persona;
  }
  if (entry.status){
    label = label ? `${label} (${entry.status})` : entry.status;
  }
  if (label){
    parts.push(label);
  }
  const meta = [];
  if (Number.isFinite(entry.scene_index) && Number.isFinite(entry.scene_total)){
    meta.push(`Sz ${entry.scene_index}/${entry.scene_total}`);
  } else if (Number.isFinite(entry.scene_index)){
    meta.push(`Sz ${entry.scene_index}`);
  }
  if (entry.mission){
    meta.push(entry.mission);
  }
  if (entry.location){
    meta.push(entry.location);
  }
  if (entry.window){
    meta.push(entry.window);
  }
  if (meta.length){
    parts.push(meta.join(' · '));
  }
  if (entry.note){
    parts.push(entry.note);
  }
  return parts.length ? parts.join(' – ') : '';
}

function render_alias_trace_summary(limit = 4){
  const entries = ensure_alias_trace();
  if (!entries.length) return '';
  const recent = entries.slice(Math.max(0, entries.length - limit));
  const lines = [`Alias-Trace (${entries.length}×):`];
  recent.forEach((entry) => {
    const line = format_alias_trace_entry(entry);
    if (line){
      lines.push(`- ${line}`);
    }
  });
  return lines.join('\n');
}

function format_squad_radio_entry(entry){
  if (!entry) return '';
  const segments = [];
  const headerParts = [];
  if (entry.speaker){
    headerParts.push(entry.speaker);
  }
  if (entry.channel){
    headerParts.push(`#${entry.channel}`);
  }
  if (entry.status){
    headerParts.push(entry.status);
  }
  if (entry.severity){
    headerParts.push(entry.severity);
  }
  if (headerParts.length){
    segments.push(headerParts.join(' · '));
  }
  if (entry.message){
    segments.push(entry.message);
  }
  const meta = [];
  if (Number.isFinite(entry.scene_index)){
    meta.push(`Sz ${entry.scene_index}`);
  }
  if (entry.location){
    meta.push(entry.location);
  }
  if (entry.note){
    meta.push(entry.note);
  }
  if (meta.length){
    segments.push(meta.join(' · '));
  }
  return segments.length ? segments.join(' – ') : '';
}

function render_squad_radio_summary(limit = 5){
  const entries = ensure_squad_radio_log();
  if (!entries.length) return '';
  const recent = entries.slice(Math.max(0, entries.length - limit));
  const lines = [`Squad-Radio (${entries.length}×):`];
  recent.forEach((entry) => {
    const line = format_squad_radio_entry(entry);
    if (line){
      lines.push(`- ${line}`);
    }
  });
  return lines.join('\n');
}

function strip_quotes(value){
  if (typeof value !== 'string') return value;
  const trimmed = value.trim();
  const quotedDouble = trimmed.startsWith('"') && trimmed.endsWith('"');
  const quotedSingle = trimmed.startsWith("'") && trimmed.endsWith("'");
  if (quotedDouble || quotedSingle){
    return trimmed.slice(1, -1).trim();
  }
  return trimmed;
}

function split_pipe_segments(text){
  if (typeof text !== 'string') return [];
  return text.split('|').map(segment => strip_quotes(segment));
}

function parse_alias_payload(text){
  const segments = split_pipe_segments(text);
  const payload = {};
  let index = 0;
  segments.forEach((segment) => {
    if (!segment) return;
    const eq = segment.indexOf('=');
    if (eq > -1){
      const key = segment.slice(0, eq).trim().toLowerCase();
      const value = segment.slice(eq + 1).trim();
      switch (key){
        case 'persona':
        case 'identity':
        case 'agent':
        case 'profile':
          payload.persona = value;
          break;
        case 'alias':
        case 'cover':
        case 'legend':
        case 'role':
          payload.cover = value;
          break;
        case 'status':
        case 'state':
        case 'result':
          payload.status = value;
          break;
        case 'mission':
        case 'op':
        case 'job':
        case 'operation':
          payload.mission = value;
          break;
        case 'note':
        case 'details':
        case 'comment':
          payload.note = value;
          break;
        case 'location':
        case 'site':
        case 'zone':
          payload.location = value;
          break;
        case 'scene':
        case 'scene_index':
          payload.scene_index = Number.parseInt(value, 10);
          break;
        case 'scene_total':
        case 'scenes':
          payload.scene_total = Number.parseInt(value, 10);
          break;
        case 'window':
        case 'phase':
          payload.window = value;
          break;
        default:
          break;
      }
      return;
    }
    switch (index){
      case 0:
        if (!payload.persona){
          payload.persona = segment;
        }
        break;
      case 1:
        if (!payload.cover){
          payload.cover = segment;
        }
        break;
      case 2:
        if (!payload.status){
          payload.status = segment;
        }
        break;
      default:
        payload.note = payload.note ? `${payload.note}; ${segment}` : segment;
        break;
    }
    index += 1;
  });
  return payload;
}

function parse_radio_payload(text){
  const segments = split_pipe_segments(text);
  const payload = {};
  let index = 0;
  segments.forEach((segment) => {
    if (!segment) return;
    const eq = segment.indexOf('=');
    if (eq > -1){
      const key = segment.slice(0, eq).trim().toLowerCase();
      const value = segment.slice(eq + 1).trim();
      switch (key){
        case 'speaker':
        case 'from':
        case 'agent':
        case 'voice':
          payload.speaker = value;
          break;
        case 'channel':
        case 'band':
        case 'freq':
        case 'frequency':
          payload.channel = value;
          break;
        case 'message':
        case 'text':
        case 'content':
          payload.message = value;
          break;
        case 'status':
        case 'state':
        case 'tag':
          payload.status = value;
          break;
        case 'severity':
        case 'priority':
        case 'level':
          payload.severity = value;
          break;
        case 'note':
        case 'comment':
        case 'details':
          payload.note = value;
          break;
        case 'location':
        case 'zone':
        case 'site':
          payload.location = value;
          break;
        case 'scene':
        case 'scene_index':
          payload.scene_index = Number.parseInt(value, 10);
          break;
        default:
          break;
      }
      return;
    }
    switch (index){
      case 0:
        if (!payload.speaker){
          payload.speaker = segment;
        }
        break;
      case 1:
        if (!payload.channel){
          payload.channel = segment;
        }
        break;
      case 2:
        if (!payload.message){
          payload.message = segment;
        }
        break;
      case 3:
        if (!payload.status){
          payload.status = segment;
        }
        break;
      default:
        payload.note = payload.note ? `${payload.note}; ${segment}` : segment;
        break;
    }
    index += 1;
  });
  return payload;
}

function handleAliasCommand(raw){
  const cmd = raw.trim();
  const normalized = cmd.toLowerCase();
  if (normalized === '!alias' || normalized === '!alias status'){
    const summary = render_alias_trace_summary();
    return summary || 'Alias-Trace leer.';
  }
  if (normalized === '!alias clear'){
    const trace = ensure_alias_trace();
    trace.length = 0;
    return 'Alias-Trace geleert.';
  }
  if (normalized === '!alias help'){
    return (
      'Alias-Trace: `!alias log Persona|Cover|Status|Notiz` oder Felder via `key=value` setzen. '
      + '`!alias status` zeigt die Übersicht.'
    );
  }
  const m = cmd.match(/^!alias\s+log\s+(.+)/i);
  if (m){
    try {
      const entry = log_alias_event(parse_alias_payload(m[1]));
      const line = format_alias_trace_entry(entry) || 'Alias-Eintrag gespeichert.';
      return `Alias-Trace aktualisiert (${ensure_alias_trace().length}×): ${line}`;
    } catch (err){
      return err.message;
    }
  }
  return 'Alias-Befehl unbekannt. Nutzt `!alias help`.';
}

function handleRadioCommand(raw){
  const cmd = raw.trim();
  const normalized = cmd.toLowerCase();
  if (normalized === '!radio' || normalized === '!radio status'){
    const summary = render_squad_radio_summary();
    return summary || 'Squad-Radio-Log leer.';
  }
  if (normalized === '!radio clear'){
    const log = ensure_squad_radio_log();
    log.length = 0;
    return 'Squad-Radio-Log geleert.';
  }
  if (normalized === '!radio help'){
    return (
      'Squad-Radio: `!radio log Sprecher|Channel|Meldung|Status` oder Felder via `key=value`. '
      + '`!radio status` zeigt die letzten Einträge.'
    );
  }
  const m = cmd.match(/^!radio\s+log\s+(.+)/i);
  if (m){
    try {
      const entry = log_squad_radio(parse_radio_payload(m[1]));
      const line = format_squad_radio_entry(entry) || 'Funk-Log gespeichert.';
      return `Squad-Radio aktualisiert (${ensure_squad_radio_log().length}×): ${line}`;
    } catch (err){
      return err.message;
    }
  }
  return 'Radio-Befehl unbekannt. Nutzt `!radio help`.';
}

function foreshadow_entries(){
  return Array.isArray(state.logs?.foreshadow) ? state.logs.foreshadow : [];
}

function foreshadow_count(){
  return foreshadow_entries().length;
}

function foreshadow_requirement(ctx = state){
  const campaign = ctx?.campaign || {};
  const rawType = typeof campaign.type === 'string' ? campaign.type.trim().toLowerCase() : '';
  const phase = typeof ctx?.phase === 'string' ? ctx.phase.trim().toLowerCase() : '';
  if (rawType === 'rift' || (!rawType && phase === 'rift')){
    return 2;
  }
  if (
    rawType === 'core' ||
    rawType === 'preserve' ||
    rawType === 'story' ||
    (!rawType && phase === 'core')
  ){
    if (campaign.boss_allowed === false) return 0;
    return 4;
  }
  return 0;
}

function gate_progress_info(ctx = state){
  const flags = ctx?.logs?.flags || {};
  const snapshot = Number(flags.foreshadow_gate_snapshot);
  const live = Number(flags.foreshadow_gate_progress);
  const value = Number.isFinite(snapshot) && snapshot > 0
    ? Math.min(FORESHADOW_GATE_REQUIRED, Math.max(0, Math.floor(snapshot)))
    : Number.isFinite(live)
    ? Math.min(FORESHADOW_GATE_REQUIRED, Math.max(0, Math.floor(live)))
    : 0;
  return {
    value,
    expected: !!flags.foreshadow_gate_expected
  };
}

function foreshadow_status(ctx = state){
  const count = foreshadow_count();
  const required = foreshadow_requirement(ctx);
  const gate = gate_progress_info(ctx);
  const missionText = required > 0 ? `Mission FS ${count}/${required}` : `Foreshadow ${count}`;
  if (gate.expected || gate.value > 0){
    return `Gate ${gate.value}/${FORESHADOW_GATE_REQUIRED} · ${missionText}`;
  }
  return missionText;
}

function sync_foreshadow_progress(){
  const missionType = resolve_mission_type();
  const sceneTotal = resolve_scene_total(missionType);
  if (!state.scene){
    state.scene = { index: 0, foreshadows: 0, total: sceneTotal };
  } else if (!Number.isFinite(state.scene.total) || state.scene.total <= 0){
    state.scene.total = sceneTotal;
  }
  state.scene.foreshadows = foreshadow_count();
  return state.scene.foreshadows;
}

function register_foreshadow(token, details = {}){
  ensure_logs();
  const entries = foreshadow_entries();
  const normalized = typeof token === 'string' ? token.trim().toLowerCase() : '';
  if (!normalized) return null;
  const now = new Date().toISOString();
  let entry = entries.find(item => item.token === normalized);
  const message = typeof details.message === 'string' ? details.message.trim() : '';
  const tag = typeof details.tag === 'string' && details.tag.trim()
    ? details.tag.trim()
    : 'Foreshadow';
  const sceneIndex = Number.isFinite(details.scene)
    ? Number(details.scene)
    : Number.isFinite(state.scene?.index)
    ? state.scene.index
    : null;
  if (!entry){
    entry = {
      token: normalized,
      tag,
      message,
      scene: sceneIndex,
      first_seen: now,
      last_seen: now
    };
    entries.push(entry);
  } else {
    entry.last_seen = now;
    if (message && !entry.message){
      entry.message = message;
    }
    if (tag && entry.tag !== tag){
      entry.tag = tag;
    }
    if (Number.isFinite(sceneIndex) && !Number.isFinite(entry.scene)){
      entry.scene = sceneIndex;
    }
  }
  sync_foreshadow_progress();
  return entry;
}

function normalize_badge_density(value, fallback = 'standard'){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  if (['standard', 'dense', 'compact'].includes(normalized)){
    return normalized;
  }
  if (normalized === 'full') return 'standard';
  if (normalized === 'minimal') return 'compact';
  return fallback;
}

function normalize_output_pace(value, fallback = 'normal'){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  if (['normal', 'slow', 'fast'].includes(normalized)){
    return normalized;
  }
  if (normalized === 'rapid' || normalized === 'quick') return 'fast';
  if (normalized === 'steady' || normalized === 'default') return 'normal';
  return fallback;
}

function normalize_action_mode(value, fallback = DEFAULT_ACTION_MODE){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  if (!normalized) return fallback;
  if (['frei', 'free', 'full', 'open', 'uncut', 'gewalt'].includes(normalized)) return 'uncut';
  const actionModes = [
    'konform',
    'compliance',
    'safe',
    'standard',
    'fsk12',
    'fsk-12',
    'fsk 12',
    'teen',
    'pg-13',
    'off',
    'aus',
    'none',
    'zero'
  ];
  if (actionModes.includes(normalized)){
    return 'konform';
  }
  return fallback;
}

function normalize_howto_guard_hits(raw){
  if (!Array.isArray(raw)) return [];
  const normalized = [];
  for (const entry of raw){
    if (!entry) continue;
    if (typeof entry === 'string'){
      const note = entry.trim();
      if (note){
        normalized.push({ note });
      }
      continue;
    }
    if (typeof entry !== 'object' || Array.isArray(entry)) continue;
    const note = typeof entry.note === 'string' ? entry.note.trim() : '';
    if (!note) continue;
    const mode = normalize_action_mode(entry.action_mode || entry.mode, null);
    const phaseRaw = normalize_phase_value(entry.phase, '');
    const phase = ['core', 'transfer', 'rift'].includes(phaseRaw) ? phaseRaw : null;
    const sceneIndex = Number(entry.scene);
    const scene = Number.isFinite(sceneIndex) ? Math.max(0, Math.floor(sceneIndex)) : null;
    const capturedAt = typeof entry.captured_at === 'string' && entry.captured_at.trim()
      ? entry.captured_at.trim()
      : null;
    const record = { note };
    if (mode) record.action_mode = mode;
    if (phase) record.phase = phase;
    if (Number.isFinite(scene)) record.scene = scene;
    if (capturedAt) record.captured_at = capturedAt;
    normalized.push(record);
  }
  return normalized.slice(-32);
}

function clamp_team_size(value, { defaultValue = 1, allowZero = false } = {}){
  const numeric = asNumber(value);
  if (!Number.isFinite(numeric)) return defaultValue;
  const min = allowZero ? 0 : 1;
  const clamped = Math.min(5, Math.max(min, Math.floor(numeric)));
  return clamped;
}

function normalize_arena_queue_state(value, { active = false, phase } = {}){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  if (ARENA_QUEUE_STATES.includes(normalized)){
    return normalized;
  }
  if (phase === 'completed') return 'completed';
  return active ? 'active' : 'idle';
}

function normalize_arena_zone(value, { active = false } = {}){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  if (ARENA_ZONES.includes(normalized)){
    return normalized;
  }
  return active ? 'combat' : 'safe';
}

function normalize_arena_match_policy(value){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  if (ARENA_MATCH_POLICIES.includes(normalized)){
    return normalized;
  }
  if (['range', 'sim_range', 'simulation'].includes(normalized)){
    return 'sim';
  }
  if (['story', 'lore_fight', 'lore-kampf'].includes(normalized)){
    return 'lore';
  }
  return 'sim';
}

function normalize_phase_value(value, fallback = ''){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  if (!normalized) return fallback;
  if (ALLOWED_PHASES.includes(normalized)) return normalized;
  if (fallback){
    return fallback;
  }
  throw new Error(
    'SaveGuard: phase erwartet einen der Werte core|transfer|rift|pvp.'
  );
}

function normalize_voice_profile(value){
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
  const allowed = ['gm_third_person', 'gm_observer'];
  if (allowed.includes(normalized)) return normalized;
  return 'gm_third_person';
}

function normalize_modes_list(modes){
  const normalized = Array.isArray(modes)
    ? modes
        .map((entry) => (typeof entry === 'string' ? entry.trim().toLowerCase() : null))
        .filter(Boolean)
    : [];
  const result = [];
  DEFAULT_MODES.forEach((mode) => {
    if (!result.includes(mode)){
      result.push(mode);
    }
  });
  normalized.forEach((mode) => {
    if (!result.includes(mode)){
      result.push(mode);
    }
  });
  return result;
}

function ensure_ui(){
  if (!state.ui || typeof state.ui !== 'object'){
    state.ui = {
      gm_style: 'verbose',
      intro_seen: false,
      suggest_mode: false,
      dice: { debug_rolls: true },
      contrast: 'standard',
      badge_density: 'standard',
      output_pace: 'normal',
      voice_profile: 'gm_third_person',
      action_mode: DEFAULT_ACTION_MODE
    };
  }
  if (typeof state.ui.gm_style !== 'string'){
    state.ui.gm_style = 'verbose';
  }
  state.ui.intro_seen = !!state.ui.intro_seen;
  if (typeof state.ui.suggest_mode !== 'boolean'){
    state.ui.suggest_mode = false;
  }
  if (!state.ui.dice || typeof state.ui.dice !== 'object'){
    state.ui.dice = { debug_rolls: true };
  }
  state.ui.dice.debug_rolls = state.ui.dice.debug_rolls !== false;
  const contrast = typeof state.ui.contrast === 'string'
    ? state.ui.contrast.trim().toLowerCase()
    : '';
  if (!['standard', 'high'].includes(contrast)){
    state.ui.contrast = 'standard';
  } else {
    state.ui.contrast = contrast;
  }
  state.ui.action_mode = normalize_action_mode(state.ui.action_mode);
  state.ui.badge_density = normalize_badge_density(state.ui.badge_density);
  state.ui.output_pace = normalize_output_pace(state.ui.output_pace);
  state.ui.voice_profile = normalize_voice_profile(state.ui.voice_profile);
  return state.ui;
}

function action_mode_status(){
  const ui = ensure_ui();
  const label = ui.action_mode ? ui.action_mode.toUpperCase() : DEFAULT_ACTION_MODE.toUpperCase();
  return `Action-Contract → ${label} (persistiert)`;
}

function set_action_mode(raw){
  const ui = ensure_ui();
  ui.action_mode = normalize_action_mode(raw);
  ensure_action_contract();
  return action_mode_status();
}

function ensure_action_contract(){
  const ui = ensure_ui();
  ensure_logs();
  const flags = state.logs.flags;
  const actionMode = normalize_action_mode(ui.action_mode);
  ui.action_mode = actionMode;
  flags.platform_action_contract = {
    action_mode: actionMode,
    pattern: 'full_scene',
    loot_policy: 'full_loot',
    body_handling: 'protocol'
  };
  flags.howto_guard_hits = normalize_howto_guard_hits(flags.howto_guard_hits);
  return flags.platform_action_contract;
}

function log_action_contract_guard(note, opts = {}){
  const message = typeof note === 'string' ? note.trim() : '';
  if (!message){
    throw new Error('How-to-Guard: Notiz fehlt.');
  }
  const options = opts && typeof opts === 'object' ? opts : {};
  const contract = ensure_action_contract();
  const flags = state.logs.flags;
  const phaseRaw = normalize_phase_value(options.phase || state.phase, '');
  const phase = ['core', 'transfer', 'rift'].includes(phaseRaw) ? phaseRaw : null;
  const sceneValue = Number.isFinite(options.scene)
    ? Math.floor(options.scene)
    : Number.isFinite(state.scene?.index)
      ? Math.floor(state.scene.index)
      : null;
  const overrideMode = normalize_action_mode(options.action_mode || options.mode, null);
  const entry = {
    note: message,
    action_mode: overrideMode
      || contract?.action_mode
      || normalize_action_mode(state.ui?.action_mode),
    captured_at: new Date().toISOString()
  };
  if (phase) entry.phase = phase;
  if (sceneValue !== null) entry.scene = sceneValue;
  const hits = Array.isArray(flags.howto_guard_hits) ? flags.howto_guard_hits : [];
  hits.push(entry);
  flags.howto_guard_hits = normalize_howto_guard_hits(hits);
  return `How-to-Guard protokolliert (${flags.howto_guard_hits.length}×).`;
}

function accessibility_status(){
  const ui = ensure_ui();
  const parts = [];
  parts.push(`Kontrast: ${ui.contrast === 'high' ? 'hoch' : 'standard'}`);
  const badgeMap = { standard: 'standard', dense: 'dicht', compact: 'kompakt' };
  parts.push(`HUD-Badges: ${badgeMap[ui.badge_density] || 'voll'}`);
  const paceMap = { slow: 'langsam', normal: 'normal', fast: 'schnell' };
  parts.push(`Output-Takt: ${paceMap[ui.output_pace] || 'normal'}`);
  return [
    'Accessibility-Panel – verfügbare Optionen:',
    '- `!accessibility contrast [standard|high]`',
    '- `!accessibility badges [standard|dense|compact]`',
    '- `!accessibility pace [slow|normal|fast]`',
    '',
    `Aktueller Status: ${parts.join(' · ')}`
  ].join('\n');
}

function set_accessibility_option(option, value){
  const ui = ensure_ui();
  const normalizedOption = option.trim().toLowerCase();
  const normalizedValue = value.trim().toLowerCase();
  switch (normalizedOption){
    case 'contrast':
      if (!['standard', 'high'].includes(normalizedValue)){
        throw new Error('Kontrastoption unbekannt – nutze `standard` oder `high`.');
      }
      ui.contrast = normalizedValue;
      hud_toast(
        normalizedValue === 'high' ? 'HUD-Kontrast erhöht.' : 'HUD-Kontrast normal.',
        'ACCESS'
      );
      break;
    case 'badges':
    case 'badge':
      ui.badge_density = normalize_badge_density(normalizedValue, null);
      if (!ui.badge_density){
        throw new Error('Badge-Dichte unbekannt – wähle `standard`, `dense` oder `compact`.');
      }
      hud_toast(`HUD-Badges → ${ui.badge_density}`, 'ACCESS');
      break;
    case 'pace':
      if (!['slow', 'normal', 'fast'].includes(normalizedValue)){
        throw new Error('Tempo unbekannt – `slow`, `normal` oder `fast` sind erlaubt.');
      }
      ui.output_pace = normalize_output_pace(normalizedValue);
      hud_toast(`Output-Takt → ${normalizedValue}`, 'ACCESS');
      break;
    default:
      throw new Error('Unbekannte Accessibility-Option.');
  }
  return accessibility_status();
}

// Echte Legacy-Geld-Toepfe (NICHT cu/credits - die sind der berechnete
// View-Spiegel). Werden in fold_legacy_pool_into_characters() beim Import
// konservativ ins Anker-Wallet gefaltet. Im Live-Betrieb wird KEIN gespeicherter
// Topf mehr gelesen (resolve_primary_currency = Summe Wallets).
const ECONOMY_LEGACY_POOL_KEYS = ['hq_pool', 'balance', 'assets'];

function normalize_primary_currency(value){
  const numeric = asNumber(value);
  if (numeric === null) return null;
  const rounded = Math.round(numeric);
  return rounded < 0 ? 0 : rounded;
}

// Primary Currency = berechneter VIEW = Summe aller Wallet-Balances.
// KEIN gespeichertes Topf-Feld mehr (Wallet-SSOT). sum_wallet_balances ist
// eine function-Deklaration weiter unten -> Hoisting greift.
function resolve_primary_currency(economy){
  if (!economy || typeof economy !== 'object'){
    return 0;
  }
  const { total } = sum_wallet_balances(economy.wallets);
  return total;
}

function record_currency_sync(reason, before, after, meta = {}){
  const reasonText = typeof reason === 'string' && reason.trim() ? reason.trim() : null;
  if (!reasonText) return null;
  const previous = normalize_primary_currency(before);
  const next = normalize_primary_currency(after);
  const beforeAmount = previous === null ? 0 : previous;
  const afterAmount = next === null ? 0 : next;
  if (beforeAmount === afterAmount) return null;
  const payload = {
    reason: reasonText,
    before: beforeAmount,
    after: afterAmount,
    delta: afterAmount - beforeAmount
  };
  if (meta && typeof meta === 'object' && !Array.isArray(meta)){
    const cleanMeta = {};
    if (typeof meta.note === 'string' && meta.note.trim()){
      cleanMeta.note = meta.note.trim();
    }
    if (typeof meta.source === 'string' && meta.source.trim()){
      cleanMeta.source = meta.source.trim();
    }
    if (Object.keys(cleanMeta).length){
      payload.meta = cleanMeta;
    }
  }
  return record_trace('currency_sync', payload);
}

// Spiegelt den View (Summe der Wallets) nach economy.cu/credits. Der override-
// Parameter ist Legacy und wird IGNORIERT: die Geldaenderung muss VORHER in den
// Wallets passiert sein, dann ist der Spiegel automatisch korrekt.
function sync_primary_currency(economy, override, trace){
  if (!economy || typeof economy !== 'object'){
    return 0;
  }
  const before = Number.isFinite(economy.cu) ? economy.cu : 0;
  const amount = resolve_primary_currency(economy); // = Summe Wallets
  economy.cu = amount;
  economy.credits = amount;
  const traceReason = typeof trace === 'object' && !Array.isArray(trace)
    ? trace.reason || trace.event || trace.type
    : trace;
  record_currency_sync(traceReason, before, amount, typeof trace === 'object' ? trace : null);
  return amount;
}

function ensure_economy(){
  if (!state.economy || typeof state.economy !== 'object'){
    state.economy = {};
  }
  const economy = state.economy;
  ensure_wallets();              // ZUERST - der View haengt davon ab
  sync_primary_currency(economy); // economy.cu/credits = Summe Wallets
  // Hinweis: der Live-View liest `hq_pool` nie (resolve_primary_currency =
  // Summe Wallets). Die Legacy-Topf-Faltung passiert auf Daten-Ebene in
  // fold_legacy_pool_into_characters() (via migrate_save), der Export-Strip in
  // prepare_save_economy().
  return economy;
}

function normalize_wallet_id(raw){
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  return trimmed || null;
}

function normalize_wallet_record(entry){
  if (entry === null || entry === undefined) return null;
  if (typeof entry === 'number'){
    const balance = Math.max(0, Math.round(entry));
    return { balance, name: null };
  }
  if (typeof entry !== 'object' || Array.isArray(entry)){
    return null;
  }
  const amount = asNumber(entry.balance ?? entry.amount ?? entry.cu ?? entry.value ?? entry.delta);
  if (amount === null){
    return null;
  }
  const balance = Math.max(0, Math.round(amount));
  const name = typeof entry.name === 'string' && entry.name.trim() ? entry.name.trim() : null;
  return { balance, name };
}

function ensure_wallets(){
  const economy = state.economy || (state.economy = {});
  const wallets = economy.wallets;
  const normalized = {};
  if (wallets && typeof wallets === 'object' && !Array.isArray(wallets)){
    for (const [key, value] of Object.entries(wallets)){
      const id = normalize_wallet_id(key);
      if (!id) continue;
      const record = normalize_wallet_record(value);
      if (!record) continue;
      normalized[id] = {
        balance: record.balance,
        name: record.name
      };
    }
  }
  economy.wallets = normalized;
  return normalized;
}

function merge_wallet_sets(hostWallets, incomingWallets, noteConflict){
  const merged = {};
  const normalizeEntry = ([id, record]) => {
    const normalizedId = normalize_wallet_id(id);
    const normalizedRecord = normalize_wallet_record(record);
    if (!normalizedId || !normalizedRecord){
      return null;
    }
    return [normalizedId, normalizedRecord];
  };

  const hostEntries = hostWallets && typeof hostWallets === 'object' && !Array.isArray(hostWallets)
    ? Object.entries(hostWallets).map(normalizeEntry).filter(Boolean)
    : [];
  const incomingEntries = incomingWallets
    && typeof incomingWallets === 'object'
    && !Array.isArray(incomingWallets)
      ? Object.entries(incomingWallets).map(normalizeEntry).filter(Boolean)
      : [];

  for (const [id, record] of hostEntries){
    merged[id] = { ...record };
  }

  for (const [id, record] of incomingEntries){
    const target = merged[id];
    if (!target){
      merged[id] = { ...record };
      continue;
    }

    const hostBalance = Number.isFinite(target.balance) ? target.balance : 0;
    const incomingBalance = Number.isFinite(record.balance) ? record.balance : 0;
    const hostName = typeof target.name === 'string' && target.name.trim() ? target.name.trim() : null;
    const incomingName = typeof record.name === 'string' && record.name.trim() ? record.name.trim() : null;
    const resolvedName = hostName || incomingName || null;
    const differs = hostBalance !== incomingBalance || (incomingName && incomingName !== hostName);

    merged[id] = {
      balance: hostBalance,
      name: resolvedName
    };

    if (differs && typeof noteConflict === 'function'){
      noteConflict({
        field: 'wallet',
        source: { balance: incomingBalance, name: incomingName },
        target: { balance: hostBalance, name: hostName },
        mode: 'merge',
        note: `Wallet union: Session-Anker-Werte bevorzugt (${id})`
      });
    }
  }

  return merged;
}

function wallet_lookup(){
  ensure_wallets();
  const economy = state.economy;
  return economy.wallets;
}

function get_wallet_record(id, label){
  if (!id) return null;
  const wallets = wallet_lookup();
  let record = wallets[id];
  if (!record){
    record = { balance: 0, name: label || null };
    wallets[id] = record;
  } else if (!record.name && label){
    record.name = label;
  }
  return record;
}

function ensure_psi_buffer_flag(target){
  if (!target || typeof target !== 'object'){
    return target;
  }
  if (target.psi_buffer === undefined){
    target.psi_buffer = true;
  }
  return target;
}

function ensure_character(){
  state.character ||= {};
  const character = state.character;
  if (character.self_reflection === undefined){
    const persisted = state.logs?.flags?.self_reflection;
    character.self_reflection = persisted === false ? false : true;
  } else if (state.logs?.flags && typeof state.logs.flags.self_reflection === 'boolean'){
    character.self_reflection = state.logs.flags.self_reflection;
  }
  if (!character.rank){
    character.rank = 'Rekrut';
  }
  if (!character.cooldowns || typeof character.cooldowns !== 'object'){
    character.cooldowns = {};
  }
  character.modes = normalize_modes_list(character.modes);
  ensure_psi_buffer_flag(character);
  return character;
}

function ensure_team(){
  state.team ||= {};
  const team = state.team;
  team.stress = Number.isFinite(team.stress) ? team.stress : 0;
  team.psi_heat = Number.isFinite(team.psi_heat) ? team.psi_heat : 0;
  if (typeof team.status !== 'string'){ team.status = 'ready'; }
  if (!team.cooldowns || typeof team.cooldowns !== 'object'){ team.cooldowns = {}; }
  ensure_psi_buffer_flag(team);
  if (!Array.isArray(team.members)){
    team.members = [];
  }
  team.members.forEach((member) => {
    ensure_psi_buffer_flag(member);
  });
  return team;
}

function ensure_party(){
  state.party ||= {};
  const party = state.party;
  if (!Array.isArray(party.characters)){
    party.characters = [];
  } else {
    party.characters = party.characters.filter(entry => entry && typeof entry === 'object');
  }
  party.characters.forEach((member) => {
    ensure_psi_buffer_flag(member);
  });
  return party;
}

function resolve_team_size(ctx = state){
  const campaignSize = asNumber(ctx?.campaign?.team_size);
  if (campaignSize !== null && campaignSize > 0){
    return clamp_team_size(campaignSize, { allowZero: false });
  }
  const partySize = Array.isArray(ctx?.party?.characters) ? ctx.party.characters.length : null;
  if (Number.isFinite(partySize) && partySize > 0){
    return clamp_team_size(partySize, { allowZero: false });
  }
  const teamSize = Array.isArray(ctx?.team?.members) ? ctx.team.members.length : null;
  if (Number.isFinite(teamSize) && teamSize > 0){
    return clamp_team_size(teamSize, { allowZero: false });
  }
  return 1;
}

function normalize_arc_timeline_entries(entries){
  if (!Array.isArray(entries)){
    return [];
  }
  return entries
    .map((entry) => {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null;
      const record = clone_plain_object(entry);
      const id = typeof record.id === 'string' && record.id.trim() ? record.id.trim() : null;
      const epoch = typeof record.epoch === 'string' && record.epoch.trim()
        ? record.epoch.trim()
        : null;
      const label = typeof record.label === 'string' && record.label.trim()
        ? record.label.trim()
        : null;
      if (!id && !epoch && !label) return null;
      const normalized = {};
      if (id) normalized.id = id;
      if (epoch) normalized.epoch = epoch;
      if (label) normalized.label = label;
      return normalized;
    })
    .filter(Boolean);
}

function ensure_arc_dashboard(){
  state.arc_dashboard ||= {};
  const dash = state.arc_dashboard;
  if (!Array.isArray(dash.offene_seeds)){
    dash.offene_seeds = [];
  } else {
    dash.offene_seeds = dash.offene_seeds
      .map((entry) => {
        if (entry && typeof entry === 'object'){
          return clone_plain_object(entry);
        }
        if (typeof entry === 'string'){
          const trimmed = entry.trim();
          return trimmed ? trimmed : null;
        }
        return null;
      })
      .filter(entry => entry !== null);
  }
  if (!dash.fraktionen || typeof dash.fraktionen !== 'object' || Array.isArray(dash.fraktionen)){
    dash.fraktionen = {};
  } else {
    const normalized = {};
    for (const [key, value] of Object.entries(dash.fraktionen)){
      const record = value && typeof value === 'object' ? clone_plain_object(value) : {};
      if (Array.isArray(record.interventions)){
        record.interventions = sanitize_intervention_entries(record.interventions)
          .map(entry => ({ ...entry }));
      } else {
        record.interventions = [];
      }
      if (record.last_intervention){
        const last = normalize_intervention_entry(
          record.last_intervention,
          record.last_intervention?.timestamp,
          { fillDefaults: false }
        );
        record.last_intervention = last || null;
      } else {
        record.last_intervention = null;
      }
      normalized[key] = record;
    }
    dash.fraktionen = normalized;
  }
  if (!Array.isArray(dash.fragen)){
    dash.fragen = [];
  } else {
    dash.fragen = dash.fragen.map(entry => (
      entry && typeof entry === 'object'
        ? clone_plain_object(entry)
        : entry
    ));
  }
  dash.timeline = normalize_arc_timeline_entries(dash.timeline);
  return dash;
}

function update_arc_dashboard_intervention(entry){
  const dash = ensure_arc_dashboard();
  dash.fraktionen ||= {};
  const factionKey = typeof entry.faction === 'string' && entry.faction.trim()
    ? entry.faction.trim()
    : 'unbekannt';
  const mapKey = factionKey.toLowerCase();
  const record = dash.fraktionen[mapKey] && typeof dash.fraktionen[mapKey] === 'object'
    ? dash.fraktionen[mapKey]
    : {};
  if (!record.id){
    record.id = mapKey;
  }
  if (factionKey && !record.name){
    record.name = factionKey;
  }
  const history = Array.isArray(record.interventions) ? record.interventions.slice() : [];
  const snapshot = { timestamp: entry.timestamp, result: entry.result };
  if (entry.impact){
    snapshot.impact = entry.impact;
  }
  if (entry.note){
    snapshot.note = entry.note;
  }
  if (entry.phase){
    snapshot.phase = entry.phase;
  }
  if (entry.location){
    snapshot.location = entry.location;
  }
  if (Number.isFinite(entry.scene_index)){
    snapshot.scene_index = entry.scene_index;
  }
  if (Number.isFinite(entry.scene_total)){
    snapshot.scene_total = entry.scene_total;
  }
  if (Number.isFinite(entry.mission)){
    snapshot.mission = entry.mission;
  }
  if (Number.isFinite(entry.episode)){
    snapshot.episode = entry.episode;
  }
  if (entry.arc){
    snapshot.arc = entry.arc;
  }
  if (entry.severity){
    snapshot.severity = entry.severity;
  }
  if (entry.observer !== undefined){
    snapshot.observer = !!entry.observer;
  }
  if (entry.escalated !== undefined){
    snapshot.escalated = !!entry.escalated;
  }
  history.push(snapshot);
  if (history.length > 6){
    history.splice(0, history.length - 6);
  }
  record.interventions = history;
  record.last_intervention = snapshot;
  record.last_result = entry.result;
  record.last_updated = entry.timestamp;
  dash.fraktionen[mapKey] = record;
  return record;
}

function ensure_initiative(){
  if (!state.initiative || typeof state.initiative !== 'object'){
    state.initiative = {};
  }
  const initiative = state.initiative;
  if (!Array.isArray(initiative.order)){
    initiative.order = [];
  } else {
    initiative.order = initiative.order
      .filter(entry => entry !== undefined && entry !== null)
      .map(entry => (typeof entry === 'object' ? clone_plain_object(entry) : entry));
  }
  if (typeof initiative.active_id === 'string'){
    const trimmed = initiative.active_id.trim();
    initiative.active_id = trimmed.length ? trimmed : null;
  } else {
    initiative.active_id = null;
  }
  return initiative;
}

function normalize_hud_timer(entry){
  if (entry === undefined || entry === null) return null;
  if (typeof entry === 'string'){
    const label = entry.trim();
    return label ? { label } : null;
  }
  if (typeof entry !== 'object') return null;
  const normalized = clone_plain_object(entry);
  if (typeof normalized.id === 'string'){
    const trimmed = normalized.id.trim();
    normalized.id = trimmed.length ? trimmed : undefined;
  }
  if (typeof normalized.label === 'string'){
    const trimmed = normalized.label.trim();
    normalized.label = trimmed.length ? trimmed : undefined;
  }
  if (typeof normalized.tag === 'string'){
    const trimmed = normalized.tag.trim();
    normalized.tag = trimmed.length ? trimmed : undefined;
  }
  if (!Number.isFinite(normalized.remaining)) delete normalized.remaining;
  if (!Number.isFinite(normalized.total)) delete normalized.total;
  if (normalized.paused !== true) delete normalized.paused;
  if (normalized.critical !== true) delete normalized.critical;
  if (typeof normalized.style === 'string'){
    const trimmed = normalized.style.trim();
    normalized.style = trimmed.length ? trimmed : undefined;
  }
  if (typeof normalized.notes === 'string'){
    const trimmed = normalized.notes.trim();
    normalized.notes = trimmed.length ? trimmed : undefined;
  }
  Object.keys(normalized).forEach(key => {
    if (normalized[key] === undefined) delete normalized[key];
  });
  return Object.keys(normalized).length ? normalized : {};
}

function ensure_hud_state(){
  if (!state.hud || typeof state.hud !== 'object'){
    state.hud = {};
  }
  const hud = state.hud;
  if (!Array.isArray(hud.timers)){
    hud.timers = [];
  } else {
    hud.timers = hud.timers
      .map(normalize_hud_timer)
      .filter(entry => entry !== null);
  }
  return hud;
}

function ensure_mission(){
  state.mission ||= {};
  const mission = state.mission;
  if (typeof mission.id !== 'string'){ mission.id = mission.id ?? null; }
  if (typeof mission.objective !== 'string'){ mission.objective = mission.objective ?? null; }
  if (!mission.clock || typeof mission.clock !== 'object'){ mission.clock = {}; }
  if (!Array.isArray(mission.timers)){ mission.timers = []; }
  return mission;
}

function ensure_runtime_flags(){
  state.flags ||= {};
  if (!state.flags.runtime || typeof state.flags.runtime !== 'object'){ state.flags.runtime = {}; }
  const runtimeFlags = state.flags.runtime;
  if (typeof runtimeFlags.skip_entry_choice !== 'boolean'){
    runtimeFlags.skip_entry_choice = false;
  } else {
    runtimeFlags.skip_entry_choice = !!runtimeFlags.skip_entry_choice;
  }
  if (runtimeFlags.physicality_guard !== false){
    runtimeFlags.physicality_guard = true;
  }
  runtimeFlags.voice_profile = normalize_voice_profile(runtimeFlags.voice_profile);
  return runtimeFlags;
}

function normalize_atmosphere_contract_capture(raw){
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const normalized = {};
  for (const [phaseKey, entry] of Object.entries(raw)){
    const phase = normalize_phase_value(phaseKey);
    if (!['core', 'transfer', 'rift'].includes(phase)) continue;
    const record = entry && typeof entry === 'object' && !Array.isArray(entry) ? entry : {};
    const lines = Array.isArray(record.lines)
      ? record.lines
          .map(line => (typeof line === 'string' ? line.trim() : ''))
          .filter(Boolean)
          .slice(0, 12)
      : [];
    const bannedTerms = record.banned_terms
      && typeof record.banned_terms === 'object'
      && !Array.isArray(record.banned_terms)
        ? record.banned_terms
        : {};
    const statusRaw = typeof bannedTerms.status === 'string'
      ? bannedTerms.status.trim().toUpperCase()
      : '';
    const status = statusRaw === 'PASS' || statusRaw === 'FAIL' ? statusRaw : null;
    const hits = Array.isArray(bannedTerms.hits)
      ? bannedTerms.hits
          .map(term => (typeof term === 'string' ? term.trim() : ''))
          .filter(Boolean)
      : [];
    const hudToasts = Number.isFinite(record.hud_toasts)
      ? Math.max(0, Math.floor(record.hud_toasts))
      : null;
    const capturedAt = typeof record.captured_at === 'string' && record.captured_at.trim()
      ? record.captured_at.trim()
      : null;
    const normalizedRecord = {};
    if (lines.length) normalizedRecord.lines = lines;
    if (status || hits.length){
      const bannedRecord = {};
      if (status) bannedRecord.status = status;
      if (hits.length) bannedRecord.hits = hits;
      normalizedRecord.banned_terms = bannedRecord;
    }
    if (hudToasts !== null) normalizedRecord.hud_toasts = hudToasts;
    if (capturedAt) normalizedRecord.captured_at = capturedAt;
    if (Object.keys(normalizedRecord).length){
      normalized[phase] = normalizedRecord;
    }
  }
  return Object.keys(normalized).length ? normalized : null;
}

function normalize_qa_flags(flags){
  const base = flags && typeof flags === 'object' && !Array.isArray(flags)
    ? { ...flags }
    : {};
  base.qa_mode = !!base.qa_mode;
  const addressingRaw = typeof base.qa_addressing === 'string'
    ? base.qa_addressing.trim().toLowerCase()
    : '';
  base.qa_addressing = addressingRaw || null;
  const playerCount = Number(base.qa_player_count);
  base.qa_player_count = Number.isFinite(playerCount) && playerCount > 0
    ? Math.max(1, Math.floor(playerCount))
    : null;
  base.qa_dispatch_seen = base.qa_mode && !!base.qa_dispatch_seen;
  base.qa_debrief = base.qa_mode && !!base.qa_debrief;
  return base;
}

function assert_atmosphere_contract_capture(){
  const flags = state?.logs?.flags;
  if (!flags?.qa_mode) return null;
  const capture = normalize_atmosphere_contract_capture(flags.atmosphere_contract_capture);
  const phases = ['core', 'transfer', 'rift'];
  const missing = [];
  const invalid = [];
  if (!capture){
    throw new Error('QA-Mode: Atmosphere-Contract-Capture fehlt (core/transfer/rift).');
  }
  for (const phase of phases){
    const entry = capture[phase];
    if (!entry){
      missing.push(phase);
      continue;
    }
    const lines = Array.isArray(entry.lines) ? entry.lines : [];
    const lineCount = lines.length;
    if (lineCount < 8 || lineCount > 12){
      invalid.push(`${phase}: lines ${lineCount}/8–12`);
    }
    const banned = entry.banned_terms && typeof entry.banned_terms === 'object'
      ? entry.banned_terms
      : {};
    const status = typeof banned.status === 'string' ? banned.status.trim() : '';
    if (!status){
      invalid.push(`${phase}: banned_terms.status fehlt`);
    }
    if (!Number.isFinite(entry.hud_toasts)){
      invalid.push(`${phase}: hud_toasts fehlt`);
    }
  }
  if (missing.length || invalid.length){
    const details = [
      missing.length ? `fehlende Phasen: ${missing.join(', ')}` : null,
      invalid.length ? `Invalid: ${invalid.join(' | ')}` : null
    ].filter(Boolean).join(' · ');
    throw new Error(`QA-Mode: Atmosphere-Contract-Capture unvollständig (${details}).`);
  }
  flags.atmosphere_contract_capture = capture;
  return capture;
}

function ensure_atmosphere_contract(){
  const runtimeFlags = ensure_runtime_flags();
  const ui = ensure_ui();
  ui.voice_profile = runtimeFlags.voice_profile || ui.voice_profile;
  runtimeFlags.voice_profile = normalize_voice_profile(ui.voice_profile);
  runtimeFlags.physicality_guard = runtimeFlags.physicality_guard !== false;
  state.logs ||= {};
  state.logs.flags ||= {};
  state.logs.flags.hud_scene_usage ||= {};
  state.logs.flags.atmosphere_contract = {
    voice_profile: runtimeFlags.voice_profile,
    physicality_guard: runtimeFlags.physicality_guard,
    default_modes: normalize_modes_list(state.character?.modes),
    hud_limit: { per_scene: HUD_SCENE_TOAST_LIMIT, narrative_ratio: '80/20' },
    banned_terms: ATMOSPHERE_BANNED_TERMS
  };
  const capture = normalize_atmosphere_contract_capture(
    state.logs.flags.atmosphere_contract_capture
  );
  if (capture){
    state.logs.flags.atmosphere_contract_capture = capture;
  } else if (state.logs.flags.atmosphere_contract_capture !== undefined){
    delete state.logs.flags.atmosphere_contract_capture;
  }
  ensure_action_contract();
  return state.logs.flags.atmosphere_contract;
}

function ensure_cooldowns(){
  const character = ensure_character();
  return character.cooldowns;
}

function set_cooldown(name, rounds){
  const pool = ensure_cooldowns();
  if (!Number.isFinite(rounds) || rounds <= 0){
    delete pool[name];
    return 0;
  }
  pool[name] = rounds;
  return rounds;
}

function get_cooldown(name){
  const pool = ensure_cooldowns();
  return pool[name] ?? 0;
}

function activate_tk_melee_cooldown(rounds = 1){
  const applied = set_cooldown('tk_melee', rounds);
  const msg = applied > 0
    ? `TK-Nahkampf kühlt ab – ${applied} Runde Sperre.`
    : 'TK-Nahkampf bereit.';
  hud_toast(msg, '🌀');
  return applied;
}

function clear_tk_melee_cooldown(){
  const wasActive = get_cooldown('tk_melee') > 0;
  set_cooldown('tk_melee', 0);
  if (wasActive){
    hud_toast('TK-Nahkampf wieder frei – Fokus stabil.', '🌀');
  }
  return wasActive;
}

function self_reflection_enabled(){
  ensure_logs();
  const flags = state.logs.flags;
  if (typeof flags.self_reflection === 'boolean'){
    return flags.self_reflection;
  }
  const character = ensure_character();
  return character.self_reflection !== false;
}

function set_self_reflection(on, opts = {}){
  const options = opts && typeof opts === 'object' ? opts : {};
  const enabled = !!on;
  const character = ensure_character();
  character.self_reflection = enabled;
  ensure_logs();
  const flags = state.logs.flags || (state.logs.flags = {});
  const statusTag = options.tag || (enabled ? 'SF-ON' : 'SF-OFF');
  const defaultMessage = enabled
    ? 'Self-Reflection aktiv – introspektive Sequenzen frei.'
    : 'Self-Reflection deaktiviert – Fokus bleibt extern.';
  const message = options.message || defaultMessage;
  const timestamp = typeof options.timestamp === 'string'
    ? options.timestamp
    : new Date().toISOString();
  flags.self_reflection = enabled;
  flags.self_reflection_off = !enabled;
  flags.self_reflection_changed_at = timestamp;
  flags.self_reflection_last_change_reason = options.reason || null;
  if (!options.silent){
    hud_toast(message, statusTag);
  }
  return { status: statusTag, message, timestamp };
}

function auto_reset_self_reflection(reason = 'mission_end', opts = {}){
  const options = opts && typeof opts === 'object' ? opts : {};
  const timestamp = typeof options.timestamp === 'string'
    ? options.timestamp
    : new Date().toISOString();
  const message = options.message || 'SF-ON (auto-reset)';
  const tag = options.tag || 'SF-ON';
  const episode = Number.isFinite(state.campaign?.episode)
    ? Math.max(0, Math.floor(state.campaign.episode))
    : null;
  const mission = Number.isFinite(state.campaign?.mission)
    ? Math.max(0, Math.floor(state.campaign.mission))
    : null;
  const missionRef = episode && mission
    ? `EP${String(episode).padStart(2, '0')}-MS${String(mission).padStart(2, '0')}`
    : null;

  set_self_reflection(true, {
    ...options,
    reason,
    tag,
    message,
    timestamp,
    silent: options.silent === true ? true : options.silent === false ? false : true
  });

  ensure_logs();
  const flags = state.logs.flags;
  flags.self_reflection_auto_reset_at = timestamp;
  flags.self_reflection_auto_reset_reason = reason;

  if (options.history_entry !== false && missionRef){
    const history = Array.isArray(state.logs.self_reflection_history)
      ? state.logs.self_reflection_history
      : [];
    if (!Array.isArray(state.logs.self_reflection_history)){
      state.logs.self_reflection_history = history;
    }
    history.push({ mission_ref: missionRef, reason, ts: timestamp });
  }

  return { mission_ref: missionRef, timestamp };
}

function suggest_mode_enabled(){
  const ui = ensure_ui();
  return !!ui.suggest_mode;
}

function set_suggest_mode(on){
  const ui = ensure_ui();
  const enabled = !!on;
  ui.suggest_mode = enabled;
  const character = ensure_character();
  const modes = normalize_modes_list(character.modes);
  const hasSuggest = modes.includes('suggest');
  if (enabled && !hasSuggest){
    modes.push('suggest');
  }
  if (!enabled && hasSuggest){
    const filtered = modes.filter((entry) => entry !== 'suggest');
    character.modes = normalize_modes_list(filtered);
  } else {
    character.modes = modes;
  }
  const statusTag = enabled ? 'SUG-ON' : 'SUG-OFF';
  const message = enabled
    ? 'Suggest-Modus aktiv – Kodex liefert auf Anfrage kurze Vorschläge.'
    : 'Ask-Modus aktiv – Kodex reagiert nur auf direkte Fragen.';
  hud_toast(message, statusTag);
  return { status: statusTag, message };
}

function sync_suggest_preferences(ctx = state){
  if (!ctx || typeof ctx !== 'object') return false;
  const ui = ensure_ui();
  const character = ensure_character();
  const modes = normalize_modes_list(character.modes);
  const modeFlag = modes.includes('suggest');
  const uiFlag = !!ui.suggest_mode;
  const enabled = modeFlag || uiFlag;
  ui.suggest_mode = enabled;
  if (enabled && !modeFlag){
    modes.push('suggest');
  }
  if (!enabled && modeFlag){
    const filtered = modes.filter((entry) => entry !== 'suggest');
    character.modes = normalize_modes_list(filtered);
  } else {
    character.modes = modes;
  }
  return enabled;
}

function reset_hud_usage(){
  ensure_logs();
  state.logs.flags.hud_scene_usage = {};
}

function register_hud_usage(tag, options = {}){
  const { priority = false } = options;
  ensure_logs();
  const sceneIndex = Number.isFinite(state.scene?.index) ? state.scene.index : null;
  if (sceneIndex === null) return;
  const usage = state.logs.flags.hud_scene_usage;
  const key = String(sceneIndex);
  const record = usage[key] && typeof usage[key] === 'object'
    ? { ...usage[key] }
    : { count: 0, tags: {} };
  const isEntry = tag && tag.toUpperCase() === 'ENTRY';
  const increment = priority && !isEntry ? 0 : 1;
  record.count = Math.max(0, Number.isFinite(record.count) ? Math.floor(record.count) : 0)
    + increment;
  record.limit = HUD_SCENE_TOAST_LIMIT;
  if (!record.tags || typeof record.tags !== 'object' || Array.isArray(record.tags)){
    record.tags = {};
  }
  record.tags[tag] = (record.tags[tag] || 0) + 1;
  usage[key] = record;
}

function ensure_hud_usage_record(sceneIndex){
  ensure_logs();
  if (!Number.isFinite(sceneIndex)) return null;
  const usage = state.logs.flags.hud_scene_usage;
  const key = String(sceneIndex);
  const record = usage[key] && typeof usage[key] === 'object'
    ? { ...usage[key] }
    : { count: 0, tags: {} };
  const tags = record.tags && typeof record.tags === 'object' && !Array.isArray(record.tags)
    ? { ...record.tags }
    : {};
  const normalized = {
    count: Math.max(0, Number.isFinite(record.count) ? Math.floor(record.count) : 0),
    limit: HUD_SCENE_TOAST_LIMIT,
    tags
  };
  usage[key] = normalized;
  return normalized;
}

function hud_event(event, details = {}){
  ensure_logs();
  const normalized = normalize_hud_event_entry({ ...details, event }, new Date().toISOString());
  if (!normalized){
    return null;
  }
  state.logs.hud.push(normalized);
  if (state.logs.hud.length > 64){
    state.logs.hud = state.logs.hud.slice(state.logs.hud.length - 64);
  }
  record_trace('hud_event', normalized);
  return normalized;
}

function emit_toast(message, tag = 'HUD', options = {}){
  const { respect_budget = true, priority = false } = options;
  const log = ensure_logs();
  const normalizedTag = typeof tag === 'string' && tag.trim() ? tag.trim() : 'HUD';
  const cleanedMessage = (message ?? '').toString().trim();
  const sceneIndex = Number.isFinite(state.scene?.index) ? state.scene.index : null;
  const usage = ensure_hud_usage_record(sceneIndex);
  const isPriorityToast = priority || HUD_PRIORITY_TAGS.has(normalizedTag.toUpperCase());
  const applyBudget = respect_budget && usage && !isPriorityToast;
  if (applyBudget && usage.count >= HUD_SCENE_TOAST_LIMIT){
    const action = usage.tags[normalizedTag] ? 'merged' : 'suppressed';
    const suppressionEntry = {
      tag: normalizedTag,
      message: cleanedMessage,
      suppressed: true,
      action,
      reason: 'budget'
    };
    record_trace('toast_suppressed', {
      tag: normalizedTag,
      message: cleanedMessage.slice(0, 200),
      action,
      reason: 'budget',
      qa_mode: !!state.logs?.flags?.qa_mode,
      hud_scene_usage: {
        count: usage.count,
        limit: usage.limit,
        tags: { ...usage.tags }
      }
    });
    const updated = sanitize_hud_entries([...log, suppressionEntry]);
    state.logs.hud = updated;
    return { id: null, ...suppressionEntry };
  }
  hudSequence = (hudSequence + 1) % 10000;
  const entry = {
    id: `hud-${hudSequence.toString().padStart(4, '0')}`,
    tag: normalizedTag,
    message
  };
  const updated = sanitize_hud_entries([...log, entry]);
  state.logs.hud = updated;
  if (state.logs.hud.length > 32){
    state.logs.hud.splice(0, state.logs.hud.length - 32);
  }
  register_hud_usage(normalizedTag, { priority: isPriorityToast });
  writeLine(`[${normalizedTag}] ${message}`);
  return entry;
}

function hud_toast(message, tag = 'HUD'){
  return emit_toast(message, tag);
}

function record_trace(event, details = {}){
  ensure_logs();
  if (!Array.isArray(state.logs.trace)){
    state.logs.trace = [];
  }
  const eventName = typeof event === 'string' && event.trim() ? event.trim() : 'event';
  const overrideAt = typeof details.at === 'string' && details.at.trim()
    ? details.at.trim()
    : null;
  const nowIso = overrideAt || new Date().toISOString();
  const location = typeof details.location === 'string' && details.location.trim()
    ? details.location.trim()
    : state.location || null;
  const phase = typeof details.phase === 'string' && details.phase.trim()
    ? details.phase.trim()
    : state.phase || state.campaign?.phase || null;
  const sceneIndex = Number.isFinite(state.scene?.index) ? state.scene.index : null;
  const sceneTotal = Number.isFinite(state.scene?.total) ? state.scene.total : null;
  const episode = Number.isFinite(state.campaign?.episode) ? state.campaign.episode : null;
  const mission = Number.isFinite(state.campaign?.mission) ? state.campaign.mission : null;
  const missionType = resolve_mission_type();
  const campaignMode = typeof state.campaign?.mode === 'string' ? state.campaign.mode : null;
  const channel = typeof details.channel === 'string' && details.channel.trim()
    ? details.channel.trim()
    : null;
  const overlay = typeof details.hud === 'string' && details.hud.trim()
    ? details.hud.trim()
    : null;
  const foreshadowRequired = foreshadow_requirement();
  const foreshadowProgress = Number.isFinite(state.logs?.flags?.foreshadow_gate_progress)
    ? state.logs.flags.foreshadow_gate_progress
    : 0;
  const trace = {
    event: eventName,
    at: nowIso,
    location: location || null,
    phase: phase || null,
    mission_type: missionType,
    campaign_mode: campaignMode,
    scene: {
      episode,
      mission,
      index: sceneIndex,
      total: sceneTotal
    },
    hud: overlay,
    channel,
    foreshadow: {
      progress: foreshadowProgress,
      required: foreshadowRequired,
      tokens: Array.isArray(state.logs?.foreshadow) ? state.logs.foreshadow.length : 0,
      expected: !!state.logs?.flags?.foreshadow_gate_expected
    },
    radio_count: Array.isArray(state.logs?.squad_radio) ? state.logs.squad_radio.length : 0,
    kodex_count: Array.isArray(state.logs?.kodex) ? state.logs.kodex.length : 0,
    alias_count: Array.isArray(state.logs?.alias_trace) ? state.logs.alias_trace.length : 0,
    economy: {
      cu: Number.isFinite(state.economy?.cu) ? state.economy.cu : null,
      wallets: state.economy?.wallets ? Object.keys(state.economy.wallets).length : 0
    },
    fr_bias: state.campaign?.fr_bias || null,
    intervention: state.fr_intervention || null,
    note: typeof details.note === 'string' && details.note.trim() ? details.note.trim() : null
  };
  const reason = typeof details.reason === 'string' && details.reason.trim()
    ? details.reason.trim()
    : null;
  if (reason){
    trace.reason = reason;
  }
  const commandExcerpt = typeof details.command === 'string' && details.command.trim()
    ? details.command.trim().slice(0, 200)
    : null;
  if (commandExcerpt){
    trace.command = commandExcerpt;
  }
  if (typeof details.qa_mode === 'boolean'){
    trace.qa_mode = details.qa_mode;
  }
  if (sceneIndex !== null){
    maybe_log_intervention_stage(sceneIndex, sceneTotal);
  }
  if (details.arena && typeof details.arena === 'object'){
    trace.arena = {
      scenario: details.arena.scenario || null,
      tier: details.arena.tier ?? null,
      team_size: details.arena.team_size ?? resolve_team_size(),
      active: details.arena.active ?? null,
      queue_state: details.arena.queue_state ?? null,
      phase: details.arena.phase || null,
      zone: details.arena.zone || null
    };
  }
  if (details.seed && typeof details.seed === 'object'){
    trace.seed = {
      id: details.seed.id || state.campaign?.active_seed_id || null,
      tier: details.seed.tier || state.campaign?.active_seed_tier || null,
      label: details.seed.label || state.campaign?.active_seed_label || null,
      status: details.seed.status || null,
      hook: details.seed.hook || state.campaign?.active_seed_hook || null
    };
  }
  if (details.economy_audit && typeof details.economy_audit === 'object'){
    trace.economy_audit = clone_plain_object(details.economy_audit);
  }
  if (details.link_state && typeof details.link_state === 'string'){
    trace.link_state = details.link_state.trim();
  }
  if (
    details.hud_scene_usage
    && typeof details.hud_scene_usage === 'object'
    && !Array.isArray(details.hud_scene_usage)
  ){
    const hudUsage = {
      count: Number.isFinite(details.hud_scene_usage.count)
        ? Math.max(0, Math.floor(details.hud_scene_usage.count))
        : 0,
      limit: Number.isFinite(details.hud_scene_usage.limit)
        ? Math.max(0, Math.floor(details.hud_scene_usage.limit))
        : HUD_SCENE_TOAST_LIMIT,
      tags: details.hud_scene_usage.tags
        && typeof details.hud_scene_usage.tags === 'object'
        && !Array.isArray(details.hud_scene_usage.tags)
          ? { ...details.hud_scene_usage.tags }
          : {}
    };
    trace.hud_scene_usage = hudUsage;
  }
  state.logs.trace.push(trace);
  if (state.logs.trace.length > 64){
    state.logs.trace.splice(0, state.logs.trace.length - 64);
  }
  return trace;
}

function ForeshadowHint(text, tag = 'Foreshadow'){
  const cleaned = (text ?? '').toString().trim();
  if (!cleaned){
    throw new Error('ForeshadowHint: text fehlt.');
  }
  const normalizedTag = typeof tag === 'string' && tag.trim() ? tag.trim() : 'Foreshadow';
  const tokenBase = cleaned
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');
  const token = tokenBase ? `manual:${tokenBase}` : `manual:${Date.now()}`;
  register_foreshadow(token, { message: cleaned, tag: normalizedTag });
  ensure_logs();
  const flags = state.logs.flags;
  const missionNumber = Number(state.campaign?.mission);
  const gateFixed = Number.isFinite(missionNumber) && (missionNumber === 5 || missionNumber === 10);
  if (!gateFixed){
    const current = Number.isFinite(flags.foreshadow_gate_progress)
      ? Math.max(0, Math.floor(flags.foreshadow_gate_progress))
      : 0;
    const next = Math.min(FORESHADOW_GATE_REQUIRED, current + 1);
    flags.foreshadow_gate_progress = next;
    if (next > 0){
      flags.foreshadow_gate_expected = true;
    }
    if (Number.isFinite(missionNumber)){
      if (missionNumber === 5 && next >= FORESHADOW_GATE_REQUIRED){
        flags.foreshadow_gate_m5_seen = true;
      }
      if (missionNumber === 10 && next >= FORESHADOW_GATE_REQUIRED){
        flags.foreshadow_gate_m10_seen = true;
      }
    }
  } else {
    flags.foreshadow_gate_expected = true;
    flags.foreshadow_gate_snapshot = FORESHADOW_GATE_REQUIRED;
    flags.foreshadow_gate_progress = 0;
    if (missionNumber === 5){
      flags.foreshadow_gate_m5_seen = true;
    }
    if (missionNumber === 10){
      flags.foreshadow_gate_m10_seen = true;
    }
  }
  return hud_toast(`${normalizedTag}: ${cleaned}`, normalizedTag);
}

function sync_compliance_flags(){
  return false;
}

function show_compliance_once(options = {}){
  void options;
  return false;
}

function play_hq_intro(force = false, mode = 'klassisch'){
  const ui = ensure_ui();
  show_compliance_once();
  if (ui.intro_seen && !force) return false;
  // Fast-Lane entfernt (refactor/remove-fast-lane, 2026-05-28): 'schnell'
  // wird still auf 'klassisch' gemappt, damit Bestandstrigger weiter laufen.
  // Es gibt nur noch ein einziges Intro-Set.
  const lines = HQ_CLASSIC_INTRO_LINES;
  writeLine(lines.join('\n'));
  ui.intro_seen = true;
  return true;
}

function ensure_exfil(){
  if (!state.exfil){
    state.exfil = {};
  }
  const exfil = state.exfil;
  if (!Number.isFinite(exfil.sweeps)) exfil.sweeps = 0;
  if (!Number.isFinite(exfil.stress)) exfil.stress = 0;
  if (!Number.isFinite(exfil.ttl_min)) exfil.ttl_min = 8;
  if (!Number.isFinite(exfil.ttl_sec)) exfil.ttl_sec = 0;
  exfil.active = !!exfil.active;
  exfil.armed = !!exfil.armed;
  if (typeof exfil.anchor !== 'string') exfil.anchor = null;
  if (typeof exfil.alt_anchor !== 'string') exfil.alt_anchor = null;
  sync_campaign_exfil(exfil);
  return exfil;
}

function normalize_anchor(raw){
  if (!raw) return null;
  const trimmed = raw.trim();
  return trimmed.length ? trimmed.toUpperCase() : null;
}

function exfil_arm(anchor){
  const exfil = ensure_exfil();
  exfil.active = true;
  exfil.armed = true;
  const resolved = normalize_anchor(anchor) ?? exfil.anchor ?? '?';
  exfil.anchor = normalize_anchor(resolved) ?? '?';
  sync_campaign_exfil(exfil);
  const parts = ['Exfil armiert'];
  if (exfil.anchor && exfil.anchor !== '?'){
    parts.push(`ANCR ${exfil.anchor}`);
  } else {
    parts.push('ANCR ?');
  }
  const message = parts.join(' · ');
  hud_toast(message);
  return message;
}

function exfil_set_alt(anchor){
  const exfil = ensure_exfil();
  const resolved = normalize_anchor(anchor);
  exfil.alt_anchor = resolved;
  sync_campaign_exfil(exfil);
  const message = resolved ? `Exfil Alt-Anchor → ${resolved}` : 'Exfil Alt-Anchor entfernt';
  hud_toast(message);
  return message;
}

function parse_rw_token(token){
  const trimmed = (token || '').trim();
  if (!trimmed) throw new Error('RW-Angabe fehlt (mm:ss).');
  const match = trimmed.match(/^(-?\d+)(?::(\d{1,2}))?$/);
  if (!match) throw new Error('RW-Format ungültig. Erwartet mm:ss.');
  const min = parseInt(match[1], 10);
  const sec = match[2] !== undefined ? parseInt(match[2], 10) : 0;
  if (!Number.isFinite(min) || !Number.isFinite(sec) || sec < 0 || sec >= 60){
    throw new Error('RW-Format ungültig. Minuten/Sekunden prüfen.');
  }
  return { min: Math.max(0, min), sec: Math.max(0, sec) };
}

function exfil_tick(token){
  const exfil = ensure_exfil();
  const { min, sec } = parse_rw_token(token);
  exfil.ttl_min = min;
  exfil.ttl_sec = sec;
  sync_campaign_exfil(exfil);
  const ttl = ttl_fmt(min, sec);
  const message = `Exfil Tick · RW ${ttl}`;
  hud_toast(message);
  return ttl;
}

function ensure_campaign(){
  state.campaign ||= {};
  const missionRaw = Number(state.campaign.mission);
  state.campaign.mission = Number.isFinite(missionRaw)
    ? Math.max(1, Math.floor(missionRaw))
    : 1;
  if (typeof state.campaign.paradoxon_index !== 'number'){
    const raw = Number(state.campaign.paradoxon_index);
    state.campaign.paradoxon_index = Number.isFinite(raw) ? raw : 0;
  }
  if (!Number.isFinite(state.campaign.px)){
    const px = Number(state.campaign.px ?? state.campaign.paradoxon_index);
    state.campaign.px = Number.isFinite(px) ? px : state.campaign.paradoxon_index ?? 0;
  }
  if (!Number.isFinite(state.campaign.paradoxon_index)){
    state.campaign.paradoxon_index = state.campaign.px ?? 0;
  }
  if (typeof state.campaign.missions_since_px !== 'number'){
    state.campaign.missions_since_px = 0;
  }
  if (!Array.isArray(state.campaign.rift_seeds)){
    state.campaign.rift_seeds = [];
  }
  state.campaign.rift_seeds = normalize_rift_seed_list(state.campaign.rift_seeds);
  if (!Array.isArray(state.campaign.rift_blueprints)){
    state.campaign.rift_blueprints = [];
  }
  if (typeof state.campaign.research_level !== 'number'){
    state.campaign.research_level = 0;
  }
  if (typeof state.campaign.chronopolis_missions_since_reset !== 'number'){
    state.campaign.chronopolis_missions_since_reset = 0;
  }
  if (typeof state.campaign.chronopolis_tick_modulo !== 'number'){
    state.campaign.chronopolis_tick_modulo = 3;
  }
  const missionInEpisodeRaw = Number(state.campaign.mission_in_episode);
  const missionInEpisode = Number.isFinite(missionInEpisodeRaw)
    ? Math.max(1, Math.floor(missionInEpisodeRaw))
    : ((state.campaign.mission - 1) % 10) + 1;
  state.campaign.mission_in_episode = missionInEpisode;
  if (typeof state.campaign.episode !== 'number'){
    const episode = Number(state.campaign.episode);
    state.campaign.episode = Number.isFinite(episode)
      ? Math.max(1, Math.floor(episode))
      : Math.max(1, Math.floor((state.campaign.mission - 1) / 10) + 1);
  } else {
    state.campaign.episode = Math.max(1, Math.floor(state.campaign.episode));
  }
  if (typeof state.campaign.episode_completed !== 'boolean'){
    state.campaign.episode_completed = missionInEpisode >= 10;
  } else {
    state.campaign.episode_completed = !!state.campaign.episode_completed;
  }
  if (typeof state.campaign.scene !== 'number'){
    const scene = Number(state.campaign.scene);
    state.campaign.scene = Number.isFinite(scene) ? scene : state.scene?.index ?? 0;
  }
  state.campaign.phase = normalize_phase_value(state.campaign.phase, state.phase || 'core');
  if (typeof state.campaign.id !== 'string' || !state.campaign.id.trim()){
    const base = state.character?.id || 'campaign';
    state.campaign.id = String(base).trim() || 'campaign';
  }
  if (typeof state.campaign.mode !== 'string' || !state.campaign.mode.trim()){
    state.campaign.mode = 'mixed';
  }
  const complianceFlag = !!(state.logs?.flags?.compliance_shown_today);
  if (typeof state.campaign.compliance_shown_today !== 'boolean'){
    state.campaign.compliance_shown_today = complianceFlag;
  } else {
    state.campaign.compliance_shown_today = !!state.campaign.compliance_shown_today;
  }
  ensure_campaign_exfil();
  return state.campaign;
}

function lookup_seed_catalog_entry(id){
  if (!id || typeof id !== 'string') return null;
  const normalizedId = id.trim().toLowerCase();
  const match = Object.entries(RIFT_SEED_CATALOG)
    .find(([key]) => key.toLowerCase() === normalizedId);
  if (!match) return null;
  const [, entry] = match;
  return { ...entry, id: match[0] };
}

function normalize_rift_seed_entry(entry){
  if (!entry) return null;
  if (typeof entry === 'string'){
    const id = entry.trim();
    if (!id) return null;
    return { id, label: id, status: 'open' };
  }
  if (typeof entry !== 'object' || Array.isArray(entry)) return null;
  const id = pickString(entry.id, entry.seed_id, entry.label, entry.name);
  if (!id) return null;
  const statusRaw = pickString(entry.status, entry.state) || 'open';
  const normalizedStatus = statusRaw.toLowerCase();
  const status = ['closed', 'active'].includes(normalizedStatus) ? normalizedStatus : 'open';
  const seedTierRaw = pickString(entry.seed_tier);
  const seedTier = seedTierRaw ? seedTierRaw.toLowerCase() : null;
  const clusterHint = pickString(entry.cluster_hint);
  const levelHint = pickString(entry.level_hint);
  const epoch = Number(entry.epoch);
  const catalog = lookup_seed_catalog_entry(id);
  const normalized = {
    id: id.trim(),
    label: pickString(entry.label, entry.name) || catalog?.label || id.trim(),
    status,
  };
  if (seedTier && ['early', 'mid', 'late'].includes(seedTier)){
    normalized.seed_tier = seedTier;
  } else if (catalog?.seed_tier){
    normalized.seed_tier = catalog.seed_tier;
  }
  if (clusterHint){
    normalized.cluster_hint = clusterHint;
  }
  if (levelHint){
    normalized.level_hint = levelHint;
  }
  if (Number.isFinite(epoch)){
    normalized.epoch = epoch;
  }
  const hook = pickString(entry.hook, entry.case_hook, entry.pitch);
  if (hook){
    normalized.hook = hook;
  } else if (catalog?.hook){
    normalized.hook = catalog.hook;
  } else {
    normalized.hook = 'Hook ausstehend – Casefile ergänzen.';
  }
  const timeMarker = pickString(entry.time_marker, entry.timeMarker, entry.marker);
  if (timeMarker){
    normalized.time_marker = timeMarker;
  } else if (catalog?.time_marker){
    normalized.time_marker = catalog.time_marker;
  }
  const discoveredAt = pickString(
    entry.discovered_at,
    entry.discoveredAt,
    entry.created_at,
    entry.created,
    entry.timestamp
  );
  if (discoveredAt){
    normalized.discovered_at = discoveredAt;
  }
  return normalized;
}

function normalize_rift_seed_list(list){
  return (Array.isArray(list) ? list : [])
    .map((entry) => normalize_rift_seed_entry(entry))
    .filter(Boolean);
}

function ensure_rift_seeds(){
  ensure_campaign();
  const seeds = Array.isArray(state.campaign.rift_seeds)
    ? state.campaign.rift_seeds
    : [];
  const normalized = seeds
    .map((entry) => normalize_rift_seed_entry(entry))
    .filter(Boolean);
  state.campaign.rift_seeds = normalized;
  return state.campaign.rift_seeds;
}

function ensure_campaign_exfil(){
  state.campaign ||= {};
  const campaign = state.campaign;
  if (!campaign.exfil || typeof campaign.exfil !== 'object'){
    campaign.exfil = {};
  }
  const exfil = campaign.exfil;
  exfil.active = !!exfil.active;
  exfil.armed = !!exfil.armed;
  exfil.hot = !!exfil.hot;
  exfil.sweeps = Number.isFinite(exfil.sweeps) ? Math.max(0, Math.floor(exfil.sweeps)) : 0;
  exfil.stress = Number.isFinite(exfil.stress) ? Math.max(0, Math.floor(exfil.stress)) : 0;
  exfil.anchor = typeof exfil.anchor === 'string' && exfil.anchor.trim()
    ? exfil.anchor.trim()
    : null;
  exfil.alt_anchor = typeof exfil.alt_anchor === 'string' && exfil.alt_anchor.trim()
    ? exfil.alt_anchor.trim()
    : null;
  exfil.ttl = Number.isFinite(exfil.ttl) ? Math.max(0, Number(exfil.ttl)) : 0;
  if (state.location === 'HQ'){
    exfil.active = false;
    exfil.armed = false;
    exfil.hot = false;
    exfil.ttl = 0;
    exfil.sweeps = 0;
    exfil.stress = 0;
    exfil.anchor = null;
    exfil.alt_anchor = null;
  } else if (state.phase === 'transfer'){
    exfil.active = false;
    exfil.armed = false;
  }
  return exfil;
}

function sync_campaign_exfil(source = state.exfil){
  ensure_campaign();
  const exfil = ensure_campaign_exfil();
  if (!source || typeof source !== 'object'){
    exfil.active = false;
    exfil.armed = false;
    exfil.hot = false;
    exfil.ttl = 0;
    exfil.sweeps = 0;
    exfil.stress = 0;
    exfil.anchor = null;
    exfil.alt_anchor = null;
    return exfil;
  }
  exfil.active = !!source.active;
  exfil.armed = !!source.armed;
  exfil.hot = !!source.hot;
  exfil.sweeps = Number.isFinite(source.sweeps) ? Math.max(0, Math.floor(source.sweeps)) : 0;
  exfil.stress = Number.isFinite(source.stress) ? Math.max(0, Math.floor(source.stress)) : 0;
  exfil.anchor =
    typeof source.anchor === 'string' && source.anchor.trim()
      ? source.anchor.trim()
      : null;
  exfil.alt_anchor =
    typeof source.alt_anchor === 'string' && source.alt_anchor.trim()
      ? source.alt_anchor.trim()
      : null;
  const ttlMinutes = Math.max(
    0,
    (Number(source.ttl_min) || 0) + (Number(source.ttl_sec) || 0) / 60
  );
  exfil.ttl = ttlMinutes;
  return exfil;
}

function campaign_mode(ctx = state){
  const fallback = state.campaign?.mode;
  const raw = ctx?.campaign?.mode ?? fallback;
  if (typeof raw !== 'string' || !raw.trim()){
    return 'mixed';
  }
  const normalized = raw.trim().toLowerCase();
  if (['pvp', 'arena', 'sparring'].includes(normalized)){
    return 'pvp';
  }
  return normalized;
}

function is_pvp(ctx = state){
  if (campaign_mode(ctx) === 'pvp'){
    return true;
  }
  const arenaState = ctx?.arena ?? state.arena;
  return !!(arenaState && typeof arenaState === 'object' && arenaState.active);
}

function phase_strike_tax(ctx = state){
  return is_pvp(ctx) ? 1 : 0;
}

function phase_strike_cost(ctx = state, baseOrOptions = 2, maybeOptions = {}){
  let base = 2;
  let options = {};
  if (Number.isFinite(baseOrOptions)){
    base = Number(baseOrOptions);
    if (maybeOptions && typeof maybeOptions === 'object'){
      options = maybeOptions;
    }
  } else if (baseOrOptions && typeof baseOrOptions === 'object'){
    options = baseOrOptions;
    if (Number.isFinite(options.base)){
      base = Number(options.base);
    }
  }
  const tax = phase_strike_tax(ctx);
  const total = base + tax;
  const feedback = options.feedback !== false;
  const persist = options.persist !== false;
  if (feedback && tax > 0){
    const customMessage = typeof options.toast_message === 'string'
      ? options.toast_message.trim()
      : '';
    const toast = customMessage || `Arena: Phase-Strike belastet +${tax} SYS (Kosten ${total})`;
    hud_toast(toast, 'ARENA');
  }
  if (persist && tax > 0){
    log_phase_strike_event(ctx, { base, tax, total, reason: options.reason });
  }
  return total;
}

function resolve_group_temp(){
  const roster = Array.isArray(state.party?.characters) && state.party.characters.length
    ? state.party.characters
    : (Array.isArray(state.team?.members) ? state.team.members : []);
  if (!roster.length){
    return null;
  }
  let total = 0;
  let count = 0;
  roster.forEach((member) => {
    const value = Number.isFinite(member?.attributes?.TEMP)
      ? Number(member.attributes.TEMP)
      : (Number.isFinite(member?.temp) ? Number(member.temp) : 0);
    total += value;
    count += 1;
  });
  if (!count){
    return null;
  }
  return Math.ceil(total / count);
}

function mission_temp(){
  const groupTemp = resolve_group_temp();
  if (groupTemp !== null){
    return groupTemp;
  }
  if (Number.isFinite(state.character?.attributes?.TEMP)){
    return Number(state.character.attributes.TEMP);
  }
  if (Number.isFinite(state.temp)){
    return Number(state.temp);
  }
  if (Number.isFinite(state.campaign?.temp)){
    return Number(state.campaign.temp);
  }
  return 0;
}

function vehicle_cadence_for_temp(temp){
  const t = Number.isFinite(temp) ? Number(temp) : 0;
  if (t <= 2) return 4;
  if (t <= 5) return 3;
  if (t <= 8) return 2;
  return 1;
}

function is_temporal_ship_context(context = null){
  if (!context || typeof context !== 'object') return false;
  if (context.temporal_ship === true || context.is_temporal_ship === true) return true;
  const type = typeof context.type === 'string' ? context.type.toLowerCase() : '';
  const vehicleType = typeof context.vehicle_type === 'string'
    ? context.vehicle_type.toLowerCase()
    : '';
  const klass = typeof context.class === 'string' ? context.class.toLowerCase() : '';
  const vehicleClass = typeof context.vehicle_class === 'string'
    ? context.vehicle_class.toLowerCase()
    : '';
  const source = typeof context.source === 'string' ? context.source.toLowerCase() : '';
  return [type, vehicleType, klass, vehicleClass].includes('temporal_ship')
    || [klass, vehicleClass].includes('tech_iv_temporal')
    || source === 'chronopolis_legendary';
}

function resolve_vehicle_window_context(outcome = null){
  const payload = outcome && typeof outcome === 'object' ? outcome : {};
  const nested = payload.vehicle_context && typeof payload.vehicle_context === 'object'
    ? payload.vehicle_context
    : payload.vehicle && typeof payload.vehicle === 'object'
      ? payload.vehicle
      : null;
  if (nested) return nested;
  return {
    temporal_ship: payload.temporal_ship,
    is_temporal_ship: payload.is_temporal_ship,
    type: payload.type,
    vehicle_type: payload.vehicle_type,
    class: payload.class,
    vehicle_class: payload.vehicle_class,
    source: payload.source
  };
}

function vehicle_window_status(temp, context = null){
  const missionType = typeof state.campaign?.type === 'string'
    ? state.campaign.type.trim().toLowerCase()
    : '';
  if (is_temporal_ship_context(context) && missionType === 'rift'){
    return {
      cadence: 0,
      slot: 0,
      ready: false,
      mission: Number.isFinite(state.campaign?.mission)
        ? Math.max(1, Math.floor(state.campaign.mission))
        : 1,
      next_in: 0,
      exceptional: false,
      blocked: true,
      note: 'Rift-Op-Sicherheitsprotokoll: keine Chrononauten-Fahrzeuge im Rissfenster, auch keine temporalen Schiffe aus Chronopolis (Tech IV).'
    };
  }
  if (is_temporal_ship_context(context)){
    return {
      cadence: 0,
      slot: 0,
      ready: true,
      mission: Number.isFinite(state.campaign?.mission)
        ? Math.max(1, Math.floor(state.campaign.mission))
        : 1,
      next_in: 0,
      exceptional: true,
      blocked: false,
      note: 'Legendäres temporales Schiff aus Chronopolis (Tech IV): eigenständiger Zeitriss-Transit als Fraktions-Asset (zusätzlicher Garagen-Slot, streng überwacht).'
    };
  }
  ensure_campaign();
  const cadence = vehicle_cadence_for_temp(temp);
  const missionCount = Number.isFinite(state.campaign?.mission)
    ? Math.max(1, Math.floor(state.campaign.mission))
    : 1;
  const slot = ((missionCount - 1) % cadence) + 1;
  const ready = slot === cadence;
  return {
    cadence,
    slot,
    ready,
    mission: missionCount,
    next_in: ready ? 0 : (cadence - slot),
    exceptional: false,
    blocked: false
  };
}

function missions_required(temp){
  const t = Number.isFinite(temp) ? temp : 0;
  if (t <= 2) return 2;  // alle 2 Missionen
  return 1;              // jede Mission
}

function px_gain_per_mission(temp){
  const t = Number.isFinite(temp) ? temp : 0;
  if (t <= 2) return 1;  // +1 Px alle 2 Missionen (via missions_required=2)
  if (t <= 5) return 1;
  if (t <= 8) return 2;
  if (t <= 11) return 2;
  return 3;
}

function incrementParadoxon(delta = 1){
  ensure_campaign();
  const current = clamp(state.campaign.paradoxon_index ?? 0, 0, 5);
  const next = clamp(current + delta, 0, 5);
  state.campaign.paradoxon_index = next;
  state.campaign.px = next;
  return next;
}

function ClusterCreate(ctx = {}){
  ensure_campaign();
  if ((state.campaign.paradoxon_index ?? 0) < 5) return state.campaign.paradoxon_index;
  const pxBefore = Number.isFinite(ctx.px_before)
    ? clamp(ctx.px_before, 0, 5)
    : clamp(state.campaign.paradoxon_index ?? 0, 0, 5);
  const pxAfter = Number.isFinite(ctx.px_after)
    ? clamp(ctx.px_after, 0, 5)
    : clamp(state.campaign.paradoxon_index ?? 0, 0, 5);
  const seedsBefore = normalize_rift_seed_list(state.campaign.rift_seeds);
  const count = Number.isFinite(ctx.count)
    ? Math.max(1, Math.min(2, Math.floor(ctx.count)))
    : 1 + Math.floor(Math.random() * 2);
  const created = [];
  for (let i = 0; i < count; i++){
    const id = typeof ctx.id_factory === 'function'
      ? String(ctx.id_factory(i))
      : `R-${Date.now().toString(36).toUpperCase()}-${i + 1}-${Math.random().toString(36).slice(2, 8).toUpperCase()}`;
    created.push(normalize_rift_seed_entry({
      id,
      label: 'Uncharted Rift',
      seed_tier: 'early',
      status: 'open'
    }));
  }
  let merged = seedsBefore;
  {
    const explicit = Array.isArray(ctx.personal_saves) ? ctx.personal_saves : null;
    const leaderId = state.character?.id;
    const runtimeRecords = leaderId
      ? [{ characters: [{ id: leaderId }], campaign: state.campaign },
        ...Object.entries(state.personal_saves || {}).map(([id, save]) => ({ ...save, characters: save.characters || [{ id }] }))]
      : [];
    const records = new Map((explicit || runtimeRecords).map((save) => [save?.characters?.[0]?.id, save]));
    const requested = Array.isArray(ctx.participants)
      ? ctx.participants
      : [leaderId, ...(state.party?.characters || []).map((c) => c?.id)].filter(Boolean);
    const participants = [...new Set(requested)].filter((id) => records.has(id));
    if (!participants.length) throw new Error('ClusterCreate benötigt tatsächliche Spieler-Teilnehmer.');
    for (const seed of created){
      const eligible = participants.filter((id) =>
        normalize_rift_seed_list(records.get(id).campaign?.rift_seeds || []).filter((entry) => entry.status === 'open').length < 12);
      if (!eligible.length) continue;
      const roll = typeof ctx.random === 'function' ? ctx.random() : Math.random();
      const ownerId = eligible[Math.min(eligible.length - 1, Math.floor(roll * eligible.length))];
      records.get(ownerId).campaign.rift_seeds.push(clone_plain_object(seed));
    }
    merged = normalize_rift_seed_list(state.campaign.rift_seeds || []);
  }
  state.campaign.px_reset_pending = true;
  state.campaign.px_reset_confirm = false;
  state.campaign.px_reset_scheduled_at = new Date().toISOString();
  const message = `ClusterCreate() aktiv – ${count} Rift-Seeds sichtbar.`;
  writeLine(message);
  const episode = Number.isFinite(ctx.episode)
    ? Math.max(1, Math.floor(ctx.episode))
    : state.campaign.episode ?? null;
  const mission = Number.isFinite(ctx.mission)
    ? Math.max(1, Math.floor(ctx.mission))
    : state.campaign.mission ?? null;
  const missionInEpisode = Number.isFinite(ctx.mission_in_episode)
    ? Math.max(1, Math.floor(ctx.mission_in_episode))
    : state.campaign.mission_in_episode ?? null;
  const location = typeof ctx.location === 'string'
    ? ctx.location
    : typeof state.location === 'string'
      ? state.location
      : null;
  const phase = typeof ctx.phase === 'string'
    ? ctx.phase
    : state.campaign.phase || state.phase || null;
  const missionScene = Number.isFinite(ctx.scene)
    ? Math.max(0, Math.floor(ctx.scene))
    : Number.isFinite(state.scene?.index)
      ? Math.max(0, Math.floor(state.scene.index))
      : null;
  const missionType = typeof state.campaign?.type === 'string'
    ? state.campaign.type
    : null;
  record_trace('cluster_create', {
    channel: 'PX',
    px_before: pxBefore,
    px_after: pxAfter,
    seeds_added: created.length,
    seed_ids: created.map((seed) => seed.id),
    open_seeds: merged.filter((seed) => seed.status === 'open').length,
    episode,
    mission,
    mission_in_episode: missionInEpisode,
    location,
    phase,
    scene: missionScene,
    campaign_type: missionType
  });
  return state.campaign.paradoxon_index;
}

function completeMission(summary = {}){
  ensure_campaign();
  const events = [];
  const temp = typeof summary.temp === 'number' ? summary.temp : mission_temp();
  const pxGain = px_gain_per_mission(temp);
  const required = missions_required(temp);
  const missionNumber = Number(state.campaign?.mission);
  const missionInEpisode = Number.isFinite(state.campaign?.mission_in_episode)
    ? Math.max(1, Math.floor(state.campaign.mission_in_episode))
    : Number.isFinite(missionNumber)
      ? ((Math.max(1, Math.floor(missionNumber)) - 1) % 10) + 1
      : null;
  const reasonCandidate = pickString(
    summary.reason,
    summary.completed,
    summary.outcome,
    summary.status
  );
  const normalizedReason = typeof reasonCandidate === 'string'
    ? reasonCandidate.trim().toLowerCase()
    : '';
  const abortedToken =
    typeof summary.aborted === 'string' ? summary.aborted.trim().toLowerCase() : '';
  const abortedFlag = asBoolean(summary.aborted) === true
    || abortedToken === 'aborted'
    || abortedToken === 'abort';
  const stabilizedFlag = asBoolean(summary.stabilized);
  const successFlag = asBoolean(summary.success);
  const completedFlag = asBoolean(summary.completed);
  const patzerFlag = normalizedReason === 'patzer' || normalizedReason === 'kritischer patzer';
  let missionEndReason = 'completed';
  if (abortedFlag || normalizedReason === 'aborted'){
    missionEndReason = 'aborted';
  } else if (successFlag === false || normalizedReason === 'failed'){
    missionEndReason = 'failed';
  } else if (normalizedReason === 'stabilized' || normalizedReason === 'completed'){
    missionEndReason = 'completed';
  }
  const stabilized =
    stabilizedFlag === true ||
    successFlag === true ||
    completedFlag === true ||
    normalizedReason === 'stabilized' ||
    normalizedReason === 'completed';
  if (!stabilized && (missionEndReason === 'failed' || patzerFlag)){
    const before = clamp(state.campaign.paradoxon_index ?? 0, 0, 5);
    const after = incrementParadoxon(-1);
    state.campaign.missions_since_px = 0;
    const note = patzerFlag ? 'Patzer' : 'Mission fehlgeschlagen';
    events.push(`Kodex: ${note} – Px sinkt auf ${after}/5 (vorher ${before}/5).`);
  }
  if (stabilized){
    if (typeof state.campaign.missions_since_px !== 'number'){
      state.campaign.missions_since_px = 0;
    }
    state.campaign.missions_since_px += 1;
    const missionsNeeded = missions_required(temp);
    if (state.campaign.missions_since_px >= missionsNeeded){
      state.campaign.missions_since_px = 0;
      events.push(`Kodex: Mission stabilisiert (+${pxGain} Px bei TEMP ${temp}).`);
      const pxBefore = clamp(state.campaign.paradoxon_index ?? 0, 0, 5);
      const after = incrementParadoxon(pxGain);
      events.push(`Kodex: Paradoxon-Index steigt auf ${after}/5.`);
      if (after >= 5){
        ClusterCreate({
          px_before: pxBefore,
          px_after: after,
          episode: state.campaign.episode,
          mission: state.campaign.mission,
          mission_in_episode: missionInEpisode,
          location: state.location,
          phase: state.campaign.phase || state.phase
        });
        events.push(
          'Kodex: ClusterCreate() aktiv – neue Rift-Seeds verfügbar. '
          + 'Px-Reset folgt nach Missionsende.'
        );
      }
    } else {
      events.push(`Kodex: Mission stabilisiert (TEMP ${temp} — Px steigt nach ${missionsNeeded - state.campaign.missions_since_px} weiteren Mission(en)).`);
    }
  }
  const chronoReset = chronopolisProgressAfterMission(summary);
  if (chronoReset === 'episode'){
    events.push('Kodex: Chronopolis-Angebote neu instanziiert – Episode abgeschlossen.');
  } else if (chronoReset === 'mission-cycle'){
    events.push('Kodex: Chronopolis-Angebote rotiert – HQ-Zyklus erreicht.');
  }
  if (missionInEpisode !== null){
    state.campaign.mission_in_episode = missionInEpisode;
    state.campaign.episode_completed = missionInEpisode >= 10;
  }
  const nowIso = new Date().toISOString();
  if (state.logs?.flags){
    const flags = state.logs.flags;
    flags.foreshadow_gate_snapshot = 0;
    flags.foreshadow_gate_progress = 0;
    flags.foreshadow_gate_expected = false;
    flags.last_mission_end_reason = missionEndReason;
    if (
      Number.isFinite(missionNumber)
      && (missionNumber === 5 || missionNumber === 10)
      && (missionEndReason === 'completed' || missionEndReason === 'aborted')
    ){
      auto_reset_self_reflection(missionEndReason, {
        message: `SF-ON (post-M${missionNumber} reset)`,
        tag: 'SF-ON',
        timestamp: nowIso,
        silent: false
      });
    }
  }
  state.campaign.last_mission_end_reason = missionEndReason;
  sync_campaign_exfil(null);
  if (state.campaign.px_reset_pending){
    state.campaign.px_reset_pending = true;
    state.campaign.px_reset_confirm = false;
    state.campaign.px_reset_scheduled_at = state.campaign.px_reset_scheduled_at
      || new Date().toISOString();
    events.push('Kodex: Px-Reset geplant – Debrief im HQ bestätigt den Rücksetzer.');
  }
  return {
    events,
    required,
    px_gain: pxGain,
    missions_since_px: state.campaign.missions_since_px ?? 0,
    paradoxon_index: state.campaign.paradoxon_index ?? 0
  };
}

function apply_px_reset_if_ready(reason = 'hq'){
  ensure_campaign();
  const location = typeof state.location === 'string' ? state.location.trim().toUpperCase() : 'HQ';
  if (location !== 'HQ') return null;
  if (!state.campaign.px_reset_pending) return null;
  ensure_logs();
  state.campaign.paradoxon_index = 0;
  state.campaign.px = 0;
  state.campaign.missions_since_px = 0;
  state.campaign.px_reset_pending = false;
  state.campaign.px_reset_confirm = true;
  state.campaign.px_reset_scheduled_at = state.campaign.px_reset_scheduled_at
    || new Date().toISOString();
  const note = 'Px Reset → 0';
  hud_toast(note, 'PX');
  record_trace('px_reset', {
    channel: 'PX',
    note,
    reason,
    scheduled_at: state.campaign.px_reset_scheduled_at
  });
  return note;
}

function reset_mission_state(){
  const missionType = resolve_mission_type();
  const missionPhase = missionType === 'rift' ? 'rift' : 'core';
  const sceneTotal = resolve_scene_total(missionType);
  state.exfil = null;
  state.fr_intervention = null;
  state.scene = { index: 0, foreshadows: 0, total: sceneTotal };
  state.phase = missionPhase;
  state.comms = { jammed: false, relays: 0, rangeMod: 1.0 };
  state.start = null;
  hudSequence = 0;
  state.mission = { id: null, objective: null, clock: {}, timers: [] };
  const initiative = ensure_initiative();
  initiative.order = [];
  initiative.active_id = null;
  const hud = ensure_hud_state();
  hud.timers = [];
  ensure_team();
  ensure_party();
  state.campaign ||= {};
  state.campaign.phase = missionPhase;
  state.campaign.scene_total = sceneTotal;
  state.campaign.scene = state.scene.index;
  sync_campaign_exfil(null);
}

function clamp(n, min, max){
  return Math.min(max, Math.max(min, n));
}

function writeLine(msg){
  console.log(normalize_chat_ui_text(msg));
}

function normalize_chat_ui_text(msg){
  const text = (msg ?? '').toString();
  if (!text.includes('```')){
    return text;
  }
  return text.replace(/```[^\n]*\n([\s\S]*?)```/g, (_, block) => {
    const lines = block
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean);
    if (!lines.length){
      return '';
    }
    return lines.map((line) => `\`${line}\``).join('\n');
  }).trim();
}

function px_bar(n){
  const total = 5;
  return '█'.repeat(n) + '░'.repeat(total - n);
}

function render_px_tracker(temp){
  ensure_campaign();
  const n = clamp(state.campaign?.paradoxon_index ?? 0, 0, 5);
  const t = temp ?? mission_temp();
  const gain = px_gain_per_mission(t);
  const needed = missions_required(t);
  const since = state.campaign?.missions_since_px ?? 0;
  const remaining = Math.max(1, needed - since);
  const pxLabel = needed > 1
    ? `+${gain} Px alle ${needed} Missionen`
    : `+${gain} Px/Mission`;
  const eta = `${remaining} Mission${remaining === 1 ? '' : 'en'}`;
  return `Px ${px_bar(n)} (${n}/5) · TEMP ${t} · ${pxLabel} · ETA +1 in ${eta}`;
}

function render_vehicle_window(temp, context = null){
  const t = Number.isFinite(temp) ? Number(temp) : mission_temp();
  const window = vehicle_window_status(t, context);
  if (window.blocked){
    return [
      'Fahrzeugfenster',
      'Rift-Protokoll aktiv',
      window.note,
      'Rift-Einsätze laufen ohne Chrononauten-Fahrzeuge; Anreise ausschließlich über ITI-Riftverfahren.'
    ].join(' · ');
  }
  if (window.exceptional){
    return [
      'Fahrzeugfenster',
      'Ausnahme aktiv',
      window.note,
      'Standardfahrzeuge bleiben TEMP-gebunden (Rhythmus 4/3/2/1).'
    ].join(' · ');
  }
  const stateLabel = window.ready
    ? 'verfügbar'
    : `wieder in ${window.next_in} Mission${window.next_in === 1 ? '' : 'en'}`;
  return [
    'Fahrzeugfenster',
    `TEMP ${t}`,
    `Rhythmus ${window.cadence}`,
    `Missions-Slot ${window.slot}/${window.cadence}`,
    stateLabel
  ].join(' · ');
}

const px_tracker = render_px_tracker;

function offline_log_entries(){
  return ensure_offline_log();
}

function offline_audit(trigger='auto', context = {}){
  ensure_logs();
  const flags = state.logs.flags || {};
  const entry = {
    timestamp: context.timestamp,
    reason: trigger,
    status: context.status || 'offline',
    device: context.device ?? state.comms?.device,
    jammed: context.jammed ?? state.comms?.jammed,
    range_m: context.range_m ?? state.comms?.range_m,
    relays: context.relays ?? state.comms?.relays,
    note: context.note,
    count: context.count ?? flags.offline_help_count,
    scene_index: context.scene_index ?? state.scene?.index,
    scene_total: context.scene_total ?? state.scene?.total,
    episode: context.episode ?? state.campaign?.episode,
    mission: context.mission ?? state.campaign?.mission,
    location: context.location ?? state.location,
    phase: context.phase ?? state.phase,
    gm_style: context.gm_style ?? ensure_ui().gm_style
  };
  const offlineLog = ensure_offline_log();
  const normalized = normalize_offline_entry(entry, new Date().toISOString());
  if (!normalized){
    return null;
  }
  offlineLog.push(normalized);
  if (offlineLog.length > OFFLINE_LOG_LIMIT){
    offlineLog.splice(0, offlineLog.length - OFFLINE_LOG_LIMIT);
  }
  return normalized;
}

function log_intervention(result, context = {}){
  const base = {};
  const nowIso = new Date().toISOString();
  if (context && typeof context === 'object'){
    Object.assign(base, context);
  }
  if (result && typeof result === 'object' && !Array.isArray(result)){
    Object.assign(base, result);
  } else if (result !== undefined){
    base.result = result;
  }
  if (!base.timestamp){
    base.timestamp = nowIso;
  }
  if (base.scene_index === undefined && Number.isFinite(state.scene?.index)){
    base.scene_index = state.scene.index;
  }
  if (base.scene_total === undefined && Number.isFinite(state.scene?.total)){
    base.scene_total = state.scene.total;
  }
  if (base.phase === undefined && typeof state.phase === 'string'){
    base.phase = state.phase;
  }
  if (base.location === undefined && typeof state.location === 'string'){
    base.location = state.location;
  }
  if (base.mission === undefined && Number.isFinite(state.campaign?.mission)){
    base.mission = state.campaign.mission;
  }
  if (base.episode === undefined && Number.isFinite(state.campaign?.episode)){
    base.episode = state.campaign.episode;
  }
  if (base.gm_style === undefined){
    base.gm_style = ensure_ui().gm_style;
  }
  const normalized = normalize_intervention_entry(base, nowIso, { fillDefaults: true });
  if (!normalized){
    throw new Error('log_intervention: Ergebnis fehlt.');
  }
  const log = ensure_intervention_log();
  log.push(normalized);
  if (log.length > FR_INTERVENTION_LOG_LIMIT){
    log.splice(0, log.length - FR_INTERVENTION_LOG_LIMIT);
  }
  update_arc_dashboard_intervention(normalized);
  const shouldToast = base.toast !== false;
  const toastTag = typeof base.toast_tag === 'string' && base.toast_tag.trim()
    ? base.toast_tag.trim()
    : 'FR-INTRV';
  if (shouldToast){
    hud_toast(`FR-INTRV: ${normalized.result}`, toastTag);
  }
  return normalized;
}

function get_intervention_log(filter = {}){
  const entries = ensure_intervention_log();
  const factions = Array.isArray(filter.faction)
    ? filter.faction.filter(f => typeof f === 'string' && f.trim()).map(f => f.trim().toLowerCase())
    : (typeof filter.faction === 'string' && filter.faction.trim())
    ? [filter.faction.trim().toLowerCase()]
    : [];
  const resultFilter = typeof filter.result === 'string' && filter.result.trim()
    ? filter.result.trim().toLowerCase()
    : null;
  const observerFilter = typeof filter.observer === 'boolean' ? filter.observer : null;
  const escalatedFilter = typeof filter.escalated === 'boolean' ? filter.escalated : null;
  const sinceMs = filter.since ? Date.parse(filter.since) : null;
  const untilMs = filter.until ? Date.parse(filter.until) : null;
  return entries
    .filter((entry) => {
      if (factions.length){
        const factionKey = typeof entry.faction === 'string'
          ? entry.faction.trim().toLowerCase()
          : '';
        if (!factions.includes(factionKey)){
          return false;
        }
      }
      if (resultFilter && (!entry.result || entry.result.trim().toLowerCase() !== resultFilter)){
        return false;
      }
      if (observerFilter !== null && !!entry.observer !== observerFilter){
        return false;
      }
      if (escalatedFilter !== null && !!entry.escalated !== escalatedFilter){
        return false;
      }
      if (sinceMs !== null){
        const ts = Date.parse(entry.timestamp);
        if (Number.isFinite(ts) && ts < sinceMs){
          return false;
        }
      }
      if (untilMs !== null){
        const ts = Date.parse(entry.timestamp);
        if (Number.isFinite(ts) && ts > untilMs){
          return false;
        }
      }
      return true;
    })
    .map(entry => clone_plain_object(entry));
}

function describe_arc_seed(entry){
  if (entry === undefined || entry === null){
    return null;
  }
  if (typeof entry === 'string'){
    const trimmed = entry.trim();
    return trimmed.length ? trimmed : null;
  }
  if (typeof entry !== 'object'){
    return String(entry);
  }
  const id = typeof entry.id === 'string' && entry.id.trim()
    ? entry.id.trim()
    : null;
  const key = typeof entry.key === 'string' && entry.key.trim()
    ? entry.key.trim()
    : null;
  const title = typeof entry.title === 'string' && entry.title.trim()
    ? entry.title.trim()
    : null;
  const hook = typeof entry.hook === 'string' && entry.hook.trim()
    ? entry.hook.trim()
    : null;
  const epoch = typeof entry.epoch === 'string' && entry.epoch.trim()
    ? entry.epoch.trim()
    : null;
  const status = typeof entry.status === 'string' && entry.status.trim()
    ? entry.status.trim()
    : null;
  const severity = entry.severity !== undefined && entry.severity !== null
    ? entry.severity
    : (entry.level !== undefined ? entry.level : null);
  const deadline = typeof entry.deadline === 'string' && entry.deadline.trim()
    ? entry.deadline.trim()
    : (typeof entry.until === 'string' && entry.until.trim() ? entry.until.trim() : null);
  const labelParts = [];
  if (id){
    labelParts.push(`#${id}`);
  } else if (key){
    labelParts.push(`#${key}`);
  }
  if (title){
    labelParts.push(title);
  } else if (hook){
    labelParts.push(hook);
  }
  if (!labelParts.length && epoch){
    labelParts.push(epoch);
  }
  if (!labelParts.length){
    labelParts.push('Seed');
  }
  const tagParts = [];
  if (epoch){
    tagParts.push(epoch);
  }
  if (status){
    tagParts.push(status);
  }
  if (Number.isFinite(severity)){
    tagParts.push(`Stufe ${severity}`);
  } else if (typeof severity === 'string' && severity.trim()){
    tagParts.push(severity.trim());
  }
  if (deadline){
    tagParts.push(`bis ${deadline}`);
  }
  if (typeof entry.priority === 'string' && entry.priority.trim()){
    tagParts.push(entry.priority.trim());
  }
  const label = labelParts.join(' · ');
  return tagParts.length
    ? `${label} · ${tagParts.join(' · ')}`
    : label;
}

function describe_arc_question(entry){
  if (entry === undefined || entry === null){
    return null;
  }
  if (typeof entry === 'string'){
    const trimmed = entry.trim();
    return trimmed.length ? trimmed : null;
  }
  if (typeof entry !== 'object'){
    return String(entry);
  }
  const title = ['title', 'question', 'prompt', 'summary', 'text']
    .map((key) => typeof entry[key] === 'string' && entry[key].trim() ? entry[key].trim() : null)
    .find(Boolean);
  const identifier = ['id', 'key', 'ref']
    .map((key) => typeof entry[key] === 'string' && entry[key].trim() ? entry[key].trim() : null)
    .find(Boolean);
  const status = typeof entry.status === 'string' && entry.status.trim()
    ? entry.status.trim()
    : null;
  const owner = typeof entry.owner === 'string' && entry.owner.trim()
    ? entry.owner.trim()
    : (typeof entry.assignee === 'string' && entry.assignee.trim()
      ? entry.assignee.trim()
      : null);
  const episode = Number.isFinite(entry.episode) ? `E${entry.episode}` : null;
  const mission = Number.isFinite(entry.mission) ? `M${entry.mission}` : null;
  const labelParts = [];
  if (identifier){
    labelParts.push(identifier);
  }
  if (title){
    labelParts.push(title);
  }
  if (!labelParts.length){
    labelParts.push('Frage');
  }
  const tagParts = [status, owner, episode, mission].filter(Boolean);
  return tagParts.length
    ? `${labelParts.join(' · ')} · ${tagParts.join(' · ')}`
    : labelParts.join(' · ');
}

function render_arc_dashboard_status(){
  const dash = ensure_arc_dashboard();
  const lines = [];
  lines.push('Arc-Dashboard Status');
  const seeds = Array.isArray(dash.offene_seeds) ? dash.offene_seeds : [];
  const seedLines = seeds
    .map(describe_arc_seed)
    .filter((line) => typeof line === 'string' && line.trim());
  if (seedLines.length){
    lines.push('Seeds:');
    seedLines.forEach((line) => {
      lines.push(`• ${line}`);
    });
  } else {
    lines.push('Seeds: keine offenen Seeds.');
  }

  const factions = dash.fraktionen
    && typeof dash.fraktionen === 'object'
    && !Array.isArray(dash.fraktionen)
      ? Object.values(dash.fraktionen)
      : [];
  const factionRecords = factions
    .filter((record) => record && typeof record === 'object')
    .map((record) => ({ ...record }));
  if (factionRecords.length){
    lines.push('Fraktionen:');
    factionRecords
      .sort((a, b) => {
        const nameA = (a.name || a.id || '').toLowerCase();
        const nameB = (b.name || b.id || '').toLowerCase();
        return nameA.localeCompare(nameB);
      })
      .forEach((record) => {
        const name = record.name || record.id || 'Fraktion';
        const last = record.last_intervention && typeof record.last_intervention === 'object'
          ? record.last_intervention
          : null;
        const result = typeof (last?.result || record.last_result) === 'string'
          ? (last?.result || record.last_result)
          : 'keine Aktivität';
        const tags = [];
        if (Number.isFinite(last?.episode)){
          tags.push(`E${last.episode}`);
        }
        if (Number.isFinite(last?.mission)){
          tags.push(`M${last.mission}`);
        }
        if (typeof last?.phase === 'string' && last.phase.trim()){
          tags.push(last.phase.trim());
        }
        if (Number.isFinite(last?.scene_index)){
          const index = Math.max(0, last.scene_index);
          const sceneNumber = index + 1;
          if (Number.isFinite(last?.scene_total)){
            tags.push(`Sz ${sceneNumber}/${last.scene_total}`);
          } else {
            tags.push(`Sz ${sceneNumber}`);
          }
        }
        if (typeof last?.location === 'string' && last.location.trim()){
          tags.push(last.location.trim());
        }
        if (last?.escalated){
          tags.push('Escal');
        }
        if (last?.observer){
          tags.push('Beobachter');
        }
        if (typeof record.interventions?.length === 'number' && record.interventions.length > 1){
          tags.push(`Verlauf ${record.interventions.length}×`);
        }
        const suffix = tags.length ? ` (${tags.join(' · ')})` : '';
        const timestamp = typeof last?.timestamp === 'string' && last.timestamp.trim()
          ? ` @ ${last.timestamp.trim()}`
          : '';
        lines.push(`• ${name}: ${result}${suffix}${timestamp}`);
        if (typeof last?.impact === 'string' && last.impact.trim()){
          lines.push(`  Impact: ${last.impact.trim()}`);
        }
        if (typeof last?.note === 'string' && last.note.trim()){
          lines.push(`  Notiz: ${last.note.trim()}`);
        }
      });
  } else {
    lines.push('Fraktionen: keine Interventionen protokolliert.');
  }

  const questions = Array.isArray(dash.fragen) ? dash.fragen : [];
  const questionLines = questions
    .map(describe_arc_question)
    .filter((line) => typeof line === 'string' && line.trim());
  if (questionLines.length){
    lines.push('Fragen:');
    questionLines.forEach((line) => {
      lines.push(`• ${line}`);
    });
  } else {
    lines.push('Fragen: keine offenen Rückfragen.');
  }

  return lines.join('\n');
}

function format_offline_report(entry, totalCount){
  if (!entry) return null;
  const segments = [];
  const reason = typeof entry.reason === 'string' ? entry.reason.trim() : '';
  if (reason){
    if (reason === 'command'){
      segments.push('manueller Abruf');
    } else if (reason === 'auto'){
      segments.push('Fallback');
    } else {
      segments.push(reason);
    }
  }
  if (entry.device){
    segments.push(`Gerät ${entry.device}`);
  }
  if (typeof entry.jammed === 'boolean'){
    segments.push(entry.jammed ? 'Jammer aktiv' : 'Jammer frei');
  }
  if (Number.isFinite(entry.range_m)){
    const range = Math.max(0, Math.round(entry.range_m));
    segments.push(`Reichweite ${range}m`);
  }
  if (Number.isFinite(entry.relays)){
    const relays = Math.max(0, Math.floor(entry.relays));
    segments.push(`Relais ${relays}`);
  }
  if (Number.isFinite(entry.scene_index) && Number.isFinite(entry.scene_total)){
    segments.push(`Szene ${entry.scene_index}/${entry.scene_total}`);
  } else if (Number.isFinite(entry.scene_index)){
    segments.push(`Szene ${entry.scene_index}`);
  }
  if (Number.isFinite(entry.episode)){
    segments.push(`EP ${entry.episode}`);
  }
  if (Number.isFinite(entry.mission)){
    segments.push(`MS ${entry.mission}`);
  }
  if (entry.note){
    segments.push(entry.note);
  }
  const total = Math.max(1, Number(totalCount) || 1);
  const header = `Offline-Protokoll (${total}×)`;
  if (!segments.length){
    return `${header}: Fallback aktiv.`;
  }
  return `${header}: ${segments.join(' · ')}`;
}

function render_offline_protocol(){
  const entries = offline_log_entries();
  if (!entries.length) return null;
  const latest = entries[entries.length - 1];
  const total = state.logs?.flags?.offline_help_count || entries.length;
  return format_offline_report(latest, total);
}

function format_market_entry(entry){
  if (!entry || typeof entry !== 'object') return '';
  const segments = [];
  if (typeof entry.timestamp === 'string' && entry.timestamp.trim()){
    segments.push(entry.timestamp.trim());
  }
  if (typeof entry.item === 'string' && entry.item.trim()){
    segments.push(entry.item.trim());
  }
  if (Number.isFinite(entry.quantity) && entry.quantity > 1){
    segments.push(`x${Math.max(1, Math.floor(entry.quantity))}`);
  }
  const cost = Number(entry.cost_cu);
  if (Number.isFinite(cost)){
    segments.push(`${Math.max(0, Math.round(cost))} CU`);
  }
  if (typeof entry.px_clause === 'string' && entry.px_clause.trim()){
    segments.push(entry.px_clause.trim());
  }
  if (typeof entry.note === 'string' && entry.note.trim()){
    segments.push(entry.note.trim());
  }
  if (typeof entry.source === 'string' && entry.source.trim()){
    segments.push(`Quelle ${entry.source.trim()}`);
  }
  return segments.join(' · ');
}

function render_market_trace(limit = 2){
  const log = ensure_market_log();
  if (!log.length) return null;
  const slice = log.slice(Math.max(0, log.length - Math.max(1, limit)));
  const entries = slice.map(format_market_entry).filter(Boolean);
  if (!entries.length) return null;
  if (log.length > slice.length){
    entries.unshift('…');
  }
  return `Chronopolis-Trace (${log.length}×): ${entries.join(' | ')}`;
}

function render_foreshadow_report(limit = 3){
  const entries = foreshadow_entries();
  if (!entries.length) return null;
  const slice = entries.slice(Math.max(0, entries.length - Math.max(1, limit)));
  const summaries = slice.map((entry) => {
    if (!entry || typeof entry !== 'object') return '';
    const parts = [];
    const tag = typeof entry.tag === 'string' && entry.tag.trim() ? entry.tag.trim() : 'Foreshadow';
    parts.push(tag);
    if (Number.isFinite(entry.scene)){
      parts.push(`Szene ${entry.scene}`);
    }
    if (typeof entry.message === 'string' && entry.message.trim()){
      parts.push(entry.message.trim());
    }
    return parts.join(' – ');
  }).filter(Boolean);
  if (!summaries.length) return null;
  if (entries.length > slice.length){
    summaries.unshift('…');
  }
  return `Foreshadow-Log (${entries.length}×): ${summaries.join(' | ')}`;
}

function render_runtime_flags_summary(){
  ensure_logs();
  ensure_action_contract();
  const flags = state.logs?.flags || {};
  const parts = [];
  if (typeof flags.runtime_version === 'string' && flags.runtime_version.trim()){
    parts.push(`Runtime ${flags.runtime_version.trim()}`);
  }
  parts.push('Compliance-Hook inaktiv');
  parts.push(
    flags.chronopolis_warn_seen
      ? 'Chronopolis-Warnung quittiert'
      : 'Chronopolis-Warnung offen'
  );
  if (Number.isFinite(flags.offline_help_count) && flags.offline_help_count > 0){
    parts.push(`Offline-Hilfe ${Math.max(0, Math.floor(flags.offline_help_count))}×`);
  }
  const offlineLast = typeof flags.offline_help_last_scene === 'string'
    ? flags.offline_help_last_scene.trim()
    : (typeof flags.offline_help_last === 'string' ? flags.offline_help_last.trim() : '');
  if (offlineLast){
    parts.push(`Offline zuletzt ${offlineLast}`);
  }
  const actionContract = flags.platform_action_contract;
  const actionMode = typeof actionContract?.action_mode === 'string'
    ? actionContract.action_mode.trim()
    : '';
  if (actionMode){
    parts.push(`Action-Contract ${actionMode.toUpperCase()}`);
  }
  const howtoHits = Array.isArray(flags.howto_guard_hits) ? flags.howto_guard_hits.length : 0;
  if (howtoHits > 0){
    parts.push(`How-to-Guard ${howtoHits}×`);
  }
  if (flags.acceptance_12_missing_sf_off){
    parts.push('Mission 5 ohne SF-OFF gestartet');
  }
  if (flags.qa_mode){
    const qaParts = [];
    if (flags.qa_addressing){
      qaParts.push(`Ansprache ${flags.qa_addressing.toUpperCase()}`);
    }
    if (Number.isFinite(flags.qa_player_count)){
      qaParts.push(`${Math.max(1, Math.floor(flags.qa_player_count))} Spieler`);
    }
    if (flags.qa_debrief){
      qaParts.push('Debrief geloggt');
    }
    parts.push(`QA-Mode${qaParts.length ? `: ${qaParts.join(' / ')}` : ''}`);
  }
  if (!parts.length) return null;
  return `Runtime-Flags: ${parts.join(' · ')}`;
}

function asNumber(value){
  if (value === null || value === undefined) return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

const BOOLEAN_TRUE_TOKENS = new Set([
  'true',
  '1',
  'yes',
  'y',
  'ja',
  'j',
  'ok',
  'okay',
  'success',
  'successful',
  'succeeded',
  'stabilized',
  'stabilised',
  'stabilise',
  'completed',
  'complete',
  'done'
]);

const BOOLEAN_FALSE_TOKENS = new Set([
  'false',
  '0',
  'no',
  'n',
  'nein',
  'not',
  'fail',
  'failed',
  'failure',
  'unstable',
  'unstabilized',
  'unstabilised',
  'aborted',
  'abort',
  'cancel',
  'cancelled',
  'canceled'
]);

function asBoolean(value){
  if (value === null || value === undefined) return null;
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number'){
    if (Number.isNaN(value)) return null;
    return value !== 0;
  }
  if (typeof value === 'string'){
    const normalized = value.trim().toLowerCase();
    if (!normalized) return null;
    if (BOOLEAN_TRUE_TOKENS.has(normalized)) return true;
    if (BOOLEAN_FALSE_TOKENS.has(normalized)) return false;
    return null;
  }
  return null;
}

function normalize_cu(value){
  const num = asNumber(value);
  if (num === null) return null;
  return Math.max(0, Math.round(num));
}

function sumCuFromArray(entries){
  if (!Array.isArray(entries)) return null;
  let total = 0;
  let found = false;
  entries.forEach((entry) => {
    if (entry === null || entry === undefined) return;
    if (typeof entry === 'number'){
      total += entry;
      found = true;
      return;
    }
    if (typeof entry !== 'object') return;
    const label = [entry.currency, entry.type, entry.kind, entry.key]
      .find((token) => typeof token === 'string' && /cu/i.test(token));
    if (!label) return;
    const amount = asNumber(entry.amount ?? entry.value ?? entry.cu ?? entry.credits);
    if (amount !== null){
      total += amount;
      found = true;
    }
  });
  return found ? total : null;
}

function normalize_risk_level(raw){
  if (typeof raw === 'string'){
    const value = raw.trim().toLowerCase();
    if (!value) return null;
    if (value.includes('low') || value.includes('niedrig')) return 'low';
    if (value.includes('high') || value.includes('hoch')) return 'high';
    if (value.includes('mid') || value.includes('medium') || value.includes('mittel')) return 'mid';
  }
  if (Number.isFinite(raw)){
    if (raw <= 1) return 'low';
    if (raw >= 3) return 'high';
    return 'mid';
  }
  return null;
}

function resolve_risk_level(outcome = {}){
  const candidates = [
    outcome?.risk,
    outcome?.risk_level,
    outcome?.riskLevel,
    outcome?.difficulty,
    outcome?.mission_risk,
    outcome?.mission?.risk,
    state.campaign?.risk,
    state.campaign?.risk_level
  ];
  for (const candidate of candidates){
    const normalized = normalize_risk_level(candidate);
    if (normalized) return normalized;
  }
  return 'mid';
}

function resolve_completion_tier(outcome = {}){
  const boolBonus = outcome?.bonus === true
    || outcome?.bonus_objectives === true
    || outcome?.bonusAchieved === true;
  const boolPartial = outcome?.partial === true || outcome?.teil_erfolg === true;
  const boolFail = outcome?.failed === true
    || outcome?.aborted === true
    || outcome?.failure === true;
  const candidates = [
    outcome?.result,
    outcome?.status,
    outcome?.outcome,
    outcome?.summary,
    outcome?.mission_result,
    outcome?.mission?.result
  ].map((value) => (typeof value === 'string' ? value.trim().toLowerCase() : ''));
  if (
    boolBonus
    || candidates.some((value) => (
      value.includes('bonus')
      || value.includes('perfect')
      || value.includes('voll')
    ))
  ){
    return 'bonus';
  }
  if (
    boolFail
    || candidates.some((value) => (
      value.includes('fail')
      || value.includes('aborted')
      || value.includes('scheiter')
    ))
  ){
    return 'fail';
  }
  if (
    boolPartial
    || candidates.some((value) => value.includes('teil') || value.includes('partial'))
  ){
    return 'partial';
  }
  return 'success';
}

function compute_default_cu_reward(outcome = {}){
  const risk = resolve_risk_level(outcome);
  const tier = resolve_completion_tier(outcome);
  const baseMap = { low: 400, mid: 500, high: 600 };
  const base = baseMap[risk] ?? 500;
  const multiplierMap = { partial: 0.6, success: 1.0, bonus: 1.2, fail: 0.3 };
  const multiplier = multiplierMap[tier] ?? 1.0;
  let reward = base * multiplier;
  const teamSize = asNumber(
    outcome?.team_size ?? outcome?.team?.size ?? state.team?.size ?? state.team?.members?.length
  );
  if (teamSize !== null && teamSize > 0 && teamSize < 3){
    reward *= 1.5;
  }
  reward = Math.round(reward);
  return reward > 0 ? reward : null;
}

function extractCuReward(outcome){
  const sources = [
    outcome,
    outcome?.reward,
    outcome?.rewards,
    outcome?.rewards?.primary,
    outcome?.currency,
    outcome?.payout,
    outcome?.economy,
    outcome?.economy?.delta,
    outcome?.economy?.change
  ];
  const keys = [
    'cu_reward',
    'chrono_units',
    'chronounits',
    'chronounit',
    'cu',
    'credits',
    'payout',
    'amount',
    'value'
  ];
  for (const source of sources){
    if (!source) continue;
    if (Array.isArray(source)){
      const summed = sumCuFromArray(source);
      if (summed !== null) return summed;
      continue;
    }
    for (const key of keys){
      const value = asNumber(source[key]);
      if (value !== null) return value;
    }
    if (typeof source === 'object'){
      for (const [key, value] of Object.entries(source)){
        if (typeof value === 'object'){
          const nested = extractCuReward(value);
          if (nested !== null) return nested;
        }
        if (typeof key === 'string' && /cu/i.test(key)){
          const asNum = asNumber(value);
          if (asNum !== null) return asNum;
        }
      }
    }
  }
  const computed = compute_default_cu_reward(outcome);
  if (computed !== null) return computed;
  const fallback = asNumber(state.campaign?.cu_payout);
  return fallback !== null && fallback > 0 ? fallback : null;
}

function resolveLevelInfo(outcome){
  const candidatePairs = [
    [outcome?.level_before, outcome?.level_after],
    [outcome?.prev_level, outcome?.new_level],
    [outcome?.level?.before, outcome?.level?.after],
    [outcome?.lvl_before, outcome?.lvl_after],
    [outcome?.level_start, outcome?.level_end]
  ];
  let before = null;
  let after = null;
  for (const [b, a] of candidatePairs){
    const nb = asNumber(b);
    const na = asNumber(a);
    if (nb !== null && na !== null){
      before = nb;
      after = na;
      break;
    }
  }
  if (after === null){
    const charLevel = asNumber(state.character?.lvl ?? state.character?.level);
    if (charLevel !== null){
      after = charLevel;
    }
  }
  if (before === null && after !== null){
    const delta = asNumber(outcome?.level_delta ?? outcome?.lvl_delta);
    if (delta !== null){
      before = after - delta;
    }
  }
  const leveledUp = (() => {
    if (before !== null && after !== null) return after > before;
    if (outcome?.level_up === true) return true;
    const delta = asNumber(outcome?.level_delta ?? outcome?.lvl_delta);
    return delta !== null && delta > 0;
  })();
  return { before, after, leveledUp };
}

function render_rewards(outcome = {}, missionResult = {}){
  ensure_campaign();
  ensure_character();
  ensure_economy();

  const segments = [];
  const cuReward = extractCuReward(outcome);
  if (cuReward !== null){
    segments.push(`Chrono Units +${cuReward} CU`);
  } else {
    segments.push('Chrono Units n/a');
  }

  const { before: lvlBefore, after: lvlAfter, leveledUp } = resolveLevelInfo(outcome);
  if (leveledUp && lvlBefore !== null && lvlAfter !== null){
    segments.push(`Level-Up ${lvlBefore}→${lvlAfter}`);
  } else if (lvlAfter !== null){
    segments.push(`Level ${lvlAfter}`);
  }

  const px = clamp(
    asNumber(missionResult?.paradoxon_index)
      ?? asNumber(state.campaign?.paradoxon_index)
      ?? 0,
    0,
    5
  );
  const pxGain = Math.max(
    0,
    asNumber(missionResult?.px_gain)
      ?? px_gain_per_mission(asNumber(outcome?.temp) ?? mission_temp())
  );
  segments.push(`Resonanz Px ${px}/5 (+${pxGain} pro Mission)`);

  const rank = state.character?.rank || state.character?.callsign;
  if (rank){
    segments.push(`Rang ${rank}`);
  }

  const reputation = asNumber(state.character?.reputation) ?? asNumber(state.character?.ruf);
  if (reputation !== null){
    const tierNames = ['0', 'I', 'II', 'III', 'IV', 'V'];
    const tierLevel = Math.max(0, Math.min(5, reputation));
    segments.push(`Ruf ${reputation >= 0 ? '+' : ''}${reputation} · Lizenz Tier ${tierNames[tierLevel] || '0'}`);
  }

  return `Belohnungen · ${segments.join(' · ')}`;
}

function build_wallet_roster(){
  const roster = [];
  const indexById = new Map();
  const register = (candidate = {}, fallbackLabel) => {
    const rawId = typeof candidate.id === 'string' && candidate.id.trim()
      ? candidate.id.trim()
      : null;
    const labels = [
      candidate.callsign,
      candidate.name,
      candidate.alias,
      candidate.handle,
      fallbackLabel
    ].filter((value) => typeof value === 'string' && value.trim());
    const label = labels.length ? labels[0].trim() : null;
    let id = rawId;
    if (!id && label){
      id = label.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '');
    }
    if (!id){
      id = `agent-${roster.length + 1}`;
    }
    if (indexById.has(id)){
      const existing = roster[indexById.get(id)];
      if (!existing.label && label){
        existing.label = label;
      }
      return existing;
    }
    const entry = { id, label: label || id };
    roster.push(entry);
    indexById.set(id, roster.length - 1);
    return entry;
  };

  const character = ensure_character();
  register(character, 'Operator');

  const party = ensure_party();
  if (Array.isArray(party.characters)){
    party.characters.forEach((member) => {
      if (member && typeof member === 'object'){
        register(member, 'Agent');
      }
    });
  }

  const team = ensure_team();
  if (Array.isArray(team.members)){
    team.members.forEach((member) => {
      if (member && typeof member === 'object'){
        register(member, 'Agent');
      }
    });
  }

  if (!roster.length){
    register({ id: 'agent-1', callsign: 'Agent' }, 'Agent');
  }

  return { roster, indexById };
}

function normalize_wallet_instruction(entry, fallbackMember, rosterInfo){
  if (entry === null || entry === undefined) return null;
  let payload = entry;
  if (typeof entry === 'number'){
    payload = { amount: entry };
  } else if (typeof entry === 'string'){
    const parts = entry.split(':');
    if (parts.length === 2){
      payload = { id: parts[0], amount: parts[1] };
    } else {
      return null;
    }
  }
  if (typeof payload !== 'object' || Array.isArray(payload)){
    return null;
  }
  let id = typeof payload.id === 'string' && payload.id.trim()
    ? payload.id.trim()
    : null;
  let label = typeof payload.label === 'string' && payload.label.trim()
    ? payload.label.trim()
    : null;
  if (!label && typeof payload.name === 'string' && payload.name.trim()){
    label = payload.name.trim();
  }
  if (!id && fallbackMember){
    id = fallbackMember.id;
    label = label || fallbackMember.label;
  }
  if (!id){
    return null;
  }
  if (!label && rosterInfo.indexById.has(id)){
    label = rosterInfo.roster[rosterInfo.indexById.get(id)].label;
  }
  const amount = normalize_cu(
    payload.amount
      ?? payload.share
      ?? payload.value
      ?? payload.cu
      ?? payload.payout
      ?? payload.delta
      ?? payload.balance
  );
  const weightSource = asNumber(
    payload.ratio ?? payload.weight ?? payload.share_ratio ?? payload.portion
  );
  let ratio = null;
  if (weightSource !== null){
    ratio = Math.max(0, weightSource);
  } else {
    const percentSource = asNumber(payload.percent ?? payload.percent_share);
    if (percentSource !== null){
      const normalizedPercent = percentSource > 1 ? percentSource / 100 : percentSource;
      ratio = Math.max(0, normalizedPercent);
    }
  }
  const result = {
    id,
    label,
    amount: amount !== null ? Math.max(0, amount) : null,
    ratio: ratio !== null ? Math.max(0, ratio) : null
  };
  if (result.amount === null && result.ratio === null){
    return null;
  }
  return result;
}

function gather_wallet_instructions(outcome, rosterInfo){
  const instructions = [];
  const fallbackQueue = rosterInfo.roster.slice();
  const nextFallback = () => (fallbackQueue.length ? fallbackQueue.shift() : null);
  const pushEntry = (entry) => {
    const normalized = normalize_wallet_instruction(entry, nextFallback(), rosterInfo);
    if (normalized){
      instructions.push(normalized);
    }
  };
  const consider = (source) => {
    if (!source) return;
    if (Array.isArray(source)){
      source.forEach((item) => pushEntry(item));
      return;
    }
    if (typeof source === 'object'){
      for (const [key, value] of Object.entries(source)){
        if (value && typeof value === 'object' && !Array.isArray(value)){
          pushEntry({ id: key, ...value });
        } else {
          pushEntry({ id: key, amount: value });
        }
      }
    }
  };

  consider(outcome?.economy?.split);
  consider(outcome?.economy?.wallet_split);
  consider(outcome?.economy?.wallets);
  consider(outcome?.wallet_split);
  consider(outcome?.wallets);
  consider(outcome?.cu_split);
  if (outcome?.split && typeof outcome.split === 'object' && !Array.isArray(outcome.split)){
    consider(outcome.split.wallets ?? outcome.split.members ?? outcome.split);
  }
  return instructions;
}

function compute_wallet_allocations(totalCu, rosterInfo, instructions){
  const aggregated = new Map();
  instructions.forEach((instruction) => {
    const { id } = instruction;
    if (!id) return;
      const base = aggregated.get(id) || {
        id,
        label:
          instruction.label ||
          (rosterInfo.indexById.has(id)
            ? rosterInfo.roster[rosterInfo.indexById.get(id)].label
            : id),
        amount: 0,
        ratio: 0
      };
    if (instruction.amount !== null){
      base.amount = Math.max(0, base.amount + instruction.amount);
    }
    if (instruction.ratio !== null){
      base.ratio = Math.max(0, base.ratio + instruction.ratio);
    }
    if (!base.label && instruction.label){
      base.label = instruction.label;
    }
    aggregated.set(id, base);
  });

  let available = Math.max(0, Math.round(totalCu));
  const allocations = [];
  const addAllocation = (id, label, amount) => {
    const value = Math.max(0, Math.round(amount));
    if (value <= 0) return 0;
    let record = allocations.find((entry) => entry.id === id);
    if (!record){
      record = {
        id,
        label:
          label ||
          (rosterInfo.indexById.has(id)
            ? rosterInfo.roster[rosterInfo.indexById.get(id)].label
            : id),
        amount: 0
      };
      allocations.push(record);
    } else if (!record.label && label){
      record.label = label;
    }
    record.amount += value;
    return value;
  };

  aggregated.forEach((entry) => {
    if (available <= 0) return;
    if (entry.amount > 0){
      const assigned = addAllocation(
        entry.id,
        entry.label,
        Math.min(available, Math.round(entry.amount))
      );
      available -= assigned;
    }
  });

  if (available > 0){
    const ratioEntries = Array.from(aggregated.values()).filter((entry) => entry.ratio > 0);
    if (ratioEntries.length){
      const totalRatio = ratioEntries.reduce((sum, entry) => sum + entry.ratio, 0);
      if (totalRatio > 0){
        let distributed = 0;
        ratioEntries.forEach((entry, index) => {
          if (available - distributed <= 0) return;
          let share = available * (entry.ratio / totalRatio);
          if (index === ratioEntries.length - 1){
            share = available - distributed;
          } else {
            share = Math.round(share);
          }
          share = Math.max(0, Math.min(share, available - distributed));
          if (share > 0){
            addAllocation(entry.id, entry.label, share);
            distributed += share;
          }
        });
        available = Math.max(0, available - distributed);
      }
    }
  }

  if (available > 0 && instructions.length === 0){
    const recipients = rosterInfo.roster.length
      ? rosterInfo.roster
      : [{ id: 'agent-1', label: 'Agent' }];
    const baseShare = Math.floor(available / recipients.length);
    let remainder = available - baseShare * recipients.length;
    recipients.forEach((member) => {
      let share = baseShare;
      if (remainder > 0){
        share += 1;
        remainder -= 1;
      }
      if (share > 0){
        addAllocation(member.id, member.label, share);
      }
    });
    available = 0;
  }

  const totalAssigned = allocations.reduce((sum, entry) => sum + entry.amount, 0);
  return { allocations, totalAssigned, leftover: Math.max(0, Math.round(totalCu) - totalAssigned) };
}

function apply_wallet_split(outcome, cuReward){
  const economy = ensure_economy();
  const rosterInfo = build_wallet_roster();
  const anchorId = rosterInfo.roster[0] ? rosterInfo.roster[0].id : null;
  const anchorLabel = rosterInfo.roster[0] ? rosterInfo.roster[0].label : null;
  const lines = [];

  // Hazard-Pay: kein Topf mehr -> wird dem Split zugeschlagen (an Anker gebucht).
  const hazardSource = outcome?.economy?.hazard_pay
    ?? outcome?.hazard_pay
    ?? outcome?.economy?.hazard;
  const hazardPay = normalize_cu(hazardSource);
  if (hazardPay !== null && hazardPay > 0 && anchorId){
    const rec = get_wallet_record(anchorId, anchorLabel);
    rec.balance = Math.max(0, Math.round(rec.balance || 0) + hazardPay);
    lines.push(`Hazard-Pay: ${hazardPay} CU priorisiert in den Split (${rec.name || anchorId}).`);
  }

  const reward = normalize_cu(cuReward);
  if (reward === null || reward <= 0){
    sync_primary_currency(economy, undefined, { reason: 'wallet_split', source: 'debrief' });
    const treasury = group_treasury_view(economy);
    lines.push(`Gruppenkasse: ${treasury} CU (Σ Wallets).`);
    return { lines, payout: hazardPay || 0, leftover: 0 };
  }
  const instructions = gather_wallet_instructions(outcome, rosterInfo);
  const { allocations, totalAssigned, leftover } = compute_wallet_allocations(
    reward,
    rosterInfo,
    instructions
  );
  // Direkt in die Wallets buchen (KEIN economy.cu-Zwischentopf).
  allocations.forEach((entry) => {
    const record = get_wallet_record(entry.id, entry.label);
    if (!record) return;
    record.balance = Math.max(0, Math.round(record.balance || 0) + entry.amount);
    if (!record.name && entry.label){
      record.name = entry.label;
    }
  });
  // Unteilbarer Rundungsrest -> Anker-Wallet (konservativ, nichts geht verloren).
  if (leftover > 0 && anchorId){
    const rec = get_wallet_record(anchorId, anchorLabel);
    rec.balance = Math.max(0, Math.round(rec.balance || 0) + leftover);
  }
  if (allocations.length){
    const summary = allocations
      .map((entry) => `${entry.label || entry.id} +${entry.amount} CU`)
      .join(' | ');
    lines.push(`Wallet-Split (${allocations.length}×): ${summary}`);
  }
  sync_primary_currency(economy, undefined, { reason: 'wallet_split', source: 'debrief' });
  const treasury = group_treasury_view(economy);
  const remainderText = leftover > 0 ? ` (Rundungsrest ${leftover} CU an Anker-Wallet)` : '';
  lines.push(`Gruppenkasse: ${treasury} CU (Σ Wallets)${remainderText}.`);
  // leftover ist jetzt verbucht -> payout enthaelt ihn, leftover-Rueckgabe = 0.
  return { lines, payout: totalAssigned + leftover, leftover: 0 };
}

// Faltet einen Alt-Topf (hq_pool/cu/credits/...) aus Legacy-Saves konservativ
// ins Anker-Wallet (Index 0). Einmalig + idempotent (hq_pool wird danach geloescht).
// Faltet einen Legacy-Geld-Topf (hq_pool/balance/assets) konservativ in die
// Charakter-Wallets und projiziert characters[].wallet -> economy.wallets.
// Arbeitet auf der DATEN-Ebene des Saves (data.party.characters[], data.economy),
// laeuft in migrate_save VOR prepare_save_economy (das den Topf strippt).
//
// WICHTIG: KEINE cu/credits in den Topf-Keys - das sind seit jeher der
// berechnete View-Spiegel (= Summe Wallets), nicht von einem echten Topf zu
// unterscheiden. Wuerde man sie falten, entstuende bei jedem Reload Inflation.
//
// Konservativ + idempotent: der Topf wird genau einmal ins Anker-Wallet (Index 0
// der kanonischen Roster-Liste) addiert, dann aus economy entfernt. Ein zweiter
// Lauf findet keinen Topf mehr.
function fold_legacy_pool_into_characters(data){
  if (!data || typeof data !== 'object') return;
  const economy = (data.economy && typeof data.economy === 'object') ? data.economy : (data.economy = {});
  const roster = Array.isArray(data?.party?.characters) ? data.party.characters : [];

  // (1) Alt-Topf sichern (nur echte Topf-Keys, NIE cu/credits).
  let legacyPool = 0;
  for (const key of ['hq_pool', 'balance', 'assets']){
    const v = normalize_primary_currency(economy[key]);
    if (v !== null && v > 0){ legacyPool = v; break; }
  }
  // (2) Topf konservativ ins Anker-Wallet (party.characters[0]) falten.
  if (legacyPool > 0 && roster.length){
    const anchor = roster[0];
    const cur = normalize_primary_currency(anchor.wallet);
    anchor.wallet = Math.max(0, (cur === null ? 0 : cur) + legacyPool);
  }
  // Legacy-Topf-Felder aus economy entfernen (kein gespeicherter Topf mehr).
  for (const key of ['hq_pool', 'balance', 'assets']){
    if (key in economy) delete economy[key];
  }
  // (3) economy.wallets aus characters[].wallet projizieren (Owner-Key = id).
  const wallets = {};
  roster.forEach((member) => {
    if (!member || typeof member !== 'object') return;
    const id = normalize_wallet_id(member.id);
    if (!id) return;
    const bal = normalize_primary_currency(member.wallet);
    const name = typeof member.name === 'string' && member.name.trim()
      ? member.name.trim()
      : (typeof member.callsign === 'string' && member.callsign.trim() ? member.callsign.trim() : null);
    wallets[id] = { balance: bal === null ? 0 : Math.max(0, bal), ...(name ? { name } : {}) };
  });
  economy.wallets = wallets;
  // cu/credits als View-Spiegel (= Summe Wallets) setzen.
  const total = sum_wallet_balances(wallets).total;
  economy.cu = total;
  economy.credits = total;
}

// Liest den gespeicherten Startwert eines Charakters (characters[].wallet,
// also state.character / party.characters[] / team.members[]) anhand der id.
// characters[].wallet ist die gespeicherte Geld-SSOT; economy.wallets ist nur
// der Laufzeit-Spiegel davon.
function wallet_seed_from_character(id){
  if (!id) return 0;
  const sources = [];
  if (state.character && typeof state.character === 'object') sources.push(state.character);
  const party = state.party;
  if (party && Array.isArray(party.characters)) sources.push(...party.characters);
  const team = state.team;
  if (team && Array.isArray(team.members)) sources.push(...team.members);
  for (const src of sources){
    if (!src || typeof src !== 'object') continue;
    const srcId = typeof src.id === 'string' && src.id.trim() ? src.id.trim() : null;
    if (srcId === id){
      const w = asNumber(src.wallet);
      if (w !== null) return Math.max(0, Math.round(w));
    }
  }
  return 0;
}

function initialize_wallets_from_roster(){
  ensure_economy();
  const wallets = wallet_lookup();
  const { roster } = build_wallet_roster();
  let created = 0;
  roster.forEach((entry) => {
    if (!entry || !entry.id) return;
    if (!wallets[entry.id]){
      // Startguthaben aus characters[].wallet (SSOT) uebernehmen, sonst 0.
      const seed = wallet_seed_from_character(entry.id);
      wallets[entry.id] = { balance: Math.max(0, Math.round(seed || 0)), name: entry.label || null };
      created += 1;
    } else if (!wallets[entry.id].name && entry.label){
      wallets[entry.id].name = entry.label;
    }
  });
  if (created > 0){
    hud_toast(`Wallets initialisiert (${created}×)`, 'HQ');
  }
  return created;
}

// Offizieller Gruppenkasse-View (= Summe aller Wallets), NICHT gespeichert.
function group_treasury_view(economy = state.economy){
  return sum_wallet_balances(economy && economy.wallets).total;
}

// Wallet->Wallet-Uebergabe, streng konservativ (Summe bleibt gleich).
function transfer_cu(fromId, toId, amount){
  const economy = ensure_economy();
  const wallets = wallet_lookup();
  const amt = normalize_cu(amount);
  if (amt === null || amt <= 0){
    throw new Error('Transfer: Betrag muss positiv sein.');
  }
  const from = normalize_wallet_id(fromId);
  const to = normalize_wallet_id(toId);
  if (!from || !to){
    throw new Error('Transfer: Ungueltige Wallet-ID.');
  }
  if (from === to){
    throw new Error('Transfer: Quelle und Ziel identisch.');
  }
  if (!wallets[from]){
    throw new Error(`Transfer: Quell-Wallet ${from} existiert nicht.`);
  }
  if (!wallets[to]){
    throw new Error(`Transfer: Ziel-Wallet ${to} existiert nicht.`);
  }
  const fromBal = Math.max(0, Math.round(wallets[from].balance || 0));
  if (fromBal < amt){
    throw new Error(
      `Transfer gescheitert: ${wallets[from].name || from} hat nur ${fromBal} CU (benoetigt ${amt}).`);
  }
  const before = group_treasury_view(economy);
  wallets[from].balance = fromBal - amt;
  wallets[to].balance = Math.max(0, Math.round(wallets[to].balance || 0)) + amt;
  sync_primary_currency(economy, undefined, { reason: 'wallet_transfer', source: 'transfer' });
  const after = group_treasury_view(economy);
  if (before !== after){
    throw new Error(`Transfer-Invariante verletzt: ${before} != ${after}`);
  }
  // Dediziertes cu_transfer-Trace (unabhaengig von der Treasury-Invariante - die
  // bleibt per Definition konstant, also wuerde record_currency_sync nichts loggen).
  record_trace('cu_transfer', { from, to, amount: amt });
  hud_toast(`Transfer: ${amt} CU ${wallets[from].name || from} → ${wallets[to].name || to}`, 'HQ');
  return { from, to, amount: amt, treasury: after };
}

function sum_wallet_balances(wallets){
  if (!wallets || typeof wallets !== 'object') return { total: 0, count: 0 };
  let total = 0;
  let count = 0;
  Object.values(wallets).forEach((record) => {
    if (!record || typeof record !== 'object') return;
    const balance = Number(record.balance);
    if (Number.isFinite(balance)){
      total += Math.max(0, Math.round(balance));
    }
    count += 1;
  });
  return { total: Math.max(0, Math.round(total)), count };
}

function sum_market_spend(logs){
  const entries = sanitize_market_entries(logs?.market);
  const total = entries.reduce((sum, entry) => {
    const cost = Number(entry?.cost_cu);
    if (!Number.isFinite(cost)) return sum;
    return sum + Math.max(0, Math.round(cost));
  }, 0);
  return { total_cu: Math.max(0, Math.round(total)), entries: entries.length };
}

function economy_audit_guidelines(level, walletCount){
  if (!Number.isFinite(level)) return null;
  let band = null;
  let walletMin = null;
  let walletMax = null;
  // Der fruehere HQ-Pool-Anteil ist in die Pro-Wallet-Baender eingerechnet
  // (moderate Stauchung, siehe cu-waehrungssystem.md). Kein separates hq-Band mehr.
  if (level >= 900){
    band = '900+';
    walletMin = 7000;
    walletMax = 12000;
  } else if (level >= 512){
    band = '512';
    walletMin = 3500;
    walletMax = 6000;
  } else if (level >= 120){
    band = '120';
    walletMin = 1200;
    walletMax = 2400;
  }
  if (!band) return null;
  // Gruppenkasse-Zielband = Pro-Wallet-Band x Wallet-Anzahl (ersetzt hq_pool-Band).
  const treasury = walletCount > 0
    ? { min: walletMin * walletCount, max: walletMax * walletCount }
    : null;
  return {
    level_band: band,
    targets: {
      wallet_avg: { min: walletMin, max: walletMax },
      treasury
    }
  };
}

function resolve_economy_audit_level(snapshot){
  const hostLevel = asNumber(snapshot?.character?.lvl ?? snapshot?.character?.level ?? snapshot?.campaign?.level);
  if (hostLevel !== null){
    return { level: hostLevel, band_reason: 'session_anchor_level' };
  }
  const roster = Array.isArray(snapshot?.party?.characters)
    ? snapshot.party.characters
    : Array.isArray(snapshot?.team?.members)
      ? snapshot.team.members
      : [];
  const levels = roster
    .map((entry) => asNumber(entry?.lvl ?? entry?.level))
    .filter((value) => Number.isFinite(value));
  if (!levels.length){
    return { level: null, band_reason: 'unknown' };
  }
  const sorted = levels.slice().sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  const median = sorted.length % 2 === 0
    ? Math.round((sorted[mid - 1] + sorted[mid]) / 2)
    : sorted[mid];
  return { level: median, band_reason: 'roster_median' };
}

function build_economy_audit(s){
  const economy = s?.economy || {};
  const { total: walletSum, count: walletCount } = sum_wallet_balances(economy.wallets);
  const treasury = walletSum; // Gruppenkasse = Summe Wallets (View)
  const walletAvg = walletCount > 0 ? Math.round(walletSum / walletCount) : null;
  const { level, band_reason: bandReason } = resolve_economy_audit_level(s);
  const walletAvgScope = 'economy.wallets';
  const guidelines = economy_audit_guidelines(level, walletCount);
  const chronopolis = sum_market_spend(s?.logs);
  const targetRange = guidelines
    ? { ...guidelines.targets, level_band: guidelines.level_band }
    : null;
  const deltaFor = (value, range) => {
    if (!range || value === null || value === undefined) return null;
    if (value < range.min) return value - range.min;
    if (value > range.max) return value - range.max;
    return 0;
  };
  const delta = targetRange
    ? {
      treasury: deltaFor(treasury, targetRange.treasury),
      wallet_avg: deltaFor(walletAvg, targetRange.wallet_avg)
    }
    : null;
  const outOfRange = delta
    ? {
      treasury: delta.treasury !== null && delta.treasury !== 0,
      wallet_avg: delta.wallet_avg !== null && delta.wallet_avg !== 0
    }
    : null;
  return {
    level,
    band_reason: bandReason,
    treasury,
    wallet_sum: walletSum,
    wallet_count: walletCount,
    wallet_avg: walletAvg,
    wallet_avg_scope: walletAvgScope,
    target_range: targetRange,
    delta,
    chronopolis_sinks: chronopolis,
    out_of_range: outOfRange
  };
}

function maybe_toast_economy_audit(audit){
  if (!audit?.out_of_range) return;
  const parts = [];
  if (audit.out_of_range.treasury) parts.push('Gruppenkasse');
  if (audit.out_of_range.wallet_avg) parts.push('Wallets');
  const scope = parts.length ? parts.join('/') : 'Ökonomie';
  const band = audit.target_range
    ? `Lvl ${audit.target_range?.level_band || audit.level || 'n/a'}`
    : 'Endgame';
  hud_toast(`Economy-Audit: ${scope} außerhalb Richtwerten (${band}).`, 'HQ');
}

function ensure_arena(){
  state.arena ||= {};
  const arena = state.arena;
  arena.active = !!arena.active;
  arena.wins_player = Number.isFinite(arena.wins_player) ? arena.wins_player : 0;
  arena.wins_opponent = Number.isFinite(arena.wins_opponent) ? arena.wins_opponent : 0;
  arena.last_reward_episode = arena.last_reward_episode ?? null;
  arena.tier = Number.isFinite(arena.tier) ? arena.tier : 1;
  arena.proc_budget = Number.isFinite(arena.proc_budget) ? arena.proc_budget : 0;
  arena.artifact_limit = Number.isFinite(arena.artifact_limit) ? arena.artifact_limit : 0;
  arena.loadout_budget = Number.isFinite(arena.loadout_budget) ? arena.loadout_budget : 0;
  arena.audit = Array.isArray(arena.audit) ? arena.audit : [];
  arena.fee = Number.isFinite(arena.fee) ? arena.fee : 0;
  arena.scenario = arena.scenario ?? null;
  arena.damage_dampener = arena.damage_dampener !== false;
  arena.team_size = clamp_team_size(arena.team_size, { allowZero: false });
  arena.mode = typeof arena.mode === 'string' ? arena.mode : 'single';
  arena.match_policy = normalize_arena_match_policy(arena.match_policy);
  arena.phase_strike_tax = Number.isFinite(arena.phase_strike_tax) ? arena.phase_strike_tax : 0;
  arena.previous_mode = typeof arena.previous_mode === 'string' ? arena.previous_mode : null;
  arena.phase = typeof arena.phase === 'string' ? arena.phase : (arena.active ? 'active' : 'idle');
  arena.queue_state = normalize_arena_queue_state(arena.queue_state, {
    active: arena.active,
    phase: arena.phase
  });
  arena.zone = normalize_arena_zone(arena.zone, { active: arena.active });
  arena.policy_players = Array.isArray(arena.policy_players)
    ? arena.policy_players
        .map((entry) =>
          entry && typeof entry === 'object' ? clone_plain_object(entry) : null
        )
        .filter(Boolean)
    : undefined;
  if (
    !arena.resume_token
    || typeof arena.resume_token !== 'object'
    || Array.isArray(arena.resume_token)
  ){
    arena.resume_token = null;
  }
  apply_arena_rules(state);
  return arena;
}

function build_arena_resume_token(arena){
  if (!arena) return null;
  const scenario =
    arena.scenario && typeof arena.scenario === 'object'
      ? {
          description:
            pickString(arena.scenario.description, arena.scenario.name, arena.scenario.id) || null,
        }
      : null;
  const policyPlayers = Array.isArray(arena.policy_players)
    ? arena.policy_players
        .map((entry) => {
          if (!entry || typeof entry !== 'object') return null;
          const id = pickString(entry.id, entry.player_id);
          if (!id) return null;
          return {
            id: String(id).trim(),
            name: pickString(entry.name, entry.label, entry.callsign) || null,
          };
        })
        .filter(Boolean)
    : [];
  return {
    created_at: new Date().toISOString(),
    scenario,
    team_size: clamp_team_size(arena.team_size, { allowZero: false }),
    mode: typeof arena.mode === 'string' ? arena.mode : 'single',
    match_policy: normalize_arena_match_policy(arena.match_policy),
    previous_mode: typeof arena.previous_mode === 'string' ? arena.previous_mode : null,
    tier:
      Number.isFinite(arena.tier) && arena.tier > 0
        ? Math.min(3, Math.floor(arena.tier))
        : 1,
    fee_paid: Number.isFinite(arena.fee) ? Math.max(0, Math.floor(arena.fee)) : 0,
    audit: Array.isArray(arena.audit) ? arena.audit.slice() : [],
    started_episode: Number.isFinite(arena.started_episode)
      ? Math.floor(arena.started_episode)
      : null,
    policy_players: policyPlayers.length ? policyPlayers : undefined,
  };
}

function reset_arena_after_load(){
  const arena = ensure_arena();
  const hadCompleted = arena.phase === 'completed';
  const wasActive =
    !!arena.active || (arena.phase && arena.phase !== 'idle' && arena.phase !== 'completed');
  const resumeTokenFromSave =
    arena.resume_token && typeof arena.resume_token === 'object' && !Array.isArray(arena.resume_token)
      ? clone_plain_object(arena.resume_token)
      : null;
  const previousMode = (() => {
    const raw = pickString(arena.previous_mode, resumeTokenFromSave?.previous_mode);
    if (!raw) return 'mixed';
    const normalized = raw.trim().toLowerCase();
    return ['preserve', 'trigger', 'mixed'].includes(normalized) ? normalized : 'mixed';
  })();
  if (wasActive && !arena.previous_mode){
    arena.previous_mode = previousMode;
  }
  let resume_token = resumeTokenFromSave;
  if (wasActive){
    resume_token = build_arena_resume_token(arena);
    if (previousMode){
      resume_token.previous_mode = previousMode;
    }
    arena.resume_token = resume_token;
  } else if (resume_token && previousMode){
    arena.resume_token.previous_mode = previousMode;
  }
  const campaign = ensure_campaign();
  campaign.mode = previousMode;
  arena.active = false;
  arena.phase = hadCompleted || wasActive ? 'completed' : 'idle';
  arena.queue_state = hadCompleted || wasActive ? 'completed' : 'idle';
  arena.zone = 'safe';
  arena.phase_strike_tax = 0;
  return { wasActive, resume_token, previous_mode: previousMode };
}

function apply_arena_rules(ctx = state){
  if (!ctx || typeof ctx !== 'object'){ return null; }
  const arena = ctx.arena;
  if (!arena || typeof arena !== 'object'){ return null; }
  const active = !!arena.active;
  if (!active && arena.phase !== 'completed'){
    arena.phase = 'idle';
  } else if (active){
    arena.phase = arena.phase === 'completed' ? 'completed' : 'active';
  }
  const normalizedQueue = normalize_arena_queue_state(arena.queue_state, {
    active,
    phase: arena.phase
  });
  arena.queue_state = active ? normalizedQueue : 'idle';
  arena.zone = normalize_arena_zone(arena.zone, { active });
  arena.damage_dampener = active && arena.damage_dampener !== false;
  arena.phase_strike_tax = active ? phase_strike_tax(ctx) : 0;
  const markBuffer = target => {
    ensure_psi_buffer_flag(target);
  };
  markBuffer(ensure_character());
  const team = ensure_team();
  markBuffer(team);
  if (Array.isArray(team.members)){
    team.members.forEach(member => markBuffer(member));
  }
  const party = ensure_party();
  if (Array.isArray(party.characters)){
    party.characters.forEach(member => markBuffer(member));
  }
  if (!active){
    return arena;
  }
  return arena;
}

function ensure_chronopolis(){
  const economy = ensure_economy();
  economy.chronopolis ||= {};
  const chrono = economy.chronopolis;
  if (!Array.isArray(chrono.stock)) chrono.stock = [];
  if (typeof chrono.reset_serial !== 'number') chrono.reset_serial = 0;
  return chrono;
}

function ensureSuspendStorage(){
  fs.mkdirSync(SUSPEND_DIR, { recursive: true });
  return SUSPEND_DIR;
}

function majorMinor(version){
  if (!version) return null;
  const parts = String(version).split('.');
  return parts.slice(0, 2).join('.');
}

function safeCampaignId(){
  ensure_campaign();
  const raw = state.campaign?.id || state.character?.id || 'campaign';
  const normalized = String(raw).toLowerCase().replace(/[^a-z0-9_-]+/g, '-');
  const trimmed = normalized.replace(/^-+|-+$/g, '').replace(/-+/g, '-');
  return trimmed || 'campaign';
}

function suspendFilePath(){
  const dir = ensureSuspendStorage();
  const file = `${safeCampaignId()}.json`;
  return path.join(dir, file);
}

function sanitizeSnapshotClock(clock){
  if (!clock || typeof clock !== 'object') return {};
  return JSON.parse(JSON.stringify(clock));
}

function sanitizeSnapshotTimers(timers){
  if (!Array.isArray(timers)) return [];
  return JSON.parse(JSON.stringify(timers));
}

function sanitizeSnapshotFlags(flags){
  if (!flags || typeof flags !== 'object') return {};
  const out = { ...flags };
  return out;
}

function sanitizeSnapshotTeam(team){
  const base = ensure_team();
  return {
    stress: Number.isFinite(team?.stress) ? team.stress : base.stress,
    psi_heat: Number.isFinite(team?.psi_heat) ? team.psi_heat : base.psi_heat,
    status: typeof team?.status === 'string' ? team.status : base.status,
    cooldowns: { ...base.cooldowns, ...(team?.cooldowns || {}) }
  };
}

function sanitizeSnapshotInitiative(raw){
  const source = raw && typeof raw === 'object' ? raw : {};
  const order = Array.isArray(source.order)
    ? source.order
        .filter(entry => entry !== undefined && entry !== null)
        .map(entry => (typeof entry === 'object' ? clone_plain_object(entry) : entry))
    : [];
  const activeId = typeof source.active_id === 'string' && source.active_id.trim()
    ? source.active_id.trim()
    : null;
  return { order, active_id: activeId };
}

function sanitizeSnapshotHud(raw){
  const source = raw && typeof raw === 'object' ? raw : {};
  const timers = Array.isArray(source.timers)
    ? source.timers
        .map(normalize_hud_timer)
        .filter(entry => entry !== null)
        .map(entry => (typeof entry === 'object' ? clone_plain_object(entry) : entry))
    : [];
  return { timers };
}

function sanitizeSnapshotExfil(exfil){
  if (!exfil || typeof exfil !== 'object') return null;
  return {
    active: !!exfil.active,
    armed: !!exfil.armed,
    sweeps: Number.isFinite(exfil.sweeps) ? exfil.sweeps : 0,
    stress: Number.isFinite(exfil.stress) ? exfil.stress : 0,
    ttl_min: Number.isFinite(exfil.ttl_min) ? exfil.ttl_min : 0,
    ttl_sec: Number.isFinite(exfil.ttl_sec) ? exfil.ttl_sec : 0,
    anchor: exfil.anchor || null,
    alt_anchor: exfil.alt_anchor || null
  };
}

function suspend_snapshot(){
  ensure_campaign();
  ensure_mission();
  const team = ensure_team();
  const runtimeFlags = ensure_runtime_flags();
  const initiative = ensure_initiative();
  const hud = ensure_hud_state();
  if (state.arena?.active){
    throw new Error('Suspend blockiert während Arena-Lauf.');
  }
  if (state.exfil?.active){
    throw new Error('Suspend blockiert während laufender Exfiltration.');
  }
  if (state.roll?.open){
    throw new Error('Suspend nur zwischen Szenen oder nach einem Wurf-Ergebnis.');
  }
  const now = Date.now();
  const expiresAt = now + SUSPEND_TTL_MS;
  const file = suspendFilePath();
  const snapshot = {
    suspend_version: SUSPEND_VERSION,
    zr_version: ZR_VERSION,
    created_at: new Date(now).toISOString(),
    expires_at: new Date(expiresAt).toISOString(),
    volatile: true,
    campaign: {
      episode: state.campaign.episode,
      scene: state.scene?.index ?? state.campaign.scene,
      phase: state.campaign.phase,
      scene_total: Number.isFinite(state.scene?.total) ? state.scene.total : resolve_scene_total()
    },
    mission: {
      id: state.mission?.id ?? null,
      objective: state.mission?.objective ?? null,
      clock: sanitizeSnapshotClock(state.mission?.clock),
      timers: sanitizeSnapshotTimers(state.mission?.timers)
    },
    team: sanitizeSnapshotTeam(team),
    exfil: sanitizeSnapshotExfil(state.exfil),
    flags: sanitizeSnapshotFlags(runtimeFlags),
    initiative: sanitizeSnapshotInitiative(initiative),
    hud: sanitizeSnapshotHud(hud)
  };
  ensureSuspendStorage();
  fs.writeFileSync(file, JSON.stringify(snapshot, null, 2), 'utf8');
  runtimeFlags.suspend_active = true;
  state.suspend_snapshot = { created_at: now, expires_at: expiresAt, path: file };
  hud_toast('Session eingefroren · Ablauf <24h', 'HUD');
  return 'Suspend-Snapshot aktiv. Nutzt !resume, bevor 24h vergehen.';
}

function resume_snapshot(){
  ensure_campaign();
  ensure_mission();
  const runtimeFlags = ensure_runtime_flags();
  const file = suspendFilePath();
  if (!fs.existsSync(file)){
    runtimeFlags.suspend_active = false;
    state.suspend_snapshot = null;
    throw new Error('Kein Suspend-Snapshot gefunden. Bitte HQ-Save laden.');
  }
  const raw = JSON.parse(fs.readFileSync(file, 'utf8'));
  const now = Date.now();
  const expiresAt = raw.expires_at ? Date.parse(raw.expires_at) : null;
  if (expiresAt && Number.isFinite(expiresAt) && now > expiresAt){
    fs.unlinkSync(file);
    runtimeFlags.suspend_active = false;
    state.suspend_snapshot = null;
    hud_toast('Suspend verworfen · HQ-Save nötig', 'HUD');
    throw new Error('Suspend-Fenster verstrichen. Bitte HQ-Save laden.');
  }
  const snapshotVersion = majorMinor(raw.zr_version);
  if (snapshotVersion && snapshotVersion !== majorMinor(ZR_VERSION)){
    throw new Error(`Suspend-Version inkompatibel (${raw.zr_version} ≠ ${ZR_VERSION}).`);
  }
  state.campaign.episode = raw.campaign?.episode ?? state.campaign.episode;
  state.campaign.phase = normalize_phase_value(raw.campaign?.phase, state.campaign.phase);
  const sceneIndex = raw.campaign?.scene ?? state.scene?.index ?? state.campaign.scene;
  const fallbackTotal = Number.isFinite(state.scene?.total)
    ? state.scene.total
    : resolve_scene_total();
  const sceneTotalSource = raw.campaign?.scene_total;
  const sceneTotal = Number.isFinite(sceneTotalSource)
    ? Math.max(1, Math.floor(sceneTotalSource))
    : fallbackTotal;
  state.campaign.scene = sceneIndex;
  state.scene = {
    index: sceneIndex,
    foreshadows: state.scene?.foreshadows ?? 0,
    total: sceneTotal
  };
  const mission = ensure_mission();
  if (raw.mission){
    mission.id = raw.mission.id ?? mission.id ?? null;
    mission.objective = raw.mission.objective ?? mission.objective ?? null;
    mission.clock = sanitizeSnapshotClock(raw.mission.clock);
    mission.timers = sanitizeSnapshotTimers(raw.mission.timers);
  }
  if (raw.exfil){
    state.exfil = sanitizeSnapshotExfil(raw.exfil);
  }
  const team = ensure_team();
  if (raw.team){
    team.stress = Number.isFinite(raw.team.stress) ? raw.team.stress : team.stress;
    team.psi_heat = Number.isFinite(raw.team.psi_heat) ? raw.team.psi_heat : team.psi_heat;
    team.status = typeof raw.team.status === 'string' ? raw.team.status : team.status;
    team.cooldowns = { ...team.cooldowns, ...(raw.team.cooldowns || {}) };
  }
  const initiativeState = ensure_initiative();
  const restoredInitiative = sanitizeSnapshotInitiative(raw.initiative);
  initiativeState.order = restoredInitiative.order;
  initiativeState.active_id = restoredInitiative.active_id;
  const hudState = ensure_hud_state();
  const restoredHud = sanitizeSnapshotHud(raw.hud);
  hudState.timers = restoredHud.timers;
  const mergedFlags = sanitizeSnapshotFlags(raw.flags);
  Object.assign(runtimeFlags, mergedFlags);
  runtimeFlags.suspend_active = false;
  state.suspend_snapshot = null;
  fs.unlinkSync(file);
  state.roll = { open: false };
  const message = `Session fortgesetzt · Szene ${sceneIndex}/${sceneTotal}`;
  hud_toast(message, 'HUD');
  return `Suspend-Snapshot geladen. Szene ${sceneIndex}/${sceneTotal}.`;
}

function resolveSuspendPath(){
  return suspendFilePath();
}

function ensureArray(value){
  if (Array.isArray(value)){
    return value.filter(item => item !== undefined && item !== null && item !== '');
  }
  if (value === undefined || value === null || value === '') return [];
  return [value];
}

function normalize_gear_alias(value){
  if (typeof value !== 'string') return value;
  const normalized = value
    .toLowerCase()
    .replace(/ä/g, 'ae')
    .replace(/ö/g, 'oe')
    .replace(/ü/g, 'ue')
    .replace(/ß/g, 'ss')
    .replace(/[^a-z0-9]+/g, '');
  const mapped = GEAR_ALIAS_MAP[normalized];
  return mapped || value;
}

function normalize_loadout_aliases(loadout){
  const base = loadout && typeof loadout === 'object' ? clone_plain_object(loadout) : {};
  for (const [key, value] of Object.entries(base)){
    if (Array.isArray(value)){
      base[key] = value
        .map(entry => normalize_gear_alias(entry))
        .filter(entry => entry !== undefined && entry !== null && entry !== '');
    } else if (value && typeof value === 'object'){
      base[key] = normalize_loadout_aliases(value);
    } else {
      base[key] = normalize_gear_alias(value);
    }
  }
  return base;
}

function cloneLoadout(loadout){
  if (!loadout || typeof loadout !== 'object') return {};
  return JSON.parse(JSON.stringify(loadout));
}

function enforceProcBudget(loadout, limit, auditLog, label){
  if (!Number.isFinite(limit) || limit < 0) return loadout;
  let remaining = limit;
  for (const key of ARENA_PROC_KEYS){
    const items = ensureArray(loadout[key]);
    if (items.length === 0){
      loadout[key] = [];
      continue;
    }
    const kept = [];
    for (const item of items){
      if (remaining > 0){
        kept.push(item);
        remaining -= 1;
      } else {
        auditLog.push(`${label}: Proc-Budget erreicht – '${item}' aus ${key} deaktiviert`);
      }
    }
    loadout[key] = kept;
  }
  return loadout;
}

function extractArtifactEntries(loadout){
  const entries = [];
  for (const key of ARENA_ARTIFACT_KEYS){
    const value = loadout[key];
    if (Array.isArray(value)){
      value.forEach((entry, index) => {
        if (entry){
          entries.push({ key, index, value: entry });
        }
      });
    } else if (value){
      entries.push({ key, index: null, value });
    }
  }
  for (const key of ARENA_PROC_KEYS){
    const arr = ensureArray(loadout[key]);
    arr.forEach((entry, index) => {
      if (typeof entry === 'string' && /artefakt|artifact/i.test(entry)){
        entries.push({ key, index, value: entry, derived: true });
      }
    });
  }
  return entries;
}

function enforceArtifactLimit(loadout, limit, auditLog, label){
  if (!Number.isFinite(limit) || limit < 0) limit = 0;
  const entries = extractArtifactEntries(loadout);
  let kept = 0;
  for (const entry of entries){
    if (kept < limit){
      kept += 1;
      continue;
    }
    auditLog.push(`${label}: Artefakt-Limit erreicht – '${entry.value}' entfernt`);
    if (entry.index === null){
      if (Array.isArray(loadout[entry.key])){
        loadout[entry.key] = [];
      } else {
        loadout[entry.key] = null;
      }
    } else if (Array.isArray(loadout[entry.key])){
      const arr = loadout[entry.key];
      if (entry.index >= 0 && entry.index < arr.length){
        arr.splice(entry.index, 1);
      }
    }
  }
  return loadout;
}

function enforceLoadoutBudget(loadout, limit, auditLog, label){
  if (!Number.isFinite(limit) || limit <= 0) return loadout;
  let remaining = limit;
  for (const key of ARENA_LOADOUT_KEYS){
    const items = ensureArray(loadout[key]);
    if (items.length === 0){
      loadout[key] = [];
      continue;
    }
    if (items.length <= remaining){
      loadout[key] = items;
      remaining -= items.length;
      continue;
    }
    const kept = items.slice(0, remaining);
    const removed = items.slice(remaining);
    removed.forEach((item) => {
      auditLog.push(`${label}: Loadout-Budget erreicht – '${item}' aus ${key} entfernt`);
    });
    loadout[key] = kept;
    remaining = 0;
  }
  return loadout;
}

function resolveArenaTier(players = []){
  const highestLevel = players.reduce((lvl, entry) => {
    const raw = entry?.level ?? entry?.character?.level ?? 1;
    const level = Number(raw);
    return Math.max(lvl, Number.isFinite(level) ? level : 1);
  }, 1);
  return (
    ARENA_TIER_RULES.find(
      (rule) => highestLevel >= rule.minLevel && highestLevel <= rule.maxLevel
    ) || ARENA_TIER_RULES[0]
  );
}

function applyArenaTierPolicy(players, tierRule){
  const audit = [];
  const sanitisedPlayers = players.map(entry => {
    const label = entry?.name || entry?.callsign || 'Agent';
    const clone = { ...entry };
    const loadout = cloneLoadout(entry?.loadout);
    enforceArtifactLimit(loadout, tierRule.artifactLimit, audit, label);
    enforceProcBudget(loadout, tierRule.procBudget, audit, label);
    enforceLoadoutBudget(loadout, tierRule.loadoutBudget, audit, label);
    clone.loadout = loadout;
    return clone;
  });
  return { tierRule, players: sanitisedPlayers, audit };
}

function nextArenaScenario(){
  const idx = arenaScenarioSerial % ARENA_SCENARIOS.length;
  const description = ARENA_SCENARIOS[idx];
  arenaScenarioSerial = (arenaScenarioSerial + 1) % ARENA_SCENARIOS.length;
  return { description };
}

function gatherArenaPlayers(){
  const character = ensure_character();
  const players = [];
  const baseFaction = character.faction || state.team?.faction || 'Projekt Phoenix';
  players.push({
    name: character.name || character.callsign || character.id || 'Agent',
    level: Number.isFinite(character.lvl) ? character.lvl : Number(character.level) || 1,
    faction: baseFaction,
    loadout: cloneLoadout(state.loadout || {})
  });
  const members = Array.isArray(state.team?.members) ? state.team.members : [];
  members.forEach((member, index) => {
    if (!member) return;
    const lvl = Number(member.lvl ?? member.level ?? character.lvl ?? 1);
    players.push({
      name: member.name || member.callsign || `Team-${index + 1}`,
      level: Number.isFinite(lvl) ? lvl : 1,
      faction: member.faction || baseFaction,
      loadout: cloneLoadout(member.loadout || {})
    });
  });
  return players;
}

// Arena-Eintritt: Initiator-Wallet ist die Zahlquelle; die Gebuehr SKALIERT aber
// am Gruppenvermoegen (Entscheidung II). Gibt id + Initiator-Balance + Treasury zurueck.
function readArenaCurrency(options = {}){
  const economy = ensure_economy();
  const rosterInfo = build_wallet_roster();
  const initiatorId = (typeof options.initiator_id === 'string' && options.initiator_id.trim())
    || (typeof options.character_id === 'string' && options.character_id.trim())
    || (rosterInfo.roster[0] && rosterInfo.roster[0].id);
  const label = (initiatorId && rosterInfo.indexById.has(initiatorId))
    ? rosterInfo.roster[rosterInfo.indexById.get(initiatorId)].label
    : null;
  const record = initiatorId ? get_wallet_record(initiatorId, label) : null;
  const value = record ? Math.max(0, Math.round(record.balance || 0)) : 0;
  return { key: initiatorId, value, treasury: group_treasury_view(economy) };
}

// Zieht die Gebuehr aus dem Initiator-Wallet ab (key = initiatorId).
function writeArenaCurrency(key, value, reason = null){
  const economy = ensure_economy();
  const record = key ? get_wallet_record(key) : null;
  if (record){
    const normalized = normalize_primary_currency(value);
    record.balance = normalized === null ? 0 : Math.max(0, normalized);
  }
  const trace = reason ? { reason, source: 'arena' } : undefined;
  sync_primary_currency(economy, undefined, trace);
}

function getArenaFee(currency = 0){
  let remaining = Math.max(0, currency);
  let fee = ARENA_BASE_FEE;
  for (const bracket of ARENA_FEE_BRACKETS){
    if (remaining <= 0) break;
    const taxable = Math.min(remaining, bracket.limit);
    fee += taxable * bracket.rate;
    remaining -= taxable;
  }
  // Rundung (PR-Entscheidung, Arena-Vertrag F1/N1): die GESAMTE Eintritts-
  // gebuehr wird EINMAL vor dem Abzug auf ganze CU gerundet, exakt halbe CU
  // aufwaerts (Math.round rundet .5 bereits aufwaerts) - getArenaFee(6045)
  // === 310 (250 + 1 % von 6045 = 310,45, gerundet 310), getArenaFee(6050)
  // === 311 (310,50 -> aufwaerts). Diese Ganzzahlregel ist eine PR-Entscheidung
  // NUR fuer die Arena-Eintrittsgebuehr, keine rueckwirkend bewiesene Altregel.
  // Math.round statt des frueheren Math.floor ist durch die vorhandene JS-
  // Normalisierung (dieselbe Rundungsfunktion auch in
  // normalize_primary_currency()/normalize_wallet_record()) technisch
  // gestuetzt - das ist aber KEINE globale Produktinvariante: die v7-Schemas
  // erlauben weiterhin `number` (nicht notwendig Integer) fuer Wallet-
  // Balances und Arena-CU. Diese Funktion rundet nur die Gebuehr, nicht das
  // gesamte Persistenzmodell.
  return Math.round(fee);
}

function arenaResume(){
  ensure_campaign();
  const arena = ensure_arena();
  if (arena.active){
    return 'Arena läuft bereits.';
  }
  const token = arena.resume_token;
  if (!token || typeof token !== 'object'){
    return 'Kein Arena-Resume-Token vorhanden.';
  }
  const teamSize = clamp_team_size(token.team_size, { allowZero: false });
  const mode = typeof token.mode === 'string' ? token.mode : 'single';
  const matchPolicy = normalize_arena_match_policy(token.match_policy ?? arena.match_policy);
  const tier =
    Number.isFinite(token.tier) && token.tier > 0 ? Math.min(Math.floor(token.tier), 3) : 1;
  const policyPlayers = Array.isArray(token.policy_players)
    ? token.policy_players
        .map((entry) => (entry && typeof entry === 'object' ? clone_plain_object(entry) : null))
        .filter(Boolean)
    : arena.policy_players || [];
  const scenario =
    token.scenario && typeof token.scenario === 'object'
      ? {
          description:
            pickString(token.scenario.description, token.scenario.name, token.scenario.id) ||
            'Arena-Szenario',
        }
      : nextArenaScenario();
  const audit = Array.isArray(token.audit) ? token.audit.slice() : [];
  const previousMode =
    typeof token.previous_mode === 'string'
      ? token.previous_mode
      : typeof state.campaign?.mode === 'string'
      ? state.campaign.mode
      : null;
  const currentEpisode = state.campaign?.episode ?? token.started_episode ?? null;
  arena.active = true;
  arena.phase = 'active';
  arena.queue_state = 'active';
  arena.zone = 'combat';
  arena.wins_player = 0;
  arena.wins_opponent = 0;
  arena.tier = tier;
  arena.proc_budget = Number.isFinite(arena.proc_budget) ? arena.proc_budget : 0;
  arena.artifact_limit = Number.isFinite(arena.artifact_limit) ? arena.artifact_limit : 0;
  arena.loadout_budget = Number.isFinite(arena.loadout_budget) ? arena.loadout_budget : 0;
  arena.audit = audit;
  arena.fee = Number.isFinite(token.fee_paid) ? Math.max(0, Math.floor(token.fee_paid)) : 0;
  arena.scenario = scenario;
  arena.damage_dampener = true;
  arena.team_size = teamSize;
  arena.mode = mode;
  arena.match_policy = matchPolicy;
  arena.previous_mode = previousMode;
  arena.policy_players = policyPlayers;
  arena.started_episode = currentEpisode;
  delete arena.resume_token;
  state.campaign.mode = 'pvp';
  apply_arena_rules();
  ensure_runtime_flags().arena_active = true;
  state.location = 'ARENA';
  const rewardWindowOpen =
    arena.last_reward_episode === null || arena.last_reward_episode !== currentEpisode;
  const rewardNote = rewardWindowOpen
    ? 'Cashout-Fenster offen'
    : 'Contract-Fenster bereits gewertet';
  const policyLabel = matchPolicy === 'lore' ? 'Lore-Kampf' : 'Sim/Range';
  const baseMessage = `Arena Resume · Tier ${arena.tier} · Policy ${policyLabel}`;
  hud_toast(`${baseMessage} · ${rewardNote}`, 'ARENA');
  if (audit.length){
    hud_toast(`Arena-Audit reaktiviert: ${audit.length} Hinweise.`, 'ARENA');
  }
  return `${baseMessage} · ${scenario.description} · ${rewardNote}`;
}

function arenaStart(options = {}){
  ensure_campaign();
  const arena = ensure_arena();
  if (arena.active){
    throw new Error('Arena bereits aktiv – beendet zuerst die laufende Serie.');
  }
  const { key, value, treasury } = readArenaCurrency(options);
  // Gebuehr skaliert am Gruppenvermoegen, bezahlt wird aus dem Initiator-Wallet.
  const fee = getArenaFee(treasury);
  if (value < fee){
    throw new Error(
      'Arena-Gebühr kann nicht bezahlt werden. Initiator-Wallet prüfen ' +
      '(ggf. vorher per CU-Übergabe zusammenlegen).');
  }
  const players = gatherArenaPlayers();
  const tierRule = resolveArenaTier(players);
  const { players: sanitisedPlayers, audit } = applyArenaTierPolicy(players, tierRule);
  const teamSize = clamp_team_size(options.teamSize, { allowZero: false });
  const mode = typeof options.mode === 'string' ? options.mode.toLowerCase() : 'single';
  const matchPolicy = normalize_arena_match_policy(
    options.matchPolicy ?? options.match_policy ?? arena.match_policy
  );
  const scenario = nextArenaScenario();
  writeArenaCurrency(key, value - fee, 'arena_fee');
  const currentEpisode = state.campaign?.episode ?? null;
  const previousMode = typeof state.campaign?.mode === 'string' ? state.campaign.mode : null;
  arena.active = true;
  arena.phase = 'active';
  arena.queue_state = 'active';
  arena.zone = 'combat';
  arena.wins_player = 0;
  arena.wins_opponent = 0;
  arena.tier = tierRule.tier;
  arena.proc_budget = tierRule.procBudget;
  arena.artifact_limit = tierRule.artifactLimit;
  arena.loadout_budget = tierRule.loadoutBudget;
  arena.audit = audit;
  arena.fee = fee;
  arena.scenario = scenario;
  arena.damage_dampener = true;
  arena.team_size = teamSize;
  arena.mode = mode;
  arena.match_policy = matchPolicy;
  arena.previous_mode = previousMode;
  arena.policy_players = sanitisedPlayers;
  arena.started_episode = currentEpisode;
  state.campaign.mode = 'pvp';
  apply_arena_rules();
  ensure_runtime_flags().arena_active = true;
  state.location = 'ARENA';
  const rewardWindowOpen =
    arena.last_reward_episode === null || arena.last_reward_episode !== currentEpisode;
  const rewardNote = rewardWindowOpen
    ? 'Cashout-Fenster offen'
    : 'Contract-Fenster bereits gewertet';
  const policyLabel = matchPolicy === 'lore' ? 'Lore-Kampf' : 'Sim/Range';
  const baseMessage = `Arena initiiert · Tier ${tierRule.tier} · Gebühr ${fee} CU · Policy ${policyLabel}`;
  hud_toast(`${baseMessage} · ${rewardNote}`, 'ARENA');
  if (audit.length){
    hud_toast(`Arena-Loadout angepasst: ${audit.length} Eingriffe.`, 'ARENA');
  }
  record_trace('arena_start', {
    hud: baseMessage,
    channel: 'ARENA',
    arena: {
      scenario: scenario?.description || null,
      tier: tierRule.tier,
      team_size: teamSize,
      queue_state: arena.queue_state,
      zone: arena.zone,
      match_policy: matchPolicy,
      mode_previous: previousMode
    },
    note: rewardNote
  });
  return `${baseMessage} · ${scenario.description} · ${rewardNote}`;
}

function arenaScore(){
  const arena = ensure_arena();
  const rewardWindowOpen =
    arena.last_reward_episode === null ||
    arena.last_reward_episode !== (state.campaign?.episode ?? null);
  const rewardNote = rewardWindowOpen ? 'Cashout offen' : 'Contract bereits gewertet';
  const scenario = arena.scenario?.description || 'n/a';
  const summary =
    `Arena-Score ${arena.wins_player}:${arena.wins_opponent} · Tier ${arena.tier} · ` +
    `Team ${arena.team_size} · ${rewardNote}`;
  return `${summary} · Szenario ${scenario}`;
}

function arenaExit(){
  const arena = ensure_arena();
  if (!arena.active){
    return 'Arena ist nicht aktiv.';
  }
  const episode = state.campaign?.episode ?? null;
  if (arena.wins_player >= 2 && arena.wins_player > arena.wins_opponent && episode !== null){
    arena.last_reward_episode = episode;
  }
  const messageParts = [`Arena Ende · Score ${arena.wins_player}:${arena.wins_opponent}`];
  if (arena.wins_player < 2 || arena.wins_player <= arena.wins_opponent){
    messageParts.push('Pending-Bonus verloren · Basisreward optional');
  } else {
    messageParts.push('Cashout möglich · Training-XP/CU/Ruf bankbar');
  }
  arena.active = false;
  arena.phase = 'completed';
  arena.queue_state = 'completed';
  arena.zone = 'safe';
  arena.wins_player = 0;
  arena.wins_opponent = 0;
  arena.proc_budget = 0;
  arena.artifact_limit = 0;
  arena.loadout_budget = 0;
  arena.audit = [];
  arena.fee = 0;
  arena.scenario = null;
  arena.damage_dampener = false;
  arena.team_size = 1;
  arena.mode = 'single';
  arena.phase_strike_tax = 0;
  delete arena.policy_players;
  delete arena.started_episode;
  // Arena-Vertrag A3: previous_mode ist NUR preserve/trigger/mixed (oder
  // leer) - niemals eine Teamgroesse (z.B. 'duo' aus einem fehlerhaften
  // Alt-/SL-Export). Dieselbe Normalisierung wie reset_arena_after_load(),
  // damit ein ungueltiger Wert nicht unnormalisiert als Kampagnenmodus
  // restauriert wird.
  const restoreModeRaw = typeof arena.previous_mode === 'string' ? arena.previous_mode.trim().toLowerCase() : '';
  state.campaign.mode = ['preserve', 'trigger', 'mixed'].includes(restoreModeRaw) ? restoreModeRaw : 'mixed';
  delete arena.previous_mode;
  ensure_runtime_flags().arena_active = false;
  apply_arena_rules();
  state.location = 'HQ';
  const message = messageParts.join(' · ');
  hud_toast(message, 'ARENA');
  return message;
}

function arenaRegisterResult(outcome){
  const arena = ensure_arena();
  if (!arena.active){
    throw new Error('Arena ist nicht aktiv. Nutzt !arena start.');
  }
  const normalized = (outcome || '').toString().toLowerCase();
  if (normalized === 'win' || normalized === 'victory'){
    arena.wins_player += 1;
  } else if (['loss', 'lose', 'defeat'].includes(normalized)){
    arena.wins_opponent += 1;
  } else {
    throw new Error('Unbekanntes Arena-Ergebnis. Nutzt win oder loss.');
  }
  const status = `Arena-Serie ${arena.wins_player}:${arena.wins_opponent}`;
  let hint = '';
  if (arena.wins_player >= 2){
    hint = 'Serie gewonnen – nutzt !arena exit für den Abschluss.';
  } else if (arena.wins_opponent >= 2){
    hint = 'Serie verloren – ihr könnt die Arena mit !arena exit verlassen.';
  }
  const message = hint ? `${status} · ${hint}` : status;
  hud_toast(message, 'ARENA');
  return message;
}

function parseArenaStartArgs(tokens){
  let teamSize;
  let mode;
  for (let i = 0; i < tokens.length; i += 1){
    const token = tokens[i];
    if (token === 'team' && Number.isFinite(Number(tokens[i + 1]))){
      teamSize = parseInt(tokens[i + 1], 10);
      i += 1;
      continue;
    }
    if (token === 'mode' && typeof tokens[i + 1] === 'string'){
      mode = tokens[i + 1];
      i += 1;
    }
  }
  return { teamSize, mode };
}

function handleArenaCommand(cmd){
  const tokens = cmd.split(/\s+/).map(t => t.trim()).filter(Boolean);
  const sub = tokens[1] || 'status';
  if (sub === 'start'){
    const options = parseArenaStartArgs(tokens.slice(2));
    return arenaStart(options);
  }
  if (sub === 'score' || sub === 'status'){
    return arenaScore();
  }
  if (sub === 'exit' || sub === 'leave'){
    return arenaExit();
  }
  if (sub === 'resume'){
    return arenaResume();
  }
  if (sub === 'result' && tokens[2]){
    return arenaRegisterResult(tokens[2]);
  }
  if (sub === 'win'){
    return arenaRegisterResult('win');
  }
  if (sub === 'loss' || sub === 'lose'){
    return arenaRegisterResult('loss');
  }
  const help = [
    '!arena start [team <n>] [mode <name>]',
    '!arena resume',
    '!arena result win|loss',
    '!arena score',
    '!arena exit'
  ].join(' · ');
  return `Arena-Befehle: ${help}`;
}

function rankIndex(rank){
  if (rank === 'Recruit') return 0;
  const idx = RANK_ORDER.indexOf(rank);
  return idx === -1 ? 0 : idx;
}

function chrono_research_level(){
  ensure_campaign();
  const char = ensure_character();
  const charResearch = Number.isFinite(char.research_level) ? char.research_level : 0;
  const campaignResearch = Number.isFinite(state.campaign.research_level)
    ? state.campaign.research_level
    : 0;
  return Math.max(charResearch, campaignResearch);
}

function hashString(input){
  let h = 0;
  for (let i = 0; i < input.length; i += 1){
    h = Math.imul(31, h) + input.charCodeAt(i) | 0;
  }
  return h >>> 0;
}

function seededRandom(seed){
  let x = seed | 0;
  return function rng(){
    x = (x + 0x6D2B79F5) | 0;
    let t = Math.imul(x ^ x >>> 15, 1 | x);
    t ^= t + Math.imul(t ^ t >>> 7, 61 | t);
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
}

function shuffleWithRng(items, rng){
  const arr = [...items];
  for (let i = arr.length - 1; i > 0; i -= 1){
    const j = Math.floor(rng() * (i + 1));
    [arr[i], arr[j]] = [arr[j], arr[i]];
  }
  return arr;
}

function chronopolis_unlock_if_ready(source = 'runtime'){
  ensure_logs();
  const char = ensure_character();
  const flags = state.logs.flags;
  const level = Number.isFinite(char.lvl) ? char.lvl : Number(char.level) || 1;
  const required = Number.isFinite(flags.chronopolis_unlock_level)
    ? Math.max(1, Math.floor(flags.chronopolis_unlock_level))
    : CHRONOPOLIS_UNLOCK_LEVEL;
  flags.chronopolis_unlock_level = required;
  const alreadyUnlocked = !!flags.chronopolis_unlocked;
  const hasKey =
    !!flags.chronopolis_key
    || !!char.flags?.chronokey
    || !!char.flags?.chronopolis_key;
  const unlockable = level >= required || hasKey;
  if (unlockable && (!alreadyUnlocked || !flags.chronopolis_unlock_logged)){
    flags.chronopolis_unlocked = true;
    flags.chronopolis_unlock_logged = true;
    const payload = { level, required, source, key_item: hasKey || undefined };
    record_trace('chronopolis_unlock', payload);
    hud_toast(`Chronopolis-Schlüssel aktiv – Level ${required}+ erreicht.`, 'CITY');
    return true;
  }
  if (unlockable){
    flags.chronopolis_unlocked = true;
  }
  return unlockable && alreadyUnlocked;
}

function chronopolis_reset(reason){
  const chrono = ensure_chronopolis();
  chrono.stock = [];
  chrono.day = null;
  chrono.cache_key = null;
  chrono.reset_serial = (chrono.reset_serial || 0) + 1;
  chrono.last_reset_reason = reason;
  chrono.last_reset_at = new Date().toISOString();
}

function rollChronopolisStock(){
  const chrono = ensure_chronopolis();
  const dayStamp = new Date().toISOString().slice(0, 10);
  const cacheKey = `${dayStamp}#${chrono.reset_serial || 0}`;
  if (chrono.cache_key === cacheKey && chrono.stock.length){
    return chrono;
  }
  const rng = seededRandom(hashString(cacheKey));
  const categories = Object.keys(CHRONO_CATEGORY_LIMITS);
  const picked = [];
  categories.forEach((category) => {
    const options = CHRONO_CATALOG.filter((item) => item.category === category);
    const limit = CHRONO_CATEGORY_LIMITS[category] || options.length;
    const pool = shuffleWithRng(options, rng).slice(0, Math.min(limit, options.length));
    picked.push(...pool);
  });
  chrono.stock = picked;
  chrono.day = dayStamp;
  chrono.cache_key = cacheKey;
  return chrono;
}

function chronopolisStockReport(){
  const chrono = rollChronopolisStock();
  const char = ensure_character();
  const research = chrono_research_level();
  const rankIdx = rankIndex(char.rank || 'Rekrut');
  const lines = [];
  lines.push(`Chronopolis · Tagesangebot ${chrono.day}`);
  const grouped = chrono.stock.reduce((acc, item) => {
    acc[item.category] ||= [];
    acc[item.category].push(item);
    return acc;
  }, {});
  Object.keys(grouped).sort().forEach((category) => {
    lines.push(`— ${category} —`);
    grouped[category].forEach((item) => {
      const needRank = rankIndex(item.minRank || 'Rekrut');
      const needResearch = Number.isFinite(item.minResearch) ? item.minResearch : 0;
      const rankOk = rankIdx >= needRank;
      const researchOk = research >= needResearch;
      const locks = [];
      if (!rankOk) locks.push(`Rank ${item.minRank}`);
      if (!researchOk) locks.push(`Research ${needResearch}`);
      if (locks.length){
        lines.push(`🔒 ${item.name} · ${item.price} CU (${locks.join(' · ')})`);
      } else {
        lines.push(`${item.name} · ${item.price} CU`);
      }
    });
  });
  return lines.join('\n');
}

function chronopolisTickStatus(){
  ensure_campaign();
  const chrono = ensure_chronopolis();
  const modulo = state.campaign.chronopolis_tick_modulo;
  const progress = state.campaign.chronopolis_missions_since_reset;
  const reason = chrono.last_reset_reason || 'init';
  const when = chrono.last_reset_at || '–';
  const missionInfo = modulo > 0 ? `alle ${modulo} Missionen` : 'deaktiviert';
  return (
    `Chronopolis-Tick · Episoden → immer · Missionen → ${missionInfo} · Fortschritt ` +
    `${progress}/${modulo || '–'} · Letzter Reset ${reason} @ ${when}`
  );
}

function chronopolisSetTickModulo(modulo){
  ensure_campaign();
  const value = Math.max(0, Math.floor(modulo));
  state.campaign.chronopolis_tick_modulo = value;
  state.campaign.chronopolis_missions_since_reset = 0;
  return value
    ? `Chronopolis-Tick nach ${value} Missionen aktiviert. Fortschritt zurückgesetzt.`
    : 'Chronopolis-Tick (Missionen) deaktiviert. Fortschritt zurückgesetzt.';
}

function chronopolisProgressAfterMission(summary){
  ensure_campaign();
  const reason = summary && summary.episode_completed ? 'episode' : null;
  if (reason){
    state.campaign.chronopolis_missions_since_reset = 0;
    chronopolis_reset('episode');
    return reason;
  }
  const modulo = state.campaign.chronopolis_tick_modulo;
  if (modulo > 0){
    state.campaign.chronopolis_missions_since_reset = (
      state.campaign.chronopolis_missions_since_reset || 0
    ) + 1;
    if (state.campaign.chronopolis_missions_since_reset >= modulo){
      state.campaign.chronopolis_missions_since_reset = 0;
      chronopolis_reset('mission-cycle');
      return 'mission-cycle';
    }
  }
  return null;
}

function acknowledge_chronopolis_warning(){
  ensure_logs();
  state.logs.flags.chronopolis_warn_seen = true;
  ensure_campaign();
  state.campaign.chronopolis_warn_seen = true;
  hud_toast('Chronopolis-Warnung quittiert – Stadtbriefing aktiv.', 'CITY');
  return 'Chronopolis-Warnung quittiert.';
}

function render_shop_tiers(level=1, faction_rep=0, rift_blueprints=[]){
  const t1 = level >= 1;
  const t2 = level >= 6;
  const count = Array.isArray(rift_blueprints)
    ? rift_blueprints.length
    : (rift_blueprints ? 1 : 0);
  const hasBlueprint = count > 0;
  const t3 = level >= 11 && faction_rep >= 3 && hasBlueprint;
  const bp = count;
  return [
    `Shop-Tiers: T1:${t1 ? 'true' : 'false'} T2:${t2 ? 'true' : 'false'}`,
    `T3:${t3 ? 'true' : 'false'} · BP:${bp}`
  ].join(' ');
}

function ttl_fmt(min=0, sec=0){
  const mm = String(Math.max(0, min)).padStart(2, '0');
  const ss = String(Math.max(0, sec)).padStart(2, '0');
  return `${mm}:${ss}`;
}

function seeded(seed){
  const x = Math.sin(seed) * 10000;
  return x - Math.floor(x);
}

function roll_fr(bias = 'normal', seed = null){
  const r = seed != null ? seeded(seed) : Math.random();
  let pR = 0.60, pB = 0.25;
  if (bias === 'hard'){ pR = 0.45; pB = 0.30; }
  if (bias === 'easy'){ pR = 0.75; pB = 0.20; }
  return r < pR ? 'ruhig' : (r < pR + pB ? 'beobachter' : 'aktiv');
}

function jam_now(on = true){
  state.comms.jammed = !!on;
}

function resolve_mission_type(){
  const campaignType = typeof state.campaign?.type === 'string'
    ? state.campaign.type.trim().toLowerCase()
    : '';
  if (campaignType === 'rift' || campaignType === 'core'){
    return campaignType;
  }
  const campaignPhase = typeof state.campaign?.phase === 'string'
    ? state.campaign.phase.trim().toLowerCase()
    : '';
  if (campaignPhase === 'rift' || campaignPhase === 'core'){
    return campaignPhase;
  }
  const currentPhase = typeof state.phase === 'string' ? state.phase.trim().toLowerCase() : '';
  if (currentPhase === 'rift' || currentPhase === 'core'){
    return currentPhase;
  }
  return 'core';
}

function find_open_rift_seed(seedId = null){
  const seeds = ensure_rift_seeds();
  if (!seeds.length) return null;
  if (seedId && typeof seedId === 'string'){
    const target = seedId.trim().toLowerCase();
    const match = seeds.find((seed) =>
      seed?.id && seed.id.toLowerCase() === target && seed.status === 'open'
    );
    return match || null;
  }
  return seeds.find((seed) => seed && seed.status === 'open') || null;
}

function can_launch_rift(seedId = null){
  const location = typeof state.location === 'string' ? state.location.trim().toUpperCase() : 'HQ';
  if (location !== 'HQ'){
    return { ok: false, reason: 'Rift-Start nur im HQ erlaubt.' };
  }
  const blockedPhases = new Set(['briefing', 'debrief', 'transfer', 'exfil', 'core', 'rift']);
  if (blockedPhases.has(String(state.phase || '').toLowerCase())){
    return { ok: false, reason: 'HQ ist noch durch Einsatz oder Übergang belegt.' };
  }
  const arenaActive = !!state.arena?.active
    || !['', 'idle', 'completed'].includes(String(state.arena?.queue_state || '').toLowerCase());
  if (arenaActive){
    return { ok: false, reason: 'Arena aktiv – Rift-Start blockiert.' };
  }
  const seed = find_open_rift_seed(seedId);
  if (!seed){
    return { ok: false, reason: 'Keine offenen Rift-Seeds verfügbar.' };
  }
  return { ok: true, seed };
}

function resolve_scene_total(missionType = resolve_mission_type()){
  const canonical = missionType === 'rift' ? 14 : 12;
  const normalize = (value) => Math.max(1, Math.floor(value));
  const storedTotal = Number(state.campaign?.scene_total);
  if (Number.isFinite(storedTotal) && storedTotal > 0){
    const normalized = normalize(storedTotal);
    if (normalized === canonical) return normalized;
  }
  const sceneTotal = Number(state.scene?.total);
  if (Number.isFinite(sceneTotal) && sceneTotal > 0){
    const normalized = normalize(sceneTotal);
    if (normalized === canonical) return normalized;
  }
  return canonical;
}

function resolve_boss_dr(teamSize, bossTier){
  const size = clamp_team_size(teamSize, { allowZero: false });
  const tier = bossTier === 'mini' ? 'mini' : 'arc';
  if (size <= 2){
    return tier === 'mini' ? 1 : 2;
  }
  if (size <= 4){
    return tier === 'mini' ? 2 : 3;
  }
  return tier === 'mini' ? 3 : 4;
}

function StartMission(){
  ensure_campaign();
  const missionType = resolve_mission_type();
  const missionPhase = missionType === 'rift' ? 'rift' : 'core';
  const sceneTotal = resolve_scene_total(missionType);
  state.location = 'FIELD';
  state.phase = missionPhase;
  state.campaign ||= {};
  state.campaign.type = missionPhase;
  state.campaign.phase = missionPhase;
  state.campaign.loop = missionPhase === 'rift' ? 'casefile' : 'episode';
  state.campaign.scene_total = sceneTotal;
  state.comms = { jammed: false, relays: 0, rangeMod: 1.0 };
  state.exfil = {
    sweeps: 0,
    stress: 0,
    ttl_min: 8,
    ttl_sec: 0,
    active: false,
    armed: false,
    anchor: null,
    alt_anchor: null
  };
  sync_campaign_exfil(state.exfil);
  const hudLog = ensure_logs();
  hudLog.length = 0;
  state.logs.physicality = [];
  state.logs.weirdness = [];
  state.logs.casefile = [];
  if ('casefile_stage' in state.logs){
    delete state.logs.casefile_stage;
  }
  reset_hud_usage();
  const foreshadowLog = foreshadow_entries();
  foreshadowLog.length = 0;
  reset_intervention_stage_flags();
  state.logs.flags.entry_choice_prompted = false;
  ensure_character();
  ensure_team();
  ensure_party();
  const flags = state.logs.flags;
  const teamSize = resolve_team_size();
  const missionNumber = Number(state.campaign?.mission);
  const missionInEpisode = Number(state.campaign?.mission_in_episode);
  state.campaign.team_size = teamSize;
  const gateProgress = Number.isFinite(flags.foreshadow_gate_progress)
    ? Math.max(0, Math.floor(flags.foreshadow_gate_progress))
    : 0;
  const m5Or10 = Number.isFinite(missionNumber) && (missionNumber === 5 || missionNumber === 10);
  const gateStartValue = m5Or10
    ? FORESHADOW_GATE_REQUIRED
    : gateProgress;
  flags.foreshadow_gate_snapshot = Math.min(FORESHADOW_GATE_REQUIRED, gateStartValue);
  flags.foreshadow_gate_progress = 0;
  const mission = ensure_mission();
  mission.clock = mission.clock && typeof mission.clock === 'object' ? mission.clock : {};
  mission.timers = Array.isArray(mission.timers) ? mission.timers : [];
  state.fr_intervention = roll_fr(state.campaign?.fr_bias || 'normal');
  state.scene = { index: 0, foreshadows: 0, total: sceneTotal };
  state.campaign.scene = state.scene.index;
  init_casefile_tracker();
  sync_casefile_stage_by_scene(state.scene.index, state.scene.total);
  const runtimeFlags = ensure_runtime_flags();
  if (runtimeFlags.skip_entry_choice !== true){
    runtimeFlags.skip_entry_choice = false;
  }
  ensure_atmosphere_contract();
  if (state.campaign?.px_reset_confirm){
    hud_toast('Paradoxon-Reset abgeschlossen – Px 0/5.', 'PX');
    delete state.campaign.px_reset_confirm;
    delete state.campaign.px_reset_scheduled_at;
  }
  if (Number.isFinite(missionNumber) && (missionNumber === 5 || missionNumber === 10)){
    state.logs.flags.foreshadow_gate_expected = true;
    if (missionNumber === 5){
      state.logs.flags.foreshadow_gate_m5_seen = true;
      if (self_reflection_enabled()){
        state.logs.flags.acceptance_12_missing_sf_off = true;
        hud_toast('Mission 5: SF-OFF empfohlen – introspektive Sequenzen sperren.', 'SF');
        record_trace('qa_flag', {
          channel: 'QA',
          note: 'Mission 5 ohne SF-OFF gestartet',
          mission: missionNumber,
          episode: state.campaign?.episode ?? null,
          team_size: teamSize
        });
      }
    }
    if (missionNumber === 10){
      state.logs.flags.foreshadow_gate_m10_seen = true;
    }
    const fsRequired = foreshadow_requirement();
    const gateBadge = `GATE ${FORESHADOW_GATE_REQUIRED}/${FORESHADOW_GATE_REQUIRED}`;
    const fsBadge = `FS 0/${fsRequired}`;
    hud_tag(gateBadge);
    hud_toast(`${gateBadge} · ${fsBadge}`, 'BOSS');
  }
  if (Number.isFinite(missionInEpisode) && missionInEpisode <= 1){
    state.campaign.episode_completed = false;
  }
  if (Number.isFinite(missionNumber) && missionNumber >= 6 && !self_reflection_enabled()){
    const existingReset = state.logs.flags.self_reflection_auto_reset_at;
    const timestamp = existingReset || new Date().toISOString();
    set_self_reflection(true, {
      silent: true,
      reason: state.logs.flags.self_reflection_last_change_reason || 'auto_recover_post_boss',
      timestamp
    });
    if (!existingReset){
      state.logs.flags.self_reflection_auto_reset_at = timestamp;
      state.logs.flags.self_reflection_auto_reset_reason = 'auto_recover_post_boss';
    }
  }
  let bossToast = null;
  let bossDrToast = null;
  let bossDrValue = null;
  let bossType = null;
  if (Number.isFinite(missionNumber) && missionNumber >= 5){
    if (missionNumber % 10 === 0){
      bossToast = 'Boss-Finale in Szene 10 – DR aktiv.';
      bossType = missionType === 'rift' ? 'rift' : 'arc';
      bossDrValue = resolve_boss_dr(teamSize, 'arc');
    } else if (missionNumber % 5 === 0){
      bossToast = 'Mini-Boss in Szene 10 – Overflow halbiert.';
      bossType = 'mini';
      bossDrValue = resolve_boss_dr(teamSize, 'mini');
    }
  }
  if (bossDrValue !== null){
    state.campaign.boss_dr = bossDrValue;
    bossDrToast = `Boss-DR aktiviert – −${bossDrValue} Schaden pro Treffer`;
  } else if (state.campaign && 'boss_dr' in state.campaign){
    delete state.campaign.boss_dr;
  }
  const overlay = scene_overlay();
  writeLine(overlay);
  if (bossToast){
    hud_toast(bossToast, 'BOSS');
  }
  if (bossDrToast){
    hud_toast(bossDrToast, 'BOSS');
  }
  record_trace('mission_start', {
    hud: overlay,
    channel: 'HUD',
    note: bossDrToast || bossToast || null,
    boss: bossType
      ? { type: bossType, dr: bossDrValue, toast: bossDrToast || bossToast }
      : null,
    seed: {
      id: state.campaign?.active_seed_id || state.campaign?.seed_id || null,
      tier: state.campaign?.active_seed_tier || null,
      label: state.campaign?.active_seed_label || null,
      status: state.campaign?.type === 'rift' ? 'open' : null
    }
  });
  prompt_entry_choice();
  return overlay;
}

function entry_choice_options(){
  const missionType = resolve_mission_type();
  return missionType === 'rift'
    ? ['Agent', 'Investigator', 'Forensik']
    : ['Cover', 'Silent', 'Asset'];
}

function prompt_entry_choice(){
  const flags = ensure_runtime_flags();
  ensure_logs();
  if (flags.skip_entry_choice || state.campaign?.entry_choice_skipped){
    return null;
  }
  if (state.logs.flags.entry_choice_prompted){
    return null;
  }
  const sceneIndex = Number.isFinite(state.scene?.index) ? state.scene.index : 0;
  if (sceneIndex > 1){
    return null;
  }
  const missionType = resolve_mission_type();
  const modeLabel = missionType === 'rift' ? 'MODE RIFT' : 'MODE CORE';
  const options = entry_choice_options();
  const line = `\`${modeLabel} · EntryChoice ${options.join('/')}\``;
  hud_toast(line, 'ENTRY');
  state.logs.flags.entry_choice_prompted = true;
  return line;
}

function scene_overlay(scene){
  const location = typeof state.location === 'string' ? state.location.trim().toUpperCase() : 'HQ';
  if (location !== 'FIELD'){
    return null;
  }
  const s = scene || state.scene;
  const ep = state.campaign?.episode ?? 0;
  const ms = state.campaign?.mission ?? 0;
  const sc = s.index ?? 0;
  const total = Number.isFinite(s.total) ? s.total : resolve_scene_total();
  const obj = state.campaign?.objective ?? '?';
  const missionType = resolve_mission_type();
  const modeLabel = missionType === 'rift' ? 'MODE RIFT' : 'MODE CORE';
  // SC-Token gemäß SSOT (gameplay/kampagnenstruktur.md#briefing-debrief-szenen-count):
  //  - Einsatz-Szenen (sc ≥ 1): SC <x>/<total>
  //  - Briefing-Transfer / IA-Übergang (sc === 0): SC 00/-- (HQ-Phase, Nullzeit)
  //  - Debrief läuft als HQ-Auto-Sequenz, nach Rückkehr nach HQ rendert
  //    scene_overlay() keinen HUD mehr (location !== 'FIELD' ⇒ null).
  const scToken = sc >= 1 ? `SC ${sc}/${total}` : `SC 00/--`;
  let h = `EP ${ep} · MS ${ms} · ${scToken} · ${modeLabel}`;
  if (missionType === 'rift'){
    const seedId = state.campaign?.active_seed_id || state.campaign?.seed_id;
    const seedLabel = state.campaign?.active_seed_label || state.campaign?.seed_label;
    const seedHook = state.campaign?.active_seed_hook || state.campaign?.seed_hook;
    const hookSnippet = seedHook ? seedHook.slice(0, 72) : null;
    const caseParts = [];
    if (seedId) caseParts.push(seedId);
    if (seedLabel) caseParts.push(seedLabel);
    if (caseParts.length){
      h += ` · CASE ${caseParts.join(': ')}`;
    }
    if (hookSnippet){
      h += ` · HOOK ${hookSnippet}`;
    }
    sync_casefile_stage_by_scene(sc, total);
    const stageLabel = casefile_stage_label();
    if (stageLabel){
      h += ` · STAGE ${stageLabel}`;
    }
  }
  if (suggest_mode_enabled()){
    h += ' · SUG';
  }
  h += ` · Objective: ${obj}`;
  if (state.exfil){
    state.exfil.ttl_min = Math.max(0, state.exfil.ttl_min);
    state.exfil.ttl_sec = Math.max(0, state.exfil.ttl_sec);
    const ttl = ttl_fmt(state.exfil.ttl_min, state.exfil.ttl_sec);
    const ancr = state.exfil.anchor || '?';
    h += ` · ANCR ${ancr} · RW ${ttl}`;
    if (state.exfil.alt_anchor) h += ` · ALT ${state.exfil.alt_anchor}`;
    if (state.exfil.sweeps) h += ` · Sweeps:${state.exfil.sweeps}`;
    if (state.exfil.stress) h += ` · Stress ${state.exfil.stress}`;
  }
  const fsCount = sync_foreshadow_progress();
  const fsRequired = foreshadow_requirement();
  if (fsRequired > 0){
    h += ` · FS ${fsCount}/${fsRequired}`;
  } else {
    h += ` · FS ${fsCount}`;
  }
  const gateInfo = gate_progress_info(state);
  if (gateInfo.expected || gateInfo.value > 0){
    h += ` · GATE ${gateInfo.value}/${FORESHADOW_GATE_REQUIRED}`;
  }
    const px = state.campaign?.px ?? state.campaign?.paradoxon_index ?? 0;
    const sys = state.character?.attributes?.SYS_max ?? 0;
    const lvl = state.character?.lvl ?? '-';
    h += ` · Px ${px} · SYS ${sys} · Lvl ${lvl}`;
    if (s.index === 0 && state.fr_intervention){
      h += ` · FR:${state.fr_intervention}`;
    }
    if (!self_reflection_enabled()){
      h += ' · SF-OFF';
    }
    const tkCooldown = get_cooldown('tk_melee');
    if (tkCooldown > 0){
      h += ` · TK🌀 ${tkCooldown}`;
    }
  return `\`${h}\``;
}

function expected_casefile_stage(sceneIndex, sceneTotal){
  if (resolve_mission_type() !== 'rift') return null;
  const total = Math.max(
    1,
    Math.floor(Number.isFinite(sceneTotal) ? sceneTotal : resolve_scene_total('rift'))
  );
  const scene = Math.max(1, Math.floor(Number.isFinite(sceneIndex) ? sceneIndex : 0));
  if (scene <= Math.min(4, total)) return 'crime_scene';
  if (scene <= Math.min(9, total)) return 'leads';
  if (scene <= Math.min(10, total)) return 'boss';
  if (total <= 10) return 'boss';
  return 'resolution';
}

function sync_casefile_stage_by_scene(sceneIndex, sceneTotal){
  if (resolve_mission_type() !== 'rift') return null;
  const target = expected_casefile_stage(sceneIndex, sceneTotal);
  const current = typeof state.casefile?.stage === 'string' ? state.casefile.stage : null;
  if (target && current !== target){
    return set_casefile_stage(target);
  }
  return current || target;
}

function casefile_stage_label(){
  if (resolve_mission_type() !== 'rift') return null;
  const raw = typeof state.casefile?.stage === 'string'
    ? state.casefile.stage
    : 'crime_scene';
  const map = {
    crime_scene: 'Tatort',
    tatort: 'Tatort',
    leads: 'Leads',
    boss: 'Boss',
    showdown: 'Boss',
    resolution: 'Auflösung',
    aufloesung: 'Auflösung',
    auflösung: 'Auflösung'
  };
  return map[raw] || raw;
}

function set_casefile_stage(stage){
  if (resolve_mission_type() !== 'rift') return null;
  const key = typeof stage === 'string' ? stage.trim().toLowerCase() : '';
  const map = {
    tatort: 'crime_scene',
    crime_scene: 'crime_scene',
    leads: 'leads',
    boss: 'boss',
    showdown: 'boss',
    resolution: 'resolution',
    aufloesung: 'resolution',
    auflösung: 'resolution'
  };
  const normalized = map[key];
  if (!normalized){
    throw new Error('Casefile-Stage unbekannt – nutze Tatort/Leads/Boss/Auflösung.');
  }
  ensure_logs();
  state.casefile ||= {};
  const previous = state.casefile.stage;
  state.casefile.stage = normalized;
  state.logs.casefile_stage = normalized;
  state.logs.casefile ||= [];
  state.logs.casefile.push({
    stage: normalized,
    scene: state.scene?.index ?? 0,
    episode: state.campaign?.episode ?? null,
    mission: state.campaign?.mission ?? null,
    ts: new Date().toISOString()
  });
  if (state.logs.casefile.length > 12){
    state.logs.casefile.splice(0, state.logs.casefile.length - 12);
  }
  if (previous !== normalized){
    const label = casefile_stage_label();
    hud_toast(`CASE STAGE · ${label}`, 'CASE');
  }
  return normalized;
}

function init_casefile_tracker(){
  if (resolve_mission_type() !== 'rift'){
    if (state.logs && 'casefile_stage' in state.logs) delete state.logs.casefile_stage;
    delete state.casefile;
    return null;
  }
  ensure_logs();
  state.casefile = state.casefile
    && typeof state.casefile === 'object'
    && !Array.isArray(state.casefile)
    ? state.casefile
    : {};
  state.casefile.stage = typeof state.casefile.stage === 'string'
    ? state.casefile.stage
    : 'crime_scene';
  state.casefile.anomalies = Array.isArray(state.casefile.anomalies)
    ? state.casefile.anomalies
    : [];
  state.logs.casefile_stage = state.casefile.stage;
  state.logs.casefile ||= [];
  state.logs.casefile.push({
    stage: state.casefile.stage,
    scene: state.scene?.index ?? 0,
    episode: state.campaign?.episode ?? null,
    mission: state.campaign?.mission ?? null,
    ts: new Date().toISOString()
  });
  if (state.logs.casefile.length > 12){
    state.logs.casefile.splice(0, state.logs.casefile.length - 12);
  }
  hud_toast('CASE STAGE · Tatort → Leads → Boss → Auflösung', 'CASE');
  return state.casefile.stage;
}

function normalize_device_id(raw){
  const dev = pickString(raw);
  if (!dev) return null;
  const canonical = dev.toLowerCase().replace(/[^a-z0-9]+/g, '_');
  const map = {
    linse: 'lens',
    lens: 'lens',
    kontaktlinse: 'lens',
    retina: 'lens',
    hud: 'lens',
    sensor: 'sensor',
    scanner: 'sensor',
    bioscanner: 'sensor',
    tablet: 'tablet',
    terminal: 'terminal',
    konsole: 'terminal',
    deck: 'terminal',
    port: 'terminal',
    node: 'terminal',
    comlink: 'comlink',
    commlink: 'comlink',
    'com-link': 'comlink',
    kabel: 'cable',
    cable: 'cable',
    hardline: 'cable',
    relay: 'relay',
    relais: 'relay'
  };
  return map[canonical] || canonical;
}

function record_physical_interaction(action, device, extra = {}){
  ensure_logs();
  if (!Array.isArray(state.logs.physicality)){
    state.logs.physicality = [];
  }
  const entry = {
    action,
    device,
    scene: state.scene?.index ?? null,
    episode: state.campaign?.episode ?? null,
    mission: state.campaign?.mission ?? null,
    ts: new Date().toISOString(),
    ...extra
  };
  state.logs.physicality.push(entry);
  if (state.logs.physicality.length > PHYSICALITY_LOG_LIMIT){
    state.logs.physicality.splice(0, state.logs.physicality.length - PHYSICALITY_LOG_LIMIT);
  }
  return entry;
}

function require_physical_device(action, options = {}){
  const normalizedAction = typeof action === 'string' ? action.toLowerCase() : 'any';
  const device = normalize_device_id(options.device);
  const allowMap = {
    scan: ['sensor', 'scanner', 'lens', 'tablet', 'terminal', 'drone'],
    hack: ['terminal', 'deck', 'cable', 'relay', 'comlink'],
    comms: ['comlink', 'cable', 'relay', 'jammer_override']
  };
  const allowed = allowMap[normalizedAction] || allowMap.any || [];
  if (!device || (allowed.length && !allowed.includes(device))){
    const expected = allowed.length ? allowed.join('/') : 'Lens/Sensor/Terminal';
    throw new Error(
      `Physicality Gate: ${normalizedAction} benötigt Hardware (${expected}). ` +
      'Signalaktion blockiert - Gerät + benannte Schnittstelle (Port/Buchse/Konsole/Relais) angeben.'
    );
  }
  const entry = record_physical_interaction(normalizedAction, device, {
    sensory: options.sensory || null,
    detail: options.detail || null
  });
  if (options.toast !== false){
    hud_toast(`Hardware ${device} · ${normalizedAction.toUpperCase()} ready`, 'HARDWARE');
  }
  return entry;
}

function require_scan_device(options = {}){
  return require_physical_device('scan', options);
}

function require_hack_device(options = {}){
  return require_physical_device('hack', options);
}

function ensure_weirdness_log(){
  ensure_logs();
  if (!Array.isArray(state.logs.weirdness)){
    state.logs.weirdness = [];
  }
  return state.logs.weirdness;
}

function weirdness_budget_status(){
  const missionType = resolve_mission_type();
  const budget = missionType === 'rift' ? 1 : 0;
  const log = ensure_weirdness_log();
  const used = log.filter((entry) => !entry.rationalized).length;
  return { missionType, budget, used };
}

function register_anomaly(note, options = {}){
  const missionType = resolve_mission_type();
  const log = ensure_weirdness_log();
  const entry = {
    note: typeof note === 'string' && note.trim() ? note.trim() : (options.note || 'Anomalie'),
    tag: options.tag || null,
    rationalized: !!options.rationalized,
    scene: state.scene?.index ?? null,
    episode: state.campaign?.episode ?? null,
    mission: state.campaign?.mission ?? null,
    ts: new Date().toISOString()
  };
  const status = weirdness_budget_status();
  const remaining = status.budget - status.used;
  if (missionType === 'core' && !entry.rationalized && options.override !== true){
    hud_toast('Core-Budget 0 – Effekt rationalisieren oder als Täuschung markieren.', 'WEIRD');
    throw new Error(
      'Core-Weirdness-Budget 0 – markiere die Erscheinung als Täuschung/Technik ' +
      'oder setze rationalized=true.'
    );
  }
  if (missionType === 'rift' && !entry.rationalized && remaining <= 0 && options.override !== true){
    hud_toast('Rift-Budget erschöpft – One-Weird-Thing schon belegt.', 'WEIRD');
    throw new Error(
      'Rift-Weirdness-Budget überschritten (Budget 1, weitere Effekte rationalisieren ' +
      'oder override setzen).'
    );
  }
  log.push(entry);
  if (log.length > WEIRDNESS_LOG_LIMIT){
    log.splice(0, log.length - WEIRDNESS_LOG_LIMIT);
  }
  if (missionType === 'rift'){
    init_casefile_tracker();
    state.casefile.anomalies.push(entry.tag || 'anomaly');
    if (state.casefile.anomalies.length > 3){
      state.casefile.anomalies.splice(0, state.casefile.anomalies.length - 3);
    }
  }
  return entry;
}

function normalize_comms_payload(input){
  const source = input && typeof input === 'object' ? input : {};
  const normalized = { ...source };
  const rawDevice = pickString(
    source.device,
    source.Device,
    source.DEVICE
  );
  let device = rawDevice ? rawDevice.toString().trim() : '';
  if (device){
    const canonical = device.toLowerCase().replace(/\s+/g, '_');
    const map = {
      comlink: 'comlink',
      commlink: 'comlink',
      'com-link': 'comlink',
      kabel: 'cable',
      cable: 'cable',
      relay: 'relay',
      relais: 'relay',
      jammer: 'jammer_override',
      jammeroverride: 'jammer_override',
      'jammer-override': 'jammer_override',
      jammer_override: 'jammer_override'
    };
    device = map[canonical] || canonical;
  } else {
    device = null;
  }
  const rangeCandidates = [
    source.range_m,
    source.rangeM,
    source.range,
    source.rangeMeters,
    source.range_meters,
    source.distance
  ];
  let range = pickNumber(...rangeCandidates);
  if (range === null){
    const km = pickNumber(
      source.range_km,
      source.rangeKm,
      source.rangeKilometers,
      source.range_kilometers
    );
    if (km !== null){
      range = km * 1000;
    }
  }
  if (range !== null){
    range = Number(range);
    if (!Number.isFinite(range)){
      range = null;
    }
  }
  const relaysCandidate = pickNumber(source.relays, source.relay_count);
  const jammerCandidate = source.jammer ?? source.jammed ?? null;
  normalized.device = device;
  normalized.range_m = range;
  if (normalized.range === undefined && range !== null){
    normalized.range = range;
  }
  normalized.relays = relaysCandidate !== null
    ? Math.max(0, relaysCandidate)
    : (source.relays === true ? 1 : 0);
  if (jammerCandidate !== null){
    normalized.jammer = !!jammerCandidate;
  }
  return normalized;
}

function comms_check(deviceOrOptions, maybeRange){
  const normalized = typeof deviceOrOptions === 'object' && deviceOrOptions !== null
    ? normalize_comms_payload(deviceOrOptions)
    : normalize_comms_payload({ device: deviceOrOptions, range_m: maybeRange });
  const device = normalized.device;
  const range = normalized.range_m;
  const okDev = ['comlink', 'cable', 'relay', 'jammer_override'].includes(device);
  const rangeFactor = state.comms?.rangeMod ?? 1;
  const okRng = Number.isFinite(range) && (range * rangeFactor) > 0;
  const jammed = normalized.jammer ?? !!state.comms?.jammed;
  const hasRelay = device === 'relay'
    || (Number.isFinite(normalized.relays) && normalized.relays > 0);
  const ok = okDev && okRng && (
    !jammed || device === 'cable' || device === 'jammer_override' || hasRelay
  );
  return ok;
}

function kodex_link_state(ctx){
  const c = ctx || state;
  // phase may be 'core', 'transfer', 'rift', ...
  if (c.location === 'HQ' || c.phase === 'transfer') return 'uplink';
  const dev = c.comms?.device;
  const rng = c.comms?.range_m;
  const jam = c.comms?.jammed;
  const inBubble = dev === 'comlink' && typeof rng === 'number' && rng <= 2000 && !jam;
  return inBubble ? 'field_online' : 'field_offline';
}

function offline_scene_marker(){
  const location = state.location || null;
  const sceneIndex = Number.isFinite(state.scene?.index) ? state.scene.index : null;
  const sceneTotal = Number.isFinite(state.scene?.total) ? state.scene.total : null;
  const episode = Number.isFinite(state.campaign?.episode) ? state.campaign.episode : null;
  const mission = Number.isFinite(state.campaign?.mission_in_episode)
    ? state.campaign.mission_in_episode
    : Number.isFinite(state.campaign?.mission)
      ? state.campaign.mission
      : null;
  const parts = [];
  if (location) parts.push(location);
  if (episode !== null && mission !== null){
    parts.push(`EP${episode}-MS${mission}`);
  } else if (sceneIndex !== null && sceneTotal !== null){
    parts.push(`SC${sceneIndex}/${sceneTotal}`);
  } else if (sceneIndex !== null){
    parts.push(`SC${sceneIndex}`);
  }
  return parts.join(':') || null;
}

function offline_help(trigger='auto'){
  ensure_logs();
  const flags = state.logs.flags;
  const now = Date.now();
  const last = typeof flags.offline_help_last === 'string'
    ? Date.parse(flags.offline_help_last)
    : NaN;
  const deltaMs = Number.isFinite(last) ? now - last : Infinity;
  if (trigger === 'command' && deltaMs < OFFLINE_HELP_MIN_INTERVAL_MS){
    const waitSeconds = Math.ceil((OFFLINE_HELP_MIN_INTERVAL_MS - deltaMs) / 1000);
    const lastScene = flags.offline_help_last_scene || flags.offline_help_last || 'n/a';
    return [
      `Offline-Protokoll bereits aktualisiert (${lastScene}) –`,
      `erneut in ${waitSeconds}s erlaubt.`
    ].join(' ');
  }
  const shouldToast = !Number.isFinite(last) || deltaMs > OFFLINE_HELP_MIN_INTERVAL_MS;
  if (shouldToast){
    hud_toast(OFFLINE_HELP_TOAST, 'OFFLINE');
  }
  const nowIso = new Date(now).toISOString();
  flags.offline_help_last = nowIso;
  flags.offline_help_last_scene = offline_scene_marker() || nowIso;
  flags.offline_help_count = (flags.offline_help_count || 0) + 1;
  const entry = offline_audit(trigger, { count: flags.offline_help_count });
  const summary = format_offline_report(entry, flags.offline_help_count);
  const guide = OFFLINE_HELP_GUIDE.join('\n');
  return summary ? `${guide}\n\n${summary}` : guide;
}

function require_uplink(ctx, action){
  const st = kodex_link_state(ctx);
  if (st === 'uplink' || st === 'field_online') return true;
  offline_help('auto');
  throw new Error(
    'Kodex-Uplink getrennt – Mission läuft weiter mit HUD-Lokaldaten. ' +
      '!offline zeigt das Feldprotokoll, HQ-Deepsave erst nach Re-Sync.'
  );
}

function must_comms(o){
  const normalized = normalize_comms_payload(o);
  if (!comms_check(normalized)){
    throw new Error(
      'CommsCheck failed: require valid device/range or relay/jammer override. ' +
      'Tipp: benannte Schnittstelle (Port/Buchse/Konsole/Relais) lokalisieren, Terminal suchen / Comlink koppeln / Kabel/Relay nutzen / ' +
      'Jammer-Override aktivieren; Reichweite anpassen. ' +
      'Mission läuft weiter mit HUD-Lokaldaten – !offline listet das Feldprotokoll.'
    );
  }
  record_physical_interaction('comms', normalized.device || 'comlink', {
    range_m: normalized.range_m ?? null,
    relays: normalized.relays ?? null,
    jammed: normalized.jammer ?? normalized.jammed ?? false
  });
  return normalized;
}

function radio_tx(o){
  const normalized = must_comms(o);
  const ctx = {
    ...state,
    comms: { ...state.comms, device: normalized.device, range_m: normalized.range_m }
  };
  require_uplink(ctx, 'radio_tx');
  return 'tx';
}

function radio_rx(o){
  const normalized = must_comms(o);
  const ctx = {
    ...state,
    comms: { ...state.comms, device: normalized.device, range_m: normalized.range_m }
  };
  require_uplink(ctx, 'radio_rx');
  return 'rx';
}

function assert_foreshadow(n=2){
  const ui = ensure_ui();
  if (ui.gm_style !== 'precision') return;
  const c = state.scene.foreshadows || 0;
  if (c < n) console.log(`Foreshadow low: ${c}/${n}`);
}

function clone_plain_object(obj){
  if (!obj || typeof obj !== 'object') return {};
  return JSON.parse(JSON.stringify(obj));
}

function prepare_save_campaign(campaign){
  const base = clone_plain_object(campaign);
  if (!Number.isFinite(base.paradoxon_index)){
    const px = Number(base.paradoxon_index);
    base.paradoxon_index = Number.isFinite(px) ? px : 0;
  }
  base.phase = normalize_phase_value(base.phase, state.phase || 'core');
  const pxValue = Number.isFinite(base.px)
    ? base.px
    : Number.isFinite(base.paradoxon_index)
    ? base.paradoxon_index
    : 0;
  base.px = Number.isFinite(pxValue) ? pxValue : 0;
  const campaignTeamSize = asNumber(base.team_size);
  base.team_size = clamp_team_size(campaignTeamSize, { defaultValue: null, allowZero: false });
  const bossDr = Number(base.boss_dr);
  base.boss_dr = Number.isFinite(bossDr) && bossDr > 0 ? Math.floor(bossDr) : 0;
  base.px_reset_pending = !!base.px_reset_pending;
  base.px_reset_confirm = !!base.px_reset_confirm;
  if (typeof base.px_reset_scheduled_at !== 'string'){
    base.px_reset_scheduled_at = null;
  }
  base.compliance_shown_today = !!base.compliance_shown_today;
  const exfilSource = base.exfil && typeof base.exfil === 'object' ? base.exfil : {};
  base.exfil = {
    active: !!exfilSource.active,
    armed: !!exfilSource.armed,
    hot: !!exfilSource.hot,
    sweeps: Number.isFinite(exfilSource.sweeps) ? Math.max(0, Math.floor(exfilSource.sweeps)) : 0,
    stress: Number.isFinite(exfilSource.stress) ? Math.max(0, Math.floor(exfilSource.stress)) : 0,
    anchor:
      typeof exfilSource.anchor === 'string' && exfilSource.anchor.trim()
        ? exfilSource.anchor.trim()
        : null,
    alt_anchor:
      typeof exfilSource.alt_anchor === 'string' && exfilSource.alt_anchor.trim()
        ? exfilSource.alt_anchor.trim()
        : null,
    ttl: Number.isFinite(exfilSource.ttl) ? Math.max(0, Number(exfilSource.ttl)) : 0
  };
  return base;
}

function prepare_save_arena(arena){
  const source = clone_plain_object(arena);
  const providedPhase = typeof source.phase === 'string'
    ? source.phase.trim().toLowerCase()
    : '';
  const providedQueue = source.queue_state;
  const baseActive = !!source.active;
  const provisionalQueue = normalize_arena_queue_state(providedQueue, {
    active: baseActive,
    phase: providedPhase
  });
  const queueActive = ['searching', 'matched', 'staging', 'active'].includes(provisionalQueue);
  const phase = providedPhase
    ? providedPhase === 'completed' && queueActive
      ? 'active'
      : providedPhase
    : provisionalQueue === 'completed'
      ? 'completed'
      : queueActive || baseActive
        ? 'active'
        : 'idle';
  const active = phase !== 'idle' && phase !== 'completed' ? true : baseActive || queueActive;
  const queue_state = normalize_arena_queue_state(provisionalQueue, { active, phase });
  const normalized = {
    active,
    phase,
    queue_state,
    zone: normalize_arena_zone(source.zone, { active }),
    mode: typeof source.mode === 'string' && source.mode.trim() ? source.mode.trim() : 'single',
    match_policy: normalize_arena_match_policy(source.match_policy),
    previous_mode: (() => {
      const raw = typeof source.previous_mode === 'string' ? source.previous_mode.trim().toLowerCase() : '';
      if (!raw) return null;
      return ['preserve', 'trigger', 'mixed'].includes(raw) ? raw : 'mixed';
    })(),
    team_size: clamp_team_size(source.team_size, { allowZero: false }),
    tier: Number.isFinite(source.tier) ? Math.max(1, Math.floor(source.tier)) : 1,
    proc_budget: Number.isFinite(source.proc_budget)
      ? Math.max(0, Math.floor(source.proc_budget))
      : 0,
    artifact_limit: Number.isFinite(source.artifact_limit)
      ? Math.max(0, Math.floor(source.artifact_limit))
      : 0,
    loadout_budget: Number.isFinite(source.loadout_budget)
      ? Math.max(0, Math.floor(source.loadout_budget))
      : 0,
    wins_player: Number.isFinite(source.wins_player)
      ? Math.max(0, Math.floor(source.wins_player))
      : 0,
    wins_opponent: Number.isFinite(source.wins_opponent)
      ? Math.max(0, Math.floor(source.wins_opponent))
      : 0,
    fee: Number.isFinite(source.fee) ? Math.max(0, Math.floor(source.fee)) : 0,
    phase_strike_tax: Number.isFinite(source.phase_strike_tax)
      ? Math.max(0, Math.floor(source.phase_strike_tax))
      : 0,
    damage_dampener: source.damage_dampener !== false,
    started_episode: Number.isFinite(source.started_episode)
      ? Math.floor(source.started_episode)
      : null,
    last_reward_episode: Number.isFinite(source.last_reward_episode)
      ? Math.floor(source.last_reward_episode)
      : null,
    scenario: source.scenario && typeof source.scenario === 'object'
      ? clone_plain_object(source.scenario)
      : (typeof source.scenario === 'string' ? source.scenario : null),
    audit: Array.isArray(source.audit)
      ? source.audit
          .map((entry) =>
            entry && typeof entry === 'object' ? clone_plain_object(entry) : entry
          )
          .filter(Boolean)
      : [],
    policy_players: Array.isArray(source.policy_players)
      ? source.policy_players
          .map((entry) =>
            entry && typeof entry === 'object' ? clone_plain_object(entry) : entry
          )
          .filter(Boolean)
      : []
  };
  return normalized;
}

function prepare_save_economy(economy){
  const base = clone_plain_object(economy);
  if ('hq_pool' in base){
    delete base.hq_pool; // niemals einen gespeicherten Topf exportieren
  }
  const primary = sync_primary_currency(base);
  base.cu = primary;     // View-Spiegel (= Summe Wallets), kein Topf
  base.credits = primary;
  const wallets = {};
  if (base.wallets && typeof base.wallets === 'object' && !Array.isArray(base.wallets)){
    for (const [key, value] of Object.entries(base.wallets)){
      const id = normalize_wallet_id(key);
      if (!id) continue;
      const record = normalize_wallet_record(value);
      if (!record) continue;
      wallets[id] = {
        balance: record.balance,
        ...(record.name ? { name: record.name } : {})
      };
    }
  }
  base.wallets = wallets;
  return base;
}

function normalize_hud_metric(value){
  if (Number.isFinite(value)){
    return value;
  }
  if (typeof value === 'string' && value.trim()){
    return value.trim();
  }
  return null;
}

function normalize_hud_entry(entry, fallbackTimestamp){
  if (typeof entry === 'string'){
    const message = entry.trim();
    return message ? message : null;
  }
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)){
    return null;
  }
  const record = {};
  const id = typeof entry.id === 'string' && entry.id.trim() ? entry.id.trim() : null;
  if (id) record.id = id;
  const tag = typeof entry.tag === 'string' && entry.tag.trim() ? entry.tag.trim() : null;
  if (tag) record.tag = tag;
  const message = typeof entry.message === 'string' && entry.message.trim()
    ? entry.message.trim()
    : null;
  if (message) record.message = message;
  const event = typeof entry.event === 'string' && entry.event.trim() ? entry.event.trim() : null;
  if (event) record.event = event;
  const at = typeof entry.at === 'string' && entry.at.trim() ? entry.at.trim() : null;
  if (at){
    record.at = at;
  } else if (event){
    record.at = fallbackTimestamp || new Date().toISOString();
  }
  const tempo = normalize_hud_metric(entry.tempo);
  if (tempo !== null) record.tempo = tempo;
  const stress = normalize_hud_metric(entry.stress);
  if (stress !== null) record.stress = stress;
  const damage = normalize_hud_metric(entry.damage ?? entry.schaden);
  if (damage !== null) record.damage = damage;
  const chaos = normalize_hud_metric(entry.chaos);
  if (chaos !== null) record.chaos = chaos;
  const breakSg = normalize_hud_metric(entry.break_sg ?? entry.breakSG);
  if (breakSg !== null) record.break_sg = breakSg;
  return Object.keys(record).length ? record : null;
}

function prepare_save_logs(logs, options = {}){
  const base = clone_plain_object(logs);
  const hudTimestamp = typeof options.hudTimestamp === 'string' && options.hudTimestamp.trim()
    ? options.hudTimestamp.trim()
    : new Date().toISOString();
  if (Array.isArray(base.hud)){
    base.hud = base.hud
      .map(entry => normalize_hud_entry(entry, hudTimestamp))
      .filter(Boolean)
      .slice(-32);
  } else {
    base.hud = [];
  }
  if (Array.isArray(base.trace)){
    base.trace = base.trace
      .map(entry => (entry && typeof entry === 'object' ? clone_plain_object(entry) : null))
      .filter(Boolean)
      .slice(-64);
  } else {
    base.trace = [];
  }
  if (!Array.isArray(base.foreshadow)){
    base.foreshadow = [];
  }
  if (Array.isArray(base.foreshadow)){
    const deduped = [];
    const byToken = new Map();
    for (const entry of base.foreshadow){
      if (!entry || typeof entry !== 'object' || typeof entry.token !== 'string') continue;
      const rawToken = entry.token.trim();
      if (!rawToken) continue;
      const token = rawToken.toLowerCase();
      const tag = typeof entry.tag === 'string' && entry.tag.trim()
        ? entry.tag.trim()
        : 'Foreshadow';
      const message = typeof entry.message === 'string' ? entry.message.trim() : '';
      const sceneIndex = Number(entry.scene);
      const scene = Number.isFinite(sceneIndex) ? sceneIndex : null;
      const firstSeen = typeof entry.first_seen === 'string' ? entry.first_seen : null;
      const lastSeen = typeof entry.last_seen === 'string' ? entry.last_seen : null;
      if (byToken.has(token)){
        const existing = byToken.get(token);
        if (!existing.message && message){
          existing.message = message;
        }
        if (!existing.tag && tag){
          existing.tag = tag;
        }
        if (!Number.isFinite(existing.scene) && Number.isFinite(scene)){
          existing.scene = scene;
        }
        if (!existing.last_seen && lastSeen){
          existing.last_seen = lastSeen;
        }
        continue;
      }
      const record = {
        token,
        tag,
        message,
        scene,
        first_seen: firstSeen,
        last_seen: lastSeen || firstSeen
      };
      deduped.push(record);
      byToken.set(token, record);
    }
    base.foreshadow = deduped;
  } else {
    base.foreshadow = [];
  }
  if (!Array.isArray(base.artifact_log)){
    base.artifact_log = [];
  }
  if (Array.isArray(base.psi)){
    base.psi = sanitize_psi_entries(base.psi);
  } else {
    base.psi = [];
  }
  if (Array.isArray(base.arena_psi)){
    base.arena_psi = sanitize_arena_psi_entries(base.arena_psi);
  } else {
    base.arena_psi = [];
  }
  if (!Array.isArray(base.kodex)){
    base.kodex = [];
  }
  if (Array.isArray(base.market)){
    base.market = sanitize_market_entries(base.market);
  } else {
    base.market = [];
  }
  if (Array.isArray(base.offline)){
    base.offline = sanitize_offline_entries(base.offline);
  } else {
    base.offline = [];
  }
  if (Array.isArray(base.fr_interventions)){
    base.fr_interventions = sanitize_intervention_entries(base.fr_interventions)
      .map(entry => ({ ...entry }));
  } else {
    base.fr_interventions = [];
  }
  if (Array.isArray(base.alias_trace)){
    base.alias_trace = sanitize_alias_entries(base.alias_trace);
  } else {
    base.alias_trace = [];
  }
  if (Array.isArray(base.squad_radio)){
    base.squad_radio = sanitize_radio_entries(base.squad_radio);
  } else {
    base.squad_radio = [];
  }
  if (Array.isArray(base.field_notes)){
    base.field_notes = base.field_notes
      .map((entry) => {
        if (!entry) return null;
        if (typeof entry === 'string'){
          const note = entry.trim();
          return note ? { note } : null;
        }
        if (typeof entry !== 'object' || Array.isArray(entry)) return null;
        const record = clone_plain_object(entry);
        const agentId = typeof record.agent_id === 'string' && record.agent_id.trim()
          ? record.agent_id.trim()
          : null;
        const mission = typeof record.mission === 'string' && record.mission.trim()
          ? record.mission.trim()
          : null;
        const timestamp = typeof record.timestamp === 'string' && record.timestamp.trim()
          ? record.timestamp.trim()
          : null;
        const note = typeof record.note === 'string' && record.note.trim()
          ? record.note.trim()
          : (typeof record.text === 'string' ? record.text.trim() : null);
        if (!note && !mission && !agentId && !timestamp) return null;
        const normalized = {};
        if (agentId) normalized.agent_id = agentId;
        if (mission) normalized.mission = mission;
        if (timestamp) normalized.timestamp = timestamp;
        if (note) normalized.note = note;
        return normalized;
      })
      .filter(Boolean);
  } else {
    base.field_notes = [];
  }
  if (!base.flags || typeof base.flags !== 'object'){
    base.flags = {};
  }
  if (!base.flags.runtime_version){
    base.flags.runtime_version = ZR_VERSION;
  }
  const lastSaveAt = typeof base.flags.last_save_at === 'string' && base.flags.last_save_at.trim()
    ? base.flags.last_save_at.trim()
    : null;
  base.flags.compliance_shown_today = !!base.flags.compliance_shown_today;
  base.flags.dispatch_syntax_hint_seen = !!base.flags.dispatch_syntax_hint_seen;
  base.flags.chronopolis_warn_seen = !!base.flags.chronopolis_warn_seen;
  base.flags.last_save_at = lastSaveAt || hudTimestamp;
  const offlineLastScene = typeof base.flags.offline_help_last_scene === 'string'
    ? base.flags.offline_help_last_scene.trim()
    : null;
  const offlineLast = typeof base.flags.offline_help_last === 'string'
    ? base.flags.offline_help_last.trim()
    : null;
  base.flags.offline_help_last_scene = offlineLastScene || offlineLast || null;
  base.flags.offline_help_last = base.flags.offline_help_last_scene;
  const offlineCount = Number(base.flags.offline_help_count);
  base.flags.offline_help_count = Number.isFinite(offlineCount) && offlineCount > 0
    ? Math.floor(offlineCount)
    : 0;
  const hasSceneUsage = base.flags.hud_scene_usage
    && typeof base.flags.hud_scene_usage === 'object'
    && !Array.isArray(base.flags.hud_scene_usage);
  if (!hasSceneUsage){
    base.flags.hud_scene_usage = {};
  } else {
    const usage = {};
    for (const [sceneIndex, raw] of Object.entries(base.flags.hud_scene_usage)){
      const count = Number.isFinite(raw?.count) ? Math.max(0, Math.floor(raw.count)) : 0;
      const tags = raw?.tags && typeof raw.tags === 'object' && !Array.isArray(raw.tags)
        ? Object.fromEntries(
          Object.entries(raw.tags)
            .map(([tag, value]) => [
              tag,
              Number.isFinite(value) ? Math.max(0, Math.floor(value)) : 0
            ])
        )
        : {};
      usage[sceneIndex] = { count, tags, limit: HUD_SCENE_TOAST_LIMIT };
    }
    base.flags.hud_scene_usage = usage;
  }
  base.flags.merge_conflicts = sanitize_merge_conflicts(base.flags.merge_conflicts);
  base.flags.self_reflection = base.flags.self_reflection !== false;
  base.flags.self_reflection_off = !!base.flags.self_reflection_off;
  base.flags.self_reflection_changed_at = typeof base.flags.self_reflection_changed_at === 'string'
    ? base.flags.self_reflection_changed_at
    : null;
  const lastChangeReason = base.flags.self_reflection_last_change_reason;
  base.flags.self_reflection_last_change_reason = typeof lastChangeReason === 'string'
    ? lastChangeReason.trim() || null
    : null;
  const autoResetAt = base.flags.self_reflection_auto_reset_at;
  base.flags.self_reflection_auto_reset_at = typeof autoResetAt === 'string'
    ? autoResetAt
    : null;
  const autoResetReason = base.flags.self_reflection_auto_reset_reason;
  base.flags.self_reflection_auto_reset_reason = typeof autoResetReason === 'string'
    ? autoResetReason.trim() || null
    : null;
  base.flags.last_mission_end_reason = typeof base.flags.last_mission_end_reason === 'string'
    ? base.flags.last_mission_end_reason.trim() || null
    : null;
  const gateProgress = Number(base.flags.foreshadow_gate_progress);
  base.flags.foreshadow_gate_progress = Number.isFinite(gateProgress) && gateProgress > 0
    ? Math.min(FORESHADOW_GATE_REQUIRED, Math.max(0, Math.floor(gateProgress)))
    : 0;
  const gateSnapshot = Number(base.flags.foreshadow_gate_snapshot);
  base.flags.foreshadow_gate_snapshot = Number.isFinite(gateSnapshot) && gateSnapshot > 0
    ? Math.min(FORESHADOW_GATE_REQUIRED, Math.max(0, Math.floor(gateSnapshot)))
    : 0;
  base.flags.foreshadow_gate_expected = !!base.flags.foreshadow_gate_expected
    || base.flags.foreshadow_gate_progress > 0
    || base.flags.foreshadow_gate_snapshot > 0;
  base.flags.foreshadow_gate_m5_seen = !!base.flags.foreshadow_gate_m5_seen;
  base.flags.foreshadow_gate_m10_seen = !!base.flags.foreshadow_gate_m10_seen;
  base.flags.psi_heat_buffer = normalize_psi_heat_buffer(base.flags.psi_heat_buffer);
  base.flags.acceptance_12_missing_sf_off = !!base.flags.acceptance_12_missing_sf_off;
  const contract = base.flags.atmosphere_contract
    && typeof base.flags.atmosphere_contract === 'object'
    ? { ...base.flags.atmosphere_contract }
    : {};
  contract.voice_profile = normalize_voice_profile(contract.voice_profile);
  contract.physicality_guard = contract.physicality_guard !== false;
  contract.default_modes = normalize_modes_list(contract.default_modes || state.character?.modes);
  contract.hud_limit = { per_scene: HUD_SCENE_TOAST_LIMIT, narrative_ratio: '80/20' };
  contract.banned_terms = ATMOSPHERE_BANNED_TERMS;
  base.flags.atmosphere_contract = contract;
  const capture = normalize_atmosphere_contract_capture(base.flags.atmosphere_contract_capture);
  if (capture){
    base.flags.atmosphere_contract_capture = capture;
  } else {
    delete base.flags.atmosphere_contract_capture;
  }
  const actionContract = base.flags.platform_action_contract
    && typeof base.flags.platform_action_contract === 'object'
    ? { ...base.flags.platform_action_contract }
    : {};
  actionContract.action_mode = normalize_action_mode(actionContract.action_mode);
  actionContract.pattern = 'full_scene';
  actionContract.loot_policy = 'full_loot';
  actionContract.body_handling = 'protocol';
  base.flags.platform_action_contract = actionContract;
  base.flags.howto_guard_hits = normalize_howto_guard_hits(base.flags.howto_guard_hits);
  const qaFlags = normalize_qa_flags(base.flags);
  base.flags.qa_mode = qaFlags.qa_mode;
  base.flags.qa_addressing = qaFlags.qa_addressing;
  base.flags.qa_player_count = qaFlags.qa_player_count;
  base.flags.qa_dispatch_seen = qaFlags.qa_dispatch_seen;
  base.flags.qa_debrief = qaFlags.qa_debrief;
  return base;
}

function prepare_save_arc_dashboard(dashboard){
  const base = dashboard && typeof dashboard === 'object' && !Array.isArray(dashboard)
    ? clone_plain_object(dashboard)
    : {};
  base.offene_seeds = Array.isArray(base.offene_seeds)
    ? base.offene_seeds
        .map((entry) => {
          if (entry && typeof entry === 'object'){
            return clone_plain_object(entry);
          }
          if (typeof entry === 'string'){
            const trimmed = entry.trim();
            return trimmed ? trimmed : null;
          }
          return null;
        })
        .filter(entry => entry !== null)
    : [];
  if (!base.fraktionen || typeof base.fraktionen !== 'object' || Array.isArray(base.fraktionen)){
    base.fraktionen = {};
  } else {
    const normalized = {};
    for (const [key, value] of Object.entries(base.fraktionen)){
      const record = value && typeof value === 'object' ? clone_plain_object(value) : {};
      if (Array.isArray(record.interventions)){
        record.interventions = sanitize_intervention_entries(record.interventions)
          .map(entry => ({ ...entry }));
      } else {
        record.interventions = [];
      }
      if (record.last_intervention){
        const last = normalize_intervention_entry(
          record.last_intervention,
          record.last_intervention?.timestamp,
          { fillDefaults: false }
        );
        record.last_intervention = last || null;
      } else {
        record.last_intervention = null;
      }
      normalized[key] = record;
    }
    base.fraktionen = normalized;
  }
  base.fragen = Array.isArray(base.fragen)
    ? base.fragen.map(entry => (
        entry && typeof entry === 'object' ? clone_plain_object(entry) : entry
      ))
    : [];
  base.timeline = normalize_arc_timeline_entries(base.timeline);
  return base;
}

function prepare_save_ui(ui){
  const base = clone_plain_object(ui);
  base.gm_style = typeof base.gm_style === 'string' ? base.gm_style : 'verbose';
  base.intro_seen = !!base.intro_seen;
  base.suggest_mode = !!base.suggest_mode;
  const dice = base.dice && typeof base.dice === 'object' ? base.dice : {};
  dice.debug_rolls = dice.debug_rolls !== false;
  base.dice = { debug_rolls: dice.debug_rolls };
  const contrast = typeof base.contrast === 'string' ? base.contrast.trim().toLowerCase() : '';
  base.contrast = ['standard', 'high'].includes(contrast) ? contrast : 'standard';
  base.badge_density = normalize_badge_density(base.badge_density);
  base.output_pace = normalize_output_pace(base.output_pace);
  base.voice_profile = normalize_voice_profile(base.voice_profile);
  base.action_mode = normalize_action_mode(base.action_mode);
  return base;
}

function prepare_save_character(character, options = {}){
  const { requireId = true } = options;
  const base = clone_plain_object(character || {});
  if (requireId && !base.id){
    throw new Error('SaveGuard: Feld character.id fehlt.');
  }
  if (!base.id){
    base.id = 'UNKNOWN';
  }
  base.stress = Number.isFinite(base.stress) ? base.stress : 0;
  base.psi_heat = Number.isFinite(base.psi_heat) ? base.psi_heat : 0;
  if (!base.cooldowns || typeof base.cooldowns !== 'object'){
    base.cooldowns = {};
  }
  const attrs = clone_plain_object(base.attributes);
  const sysMaxRaw = Number(attrs.SYS_max);
  const sysMax = Number.isFinite(sysMaxRaw) ? sysMaxRaw : 0;
  const sysInstalledRaw = Number(
    Number.isFinite(attrs.SYS_installed) ? attrs.SYS_installed : attrs.SYS_used
  );
  const sysInstalled = Number.isFinite(sysInstalledRaw) ? sysInstalledRaw : sysMax;
  const sysRuntimeRaw = Number(
    Number.isFinite(attrs.SYS_runtime) ? attrs.SYS_runtime : sysInstalled
  );
  const sysRuntime = Number.isFinite(sysRuntimeRaw) ? sysRuntimeRaw : sysInstalled;
  attrs.SYS_max = sysMax;
  attrs.SYS_installed = clamp(sysInstalled, 0, sysMax);
  attrs.SYS_runtime = clamp(sysRuntime, 0, attrs.SYS_installed);
  attrs.SYS_used = attrs.SYS_installed;
  base.attributes = attrs;
  if (base.quarters && typeof base.quarters === 'object' && !Array.isArray(base.quarters)){
    const quarters = clone_plain_object(base.quarters);
    quarters.id = typeof quarters.id === 'string' && quarters.id.trim() ? quarters.id.trim() : null;
    const preset = typeof quarters.preset === 'string' ? quarters.preset.trim() : '';
    quarters.preset = preset || 'custom';
    quarters.deck = typeof quarters.deck === 'string' && quarters.deck.trim()
      ? quarters.deck.trim()
      : null;
    quarters.notes = typeof quarters.notes === 'string' && quarters.notes.trim()
      ? quarters.notes.trim()
      : null;
    quarters.layout_tags = Array.isArray(quarters.layout_tags)
      ? quarters.layout_tags
          .map((tag) => (typeof tag === 'string' ? tag.trim() : null))
          .filter(Boolean)
      : [];
    base.quarters = quarters;
  }
  base.modes = normalize_modes_list(base.modes);
  return base;
}

function prepare_save_team(team){
  const base = clone_plain_object(team);
  if (Array.isArray(team?.members)){
    base.members = team.members.map(member => {
      const clone = clone_plain_object(member);
      if (clone.loadout){
        clone.loadout = normalize_loadout_aliases(clone.loadout);
      }
      return clone;
    });
  } else if (!Array.isArray(base.members)){
    base.members = [];
  }
  return base;
}

function prepare_save_loadout(loadout){
  return normalize_loadout_aliases(loadout);
}

function prepare_save_party(party, team){
  const sourceParty = party && typeof party === 'object' ? party : {};
  const base = clone_plain_object(sourceParty);
  const fallback = Array.isArray(base.characters) && base.characters.length
    ? base.characters
    : Array.isArray(team?.members)
    ? team.members
    : [];
  base.characters = fallback.map(member => {
    const clone = clone_plain_object(member);
    if (clone.loadout){
      clone.loadout = normalize_loadout_aliases(clone.loadout);
    }
    return clone;
  });
  return base;
}

function assert_save_field(payload, path){
  let current = payload;
  for (const segment of path){
    if (current == null || !(segment in current)){
      throw new Error(`SaveGuard: Feld ${path.join('.')} fehlt.`);
    }
    current = current[segment];
  }
  if (current === undefined || current === null){
    throw new Error(`SaveGuard: Feld ${path.join('.')} fehlt.`);
  }
  return current;
}

const SAVE_SCHEMA_PATH = path.join(__dirname, 'systems', 'gameflow', 'saveGame.v6.schema.json');

const SAVE_REQUIRED_PATHS = [
  ['character', 'id'],
  ['character', 'cooldowns'],
  ['character', 'attributes', 'SYS_max'],
  ['character', 'attributes', 'SYS_installed'],
  ['character', 'attributes', 'SYS_runtime'],
  ['character', 'attributes', 'SYS_used'],
  ['character', 'stress'],
  ['character', 'psi_heat'],
  ['campaign', 'px'],
  ['economy'],
  ['economy', 'wallets'],
  ['logs'],
  ['logs', 'hud'],
  ['logs', 'trace'],
  ['logs', 'foreshadow'],
  ['logs', 'artifact_log'],
  ['logs', 'market'],
  ['logs', 'offline'],
  ['logs', 'kodex'],
  ['logs', 'alias_trace'],
  ['logs', 'squad_radio'],
  ['logs', 'fr_interventions'],
  ['logs', 'arena_psi'],
  ['logs', 'psi'],
  ['logs', 'flags'],
  ['logs', 'flags', 'merge_conflicts'],
  ['ui'],
  ['ui', 'gm_style'],
  ['ui', 'intro_seen'],
  ['ui', 'suggest_mode'],
  ['ui', 'contrast'],
  ['ui', 'badge_density'],
  ['ui', 'output_pace'],
  ['ui', 'action_mode'],
  ['arc_dashboard'],
  ['arc_dashboard', 'offene_seeds'],
  ['arc_dashboard', 'fraktionen'],
  ['arc_dashboard', 'fragen'],
  ['arc_dashboard', 'timeline'],
  ['arena']
];

let cachedSaveSchema = null;

function load_save_schema(){
  if (cachedSaveSchema) return cachedSaveSchema;
  try {
    const raw = fs.readFileSync(SAVE_SCHEMA_PATH, 'utf8');
    cachedSaveSchema = JSON.parse(raw);
  } catch (err){
    console.warn('Save-Schema konnte nicht geladen werden:', err.message || err);
    cachedSaveSchema = null;
  }
  return cachedSaveSchema;
}

function validate_type(value, expected){
  switch (expected){
  case 'object':
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  case 'array':
    return Array.isArray(value);
  case 'number':
    return typeof value === 'number' && Number.isFinite(value);
  case 'integer':
    return Number.isInteger(value);
  case 'string':
    return typeof value === 'string';
  case 'boolean':
    return typeof value === 'boolean';
  case 'null':
    return value === null;
  default:
    return true;
  }
}

function validate_schema_node(value, schema, pathLabel){
  if (!schema) return;
  const typeList = schema.type ? (Array.isArray(schema.type) ? schema.type : [schema.type]) : [];
  if (typeList.length){
    const matches = typeList.some(type => validate_type(value, type));
    if (!matches){
      const expectedTypes = typeList.join('|');
      throw new Error(
        `Save-Schema (saveGame.v6): ${pathLabel} hat Typ ${typeof value},`
          + ` erwartet ${expectedTypes}.`
      );
    }
  }
  if (schema.const !== undefined && value !== schema.const){
    throw new Error(`Save-Schema (saveGame.v6): ${pathLabel} erwartet Wert ${schema.const}.`);
  }
  if (schema.required && Array.isArray(schema.required) && validate_type(value, 'object')){
    for (const key of schema.required){
      if (!(key in value) || value[key] === undefined){
        throw new Error(`Save-Schema (saveGame.v6): Feld ${pathLabel}.${key} fehlt.`);
      }
    }
  }
  if (schema.properties && validate_type(value, 'object')){
    for (const [key, childSchema] of Object.entries(schema.properties)){
      if (value[key] !== undefined){
        validate_schema_node(value[key], childSchema, `${pathLabel}.${key}`);
      }
    }
  }
  if (schema.items && validate_type(value, 'array')){
    value.forEach((item, index) => {
      validate_schema_node(item, schema.items, `${pathLabel}[${index}]`);
    });
  }
}

function validate_save_schema(payload){
  const schema = load_save_schema();
  if (!schema) return;
  validate_schema_node(payload, schema, 'saveGame');
}

function enforce_required_save_fields(payload){
  for (const path of SAVE_REQUIRED_PATHS){
    assert_save_field(payload, path);
  }
}

function toast_save_block(reason){
  const trimmed = typeof reason === 'string' ? reason.trim() : '';
  return trimmed
    ? `SaveGuard: ${trimmed} – HQ-Save gesperrt.`
    : 'SaveGuard: HQ-Save gesperrt.';
}

function record_save_block(reason, payload = {}, sourceState = state){
  ensure_logs();
  const payloadLocation = typeof payload.location === 'string'
    ? payload.location
    : null;
  const payloadPhase = typeof payload.phase === 'string'
    ? payload.phase
    : null;
  const location = payloadLocation
    || (typeof sourceState?.location === 'string'
      ? sourceState.location.trim()
      : null);
  const phase = payloadPhase
    || (typeof sourceState?.phase === 'string'
      ? sourceState.phase.trim()
      : null)
    || (typeof sourceState?.campaign?.phase === 'string'
      ? sourceState.campaign.phase.trim()
      : null);
  record_trace('save_blocked', {
    channel: 'SAVE',
    reason,
    location: location || null,
    phase: phase || null,
    ...payload
  });
}

const HQ_ONLY_SAVE_REASON =
  'Speichern nur im HQ. Missionszustände sind flüchtig und werden nicht persistiert.';
const HQ_ONLY_SAVE_TEXT = toast_save_block(HQ_ONLY_SAVE_REASON);

function resolve_save_timestamp(sourceState){
  const candidate = typeof sourceState?.logs?.flags?.last_save_at === 'string'
    && sourceState.logs.flags.last_save_at.trim()
    ? sourceState.logs.flags.last_save_at.trim()
    : null;
  if (candidate){
    return candidate;
  }
  const fallback = new Date().toISOString();
  if (sourceState?.logs?.flags && typeof sourceState.logs.flags === 'object'){
    sourceState.logs.flags.last_save_at = fallback;
  }
  ensure_logs();
  state.logs.flags.last_save_at = fallback;
  return fallback;
}

function select_state_for_save(s, options = {}){
  const saveTimestamp = typeof options.saveTimestamp === 'string' && options.saveTimestamp.trim()
    ? options.saveTimestamp.trim()
    : null;
  const arcDashboard = s === state
    ? prepare_save_arc_dashboard(ensure_arc_dashboard())
    : prepare_save_arc_dashboard(s.arc_dashboard);
  const ui = prepare_save_ui({ ...ensure_ui(), ...clone_plain_object(s.ui) });
  const phase = normalize_phase_value(s.phase, 'core');
  const payload = {
    save_version: 6,
    zr_version: ZR_VERSION,
    location: s.location,
    phase,
    campaign: prepare_save_campaign(s.campaign),
    character: prepare_save_character(s.character),
    team: prepare_save_team(s.team),
    party: prepare_save_party(s.party, s.team),
    loadout: prepare_save_loadout(s.loadout),
    economy: prepare_save_economy(s.economy),
    logs: prepare_save_logs(s.logs, { hudTimestamp: saveTimestamp }),
    ui,
    arena: prepare_save_arena(s.arena),
    arc_dashboard: arcDashboard
  };
  project_wallets_to_characters(payload);
  enforce_required_save_fields(payload);
  return payload;
}

// Schreibt die Runtime-Wallets (economy.wallets, Owner-Key = id) zurueck in die
// gespeicherte Geld-SSOT characters[].wallet (party.characters[] + character).
// So ist die in Schema/Doku deklarierte SSOT im echten Export auch real
// vorhanden und deckungsgleich mit economy.wallets (kein Doku-/Code-Drift).
function project_wallets_to_characters(payload){
  if (!payload || typeof payload !== 'object') return;
  const wallets = (payload.economy && payload.economy.wallets && typeof payload.economy.wallets === 'object')
    ? payload.economy.wallets
    : {};
  const applyTo = (member) => {
    if (!member || typeof member !== 'object') return;
    const id = normalize_wallet_id(member.id);
    if (!id) return;
    const rec = wallets[id];
    if (rec && Number.isFinite(rec.balance)){
      member.wallet = Math.max(0, Math.round(rec.balance));
    }
  };
  if (payload.party && Array.isArray(payload.party.characters)){
    payload.party.characters.forEach(applyTo);
  }
  if (payload.character){
    applyTo(payload.character);
  }
}

function save_deep(s=state){
  const arenaState = s?.arena;
  const linkState = kodex_link_state(s);
  if (linkState !== 'uplink'){
    record_save_block('offline', {
      note: 'offline',
      arena: arenaState || null,
      link_state: linkState
    });
    throw new Error(toast_save_block('Offline – HQ-Deepsave erst nach Re-Sync'));
  }
  const queueState = normalize_arena_queue_state(arenaState?.queue_state, {
    active: !!arenaState?.active,
    phase: arenaState?.phase
  });
  const queueBlocked = queueState !== 'idle' && queueState !== 'completed';
  const phaseActive = arenaState
    && arenaState.phase
    && arenaState.phase !== 'idle'
    && arenaState.phase !== 'completed';
  if (arenaState?.active || phaseActive || queueBlocked){
    record_save_block('arena_active', {
      arena: {
        active: !!arenaState?.active,
        queue_state: queueState,
        phase: arenaState?.phase || null,
        zone: arenaState?.zone || null
      },
      link_state: linkState
    });
    throw new Error(toast_save_block('Arena aktiv'));
  }
  const location = typeof s.location === 'string' ? s.location.trim() : '';
  if (location !== 'HQ'){
    const cityBlock = location.toUpperCase() === 'CITY';
    record_save_block(cityBlock ? 'chronopolis' : 'hq_only', {
      note: cityBlock ? 'chronopolis' : 'hq_only',
      arena: arenaState || null,
      link_state: linkState
    });
    const guardNote = cityBlock
      ? 'Chronopolis ist kein HQ-Savepunkt'
      : HQ_ONLY_SAVE_REASON;
    throw new Error(toast_save_block(guardNote));
  }
  if (s?.exfil?.active || s?.campaign?.exfil?.active){
    record_save_block('exfil_active', {
      arena: arenaState || null,
      link_state: linkState
    });
    throw new Error(toast_save_block('Exfil aktiv'));
  }
  const c = s.character || {};
  const a = c.attributes || {};
  const sysMax = Number.isFinite(a.SYS_max) ? Number(a.SYS_max) : 0;
  const sysInstalled = Number.isFinite(a.SYS_installed)
    ? Number(a.SYS_installed)
    : Number.isFinite(a.SYS_used)
      ? Number(a.SYS_used)
      : sysMax;
  const sysRuntime = Number.isFinite(a.SYS_runtime)
    ? Number(a.SYS_runtime)
    : sysInstalled;
  if (c.stress !== 0){
    record_save_block('stress_active', { arena: arenaState || null, link_state: linkState });
    throw new Error(toast_save_block('Stress aktiv'));
  }
  if ((c.psi_heat ?? 0) !== 0){
    record_save_block('psi_heat_active', { arena: arenaState || null, link_state: linkState });
    throw new Error(toast_save_block('Psi-Heat aktiv'));
  }
  if (sysInstalled > sysMax){
    record_save_block('sys_overflow', { arena: arenaState || null, link_state: linkState });
    throw new Error(toast_save_block('SYS overflow'));
  }
  if (sysRuntime > sysInstalled){
    record_save_block('sys_runtime_overflow', { arena: arenaState || null, link_state: linkState });
    throw new Error(toast_save_block('SYS runtime overflow'));
  }
  if (sysInstalled !== sysMax){
    record_save_block('sys_not_full', { arena: arenaState || null, link_state: linkState });
    throw new Error(toast_save_block('SYS nicht voll installiert'));
  }
  ensure_atmosphere_contract();
  assert_atmosphere_contract_capture();
  const saveTimestamp = resolve_save_timestamp(s);
  const economyAudit = build_economy_audit(s);
  record_trace('economy_audit', {
    channel: 'SAVE',
    economy_audit: economyAudit,
    note: 'hq_save',
    at: saveTimestamp
  });
  maybe_toast_economy_audit(economyAudit);
  const payload = select_state_for_save(s, { saveTimestamp });
  return JSON.stringify(payload);
}

function roster_entry_key(entry, fallbackIndex){
  const candidates = [
    entry?.id,
    entry?.character?.id,
    entry?.callsign,
    entry?.character?.callsign,
    entry?.name,
    entry?.character?.name
  ];
  for (const candidate of candidates){
    if (candidate === undefined || candidate === null) continue;
    const value = String(candidate).trim();
    if (value){
      return value.toLowerCase();
    }
  }
  return `idx:${fallbackIndex}`;
}

function normalize_party_roster(data){
  if (!data || typeof data !== 'object') return;
  const team = data.team && typeof data.team === 'object' ? data.team : (data.team = {});
  const party = data.party && typeof data.party === 'object' ? data.party : (data.party = {});
  const group = data.group && typeof data.group === 'object' ? data.group : undefined;
  const candidateArrays = [];
  const pushArray = arr => {
    if (Array.isArray(arr) && arr.length){
      candidateArrays.push(arr);
    }
  };
  const wrapperKeys = new Set([
    'charaktere',
    'characters',
    'character',
    'gruppe',
    'group'
  ]);
  pushArray(party.characters);
  pushArray(team.members);
  pushArray(team.roster);
  pushArray(team.characters);
  pushArray(party.members);
  if (group){
    pushArray(group.characters);
    pushArray(group.members);
  }
  pushArray(data.npc_team);
  pushArray(data.npcs);
  pushArray(data.roster);
  Object.entries(data).forEach(([key, value]) => {
    const normalizedKey = typeof key === 'string' ? key.trim().toLowerCase() : '';
    if (wrapperKeys.has(normalizedKey)){
      pushArray(value);
    }
  });
  const seen = new Set();
  const canonical = [];
  let fallbackIndex = 0;
  const addEntry = (entry) => {
    if (!entry || typeof entry !== 'object') return;
    const clone = clone_plain_object(entry);
    const key = roster_entry_key(clone, fallbackIndex);
    fallbackIndex += 1;
    if (seen.has(key)) return;
    seen.add(key);
    canonical.push(clone);
  };
  candidateArrays.forEach(arr => arr.forEach(addEntry));
  party.characters = canonical.map(entry => clone_plain_object(entry));
  data.party = { ...party, characters: party.characters };
  team.members = party.characters.map(entry => clone_plain_object(entry));
  if (Array.isArray(team.roster)){
    team.roster = team.members.map(entry => clone_plain_object(entry));
  }
  if (Array.isArray(team.characters)){
    team.characters = team.members.map(entry => clone_plain_object(entry));
  }
  if (group){
    group.characters = party.characters.map(entry => clone_plain_object(entry));
    if (Array.isArray(group.members)){
      group.members = party.characters.map(entry => clone_plain_object(entry));
    }
  }
}

function migrate_save(data){
  if (!data.save_version) data.save_version = 1;
  if (data.save_version === 1){
    data.campaign ||= {};
    data.save_version = 2;
  }
  if (data.save_version === 2){
    data.ui ||= { gm_style: 'verbose' };
    data.save_version = 3;
  }
  if (data.save_version === 3){
    data.phase = normalize_phase_value(data.phase, 'core');
    data.save_version = 4;
  }
  if (data.save_version === 4){
    const character = data.character ||= {};
    const carryHeat = character.psi_heat ?? character.heat ?? 0;
    if (typeof carryHeat !== 'number' || !Number.isFinite(carryHeat)){
      character.psi_heat = 0;
    } else {
      character.psi_heat = carryHeat;
    }
    if (character.psi_heat_max === undefined && character.heat_max !== undefined){
      character.psi_heat_max = character.heat_max;
    }
    delete character.heat;
    delete character.heat_max;
    data.save_version = 5;
  }
  if (data.save_version === 5){
    data.ui ||= { gm_style: 'verbose' };
    data.ui.intro_seen = !!data.ui.intro_seen;
    data.save_version = 6;
  }
  data.phase = normalize_phase_value(data.phase, 'core');
  if (data.campaign && typeof data.campaign === 'object'){
    data.campaign.phase = normalize_phase_value(data.campaign.phase, data.phase);
  }
  normalize_party_roster(data);
  // Wallet-SSOT-Migration auf DATEN-Ebene, BEVOR prepare_save_economy den
  // Legacy-Topf strippt. Faltet hq_pool/balance/assets konservativ ins
  // Anker-Wallet (party.characters[0]) und projiziert characters[].wallet ->
  // economy.wallets, damit der Runtime das Geld sieht. Idempotent: laeuft nur,
  // solange noch ein echter Alt-Topf vorhanden ist.
  fold_legacy_pool_into_characters(data);
  data.character = prepare_save_character(data.character, { requireId: false });
  data.campaign = prepare_save_campaign(data.campaign);
  data.economy = prepare_save_economy(data.economy);
  const saveTimestamp = typeof data?.logs?.flags?.last_save_at === 'string'
    && data.logs.flags.last_save_at.trim()
    ? data.logs.flags.last_save_at.trim()
    : null;
  data.logs = prepare_save_logs(data.logs, { hudTimestamp: saveTimestamp });
  data.arc_dashboard = prepare_save_arc_dashboard(data.arc_dashboard);
  data.initiative = sanitizeSnapshotInitiative(data.initiative);
  data.hud = sanitizeSnapshotHud(data.hud);
  if (data.campaign && typeof data.campaign === 'object'){
    const shown = !!data.logs?.flags?.compliance_shown_today;
    data.campaign.compliance_shown_today = shown || !!data.campaign.compliance_shown_today;
  }
  if (data.logs && data.logs.flags){
    data.logs.flags.compliance_shown_today = !!data.logs.flags.compliance_shown_today;
    if (typeof data.logs.flags.chronopolis_warn_seen !== 'boolean'){
      data.logs.flags.chronopolis_warn_seen = false;
    } else {
      data.logs.flags.chronopolis_warn_seen = !!data.logs.flags.chronopolis_warn_seen;
    }
  }
  data.ui = prepare_save_ui(data.ui);
  data.arena = prepare_save_arena(data.arena);
  return data;
}

function hydrate_state(data){
  state.location = data.location || 'HQ';
  state.phase = normalize_phase_value(data.phase, 'core');
  state.campaign = data.campaign || {};
  state.character = data.character || {};
  ensure_character();
  const legacyHeat = state.character.psi_heat ?? state.character.heat ?? 0;
  state.character.psi_heat = Number.isFinite(legacyHeat) ? legacyHeat : 0;
  delete state.character.heat;
  if (state.character.psi_heat_max === undefined && state.character.heat_max !== undefined){
    state.character.psi_heat_max = state.character.heat_max;
  }
  delete state.character.heat_max;
  state.team = data.team || {};
  state.loadout = normalize_loadout_aliases(data.loadout);
  state.economy = data.economy || {};
  state.logs = data.logs || {};
  state.arc_dashboard = data.arc_dashboard || {};
  state.initiative = data.initiative && typeof data.initiative === 'object'
    ? JSON.parse(JSON.stringify(data.initiative))
    : {};
  state.hud = data.hud && typeof data.hud === 'object'
    ? JSON.parse(JSON.stringify(data.hud))
    : {};
  ensure_economy();
  ensure_logs();
  sync_compliance_flags();
  sync_foreshadow_progress();
  ensure_arc_dashboard();
  ensure_initiative();
  ensure_hud_state();
  state.flags = data.flags && typeof data.flags === 'object'
    ? JSON.parse(JSON.stringify(data.flags))
    : { runtime: {} };
  ensure_runtime_flags();
  state.roll = { open: false };
  state.arena = data.arena && typeof data.arena === 'object'
    ? { ...data.arena }
    : {};
  ensure_arena();
  state.ui = prepare_save_ui(data.ui);
  ensure_ui();
  state.party = data.party && typeof data.party === 'object'
    ? JSON.parse(JSON.stringify(data.party))
    : {};
  const party = ensure_party();
  const roster = Array.isArray(party.characters)
    ? party.characters.map(entry => clone_plain_object(entry))
    : [];
  const normalizedRoster = roster.map(entry => {
    const clone = clone_plain_object(entry);
    if (clone.loadout){
      clone.loadout = normalize_loadout_aliases(clone.loadout);
    }
    return clone;
  });
  party.characters = normalizedRoster.map(entry => clone_plain_object(entry));
  const team = ensure_team();
  team.members = normalizedRoster.map(entry => clone_plain_object(entry));
  if (Array.isArray(team.roster)){
    team.roster = normalizedRoster.map(entry => clone_plain_object(entry));
  }
  reset_mission_state();
  ensure_campaign();
  state.suspend_snapshot = null;
}

function normalize_save_v6(data){
  if (!data || typeof data !== 'object') return data;
  const normalized = data;
  const ensureObject = (value) => (
    value && typeof value === 'object' && !Array.isArray(value)
      ? value
      : {}
  );
  normalized.character = ensureObject(normalized.character);
  const character = normalized.character;
  const assignString = (targetKey, ...sourceKeys) => {
    if (typeof character[targetKey] === 'string' && character[targetKey].trim()){
      sourceKeys.forEach((key) => {
        if (key in normalized) delete normalized[key];
      });
      return;
    }
    const candidates = sourceKeys.map((key) => normalized[key]);
    candidates.push(character[targetKey]);
    const value = pickString(...candidates);
    if (value){
      character[targetKey] = value;
    }
    sourceKeys.forEach((key) => {
      if (key in normalized) delete normalized[key];
    });
  };
  const assignNumber = (targetKey, ...sourceKeys) => {
    if (Number.isFinite(character[targetKey])){
      sourceKeys.forEach((key) => {
        if (key in normalized) delete normalized[key];
      });
      return;
    }
    for (const key of sourceKeys){
      if (!(key in normalized)) continue;
      const candidate = asNumber(normalized[key]);
      if (candidate !== null){
        character[targetKey] = candidate;
        break;
      }
    }
    sourceKeys.forEach((key) => {
      if (key in normalized) delete normalized[key];
    });
  };
  assignString('id', 'id', 'character_id');
  assignString('name', 'name');
  assignString('callsign', 'callsign');
  assignString('rank', 'rank');
  assignNumber('lvl', 'lvl', 'level');
  assignNumber('xp', 'xp');
  assignNumber('stress', 'stress');
  assignNumber('psi_heat', 'psi_heat');
  assignNumber('psi_heat_max', 'psi_heat_max', 'psi_heat_cap');
  if (typeof character.self_reflection !== 'boolean' && 'self_reflection' in normalized){
    character.self_reflection = !!normalized.self_reflection;
    delete normalized.self_reflection;
  }
  const ensurePlainObject = (value) => (
    value && typeof value === 'object' && !Array.isArray(value)
      ? value
      : {}
  );
  const cooldownIsObject = character.cooldowns
    && typeof character.cooldowns === 'object'
    && !Array.isArray(character.cooldowns);
  if (!cooldownIsObject){
    character.cooldowns = ensurePlainObject(normalized.cooldowns);
    const normalizedCooldowns = character.cooldowns
      && typeof character.cooldowns === 'object'
      && !Array.isArray(character.cooldowns);
    if (!normalizedCooldowns){
      character.cooldowns = {};
    }
  } else if (
    normalized.cooldowns
    && typeof normalized.cooldowns === 'object'
    && !Array.isArray(normalized.cooldowns)
  ){
    const source = normalized.cooldowns;
    for (const [key, value] of Object.entries(source)){
      if (!(key in character.cooldowns)){
        character.cooldowns[key] = value;
      }
    }
  }
  if ('cooldowns' in normalized){
    delete normalized.cooldowns;
  }
  const attributes = ensurePlainObject(character.attributes);
  const assignAttributeNumber = (targetKey, ...sourceKeys) => {
    if (Number.isFinite(attributes[targetKey])){
      sourceKeys.forEach((key) => {
        if (key in normalized) delete normalized[key];
      });
      return;
    }
    for (const key of sourceKeys){
      if (!(key in normalized)) continue;
      const candidate = asNumber(normalized[key]);
      if (candidate !== null){
        attributes[targetKey] = candidate;
        break;
      }
    }
    sourceKeys.forEach((key) => {
      if (key in normalized) delete normalized[key];
    });
  };
  if (
    normalized.attributes
    && typeof normalized.attributes === 'object'
    && !Array.isArray(normalized.attributes)
  ){
    for (const [key, value] of Object.entries(normalized.attributes)){
      if (!(key in attributes)){
        attributes[key] = value;
      }
    }
    delete normalized.attributes;
  }
  assignAttributeNumber('SYS_max', 'sys', 'sys_max');
  assignAttributeNumber('SYS_installed', 'sys_installed');
  assignAttributeNumber('SYS_runtime', 'sys_runtime');
  assignAttributeNumber('SYS_used', 'sys_used');
  if (
    character.attributes
    && typeof character.attributes === 'object'
    && !Array.isArray(character.attributes)
  ){
    for (const [key, value] of Object.entries(character.attributes)){
      if (!(key in attributes)){
        attributes[key] = value;
      }
    }
  }
  character.attributes = attributes;
  const normalizedModes = normalize_modes_list(character.modes || normalized.modes);
  character.modes = normalizedModes;
  if ('modes' in normalized){
    delete normalized.modes;
  }
  const uiRaw = ensureObject(normalized.ui);
  const accessibility = ensureObject(normalized.accessibility);
  const legacyContrast = pickString(
    uiRaw.contrast,
    accessibility.contrast,
    normalized.contrast,
    normalized.ui_contrast
  );
  if (legacyContrast){
    uiRaw.contrast = legacyContrast;
  }
  const legacyBadges = pickString(
    uiRaw.badge_density,
    accessibility.badge_density,
    accessibility.badges,
    normalized.badge_density,
    normalized.badges,
    normalized.ui_badges
  );
  if (legacyBadges){
    uiRaw.badge_density = legacyBadges;
  }
  const legacyPace = pickString(
    uiRaw.output_pace,
    accessibility.output_pace,
    accessibility.pace,
    normalized.output_pace,
    normalized.pace,
    normalized.ui_pace
  );
  if (legacyPace){
    uiRaw.output_pace = legacyPace;
  }
  normalized.ui = prepare_save_ui(uiRaw || {});
  const suggestFromModes = normalizedModes.includes('suggest');
  const suggestFromUi = !!normalized.ui.suggest_mode;
  const suggestEnabled = suggestFromModes || suggestFromUi;
  normalized.ui.suggest_mode = suggestEnabled;
  if (suggestEnabled && !suggestFromModes){
    character.modes = normalize_modes_list([...normalizedModes, 'suggest']);
  }
  if (!suggestEnabled && suggestFromModes){
    character.modes = normalize_modes_list(normalizedModes.filter((entry) => entry !== 'suggest'));
  }
  [
    'contrast',
    'badge_density',
    'output_pace',
    'ui_contrast',
    'ui_badges',
    'ui_pace',
    'badges',
    'pace'
  ].forEach((key) => { if (key in normalized) delete normalized[key]; });
  if ('accessibility' in normalized){
    delete normalized.accessibility;
  }
  normalized.campaign = ensureObject(normalized.campaign);
  const campaign = normalized.campaign;
  const riftSeeds = Array.isArray(campaign.rift_seeds)
    ? campaign.rift_seeds
    : Array.isArray(normalized.rift_seeds)
      ? normalized.rift_seeds
      : [];
  campaign.rift_seeds = normalize_rift_seed_list(riftSeeds);
  if ('rift_seeds' in normalized){
    delete normalized.rift_seeds;
  }
  return normalized;
}

function load_deep(raw){
  const source = typeof raw === 'string' ? JSON.parse(raw) : clone_plain_object(raw);
  const hostHasState =
    (state?.character && Object.keys(state.character).length > 0)
    || (state?.campaign && Object.keys(state.campaign).length > 0)
    || (state?.party && Array.isArray(state.party.characters) && state.party.characters.length > 0);
  const hostCampaign = hostHasState && state?.campaign ? clone_plain_object(state.campaign) : null;
  const hostUi = hostHasState && state?.ui ? prepare_save_ui(state.ui) : null;
  const hostEconomy = hostHasState && state?.economy ? prepare_save_economy(state.economy) : null;
  const personalSaves = hostHasState && state?.personal_saves
    ? clone_plain_object(state.personal_saves)
    : {};
  const normalized = normalize_save_v6(source);
  const migrated = migrate_save(normalized);
  migrated.zr_version = migrated.zr_version || migrated.ZR_VERSION || ZR_VERSION;
  validate_save_schema(migrated);
  // Die persönliche, migrierte Gastbasis wird vor allen Session-Anker-
  // Überschreibungen gesichert. Nur die anschließende Laufzeitansicht folgt A.
  const incomingPersonalBase = clone_plain_object(migrated);
  const runtimeSemver = majorMinor(ZR_VERSION);
  const saveSemver = majorMinor(migrated.zr_version);
  if (saveSemver && saveSemver !== runtimeSemver){
    throw new Error(
      `Kodex-Archiv: Datensatz v${saveSemver} nicht kompatibel mit v${runtimeSemver}. ` +
        'Bitte HQ-Migration veranlassen.'
    );
  }
  migrated.logs ||= {};
  migrated.logs.flags ||= {};
  let mergeConflicts = Array.isArray(migrated.logs.flags.merge_conflicts)
    ? sanitize_merge_conflicts(migrated.logs.flags.merge_conflicts)
    : [];
  const initialConflictCount = mergeConflicts.length;
  let mergeConflictsChanged = false;
  const noteConflict = (payload) => {
    const before = mergeConflicts.length;
    mergeConflicts = push_merge_conflict(mergeConflicts, payload);
    if (mergeConflicts.length > before){
      mergeConflictsChanged = true;
    }
  };
  const incomingLocation = typeof normalized.location === 'string'
    ? normalized.location
    : migrated.location;
  if (incomingLocation && incomingLocation !== 'HQ'){
    noteConflict({
      field: 'location_bridge',
      source: incomingLocation,
      target: 'HQ',
      mode: 'load',
      note: 'HQ-only: Standort zurückgesetzt'
    });
  }
  const arenaSource = migrated.arena && typeof migrated.arena === 'object' ? migrated.arena : {};
  const arenaActive =
    !!arenaSource.active
    || (arenaSource.phase && arenaSource.phase !== 'idle' && arenaSource.phase !== 'completed');
  const arenaConflictLogged = arenaActive;
  if (arenaActive){
    noteConflict({
      field: 'arena_resume',
      source: arenaSource.phase || 'active',
      target: 'reset:completed',
      mode: 'load',
      note: 'Arena-Status verworfen (HQ-Save)'
    });
  }
  if (hostCampaign && migrated.campaign){
    const guestId = incomingPersonalBase.character?.id;
    if (guestId) personalSaves[guestId] = incomingPersonalBase;
    const phaseKeys = [
      'mission',
      'mission_in_episode',
      'episode',
      'scene'
    ];
    phaseKeys.forEach((key) => {
      const hostValue = hostCampaign[key];
      const incomingValue = migrated.campaign[key];
      if (
        hostValue !== undefined
        && hostValue !== null
        && incomingValue !== undefined
        && incomingValue !== null
        && hostValue !== incomingValue
      ){
        noteConflict({
          field: 'phase_bridge',
          source: incomingValue,
          target: hostValue,
          mode: 'merge',
          note: `Session-Anker-Kampagnenzähler behalten (${key})`
        });
        migrated.campaign[key] = hostValue;
      }
    });
    const modeKeys = ['mode', 'seed_source'];
    modeKeys.forEach((key) => {
      const hostValue = hostCampaign[key];
      const incomingValue = migrated.campaign[key];
      if (
        hostValue !== undefined
        && hostValue !== null
        && incomingValue !== undefined
        && incomingValue !== null
        && hostValue !== incomingValue
      ){
        noteConflict({
          field: 'campaign_mode',
          source: incomingValue,
          target: hostValue,
          mode: 'merge',
          note: `Session-Anker-Kampagnenmodus behalten (${key})`
        });
        migrated.campaign[key] = hostValue;
      }
    });
    const hostSeeds = normalize_rift_seed_list(hostCampaign.rift_seeds || []);
    // Persönliche Rift-Bestände werden beim Gruppenimport nie vereinigt. Der
    // zuerst geladene Save bleibt Leader und damit einzige aktive Seed-Quelle.
    migrated.campaign.rift_seeds = hostSeeds;
  }
  const incomingEconomy = prepare_save_economy(migrated.economy);
  if (hostEconomy){
    const hostCu = resolve_primary_currency(hostEconomy);
    const incomingCu = resolve_primary_currency(incomingEconomy);
    if (Number.isFinite(hostCu) && Number.isFinite(incomingCu) && hostCu !== incomingCu){
      noteConflict({
        field: 'wallet',
        source: incomingCu,
        target: hostCu,
        mode: 'merge',
        note: 'HQ-Pool (economy.cu): Session-Anker-Vorrang'
      });
    }
    incomingEconomy.cu = hostCu;
    incomingEconomy.credits = hostCu;
    incomingEconomy.wallets = merge_wallet_sets(hostEconomy.wallets, incomingEconomy.wallets, noteConflict);
  }
  migrated.economy = incomingEconomy;
  const incomingUi = prepare_save_ui(migrated.ui);
  const uiSessionAnchorOverrides = [];
  if (hostUi){
    const uiKeys = ['gm_style', 'contrast', 'badge_density', 'output_pace'];
    uiKeys.forEach((key) => {
      const hostValue = hostUi[key];
      const incomingValue = incomingUi[key];
      const differs = hostValue !== undefined
        && incomingValue !== undefined
        && hostValue !== incomingValue;
      if (!differs) return;
      incomingUi[key] = hostValue;
      uiSessionAnchorOverrides.push({
        key,
        host: hostValue,
        incoming: incomingValue
      });
    });
  }
  migrated.ui = incomingUi;
  migrated.location = 'HQ';
  migrated.logs.flags.merge_conflicts = mergeConflicts;
  const chronoUnlock = Number.isFinite(migrated.logs.flags.chronopolis_unlock_level)
    ? Math.max(1, Math.floor(migrated.logs.flags.chronopolis_unlock_level))
    : CHRONOPOLIS_UNLOCK_LEVEL;
  migrated.logs.flags.chronopolis_unlock_level = chronoUnlock;
  if (!migrated.logs.flags.chronopolis_unlocked){
    const charLevel = Number.isFinite(migrated.character?.lvl)
      ? migrated.character.lvl
      : Number(migrated.character?.level) || 1;
    migrated.logs.flags.chronopolis_unlocked = charLevel >= chronoUnlock;
  }
  const qaFlags = normalize_qa_flags(migrated.logs.flags);
  migrated.logs.flags.qa_mode = qaFlags.qa_mode;
  migrated.logs.flags.qa_addressing = qaFlags.qa_addressing;
  migrated.logs.flags.qa_player_count = qaFlags.qa_player_count;
  migrated.logs.flags.qa_dispatch_seen = qaFlags.qa_dispatch_seen;
  migrated.logs.flags.qa_debrief = qaFlags.qa_debrief;
  migrated.logs.flags.dispatch_syntax_hint_seen = !!migrated.logs.flags.dispatch_syntax_hint_seen;
  if (Array.isArray(migrated.logs.offline)){
    migrated.logs.offline = sanitize_offline_entries(migrated.logs.offline);
  } else {
    migrated.logs.offline = [];
  }
  if (Array.isArray(migrated.logs.foreshadow)){
    const deduped = [];
    const byToken = new Map();
    for (const entry of migrated.logs.foreshadow){
      if (!entry || typeof entry !== 'object' || typeof entry.token !== 'string') continue;
      const rawToken = entry.token.trim();
      if (!rawToken) continue;
      const token = rawToken.toLowerCase();
      const tag = typeof entry.tag === 'string' && entry.tag.trim()
        ? entry.tag.trim()
        : 'Foreshadow';
      const message = typeof entry.message === 'string' ? entry.message.trim() : '';
      const sceneIndex = Number(entry.scene);
      const scene = Number.isFinite(sceneIndex) ? sceneIndex : null;
      const firstSeen = typeof entry.first_seen === 'string' ? entry.first_seen : null;
      const lastSeen = typeof entry.last_seen === 'string' ? entry.last_seen : null;
      if (byToken.has(token)){
        const existing = byToken.get(token);
        if (!existing.message && message){
          existing.message = message;
        }
        if (!existing.tag && tag){
          existing.tag = tag;
        }
        if (!Number.isFinite(existing.scene) && Number.isFinite(scene)){
          existing.scene = scene;
        }
        if (!existing.last_seen && lastSeen){
          existing.last_seen = lastSeen;
        }
        continue;
      }
      const record = {
        token,
        tag,
        message,
        scene,
        first_seen: firstSeen,
        last_seen: lastSeen || firstSeen
      };
      deduped.push(record);
      byToken.set(token, record);
    }
    migrated.logs.foreshadow = deduped;
  } else {
    migrated.logs.foreshadow = [];
  }
  if (!migrated.logs.flags || typeof migrated.logs.flags !== 'object'){
    migrated.logs.flags = {};
  }
  if (!migrated.logs.flags.runtime_version){
    migrated.logs.flags.runtime_version = migrated.zr_version || ZR_VERSION;
  }
  migrated.arc_dashboard = prepare_save_arc_dashboard(migrated.arc_dashboard);
  if (typeof migrated.logs.flags.compliance_shown_today !== 'boolean'){
    const fallback = !!migrated.campaign?.compliance_shown_today;
    migrated.logs.flags.compliance_shown_today = fallback;
  }
  if (typeof migrated.logs.flags.chronopolis_warn_seen !== 'boolean'){
    migrated.logs.flags.chronopolis_warn_seen = false;
  } else {
    migrated.logs.flags.chronopolis_warn_seen = !!migrated.logs.flags.chronopolis_warn_seen;
  }
  const offlineLastSceneRaw = migrated.logs.flags.offline_help_last_scene;
  const migratedOfflineLastScene = typeof offlineLastSceneRaw === 'string'
    ? offlineLastSceneRaw.trim()
    : null;
  const offlineLastRaw = migrated.logs.flags.offline_help_last;
  const migratedOfflineLast = typeof offlineLastRaw === 'string'
    ? offlineLastRaw.trim()
    : null;
  migrated.logs.flags.offline_help_last_scene =
    migratedOfflineLastScene || migratedOfflineLast || null;
  migrated.logs.flags.offline_help_last = migrated.logs.flags.offline_help_last_scene;
  const migratedOfflineCount = Number(migrated.logs.flags.offline_help_count);
  const hasOfflineCount = Number.isFinite(migratedOfflineCount) && migratedOfflineCount > 0;
  migrated.logs.flags.offline_help_count = hasOfflineCount
    ? Math.floor(migratedOfflineCount)
    : 0;
  if (
    migrated.campaign &&
    typeof migrated.campaign === 'object' &&
    typeof migrated.campaign.compliance_shown_today !== 'boolean'
  ){
    migrated.campaign.compliance_shown_today = !!migrated.logs.flags.compliance_shown_today;
  }
  migrated.location = 'HQ';
  hydrate_state(migrated);
  state.personal_saves = personalSaves;
  ensure_economy();
  // Legacy-Topf-Faltung passiert bereits in migrate_save (Daten-Ebene, vor
  // prepare_save_economy). Hier nur noch der normale Wallet-Sync via ensure_economy.
  ensure_rift_seeds();
  const pxResetNote = apply_px_reset_if_ready('load');
  const arenaReset = reset_arena_after_load();
  initialize_wallets_from_roster();
  ensure_runtime_flags().skip_entry_choice = true;
  ensure_campaign();
  state.campaign.entry_choice_skipped = true;
  ensure_ui();
  state.ui.intro_seen = true;
  sync_suggest_preferences();
  ensure_atmosphere_contract();
  reset_hud_usage();
  show_compliance_once();
  sync_foreshadow_progress();
  chronopolis_unlock_if_ready('load');
  const hud = scene_overlay();
  if (hud){
    writeLine(hud);
  }
  if (pxResetNote){
    writeLine(pxResetNote);
  }
  if (arenaReset.wasActive){
    writeLine('Arena-Zustand auf HQ zurückgesetzt.');
    if (arenaReset.resume_token){
      writeLine('Arena-Resume-Token gesichert: Serie kann aus dem HQ fortgesetzt werden.');
    }
  }
  if (arenaConflictLogged){
    hud_toast('Merge-Konflikt: Arena-Status verworfen', 'HUD');
  }
  const conflictCount = mergeConflicts.length;
  const conflictsAdded = Math.max(0, conflictCount - initialConflictCount);
  const conflictFields = mergeConflicts.map((entry) => entry.field).filter(Boolean);
  if (
    mergeConflictsChanged
    || conflictCount !== initialConflictCount
    || conflictCount > 0
    || arenaConflictLogged
  ){
    record_trace('merge_conflicts', {
      channel: 'LOAD',
      note: arenaReset.wasActive ? 'Session-Anker-Vorrang + Arena-Reset' : 'Session-Anker-Vorrang beim Merge',
      arena: {
        phase: state.arena?.phase || null,
        queue_state: state.arena?.queue_state || null,
        zone: state.arena?.zone || null,
        reset: arenaReset.wasActive || false,
        resume_token: !!arenaReset.resume_token
      },
      merge_conflicts: conflictCount,
      conflicts_added: conflictsAdded,
      conflict_fields: conflictFields
    });
  }
  if (uiSessionAnchorOverrides.length){
    record_trace('ui_session_anchor_override', {
      channel: 'LOAD',
      keys: uiSessionAnchorOverrides.map((entry) => entry.key),
      overrides: uiSessionAnchorOverrides
    });
  }
  return { status: 'ok', state, hud };
}

function apply_qa_dispatch_meta(addressing, playerCount){
  ensure_logs();
  const flags = state.logs.flags;
  if (!flags.qa_mode) return;
  const normalized = normalize_qa_flags(flags);
  const addressingToken = typeof addressing === 'string'
    ? addressing.trim().toLowerCase()
    : null;
  if (addressingToken){
    normalized.qa_addressing = addressingToken;
  }
  const count = asNumber(playerCount);
  if (Number.isFinite(count) && count > 0){
    normalized.qa_player_count = Math.max(1, Math.floor(count));
  }
  normalized.qa_dispatch_seen = true;
  state.logs.flags = { ...state.logs.flags, ...normalized };
}

function startSolo(mode='klassisch'){
  ensure_ui();
  ensure_campaign();
  const normalizedSeed = campaign_mode();
  state.start = { type: 'solo', mode, seed_mode: normalizedSeed };
  state.location = 'HQ';
  state.campaign.team_size = 1;
  state.character = {
    id: 'CHR-NEW',
    stress: 0,
    psi_heat: 0,
    self_reflection: true,
    cooldowns: {},
    attributes: { SYS_max: 1, SYS_used: 1 },
    modes: DEFAULT_MODES.slice()
  };
  ensure_logs();
  set_self_reflection(true, { silent: true, reason: 'start_solo' });
  const flags = state.logs.flags;
  flags.compliance_shown_today = false;
  flags.chronopolis_warn_seen = false;
  flags.self_reflection_auto_reset_at = null;
  flags.self_reflection_auto_reset_reason = null;
  flags.foreshadow_gate_progress = 0;
  flags.foreshadow_gate_snapshot = 0;
  flags.foreshadow_gate_expected = false;
  flags.qa_dispatch_seen = false;
  flags.qa_player_count = null;
  flags.qa_addressing = null;
  flags.qa_debrief = false;
  state.campaign.compliance_shown_today = false;
  state.campaign.mode = normalizedSeed;
  state.campaign.seed_source = normalizedSeed;
  ensure_runtime_flags().skip_entry_choice = false;
  ensure_atmosphere_contract();
  sync_compliance_flags();
  play_hq_intro(false, mode);
  apply_qa_dispatch_meta('du', state.campaign.team_size);
  return ['preserve', 'mixed'].includes(normalizedSeed)
    ? `solo-${mode}`
    : `solo-${normalizedSeed}-${mode}`;
}

function setupNpcTeam(size=0){
  const numeric = Number.isFinite(size) ? size : parseInt(size, 10);
  const npcCount = Number.isFinite(numeric)
    ? Math.min(4, Math.max(0, Math.floor(numeric)))
    : 0;
  const total = clamp_team_size(npcCount + 1, { allowZero: false });
  state.team = {
    size: total,
    members: Array.from({ length: npcCount }, (_, index) => ({ id: `NPC-${index + 1}` }))
  };
  if (state.campaign && typeof state.campaign === 'object'){
    state.campaign.team_size = total;
  }
  initialize_wallets_from_roster();
  record_npc_autoradio(npcCount, state.campaign?.mode || 'mixed');
  apply_qa_dispatch_meta('du', total);
}

function startGroup(mode='klassisch'){
  ensure_ui();
  ensure_campaign();
  const normalizedSeed = campaign_mode();
  state.start = { type: 'gruppe', mode, seed_mode: normalizedSeed };
  state.location = 'HQ';
  state.campaign.team_size = 5;
  state.team = { size: 5 };
  ensure_logs();
  set_self_reflection(true, { silent: true, reason: 'start_group' });
  const flags = state.logs.flags;
  flags.compliance_shown_today = false;
  flags.chronopolis_warn_seen = false;
  flags.self_reflection_auto_reset_at = null;
  flags.self_reflection_auto_reset_reason = null;
  flags.foreshadow_gate_progress = 0;
  flags.foreshadow_gate_snapshot = 0;
  flags.foreshadow_gate_expected = false;
  flags.qa_dispatch_seen = false;
  flags.qa_player_count = null;
  flags.qa_addressing = null;
  flags.qa_debrief = false;
  state.campaign.compliance_shown_today = false;
  state.campaign.mode = normalizedSeed;
  state.campaign.seed_source = normalizedSeed;
  ensure_runtime_flags().skip_entry_choice = false;
  ensure_atmosphere_contract();
  sync_compliance_flags();
  initialize_wallets_from_roster();
  play_hq_intro(false, mode);
  apply_qa_dispatch_meta('ihr', state.campaign.team_size);
  return ['preserve', 'mixed'].includes(normalizedSeed)
    ? `gruppe-${mode}`
    : `gruppe-${normalizedSeed}-${mode}`;
}

function set_campaign_mode_command(raw){
  const normalized = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  const mode = normalized === 'mix' ? 'mixed' : normalized;
  if (!['preserve', 'trigger', 'mixed'].includes(mode)){
    return 'Kampagnenmodus setzen: `!kampagnenmodus mixed|preserve|trigger`.';
  }
  ensure_campaign();
  state.campaign.mode = mode;
  state.campaign.seed_source = mode;
  return `Kampagnenmodus gesetzt: ${mode.toUpperCase()} (persistiert im HQ-Save).`;
}

function snapshot_rift_modifiers(){
  const missionType = resolve_mission_type();
  if (!['core', 'rift'].includes(missionType) || state.arena?.active) return null;
  const n = ensure_rift_seeds().filter((seed) => seed.status === 'open').length;
  const snapshot = { open_rifts: n, sg_bonus: Math.min(3, n), cu_multi: Math.min(1.6, 1 + 0.2 * n) };
  ensure_mission().rift_mods = snapshot;
  record_trace('rift_mods_snapshot', { channel: 'RIFT', ...snapshot });
  return snapshot;
}

function launch_mission(type = 'core'){
  state.phase = 'transfer';
  ensure_campaign();
  state.campaign.type = type === 'rift' ? 'rift' : 'core';
  state.campaign.phase = state.campaign.type;
  snapshot_rift_modifiers();
  StartMission();
  return 'mission-launched';
}

function launch_rift(seedId = null){
  const check = can_launch_rift(seedId);
  if (!check.ok){
    throw new Error(check.reason);
  }
  const seed = check.seed;
  ensure_campaign();
  state.campaign.type = 'rift';
  state.campaign.phase = 'rift';
  state.phase = 'transfer';
  state.campaign.seed_source = 'rift';
  state.campaign.active_seed_id = seed?.id ?? null;
  state.campaign.active_seed_label = seed?.label ?? null;
  if (seed?.seed_tier){
    state.campaign.active_seed_tier = seed.seed_tier;
  }
  if (seed?.hook){
    state.campaign.active_seed_hook = seed.hook;
  } else if ('active_seed_hook' in state.campaign){
    delete state.campaign.active_seed_hook;
  }
  state.campaign.active_seed_epoch = seed?.epoch ?? null;
  record_trace('rift_launch', {
    channel: 'RIFT',
    hud: seed?.label ? `Rift ${seed.id}: ${seed.label}` : null,
    seed: {
      id: seed?.id || null,
      label: seed?.label || null,
      tier: seed?.seed_tier || null,
      status: seed?.status || 'open'
    }
  });
  return launch_mission('rift');
}

function resolve_rifts(ids, ownerId = null){
  const location = typeof state.location === 'string' ? state.location.trim().toUpperCase() : '';
  if (location !== 'HQ' || state.arena?.active || ['briefing', 'debrief', 'exfil', 'transfer', 'rift', 'core'].includes(state.phase)){
    throw new Error('Rift-Abgabe nur im freien HQ erlaubt.');
  }
  const owner = ownerId || state.character?.id;
  const ownerCampaign = owner === state.character?.id
    ? state.campaign
    : state.personal_saves?.[owner]?.campaign;
  if (!ownerCampaign) throw new Error('Unbekannter persönlicher Besitzer.');
  const wanted = new Set((Array.isArray(ids) ? ids : [ids]).filter(Boolean).map((id) => String(id).toLowerCase()));
  const resolved = [];
  const seeds = normalize_rift_seed_list(ownerCampaign.rift_seeds || []);
  const activeId = owner === state.character?.id ? state.campaign?.active_seed_id : null;
  seeds.forEach((seed) => {
    if (seed.status === 'open' && seed.id !== activeId && wanted.has(seed.id.toLowerCase())){
      seed.status = 'closed';
      resolved.push(seed.id);
    }
  });
  ownerCampaign.rift_seeds = seeds;
  if (resolved.length) record_trace('rift_handoff', { channel: 'RIFT', owner_id: owner, seed_ids: resolved });
  return resolved;
}

function debrief(st){
  let outcome = st || {};
  const snap = state.mission?.rift_mods;
  if (snap && outcome.cu_is_final !== true){
    const baseCu = extractCuReward(outcome);
    if (baseCu !== null) outcome = { ...outcome, cu_reward: Math.round(baseCu * snap.cu_multi), cu_is_final: true };
  }
  const cuReward = extractCuReward(outcome);
  const result = completeMission(outcome);
  const lines = [];
  ensure_logs();
  if (state.logs.flags.qa_mode){
    state.logs.flags.qa_debrief = true;
  }
  state.location = 'HQ';
  reset_psi_heat('hq_transfer', { note: 'Debrief' });
  chronopolis_unlock_if_ready('debrief');
  const pxResetNote = apply_px_reset_if_ready('debrief');
  if (!state.logs.flags.fr_intervention_debrief_logged){
    const logged = log_fr_intervention('debrief', 'Fraktion reagiert im Debrief.');
    state.logs.flags.fr_intervention_debrief_logged = !!logged;
  }
  if (pxResetNote){
    lines.push(pxResetNote);
  }
  lines.push(render_rewards(outcome, result));
  if (cuReward !== null && cuReward > 0){
    const split = apply_wallet_split(outcome, cuReward);
    if (split.lines.length){
      lines.push(...split.lines);
    }
  }
  const tempValue = asNumber(outcome.temp) ?? mission_temp();
  lines.push(render_px_tracker(tempValue));
  lines.push(render_vehicle_window(tempValue, resolve_vehicle_window_context(outcome)));
  const marketTrace = render_market_trace();
  if (marketTrace){
    lines.push(marketTrace);
  }
  const foreshadowSummary = render_foreshadow_report();
  if (foreshadowSummary){
    lines.push(foreshadowSummary);
  }
  const offlineSummary = render_offline_protocol();
  if (offlineSummary){
    lines.push(offlineSummary);
  }
  const aliasSummary = render_alias_trace_summary();
  if (aliasSummary){
    lines.push(aliasSummary);
  }
  const radioSummary = render_squad_radio_summary();
  if (radioSummary){
    lines.push(radioSummary);
  }
  const flagSummary = render_runtime_flags_summary();
  if (flagSummary){
    lines.push(flagSummary);
  }
  if (result.events.length){
    lines.push(result.events.join('\n'));
  }
  return lines.join('\n');
}

const DISPATCHER_STRINGS = Object.freeze({
  start_hint: [
    'Startsyntax: Spiel starten (solo|npc-team [0–4]|gruppe).',
    'Klammern sind Pflicht.'
  ].join(' '),
  npc_team_size_error:
    'NPC-Begleiter: 0–4 (Team gesamt 1–5). Bitte erneut eingeben (z. B. npc-team 3).',
  group_number_error: 'Bei gruppe keine Zahl angeben.'
});
const DISPATCHER_START_SYNTAX_HINT = DISPATCHER_STRINGS.start_hint;
const NPC_TEAM_SIZE_ERROR = DISPATCHER_STRINGS.npc_team_size_error;
const GROUP_NUMBER_ERROR = DISPATCHER_STRINGS.group_number_error;

function normalize_psi_heat_buffer(value){
  if (!value || typeof value !== 'object' || Array.isArray(value)){
    return { scene_index: null, total: 0, triggers: [] };
  }
  const sceneIndex = Number(value.scene_index);
  const totalRaw = Number(value.total ?? value.delta ?? value.amount);
  const triggers = Array.isArray(value.triggers)
    ? value.triggers
        .map((entry) => (typeof entry === 'string' ? entry.trim() : ''))
        .filter(Boolean)
    : [];
  const unique = [];
  const seen = new Set();
  for (const trigger of triggers){
    if (seen.has(trigger)) continue;
    seen.add(trigger);
    unique.push(trigger);
    if (unique.length >= 8) break;
  }
  return {
    scene_index: Number.isFinite(sceneIndex) ? Math.max(0, Math.floor(sceneIndex)) : null,
    total: Number.isFinite(totalRaw) && totalRaw > 0 ? Math.max(0, Math.floor(totalRaw)) : 0,
    triggers: unique
  };
}

function record_dispatch_syntax_hint(command){
  ensure_logs();
  const flags = state.logs.flags;
  if (flags.dispatch_syntax_hint_seen){
    return;
  }
  flags.dispatch_syntax_hint_seen = true;
  const trimmed = typeof command === 'string' ? command.trim() : '';
  const commandExcerpt = trimmed ? trimmed.slice(0, 160) : null;
  record_trace('dispatch_hint', {
    channel: 'dispatcher',
    reason: 'start_syntax',
    command: commandExcerpt
  });
}

function on_command(command){
    let cmd = command.toLowerCase().trim();
    if (cmd.startsWith('!load ')){
      const json = command.slice(6).trim();
      return load_deep(json);
    }
    if (cmd === '!load' || cmd === 'spiel laden' || cmd === 'spielstand laden'){
      return 'Kodex: Poste Speicherstand als JSON.';
    }
    if (cmd === '!suspend'){
      try {
        return suspend_snapshot();
      } catch (err){
        return err.message;
      }
    }
    if (cmd === '!resume'){
      try {
        return resume_snapshot();
      } catch (err){
        return err.message;
      }
    }
    if (cmd.startsWith('!arena')){
      try {
        return handleArenaCommand(cmd);
      } catch (err){
        return err.message;
      }
    }
    if (cmd.startsWith('!uebergabe') || cmd.startsWith('!übergabe')){
      // CU-Uebergabe Wallet->Wallet: !uebergabe <von> <an> <betrag>
      // (IDs case-sensitiv aus dem Originalbefehl, nicht aus cmd).
      const parts = command.trim().split(/\s+/);
      if (parts.length < 4){
        return 'Kodex: Syntax `!uebergabe <von-id> <an-id> <betrag>` '
          + '(CU-Uebergabe zwischen zwei Wallets, in der HQ-Phase).';
      }
      try {
        const res = transfer_cu(parts[1], parts[2], parts[3]);
        return `Kodex: CU-Uebergabe verbucht. ${res.from} -> ${res.to}: ${res.amount} CU. `
          + `Gruppenkasse: ${res.treasury} CU.`;
      } catch (err){
        return `Kodex: ${err.message}`;
      }
    }
    const missingStartBrackets = cmd.startsWith('spiel starten')
      && (!cmd.includes('(') || !cmd.includes(')'));
    if (missingStartBrackets){
      record_dispatch_syntax_hint(command);
      return DISPATCHER_START_SYNTAX_HINT;
    }
    let m;
    if ((m = cmd.match(/^spiel starten\s*\(npc-team\s+([0-9]+)/))){
      const size = parseInt(m[1], 10);
      if (Number.isFinite(size) && size > 4){
        return NPC_TEAM_SIZE_ERROR;
      }
    }
    if (cmd.match(/^spiel starten\s*\(gruppe\s+\d/)){
      return GROUP_NUMBER_ERROR;
    }
    if ((m = cmd.match(/^spiel starten\s*\(solo([^)]*)\)$/))){
      const options = m[1] ? m[1].trim().split(/\s+/).filter(Boolean) : [];
      // Fast-Lane wurde entfernt (refactor/remove-fast-lane, 2026-05-28):
      // Trigger `schnell`/`fast` werden still auf `klassisch` gemappt, damit
      // Bestands-Skripte und Tester nicht crashen. Es gibt nur noch einen
      // Onboarding-Pfad.
      let mode = 'klassisch';
      let legacySeed = null;
      options.forEach((token) => {
        if (token === 'trigger' || token === 'preserve') legacySeed = token;
        // `schnell`, `fast`, `klassisch`, `classic` werden alle zu `klassisch`.
      });
      if (legacySeed){
        return [
          'Startsyntax aktualisiert: Kampagnenmodus im HQ setzen',
          '(z. B. `!kampagnenmodus trigger`).',
          'Start-Klammern brauchen jetzt nur noch `klassisch` (oder leer).'
        ].join(' ');
      }
      return startSolo(mode);
    }
    if ((m = cmd.match(/^spiel starten\s*\(npc-team([^)]*)\)$/))){
      const options = m[1] ? m[1].trim().split(/\s+/).filter(Boolean) : [];
      let size = 0;
      // Fast-Lane entfernt: `schnell`/`fast` werden still zu `klassisch`.
      let mode = 'klassisch';
      let legacySeed = null;
      options.forEach((token) => {
        if (/^[0-9]+$/.test(token)){
          const parsed = parseInt(token, 10);
          if (Number.isFinite(parsed)){
            size = parsed;
          }
        } else if (token === 'trigger' || token === 'preserve'){
          legacySeed = token;
        }
        // `schnell`, `fast`, `klassisch`, `classic` werden alle zu `klassisch`.
      });
      if (legacySeed){
        return [
          'Kampagnenmodus wird nicht mehr im Startbefehl gesetzt.',
          'Nutze `!kampagnenmodus mixed|preserve|trigger` im HQ und wiederhole den Start',
          'mit `klassisch` (oder leer).'
        ].join(' ');
      }
      if (size > 4){
        return NPC_TEAM_SIZE_ERROR;
      }
      startSolo(mode);
      setupNpcTeam(size);
      state.start.type = 'npc-team';
      state.start.seed_mode = campaign_mode();
      return `npc-team-${mode}`;
    }
    if ((m = cmd.match(/^spiel starten\s*\(gruppe([^)]*)\)$/))){
      const options = m[1] ? m[1].trim().split(/\s+/).filter(Boolean) : [];
      // Fast-Lane entfernt: `schnell`/`fast` werden still zu `klassisch`.
      let mode = 'klassisch';
      let legacySeed = null;
      options.forEach((token) => {
        if (token === 'trigger' || token === 'preserve') legacySeed = token;
        // `schnell`, `fast`, `klassisch`, `classic` werden alle zu `klassisch`.
      });
      if (legacySeed){
        return 'Kampagnenmodus separat setzen: `!kampagnenmodus mixed|preserve|trigger`. ' +
          'Start-Klammern brauchen jetzt nur noch `klassisch` (oder leer).';
      }
      return startGroup(mode);
    }
    if (cmd.startsWith('spiel starten')){
      record_dispatch_syntax_hint(command);
      return DISPATCHER_START_SYNTAX_HINT;
    }
    if (
      cmd === '!kampagnenmodus'
      || cmd.startsWith('!kampagnenmodus ')
      || cmd === '!campaign-mode'
    ){
      const tokens = command.trim().split(/\s+/);
      const choice = tokens[1];
      return set_campaign_mode_command(choice);
    }
    if (cmd === '!helper delay'){
      return helper_delay_text();
    }
    if (cmd === '!helper comms'){
      return helper_comms_text();
    }
    if (cmd === '!helper boss'){
      return helper_boss();
    }
    if (cmd === '!help start' || cmd === '/help start'){
        return [
          'Startbefehle:',
          '- Vor jedem Einsatz: !radio clear und !alias clear ausführen, '
            + 'damit Funk- und Alias-Logs frisch sind.',
          '- Spiel starten (solo [klassisch])',
          '- Spiel starten (npc-team [0–4] [klassisch])',
          '- Spiel starten (gruppe [klassisch])',
          '  (Legacy-Trigger `schnell`/`fast` werden still auf `klassisch` gemappt.)',
          '- Spiel laden',
          'Kampagnenmodus separat setzen: !kampagnenmodus mixed|preserve|trigger'
            + ' (persistiert im Save).',
          'Klammern sind Pflicht. Rollen-Kurzformen: infil/tech/face/cqb/psi.',
          'SaveGuard: Speichern nur im HQ – HQ-Save gesperrt. '
            + 'Px 5 ⇒ ClusterCreate() (Rift-Seeds nach vollständigem Debrief im nächsten freien HQ-Chat).'
        ].join('\n');
      }
    if (
      cmd === '!offline'
      || cmd === '!help offline'
      || cmd === '/help offline'
      || cmd === 'offline hilfe'
    ){
      return offline_help('command');
    }
    if (
      cmd === '!accessibility'
      || cmd === '!accessibility status'
      || cmd === '/help accessibility'
    ){
      return accessibility_status();
    }
    if (cmd.startsWith('!accessibility ')){
      const parts = cmd.split(/\s+/);
      if (parts.length < 3){
        return 'Syntax: `!accessibility <contrast|badges|pace> <wert>`';
      }
      try {
        return set_accessibility_option(parts[1], parts[2]);
      } catch (err){
        return err.message;
      }
    }
    if (cmd === '!help urban' || cmd === '/help urban'){
        return [
          'Urban Quick-Card:',
          'Deckung: Offen 0 · Teildeckung +1 SG · Volldeckung +2 SG (Peek kostet 1 Aktion).',
          'Mobile Deckung (Schild/Drohne) +1 SG, zerfällt nach 2 Treffern oder 1 Krit.',
          'Verfolgungsjagd: Distanzstufen 0–3. Erfolg +1, Stunt (SG +2) → +2 '
            + 'oder Komplikation für Gegner.',
          'Speed-Delta π = Fahrstufen-Differenz × 2 m pro Szene; '
            + 'Doppel-Fail → Crashbeat & Distanz −2.',
          'HUD-Tags: COVER · PURSUIT · MOVE – Toasts maximal 6 Wörter, haltet sie filmisch.'
        ].join('\n');
      }
    if (cmd === '!help sg' || cmd === '/help sg'){
        return [
          'SG & Exploding Quick-Card:',
          'Attribute 1–10 → W6 · ab 11 W10 · Heldenwürfel ab 14 (1× Reroll).',
          'Exploding: jede 6/10 explodiert einmal; Arena/Boss halbieren Overflow automatisch.',
          'SG-Richtwerte: Leicht 5 · Mittel 8–9 · Schwer 12 · Extrem 15+.',
          'Phasen-Fokus: Aufklärung 8 · Zugriff 12 · Exfiltration 10 – callt eure Ziele laut.',
          'Explosionsketten ansagen: z.B. 6→6→3 = 15, damit das HUD den Peak loggt.'
        ].join('\n');
      }
    if (cmd === 'begin mission'){
      return launch_mission();
    }
    if (cmd === '!gear shop'){
      ensure_campaign();
      const lvl = state.character?.lvl ?? 1;
      const rep = state.campaign?.faction_rep ?? 0;
      const bp = state.campaign?.rift_blueprints ?? [];
      return render_shop_tiers(lvl, rep, bp);
    }
    if (cmd === '!chrono stock'){
      return chronopolisStockReport();
    }
    if (cmd === '!chrono tick'){
      return chronopolisTickStatus();
    }
    if ((m = cmd.match(/^!chrono\s+tick\s+(off|0|[1-9]\d*)$/))){
      const token = m[1];
      const value = token === 'off' ? 0 : parseInt(token, 10);
      return chronopolisSetTickModulo(value);
    }
    if (cmd === '!chrono reset'){
      chronopolis_reset('manual');
      state.campaign.chronopolis_missions_since_reset = 0;
      return 'Chronopolis-Reset durchgeführt. Tagesangebot wird bei nächstem Abruf neu geladen.';
    }
    if (cmd === '!chronopolis ack' || cmd === '!chronopolis warn ack'){
      return acknowledge_chronopolis_warning();
    }
    if (cmd === '!alias' || cmd.startsWith('!alias ')){
      return handleAliasCommand(command.trim());
    }
    if (cmd === '!radio' || cmd.startsWith('!radio ')){
      return handleRadioCommand(command.trim());
    }
    if (cmd === '!dashboard' || cmd === '!dashboard status'){
      return render_arc_dashboard_status();
    }
    if (cmd === '!help dashboard'){
      return [
        'Arc-Dashboard: !dashboard status fasst Seeds, Fraktionsmeldungen',
        'und offene Fragen als Text zusammen.'
      ].join(' ');
    }
    if (cmd === '!px'){
      return render_px_tracker();
    }
  if ((m = cmd.match(/^!exfil\s+arm(?:\s+(.+))?/))){
    return exfil_arm(m[1]);
  }
  if ((m = cmd.match(/^!exfil\s+alt(?:\s+(.+))?/))){
    return exfil_set_alt(m[1]);
  }
  if ((m = cmd.match(/^!exfil\s+(?:tick|rw)\s+(.+)/))){
    const ttl = exfil_tick(m[1]);
    return `RW ${ttl}`;
  }
  if (cmd === '!exfil status'){
    const exfil = ensure_exfil();
    const ttl = ttl_fmt(exfil.ttl_min, exfil.ttl_sec);
    const armed = exfil.armed ? 'armiert' : 'inaktiv';
    const alt = exfil.alt_anchor ? ` · ALT ${exfil.alt_anchor}` : '';
    return `Exfil ${armed} · ANCR ${exfil.anchor || '?'} · RW ${ttl}${alt}`;
  }
  if ((m = cmd.match(/^modus\s+(action|gewalt)(?:\s+(.+))?$/))){
    return m[2] ? set_action_mode(m[2]) : action_mode_status();
  }
  if (cmd === 'modus suggest'){
    const result = set_suggest_mode(true);
    return `${result.status} – Kodex liefert auf Anfrage Vorschläge.`;
  }
  if (cmd === 'modus ask'){
    const result = set_suggest_mode(false);
    return `${result.status} – Kodex wartet auf direkte Fragen.`;
  }
  if (
    cmd === '!sf off'
    || cmd === 'sf off'
    || cmd === 'self reflection off'
    || cmd === 'self-reflection off'
  ){
    const result = set_self_reflection(false, { reason: 'hud_command_sf_off' });
    return `${result.status} – introspektive Sequenzen gesperrt.`;
  }
  if (
    cmd === '!sf on'
    || cmd === 'sf on'
    || cmd === 'self reflection on'
    || cmd === 'self-reflection on'
  ){
    const result = set_self_reflection(true, { reason: 'hud_command_sf_on' });
    return `${result.status} – introspektive Sequenzen freigegeben.`;
  }
  if (cmd === '!sf' || cmd === '!sf status' || cmd === 'sf status'){
    return self_reflection_enabled()
      ? 'SF-ON – introspektive Sequenzen erlaubt.'
      : 'SF-OFF – Fokus bleibt extern.';
  }
  if (cmd === '!tk melee' || cmd === 'tk melee'){
    const remaining = activate_tk_melee_cooldown(1);
    return remaining > 0
      ? `TK🌀 Cooldown ${remaining} Runde aktiv.`
      : 'TK🌀 bereit.';
  }
  if (cmd === '!tk ready' || cmd === 'tk ready'){
    return clear_tk_melee_cooldown()
      ? 'TK🌀 wieder einsatzbereit.'
      : 'TK🌀 war nicht blockiert.';
  }
  if (cmd === 'modus precision'){
    ensure_ui().gm_style = 'precision';
    return 'GM_STYLE → precision (persistiert)';
  }
  if (cmd === 'modus verbose'){
    ensure_ui().gm_style = 'verbose';
    return 'GM_STYLE → verbose (persistiert)';
  }
  if (cmd === '!fr help'){
    return 'FR-Status:\nruhig · beobachter · aktiv';
  }
  if (cmd === '!boss status'){
    return foreshadow_status();
  }
  return '';
}

module.exports = {
  ZR_VERSION,
  DISPATCHER_STRINGS,
  DISPATCHER_START_SYNTAX_HINT,
  state,
  on_command,
  debrief,
  render_shop_tiers,
  render_px_tracker,
  px_tracker,
  StartMission,
  scene_overlay,
  emit_toast,
  hud_toast,
  hud_event,
  completeMission,
  incrementParadoxon,
  ClusterCreate,
  radio_tx,
  radio_rx,
  kodex_link_state,
  require_uplink,
  require_physical_device,
  require_scan_device,
  require_hack_device,
  register_anomaly,
  weirdness_budget_status,
  set_casefile_stage,
  init_casefile_tracker,
  assert_foreshadow,
  ForeshadowHint,
  save_deep,
  migrate_save,
  load_deep,
  record_trace,
  ensure_rift_seeds,
  can_launch_rift,
  snapshot_rift_modifiers,
  resolve_rifts,
  startSolo,
  setupNpcTeam,
  startGroup,
  jam_now,
  launch_mission,
  launch_rift,
  chronopolisStockReport,
  chronopolisTickStatus,
  acknowledge_chronopolis_warning,
  suspend_snapshot,
  resume_snapshot,
  resolveSuspendPath,
  campaign_mode,
  is_pvp,
  phase_strike_tax,
  phase_strike_cost,
  apply_arena_rules,
  apply_wallet_split,
  transfer_cu,
  group_treasury_view,
  build_wallet_roster,
  wallet_lookup,
  initialize_wallets_from_roster,
  getArenaFee,
  arenaResume,
  arenaStart,
  arenaScore,
  arenaExit,
  arenaRegisterResult,
  handleArenaCommand,
  offline_help,
  offline_audit,
  render_offline_protocol,
  log_intervention,
  get_intervention_log,
  set_suggest_mode,
  suggest_mode_enabled,
  set_accessibility_option,
  log_action_contract_guard,
  log_market_purchase,
  log_alias_event,
  log_psi_event,
  reset_psi_heat,
  log_squad_radio,
  render_alias_trace_summary,
  render_squad_radio_summary,
  render_arc_dashboard_status,
  SAVE_REQUIRED_PATHS,
  enforce_required_save_fields
};
