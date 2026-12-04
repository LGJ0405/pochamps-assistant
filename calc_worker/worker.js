/**
 * worker.js
 * @smogon/calc 래핑 워커 — Python에서 JSON 요청을 받아 계산 결과를 반환
 *
 * 사용법:
 *   node calc_worker/worker.js
 *   stdin으로 JSON 한 줄 입력 → stdout으로 JSON 한 줄 출력
 *
 * 요청 형식:
 *   { "attacker": {...}, "defender": {...}, "move": "...", "field": {...} }
 *
 * 응답 형식:
 *   { "ok": true, "result": { "damage": [...], "desc": "...", ... } }
 *   { "ok": false, "error": "..." }
 */

"use strict";

const { Generations, Pokemon, Move, Field, calculate, MEGA_STONES } = require("@smogon/calc");
const readline = require("readline");

// 0세대: 포켓몬 챔피언스 (Champions) 모드 기본 (실수치 66 분배 체계)
const DEFAULT_GEN = 0;

function wrapGenTable(primary, fallback) {
  return {
    get(id) {
      return primary.get(id) || fallback.get(id);
    },
    [Symbol.iterator]() {
      return primary[Symbol.iterator]();
    },
  };
}

// @smogon/calc 0.12.0 Champions(Gen 0) 미반영 종족 특성 보정
const GEN0_SPECIES_ABILITY_OVERRIDES = {
  tatsugiricurlymega: "Special Order",
  tatsugiridroopymega: "Special Order",
  tatsugiristretchymega: "Special Order",
};

const GEN0_CUSTOM_ABILITIES = {
  specialorder: { kind: "Ability", id: "specialorder", name: "Special Order" },
};

let _cachedPatchedGen0 = null;
function getGen(genNum) {
  const num = genNum !== undefined ? genNum : DEFAULT_GEN;
  if (num !== 0) {
    return Generations.get(num);
  }
  if (!_cachedPatchedGen0) {
    const g0 = Generations.get(0);
    const g9 = Generations.get(9);
    const patched = Object.create(g0);
    const baseSpecies = wrapGenTable(g0.species, g9.species);
    const baseAbilities = wrapGenTable(g0.abilities, g9.abilities);
    patched.species = {
      get(id) {
        const sp = baseSpecies.get(id);
        const override = GEN0_SPECIES_ABILITY_OVERRIDES[id];
        if (!sp || !override) return sp;
        return { ...sp, abilities: { ...(sp.abilities || {}), 0: override } };
      },
      [Symbol.iterator]() {
        return baseSpecies[Symbol.iterator]();
      },
    };
    patched.moves = wrapGenTable(g0.moves, g9.moves);
    patched.abilities = {
      get(id) {
        return baseAbilities.get(id) || GEN0_CUSTOM_ABILITIES[id];
      },
      [Symbol.iterator]() {
        return baseAbilities[Symbol.iterator]();
      },
    };
    patched.items = wrapGenTable(g0.items, g9.items);
    _cachedPatchedGen0 = patched;
  }
  return _cachedPatchedGen0;
}

// 메가진화 폼 -> 메가스톤 역참조 맵 구축
const MEGA_FORM_TO_STONE = {};
if (MEGA_STONES) {
  for (const [stone, formMap] of Object.entries(MEGA_STONES)) {
    for (const form of Object.values(formMap || {})) {
      if (!MEGA_FORM_TO_STONE[form]) {
        MEGA_FORM_TO_STONE[form] = stone;
      }
    }
  }
}

/**
 * JSON 요청으로부터 Pokemon 객체 생성
 */
function buildPokemon(gen, data) {
  const opts = {
    level: data.level || 50,
    item: data.item,
    ability: data.ability,
    nature: data.nature,
    evs: data.evs,
    ivs: data.ivs,
    boosts: data.boosts,
    status: data.status,
    curHP: data.curHP,
  };
  if (data.abilityOn !== undefined) {
    opts.abilityOn = data.abilityOn;
  }

  return new Pokemon(gen, data.species, opts);
}

/**
 * Champions(Gen 0) 미구현 등장 시 랭크업 특성 보정
 */
function applyCustomEntryAbilities(pokemon, data) {
  if (pokemon.hasAbility("Special Order") && data?.abilityOn !== false) {
    pokemon.boosts.spa = Math.min(6, (pokemon.boosts.spa || 0) + 1);
  }
}

/**
 * 데미지 계산 실행
 */
