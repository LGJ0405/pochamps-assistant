# -*- coding: utf-8 -*-
"""
sync_species.py
championsbattledata.com 시즌 랭킹 + @smogon/calc 메가진화 인덱스 + PokeAPI 한국어명을 결합해
data/ko_to_en.json의 포켓몬 종족명(species)을 자동으로 증분 업데이트합니다.

실행:
    python scripts/sync_species.py
    python scripts/sync_species.py --with-icons
    python scripts/sync_species.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.adapter import DataAdapter

DATA_DIR = PROJECT_ROOT / "data"
KO_TO_EN_PATH = DATA_DIR / "ko_to_en.json"
DEFAULT_BASE_URL = "https://championsbattledata.com"
POKEAPI_BASE = "https://pokeapi.co/api/v2"

_MEGA_RE = re.compile(r"^(?P<base>.+?)-Mega(?:-(?P<suffix>[XYZ]))?$", re.IGNORECASE)
_REGION_KO = {
    "Alola": "알로라의 모습",
    "Galar": "가라르의 모습",
    "Hisui": "히스이의 모습",
    "Paldea": "팔데아의 모습",
}
_FORM_KO_FALLBACK = {
    "Bond": "유대변화",
    "Droopy": "늘어진 모습",
    "Stretchy": "뻗은 모습",
    "Curly": "젖힌 모습",
}
_HYPHENATED_BASE_SPECIES = {
    "porygon-z",
    "ho-oh",
    "jangmo-o",
    "hakamo-o",
    "kommo-o",
    "wo-chien",
    "chien-pao",
    "ting-lu",
    "chi-yu",
    "type-null",
    "mr-mime",
    "mr-rime",
    "mime-jr",
    "tapu-koko",
    "tapu-lele",
    "tapu-bulu",
    "tapu-fini",
}
_POKEAPI_FORM_ALIASES = {
    "greninja-bond": "greninja-battle-bond",
}


def _to_id(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def get_smogon_species_index() -> Tuple[Dict[str, str], Set[str]]:
    """@smogon/calc의 Gen 9 + Gen 0(우선) 전체 종족명 인덱스를 반환합니다."""
    node_code = """
