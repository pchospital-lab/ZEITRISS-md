const assert = require('assert');

// Arena-Vertrag-Nachzug (ZR-ALTAIR-ARENA-VERTRAG-NACHZUG-20261128-r1, A3/A4):
// Die vorherige Fixture dieser Datei setzte `rt.state.economy = { credits: 6000 }`
// und erwartete eine Px-Bonus-Meldung bei Arena-Exit - beides stammt aus VOR der
// Wallet-SSOT (`f55e8688`, "hq_pool als gespeicherte Geld-Quelle abschaffen") und
// war bereits VOR diesem Nachzug kaputt (node tools/test_arena.js schlug schon auf
// main @90316eb7 fehl: `!arena start` warf, weil `readArenaCurrency`/`get_wallet_
// record` ein `economy.wallets`-Objekt + Roster erwarten, kein `economy.credits`).
// Arena vergibt laut SSOT ohnehin **kein** Px (gameplay/kampagnenstruktur.md
// §PvP-only Progression) - die alte Px-Erwartung war bereits inhaltlich falsch.
// Diese Datei nutzt jetzt dieselbe Wallet-Fixture wie der bestehende, lauffaehige
// `runPhaseStrikeArenaCheck` in `tools/test_acceptance_followups.js`.
if (typeof global.hud_tag !== 'function'){
  global.hud_tag = () => {};
}

function freshRuntime(){
  delete require.cache[require.resolve('../runtime')];
  return require('../runtime');
}

function freshArenaRuntime({ mode = 'mixed', teamSize = 2, anchorBalance = 50000 } = {}){
  const rt = freshRuntime();
  rt.startGroup('klassisch');
  rt.state.campaign.episode = 2;
  rt.state.campaign.mode = mode;
  rt.state.economy = { wallets: {} };
  rt.state.team = {
    size: teamSize,
    members: teamSize > 1 ? [{ name: 'Beta', lvl: 8 }] : []
  };
  rt.initialize_wallets_from_roster();
  const roster = rt.build_wallet_roster();
  const anchorId = roster.roster[0].id;
  rt.wallet_lookup()[anchorId].balance = anchorBalance;
  return rt;
}

// ── A4: Gebuehr flat 1 % (kein progressives Staffelmodell, kein Doppelpfad) ──

(function testFeeIsFlatOnePercentNoBracketStaffel(){
  const rt = freshRuntime();
  // Kanonischer Fall aus 01_GENERAL-ABNAHME.md: Treasury 6045 -> 250 + 1% = 310,45,
  // gerundet (Math.round, konsistent mit normalize_primary_currency) auf 310.
  // Die alte progressive Staffel (1%/2%/3%) ergab stattdessen 371 - klar falsch.
  assert.strictEqual(rt.getArenaFee(6045), 310, 'getArenaFee(6045) muss die flache 1%-Regel liefern (310), nicht die alte Staffel (371)');
  assert.strictEqual(rt.getArenaFee(0), 250, 'Basisgebuehr ohne Gruppenvermoegen muss 250 bleiben');
  assert.strictEqual(rt.getArenaFee(100000), 1250, '250 + 1% von 100000 = 1250 (kein zweiter, teurerer Bracket)');
})();

(function testFeeChargedExactlyOnceAtStart(){
  const rt = freshArenaRuntime({ anchorBalance: 50000 });
  const roster = rt.build_wallet_roster();
  const anchorId = roster.roster[0].id;
  const balanceBefore = rt.wallet_lookup()[anchorId].balance;
  const expectedFee = rt.getArenaFee(rt.group_treasury_view(rt.state.economy));
  rt.arenaStart({ teamSize: 2 });
  const balanceAfter = rt.wallet_lookup()[anchorId].balance;
  assert.strictEqual(balanceBefore - balanceAfter, expectedFee, 'Gebuehr muss genau einmal und in der erwarteten Hoehe abgezogen werden');
  assert.strictEqual(rt.state.arena.fee, expectedFee, 'arena.fee muss die tatsaechlich gezogene Gebuehr spiegeln');
})();