function runCalc(request) {
  const gen = getGen(request.gen);

  const attacker = buildPokemon(gen, request.attacker);
  const defender = buildPokemon(gen, request.defender);
  applyCustomEntryAbilities(attacker, request.attacker);
  applyCustomEntryAbilities(defender, request.defender);
  const move = new Move(gen, request.move, request.moveOptions || undefined);
  const field = request.field ? new Field(request.field) : new Field();

  // Champions(Gen 0) 독폭주(Toxic Boost): 독/맹독 상태 + 물리 기술 시 2배(8192/4096)
  const applyGen0ToxicBoost =
    gen.num === 0 &&
    attacker.hasAbility("Toxic Boost") &&
    attacker.hasStatus("psn", "tox") &&
    move.category === "Physical";
  if (applyGen0ToxicBoost) {
    attacker.ability = "Huge Power";
  }

  const result = calculate(gen, attacker, defender, move, field);

  if (applyGen0ToxicBoost) {
    attacker.ability = "Toxic Boost";
    result.attacker.ability = "Toxic Boost";
    if (result.rawDesc && result.rawDesc.attackerAbility === "Huge Power") {
      result.rawDesc.attackerAbility = "Toxic Boost";
    }
  }

  // 0배 무효 상성 체크 (damage가 0이거나 모든 난수가 0인 경우)
  const isZero = Array.isArray(result.damage)
    ? (result.damage.length > 0 && result.damage[result.damage.length - 1] === 0)
    : result.damage === 0;

  let desc = "";
  let fullDesc = "";
  let moveDesc = "";

  if (isZero) {
    try {
      // err=false 옵션으로 throw 방지
      const baseDesc = result.fullDesc("%", false);
      desc = `${baseDesc} -- 효과 없음`;
      fullDesc = `${baseDesc} -- 효과 없음`;
    } catch (_) {
      desc = `${attacker.name} ${move.name} vs. ${defender.name}: 0-0 (0 - 0%) -- 효과 없음`;
      fullDesc = desc;
    }
    moveDesc = "0 - 0% (효과 없음)";
  } else {
    try {
      desc = result.desc();
      fullDesc = result.fullDesc();
      moveDesc = result.moveDesc();
    } catch (_) {
      desc = result.fullDesc("%", false);
      fullDesc = desc;
      moveDesc = result.moveDesc();
    }
  }

  return {
    ok: true,
    result: {
      damage: Array.isArray(result.damage) ? result.damage : [result.damage],
      desc: desc,
      fullDesc: fullDesc,
      moveDesc: moveDesc,
      move: {
        name: move.name,
        category: move.category,
        bp: move.bp,
        type: move.type,
        priority: move.priority || 0,
      },
      // 추가 메타정보 (stats: 랭크·도구·특성·필드 반영 최종 스탯 / rawStats: 0랭크 기본 스탯)
      attacker: {
        species: result.attacker.name,
        ability: result.attacker.ability || "",
        stats: result.attacker.stats,
        rawStats: result.attacker.rawStats,
      },
      defender: {
        species: result.defender.name,
        ability: result.defender.ability || "",
        stats: result.defender.stats,
        rawStats: result.defender.rawStats,
      },
    },
  };
}

/**
 * 종족 공식 메타데이터(특성, 메가스톤, 타입) 조회
 */
function runSpeciesInfo(request) {
  const gen = getGen(request.gen);
  const p = new Pokemon(gen, request.species, { level: 50 });
  return {
    ok: true,
    result: {
      species: p.name,
      ability: p.ability || "",
      megaStone: MEGA_FORM_TO_STONE[p.name] || "",
      types: p.types || [],
    },
  };
}

/**
 * 메가스톤(item)과 기본 종족(species)으로부터 메가진화 폼 및 특성 조회
 */
function runMegaByStone(request) {
  const gen = getGen(request.gen);
  const item = request.item || "";
  const formMap = (MEGA_STONES && MEGA_STONES[item]) || null;
  if (!formMap) {
    return { ok: false, error: `Unknown mega stone: ${item}` };
  }
  let form = null;
  if (request.species && formMap[request.species]) {
    form = formMap[request.species];
  } else {
    const reqLower = (request.species || "").toLowerCase();
    for (const [baseName, megaForm] of Object.entries(formMap)) {
      if (reqLower && baseName.toLowerCase() === reqLower) {
        form = megaForm;
        break;
      }
    }
    if (!form) {
      const vals = Object.values(formMap);
      form = vals.length > 0 ? vals[0] : null;
    }
  }
  if (!form) {
    return { ok: false, error: `No mega form mapped for stone: ${item}` };
  }
  const p = new Pokemon(gen, form, { level: 50 });
  return {
    ok: true,
    result: {
      form: form,
      ability: p.ability || "",
    },
  };
}

// ── REPL: stdin에서 줄 단위 JSON 읽기 ──
const rl = readline.createInterface({ input: process.stdin, terminal: false });

rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let response;
  try {
    const request = JSON.parse(trimmed);
    if (request.action === "species_info") {
      response = runSpeciesInfo(request);
    } else if (request.action === "mega_by_stone") {
      response = runMegaByStone(request);
    } else {
      response = runCalc(request);
    }
  } catch (err) {
    response = { ok: false, error: err.message || String(err) };
  }
  process.stdout.write(JSON.stringify(response) + "\n");
});

rl.on("close", () => {
  process.exit(0);
});