const { Generations, toID } = require('@smogon/calc');
const g0 = Generations.get(0);
const g9 = Generations.get(9);
const map = {};
const gen0Ids = [];
for (const sp of g9.species) map[toID(sp.name)] = sp.name;
for (const sp of g0.species) {
  const id = toID(sp.name);
  map[id] = sp.name;
  gen0Ids.push(id);
}
process.stdout.write(JSON.stringify({ map, gen0Ids }));
"""
    res = subprocess.run(
        ["node", "-e", node_code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(PROJECT_ROOT),
        check=True,
    )
    data = json.loads(res.stdout)
    return dict(data.get("map", {})), set(data.get("gen0Ids", []))


def fetch_active_rankings(
    session: requests.Session,
    base_url: str = DEFAULT_BASE_URL,
    formats: Iterable[str] = ("Singles", "Doubles"),
    timeout: float = 15.0,
) -> Dict[str, str]:
    """championsbattledata.com 랭킹에서 활성 포켓몬 {showdownId: displayName} 합집합을 수집합니다."""
    active: Dict[str, str] = {}
    for fmt in formats:
        resp = session.get(
            f"{base_url.rstrip('/')}/api/rankings",
            params={"format": fmt},
            timeout=timeout,
        )
        resp.raise_for_status()
        for row in resp.json().get("rankings", []):
            if not isinstance(row, dict):
                continue
            sid = str(row.get("showdownId") or row.get("showdown_id") or "").strip().lower()
            name = str(row.get("name") or "").strip()
            if sid and sid not in active:
                active[sid] = name or sid
    return active


def _fetch_pokeapi_species_ko(
    species_slug: str,
    session: requests.Session,
    cache: Dict[str, str],
    timeout: float = 15.0,
) -> Optional[str]:
    slug = species_slug.strip().lower()
    if slug in cache:
        return cache[slug]
    try:
        resp = session.get(f"{POKEAPI_BASE}/pokemon-species/{slug}", timeout=timeout)
        if resp.status_code == 200:
            for entry in resp.json().get("names", []):
                if (entry.get("language") or {}).get("name") == "ko":
                    ko = str(entry.get("name") or "").strip()
                    if ko:
                        cache[slug] = ko
                        return ko
    except requests.RequestException:
        pass
    return None


def _fetch_pokeapi_form_ko(
    form_slug: str,
    session: requests.Session,
    cache: Dict[str, str],
    timeout: float = 15.0,
) -> Optional[str]:
    slug = _POKEAPI_FORM_ALIASES.get(form_slug.strip().lower(), form_slug.strip().lower())
    if slug in cache:
        return cache[slug]
    try:
        resp = session.get(f"{POKEAPI_BASE}/pokemon-form/{slug}", timeout=timeout)
        if resp.status_code == 200:
            for entry in resp.json().get("form_names", []):
                if (entry.get("language") or {}).get("name") == "ko":
                    ko = str(entry.get("name") or "").strip()
                    if ko:
                        cache[slug] = ko
                        return ko
    except requests.RequestException:
        pass
    return None


def resolve_korean_name(
    en_name: str,
    existing_en_to_ko: Dict[str, str],
    session: requests.Session,
    species_ko_cache: Dict[str, str],
    form_ko_cache: Dict[str, str],
    timeout: float = 15.0,
) -> Optional[str]:
    """영문 종족명(일반/리전폼/특수폼/메가진화)을 기존 사전 규칙에 맞는 한국어명으로 변환합니다."""
    if en_name in existing_en_to_ko:
        return existing_en_to_ko[en_name]

    mega_m = _MEGA_RE.match(en_name)
    if mega_m:
        base_en = mega_m.group("base")
        suffix = (mega_m.group("suffix") or "").upper()
        base_ko = resolve_korean_name(
            base_en,
            existing_en_to_ko,
            session,
            species_ko_cache,
            form_ko_cache,
            timeout=timeout,
        )
        if not base_ko:
            return None
        if " (" in base_ko and base_ko.endswith(")"):
            head, tail = base_ko.split(" (", 1)
            return f"메가{head}{suffix} ({tail}"
        return f"메가{base_ko}{suffix}"

    lower_en = en_name.strip().lower()
    if lower_en in _HYPHENATED_BASE_SPECIES or "-" not in en_name:
        return _fetch_pokeapi_species_ko(lower_en, session, species_ko_cache, timeout=timeout)

    base_part, form_part = en_name.split("-", 1)
    base_ko = resolve_korean_name(
        base_part,
        existing_en_to_ko,
        session,
        species_ko_cache,
        form_ko_cache,
        timeout=timeout,
    )
    if not base_ko:
        return None

    if form_part in _REGION_KO:
        return f"{base_ko} ({_REGION_KO[form_part]})"

    form_ko = _fetch_pokeapi_form_ko(lower_en, session, form_ko_cache, timeout=timeout)
    if not form_ko:
        form_ko = _FORM_KO_FALLBACK.get(form_part)
    if form_ko:
        return f"{base_ko} ({form_ko})"
    return f"{base_ko} ({form_part})"


def sync_species(
    formats: Iterable[str] = ("Singles", "Doubles"),
    with_icons: bool = False,
    dry_run: bool = False,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """신규 시즌 포켓몬명을 data/ko_to_en.json에 자동 병합하고 선택적으로 아이콘을 내려받습니다."""
    with open(KO_TO_EN_PATH, "r", encoding="utf-8") as f:
        ko2en = json.load(f)

    orig_species: Dict[str, str] = ko2en.get("species", {})
    existing_en: Set[str] = set(orig_species.values())
    existing_en_to_ko: Dict[str, str] = {}
    for ko, en in orig_species.items():
        if en not in existing_en_to_ko:
            existing_en_to_ko[en] = ko

    adapter = DataAdapter(KO_TO_EN_PATH)
    existing_sids: Set[str] = {
        adapter.to_showdown_id(en, normalize_mega=False) for en in existing_en
    }

    id_to_calc_name, gen0_ids = get_smogon_species_index()

    session = requests.Session()
    session.headers.update({"User-Agent": "pochamps-assistant/1.0 (+species-sync)"})
    active_rankings = fetch_active_rankings(session, formats=formats, timeout=timeout)

    candidates_en: List[str] = []
    seen_candidates: Set[str] = set()
    unsupported_in_calc: List[Tuple[str, str]] = []

    def _add_candidate(en_val: str) -> None:
        if en_val and en_val not in existing_en and en_val not in seen_candidates:
            seen_candidates.add(en_val)
            candidates_en.append(en_val)

    for sid, api_name in sorted(active_rankings.items()):
        calc_name = id_to_calc_name.get(sid)
        if not calc_name:
            if sid not in existing_sids:
                unsupported_in_calc.append((sid, api_name))
            continue

        if sid not in existing_sids:
            _add_candidate(calc_name)

        mega_keys = [
            f"{sid}mega",
            f"{sid}megax",
            f"{sid}megay",
            f"{sid}megaz",
        ]
        if sid == "tatsugiri":
            mega_keys.append("tatsugiricurlymega")
        for mkey in mega_keys:
            if mkey in id_to_calc_name:
                _add_candidate(id_to_calc_name[mkey])

    # Gen 0 공식 메가폼 중 아직 ko_to_en.json에 없는 항목도 함께 보완
    for g0_id in sorted(gen0_ids):
        if "mega" in g0_id and g0_id in id_to_calc_name:
            _add_candidate(id_to_calc_name[g0_id])

    species_ko_cache: Dict[str, str] = {}
    form_ko_cache: Dict[str, str] = {}
    added: List[Tuple[str, str]] = []
    unresolved_ko: List[str] = []

    for en_name in candidates_en:
        ko_name = resolve_korean_name(
            en_name=en_name,
            existing_en_to_ko=existing_en_to_ko,
            session=session,
            species_ko_cache=species_ko_cache,
            form_ko_cache=form_ko_cache,
            timeout=timeout,
        )
        if not ko_name:
            unresolved_ko.append(en_name)
            continue

        final_ko = ko_name
        if final_ko in orig_species and orig_species[final_ko] != en_name:
            suffix = en_name.split("-", 1)[1] if "-" in en_name else en_name
            final_ko = f"{ko_name} ({suffix})"
        if final_ko in orig_species:
            continue

        orig_species[final_ko] = en_name
        existing_en.add(en_name)
        existing_en_to_ko[en_name] = final_ko
        added.append((final_ko, en_name))

    if added and not dry_run:
        ko2en["species"] = orig_species
        tmp_path = KO_TO_EN_PATH.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(ko2en, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, KO_TO_EN_PATH)

    icons_updated = False
    if with_icons and not dry_run:
        from scripts.download_icons import main as download_icons_main

        download_icons_main(force=False)
        icons_updated = True

    return {
        "added": added,
        "added_count": len(added),
        "total_species": len(orig_species),
        "unsupported_in_calc": unsupported_in_calc,
        "unresolved_ko": unresolved_ko,
        "icons_updated": icons_updated,
        "dry_run": dry_run,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="championsbattledata.com 랭킹 기준으로 신규 입국 포켓몬명을 data/ko_to_en.json에 자동 반영합니다."
    )
    parser.add_argument(
        "--with-icons",
        action="store_true",
        help="신규 포켓몬 추가 후 누락된 2D 미니 아이콘을 자동으로 다운로드합니다.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="파일을 수정하지 않고 추가 예정 목록만 출력합니다.",
    )
    args = parser.parse_args()

    result = sync_species(with_icons=args.with_icons, dry_run=args.dry_run)
    mode_tag = "[DRY-RUN] " if result["dry_run"] else ""
    print(f"{mode_tag}포켓몬명 동기화 완료: 신규 {result['added_count']}종 (전체 {result['total_species']}종)")
    for ko, en in result["added"]:
        print(f"  + {ko} -> {en}")
    if result["unsupported_in_calc"]:
        print(
            f"⚠️ @smogon/calc 미지원 {len(result['unsupported_in_calc'])}종 "
            f"(npm update @smogon/calc 권장): {result['unsupported_in_calc']}"
        )
    if result["unresolved_ko"]:
        print(f"⚠️ 한국어명 조회 실패 {len(result['unresolved_ko'])}종: {result['unresolved_ko']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