// ── FEE-2: Rundungsgrenzfaelle, Halbfall ausdruecklich aufwaerts (F1/N1) ──
// Erwartungen hart kodiert (KEIN Vergleich gegen getArenaFee als Testorakel
// fuer sich selbst) - 6050 ist der kanonische Halbfall aus GENERAL-URTEIL.md.

(function testFeeRoundingHalfCaseGoesUp(){
  const rt = freshRuntime();
  assert.strictEqual(rt.getArenaFee(6049), 310, '6049 -> 250+60,49=310,49 -> 310 (abwaerts, kein Halbfall)');
  assert.strictEqual(rt.getArenaFee(6050), 311, '6050 -> 250+60,50=310,50 -> 311 (Halbfall MUSS aufwaerts runden)');
  assert.strictEqual(rt.getArenaFee(6051), 311, '6051 -> 250+60,51=310,51 -> 311 (abwaerts auf naechste Ganzzahl)');
})();

// ── FEE-3: hohe Vermoegen bleiben auf der flachen 1%-Formel (keine Staffel) ──

(function testFeeStaysFlatAtHighTreasury(){
  const rt = freshRuntime();
  assert.strictEqual(rt.getArenaFee(100050), 1251, '100050 -> 250+1000,50=1250,50 -> 1251, keine progressive Staffel');
})();

// ── FEE-4: echter arenaStart mit zwei synthetischen Wallets (Initiator + Team) ──

(function testFeeDeductionAcrossTwoRealWallets(){
  const rt = freshArenaRuntime({ anchorBalance: 5000 });
  const roster = rt.build_wallet_roster();
  const initiatorId = roster.roster[0].id;
  const secondId = roster.roster[1].id;
  rt.wallet_lookup()[secondId].balance = 1050;
  const msg = rt.arenaStart({ teamSize: 2 });
  assert.ok(/311 CU/.test(msg), 'Gebuehr-Meldung muss 311 CU nennen (6050 -> 310,50 -> 311)');
  assert.strictEqual(rt.state.arena.fee, 311, 'arena.fee muss 311 sein (Treasury 5000+1050=6050)');
  assert.strictEqual(rt.wallet_lookup()[initiatorId].balance, 4689, 'Initiator-Wallet muss die volle Gebuehr tragen (5000-311=4689)');
  assert.strictEqual(rt.wallet_lookup()[secondId].balance, 1050, 'Zweites Wallet bleibt unberuehrt (Gebuehr nur aus Initiator-Wallet)');
})();

// ── FEE-5: zweiter Start waehrend aktiver Arena wird abgelehnt, kein Doppelabzug ──

(function testSecondArenaStartWhileActiveIsRejected(){
  const rt = freshArenaRuntime({ anchorBalance: 50000 });
  rt.arenaStart({ teamSize: 2 });
  const roster = rt.build_wallet_roster();
  const anchorId = roster.roster[0].id;
  const balanceAfterFirstStart = rt.wallet_lookup()[anchorId].balance;
  assert.throws(
    () => rt.arenaStart({ teamSize: 2 }),
    /bereits aktiv/,
    'Zweiter Start waehrend aktiver Arena muss verweigert werden'
  );
  assert.strictEqual(
    rt.wallet_lookup()[anchorId].balance, balanceAfterFirstStart,
    'Abgelehnter zweiter Start darf keine zweite Gebuehr abziehen'
  );
})();

// ── A1/Serienstand: wins_player/wins_opponent sind Serienstand, kein Karrierezaehler ──

(function testSeriesScoreResetsPerRunNotCareerAccumulator(){
  const rt = freshArenaRuntime();
  rt.arenaStart({ teamSize: 2 });
  rt.on_command('!arena result win');
  rt.on_command('!arena result win');
  assert.strictEqual(rt.state.arena.wins_player, 2, 'Serienstand nach 2 Siegen muss 2 sein');
  assert.strictEqual(rt.state.arena.wins_opponent, 0);
  rt.arenaExit();
  assert.strictEqual(rt.state.arena.wins_player, 0, 'Serienstand muss nach Exit auf 0 zurueckgesetzt sein (kein Karriere-Summenzaehler)');
  assert.strictEqual(rt.state.arena.wins_opponent, 0);

  // Zweiter Run in derselben Episode: Serienstand startet wieder bei 0:0,
  // unabhaengig vom Ergebnis des ersten Runs (kein Fortschreiben).
  rt.arenaStart({ teamSize: 2 });
  assert.strictEqual(rt.state.arena.wins_player, 0, 'Neuer Run muss mit 0:0 beginnen');
  rt.on_command('!arena result win');
  rt.on_command('!arena result loss');
  rt.on_command('!arena result win');
  assert.strictEqual(rt.state.arena.wins_player, 2);
  assert.strictEqual(rt.state.arena.wins_opponent, 1, '2:1-Serie muss als Serienstand 2:1 stehen (kein auf 3:0 hochgezogener Gemeinschaftsstand)');
})();

// ── A3: previous_mode-Domaene + Normalisierung bei Exit (mirror reset_arena_after_load) ──

(function testValidPreviousModeRoundTripsThroughExit(){
  for (const mode of ['preserve', 'trigger', 'mixed']){
    const rt = freshArenaRuntime({ mode });
    rt.arenaStart({ teamSize: 2 });
    assert.strictEqual(rt.state.campaign.mode, 'pvp');
    assert.strictEqual(rt.state.arena.previous_mode, mode, `previous_mode muss beim Start den Ursprungsmodus '${mode}' merken`);
    rt.arenaExit();
    assert.strictEqual(rt.state.campaign.mode, mode, `gueltiger Modus '${mode}' muss beim Exit unverändert restauriert werden`);
    assert.strictEqual(rt.state.arena.previous_mode, undefined, 'previous_mode muss nach erfolgreichem Exit geleert sein');
  }
})();

(function testCorruptedTeamSizePreviousModeIsNotRestoredAsCampaignMode(){
  // Reproduziert den Befund aus 01_GENERAL-ABNAHME.md A3: ein fehlerhafter
  // GM-/Alt-Export kann `arena.previous_mode = "duo"` (eine Teamgroesse, keine
  // Kampagnenmodus-Domaene) tragen. arenaExit() darf das NICHT unnormalisiert
  // in state.campaign.mode uebernehmen (sonst "duo" als Kampagnenmodus aktiv).
  const rt = freshArenaRuntime({ mode: 'mixed' });
  rt.arenaStart({ teamSize: 2 });
  assert.strictEqual(rt.state.arena.previous_mode, 'mixed');
  // Korruption nach dem Start simulieren (z.B. durch einen fehlerhaften Import
  // waehrend einer laufenden Arena-Session).
  rt.state.arena.previous_mode = 'duo';
  rt.arenaExit();
  assert.strictEqual(rt.state.campaign.mode, 'mixed', '"duo" ist keine previous_mode-Domaene (preserve/trigger/mixed) und muss auf mixed normalisiert werden');
  assert.notStrictEqual(rt.state.campaign.mode, 'duo', 'Teamgroessen-Werte duerfen niemals als Kampagnenmodus aktiv werden');
})();

(function testMissingPreviousModeFallsBackToMixedOnExit(){
  const rt = freshArenaRuntime({ mode: 'mixed' });
  rt.arenaStart({ teamSize: 2 });
  delete rt.state.arena.previous_mode;
  rt.arenaExit();
  assert.strictEqual(rt.state.campaign.mode, 'mixed', 'fehlendes previous_mode muss wie bei reset_arena_after_load auf mixed zurueckfallen');
})();

// ── Tierwechsel vs. Gegnerwechsel: Tier haengt am Level, nicht am Gegnernamen ──
// (first_wins/defeated_types selbst sind reine GM-/SSOT-Konzepte ohne eigenes
// runtime.js-Feld - hier wird nur die tatsaechlich im Code vorhandene
// Tier-Ableitung ueber das Spielerlevel regressionsgesichert, s. Report.)

(function testTierDerivesFromLevelNotFromOpponentLabel(){
  const rt = freshArenaRuntime();
  rt.state.character.lvl = 8;
  const msg = rt.arenaStart({ teamSize: 2 });
  assert.ok(/Tier 2/.test(msg), 'Tier muss aus dem Spielerlevel abgeleitet werden');
  assert.strictEqual(rt.state.arena.tier, 2);
  rt.arenaExit();
})();

console.log('arena-ok');
