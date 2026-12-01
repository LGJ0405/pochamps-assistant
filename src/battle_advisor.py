# -*- coding: utf-8 -*-
"""
battle_advisor.py
배틀 커맨드 페이즈(BATTLE_COMMAND) 의사결정 지원 및 실시간 데미지/선후공 브리퍼

주요 역할:
1. my_team.json과 실시간 비전/자막 추적을 통해 현재 필드 대진 포켓몬의 스펙을 구성합니다.
2. 아군 포켓몬의 4개 기술에 대해 상대 포켓몬의 현재 남은 HP 기준 데미지 범위 및 KO 확정/난수타를 계산합니다.
3. 자막으로 확인된 상대 기술에 대해 아군 포켓몬의 현재 남은 HP 기준 피격 데미지 및 생존 여부를 계산합니다.
4. 양측의 스피드 실수치를 비교(다중 티어, 트릭룸/순풍/필드·상태이상·역추론 반영)하여 선공/후공/동속 판정을 산출합니다.
5. 터미널 및 GUI 대시보드에서 활용 가능한 구조화된 브리핑 리포트 및 수동 오버라이드 API를 제공합니다.
"""

from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from .adapter import DataAdapter
from .calc_bridge import CalcBridge
from .meta_store import BattleMetaStore
from .schemas import Boosts, CalcRequest, FieldInput, PokemonInput, StatSpread

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
MY_TEAM_PATH = DATA_DIR / "my_team.json"

# 선공기(우선도 > 0) 및 후공기(우선도 < 0) 목록 — 순수 스피드 역추론 시 우선도 차이 배제용
_HIGH_PRIORITY_MOVES: Set[str] = {
    "전광석화", "신속", "불릿펀치", "마하펀치", "아쿠아제트", "얼음뭉치",
    "야습", "기습", "속이기", "진공파", "페인트",
    "방어", "판별", "니들가드", "블로킹", "토치카", "버티기", "퍼스트가드",
    "도우미", "날따름", "분노가루",
}
_LOW_PRIORITY_MOVES: Set[str] = {
    "드래곤테일", "배대뒤치기", "울부짖기", "날려버리기", "리벤지", "눈사태", "트릭룸",
    "미러코트", "카운터", "메탈버스트", "기합펀치",
}

# 확정 자가 스탯 변화 기술 (자막 누락 보완용)
_SELF_MOVE_STAT_EFFECTS: Dict[str, List[Tuple[str, int]]] = {
    "스케일샷": [("spe", 1), ("def_", -1)],
    "용의춤": [("atk", 1), ("spe", 1)],
    "칼춤": [("atk", 2)],
    "나쁜음모": [("spa", 2)],
    "철벽": [("def_", 2)],
    "벌크업": [("atk", 1), ("def_", 1)],
    "명상": [("spa", 1), ("spd", 1)],
    "고속이동": [("spe", 2)],
    "개척하기": [("spe", 1)],
    "니트로차지": [("spe", 1)],
    "아쿠아스텝": [("spe", 1)],
    "인파이트": [("def_", -1), ("spd", -1)],
    "골드러시": [("spa", -1)],
    "오버히트": [("spa", -2)],
    "리프스톰": [("spa", -2)],
    "용성군": [("spa", -2)],
    "엄청난힘": [("atk", -1), ("def_", -1)],
}

# 기술명 한글 -> 랭크 표시 라벨
_STAT_KEY_KO = {
    "atk": "공격",
    "def_": "방어",
    "spa": "특공",
    "spd": "특방",
    "spe": "스피드",
}

# 자동 날씨 발동 특성 매핑 (메가진화 등 필드 확정 시 활용)
_AUTO_WEATHER_ABILITY_MAP: Dict[str, Tuple[str, str]] = {
    "Drought": ("Sun", "쾌청 ☀️"),
    "Drizzle": ("Rain", "비 🌧️"),
    "Sand Stream": ("Sand", "모래바람 🏜️"),
    "Snow Warning": ("Snow", "싸라기눈 ❄️"),
}

# 내구 역산 및 수동 오버라이드용 프리셋 테이블
_PHYSICAL_BULK_PRESETS: List[Tuple[str, str, StatSpread]] = [
    ("H2 B0 (딜러형)", "명랑", StatSpread(hp=2, atk=32, spe=32)),
    ("H32 B0 (H투자)", "고집", StatSpread(hp=32, atk=32, spe=2)),
    ("H32 B32 (무보정HB)", "고집", StatSpread(hp=32, atk=2, def_=32)),
    ("H32 B32+ (보정HB)", "장난꾸러기", StatSpread(hp=32, atk=2, def_=32)),
]
_SPECIAL_BULK_PRESETS: List[Tuple[str, str, StatSpread]] = [
    ("H2 D0 (딜러형)", "겁쟁이", StatSpread(hp=2, spa=32, spe=32)),
    ("H32 D0 (H투자)", "조심", StatSpread(hp=32, spa=32, spe=2)),
    ("H32 D32 (무보정HD)", "조심", StatSpread(hp=32, atk=0, spd=32, spa=2)),
    ("H32 D32+ (보정HD)", "차분", StatSpread(hp=32, atk=0, spd=32, spa=2)),
]
_BULK_OVERRIDE_PRESETS: Dict[str, Tuple[str, str, StatSpread]] = {
    label.split(" ")[0] + " " + label.split(" ")[1]: (label, nat_ko, evs)
    for label, nat_ko, evs in (_PHYSICAL_BULK_PRESETS + _SPECIAL_BULK_PRESETS)
}

# 25종 성격별 상승/하락 스탯 매핑
_NATURE_MODIFIERS: Dict[str, Tuple[str, str]] = {
    "Lonely": ("atk", "def"),
    "Brave": ("atk", "spe"),
    "Adamant": ("atk", "spa"),
    "Naughty": ("atk", "spd"),
    "Bold": ("def", "atk"),
    "Relaxed": ("def", "spe"),
    "Impish": ("def", "spa"),
    "Lax": ("def", "spd"),
    "Timid": ("spe", "atk"),
    "Hasty": ("spe", "def"),
    "Jolly": ("spe", "spa"),
    "Naive": ("spe", "spd"),
    "Modest": ("spa", "atk"),
    "Mild": ("spa", "def"),
    "Quiet": ("spa", "spe"),
    "Rash": ("spa", "spd"),
    "Calm": ("spd", "atk"),
    "Gentle": ("spd", "def"),
    "Sassy": ("spd", "spe"),
    "Careful": ("spd", "spa"),
    "Hardy": ("", ""),
    "Docile": ("", ""),
    "Serious": ("", ""),
    "Bashful": ("", ""),
    "Quirky": ("", ""),
}


def _nature_sign(nature_en: str, stat_key: str) -> int:
    """성격이 특정 능력치(atk/def/spa/spd/spe)를 올리면 +1, 내리면 -1, 무관하면 0을 반환합니다."""
    up, down = _NATURE_MODIFIERS.get(nature_en, ("", ""))
    if up == stat_key:
        return 1
    if down == stat_key:
        return -1
    return 0


def _format_evs_short(evs: StatSpread) -> str:
    """0이 아닌 SP 분배만 'H2 A32 S32' 형식으로 간결하게 포맷합니다."""
    parts = []
    for attr, tag in (
        ("hp", "H"),
        ("atk", "A"),
        ("def_", "B"),
        ("spa", "C"),
        ("spd", "D"),
        ("spe", "S"),
    ):
        val = int(getattr(evs, attr, 0) or 0)
        if val > 0:
            parts.append(f"{tag}{val}")
    return " ".join(parts) if parts else "무투자"


def _spread_from_dict(evs_dict: Dict[str, Any]) -> StatSpread:
    """API stat_points 딕셔너리를 StatSpread로 변환합니다."""
    return StatSpread(
        hp=int(evs_dict.get("hp", 0) or 0),
        atk=int(evs_dict.get("atk", 0) or 0),
        def_=int(evs_dict.get("def", 0) or 0),
        spa=int(evs_dict.get("spa", 0) or 0),
        spd=int(evs_dict.get("spd", 0) or 0),
        spe=int(evs_dict.get("spe", 0) or 0),
    )


@dataclass
class SpeedTier:
    """상대 포켓몬의 단일 스피드 분포 티어"""
    label: str                  # "최속", "준속", "무투자" 등
    base_spe: int               # 0랭크 기본 스피드 실수치
    effective_spe: int          # 현재 랭크 반영 실수치
    relation: str               # "ally_faster", "enemy_faster", "speed_tie"
    is_eliminated: bool = False # 인게임 선후공 역추론으로 배제되었는지 여부
    elim_reason: str = ""


@dataclass
class EnemySpreadCandidate:
    """상대 노력치/성격 후보 케이스 (메타 상위 + 무보정/준보정/극보정 기준축)"""
    case_id: str
    label: str
    source: str                         # "meta" | "reference" | "meta+reference"
    meta_rank: Optional[int] = None
    meta_pct: float = 0.0
    ref_kind: str = ""                  # "", "무보정", "준보정", "극보정"
    nature_en: str = "Serious"
    nature_ko: str = "성실"
    evs: StatSpread = field(default_factory=StatSpread)
    base_spe: Optional[int] = None
    is_eliminated: bool = False
    elim_reason: str = ""


@dataclass
class MoveCaseCalc:
    """단일 후보 케이스별 데미지 계산 요약"""
    case_id: str
    label: str
    source: str
    meta_rank: Optional[int] = None
    meta_pct: float = 0.0
    ref_kind: str = ""
    nature_ko: str = ""
    evs_summary: str = ""
    damage_range: tuple[int, int] = (0, 0)
    percent_range_str: str = ""
    ko_desc: str = ""
    is_ko: bool = False
    is_eliminated: bool = False
    elim_reason: str = ""


@dataclass
class MoveCalcBrief:
    """단일 기술 계산 브리핑 요약"""
    move_ko: str
    move_en: str
    damage_range: tuple[int, int]  # (min_dmg, max_dmg)
    percent_range_str: str        # e.g. "188.5 - 223.5%"
    ko_desc: str                  # e.g. "확정 1타 (KO)", "난수 2타 (42.5%)"
    full_desc: str                # 쇼다운 전체 계산 결과 문구
    category: str = "Physical"    # "Physical", "Special", "Status"
    is_ko: bool = False           # 최소 데미지만으로 현재 잔여 HP 이상인가
    case_calcs: List[MoveCaseCalc] = field(default_factory=list)


@dataclass
class TurnDecisionBrief:
    """한 턴의 종합 의사결정 브리핑 리포트"""
    turn_index: Optional[int]
    timestamp_sec: float
    # 아군 상태
    ally_species_ko: str
    ally_species_en: str
    ally_cur_hp: int
    ally_max_hp: int
    ally_hp_percent: float
    ally_speed: int
    # 상대 상태
    enemy_species_ko: str
    enemy_species_en: str
    enemy_hp_percent: int
    enemy_cur_hp_est: int
    enemy_max_hp_est: int
    enemy_speed: int
    # 도구 및 특성 추론 정보
    ally_item: str = ""
    ally_ability: str = ""
    enemy_item: str = ""
    enemy_ability: str = ""
    # 아군 랭크업 및 상대 내구 역산 정보
    ally_boost_desc: str = ""
    enemy_bulk_desc: str = ""
    # 선공 판정: 'ally_faster', 'enemy_faster', 'speed_tie', 'mixed'
    speed_relation: str = "speed_tie"
    speed_desc: str = ""
    speed_tiers: List[SpeedTier] = field(default_factory=list)
    scarf_speed_ref: Optional[int] = None
    # 전황 경고 및 특이사항 (선후공 역전, 기합의띠 발동, 내구/스피드 역추론 등)
    warning_notes: List[str] = field(default_factory=list)
    # 데미지 브리핑 (Physical / Special 공격 기술만)
    offense_moves: List[MoveCalcBrief] = field(default_factory=list)
    defense_moves: List[MoveCalcBrief] = field(default_factory=list)
    # 변화기 (Status) 목록 (결정력 계산 제외)
    ally_status_moves: List[str] = field(default_factory=list)
    enemy_status_moves: List[str] = field(default_factory=list)
    # 싱글 배틀 메타 통계 요약 및 6케이스 후보 목록
    enemy_meta_rank: Optional[int] = None
    enemy_meta_top_items: List[Tuple[str, float]] = field(default_factory=list)
    enemy_meta_top_abilities: List[Tuple[str, float]] = field(default_factory=list)
    enemy_meta_top_moves: List[Tuple[str, float]] = field(default_factory=list)
    enemy_candidates: List[EnemySpreadCandidate] = field(default_factory=list)
    predicted_backline: List["BacklineCandidate"] = field(default_factory=list)

    def format_console_text(self) -> str:
        """콘솔 출력용 깔끔한 브리핑 문자열 생성"""
        turn_str = f"Turn {self.turn_index:2d}" if self.turn_index is not None else "COMMAND"
        lines = [
            f"⚡ [{turn_str} 브리핑 | {self.timestamp_sec:5.1f}s] "
            f"아군: {self.ally_species_ko} (HP {self.ally_cur_hp}/{self.ally_max_hp}) "
            f"vs 상대: {self.enemy_species_ko} (HP {self.enemy_hp_percent}%) | {self.speed_desc}"
        ]

        # 아군 랭크 상태 표시 (0랭크가 아닌 스탯이 있을 때)
        if self.ally_boost_desc:
            lines.append(f"   📈 [아군 현재 랭크]: {self.ally_boost_desc}")

        # 상대 분석 정보 (인게임 확정/역추론 정보 표시)
        info_parts = []
        if self.enemy_ability and "추정" not in self.enemy_ability:
            info_parts.append(f"특성: {self.enemy_ability}")
        if self.enemy_item and "추정" not in self.enemy_item:
            info_parts.append(f"도구: {self.enemy_item}")
        if self.enemy_bulk_desc:
            info_parts.append(f"내구 역산: {self.enemy_bulk_desc}")
        if info_parts:
            lines.append(f"   🔍 [상대 정보 분석]: {' | '.join(info_parts)}")

        # 싱글 배틀 메타 요약
        if self.enemy_meta_rank is not None or self.enemy_meta_top_items:
            rank_tag = f"#{self.enemy_meta_rank}" if self.enemy_meta_rank is not None else "정보"
            meta_parts = []
            if self.enemy_meta_top_items:
                item_str = ", ".join(f"{name} {pct:.1f}%" for name, pct in self.enemy_meta_top_items[:3])
                meta_parts.append(f"도구: {item_str}")
            if self.enemy_meta_top_abilities:
                ab_str = ", ".join(f"{name} {pct:.0f}%" for name, pct in self.enemy_meta_top_abilities[:2])
                meta_parts.append(f"특성: {ab_str}")
            if meta_parts:
                lines.append(f"   📊 [싱글 메타 {rank_tag}]: {' | '.join(meta_parts)}")

        # 미등장 뒷라인 예측 요약
        if self.predicted_backline:
            dir_arrow = {"mutual": "↔", "forward": "→", "reverse": "←"}
            bl_parts = []
            for bc in self.predicted_backline[:3]:
                if bc.matched_revealed:
                    ref_str = ", ".join(
                        f"{rev}{dir_arrow.get(bc.match_directions.get(rev, 'forward'), '→')}#{rk}"
                        for rev, rk in bc.matched_revealed[:2]
                    )
                    bl_parts.append(f"{bc.species_ko}({ref_str})")
                elif bc.meta_rank is not None:
                    bl_parts.append(f"{bc.species_ko}(#{bc.meta_rank})")
                else:
                    bl_parts.append(bc.species_ko)
            lines.append(f"   🧩 [뒷라인 유력 후보]: {', '.join(bl_parts)}")

        # 특별 전황 경고 (선후공 역전 경고 등)
        for warn in self.warning_notes:
            lines.append(f"   {warn}")

        def _append_case_summary(m: MoveCalcBrief) -> None:
            if not m.case_calcs:
                return
            alive = [c for c in m.case_calcs if not c.is_eliminated]
            if not alive:
                return
            snippets = []
            for c in alive[:4]:
                short_lbl = c.label.split(" (")[0]
                snippets.append(f"{short_lbl}: {c.percent_range_str}")
            extra_cnt = len(alive) - len(snippets)
            tail = f" 외 {extra_cnt}건" if extra_cnt > 0 else ""
            lines.append(f"         · [후보 {len(alive)}/{len(m.case_calcs)}] {' | '.join(snippets)}{tail}")

        if self.offense_moves:
            lines.append(f"   🗡️ [내 공격 기술 ({self.ally_species_ko} ➔ {self.enemy_species_ko})]")
            for m in self.offense_moves:
                ko_tag = f" ➔ {m.ko_desc}" if m.ko_desc else ""
                lines.append(
                    f"      - {m.move_ko:12s} ({m.move_en:16s}): "
                    f"{m.damage_range[0]:3d}~{m.damage_range[1]:3d} ({m.percent_range_str}){ko_tag}"
                )
                _append_case_summary(m)

        if self.defense_moves:
            lines.append(f"   🛡️ [확인된 상대 기술 피격 예상 ({self.enemy_species_ko} ➔ {self.ally_species_ko})]")
            for m in self.defense_moves:
                ko_tag = f" ➔ {m.ko_desc}" if m.ko_desc else ""
                lines.append(
                    f"      - {m.move_ko:12s} ({m.move_en:16s}): "
                    f"{m.damage_range[0]:3d}~{m.damage_range[1]:3d} ({m.percent_range_str}){ko_tag}"
                )
                _append_case_summary(m)

        if self.ally_status_moves:
            status_str = ", ".join(self.ally_status_moves)
            lines.append(f"   🛠️ [내 보유 변화기]: {status_str}")

        return "\n".join(lines)


def get_stat_multiplier(rank: int) -> float:
    """공/방/특공/특방/스피드 랭크 배율 (-6 ~ +6)"""
    rank = max(-6, min(6, rank))
    if rank >= 0:
        return (2.0 + rank) / 2.0
    else:
        return 2.0 / (2.0 - rank)


@dataclass
class PokemonBattleMemory:
    """단일 포켓몬에 대해 배틀 중 누적 추론된 상태 메모리"""
    species_ko: str
    species_en: str
    is_ally: bool
    current_form_ko: str = ""
    current_form_en: str = ""
    # 도구 상태
    item_ko: str = ""
    item_en: str = ""
    item_status: str = "추정"  # "확정 🔥", "추정", "소모됨 ❌"
    # 특성 상태
    ability_ko: str = ""
    ability_en: str = ""
    ability_status: str = "추정"  # "확정 🔥", "추정", "발동 ⚡"
    # 필드 상태, 상태이상 및 랭크업
    turns_on_field: int = 0
    boosts: Boosts = field(default_factory=Boosts)
    status: Optional[str] = None
    last_hp: Optional[int] = None
    last_hp_percent: Optional[int] = None
    is_fainted: bool = False
    # 스피드 역추론 제약 (0랭크 기준)
    max_possible_base_spe: Optional[int] = None
    min_possible_base_spe: Optional[int] = None
    scarf_possible: bool = True
    suspected_scarf: bool = False
    speed_inference_note: str = ""
    # 내구 역추론 결과
    inferred_bulk_label: str = ""
    inferred_bulk_candidates: Optional[Set[str]] = None
    inferred_phys_bulk_candidates: Optional[Set[str]] = None
    inferred_spec_bulk_candidates: Optional[Set[str]] = None
    inferred_phys_bulk_desc: str = ""
    inferred_spec_bulk_desc: str = ""
    inferred_defender_evs: Optional[StatSpread] = None
    inferred_defender_nature: Optional[str] = None
    bulk_inference_note: str = ""
    # 확인된 사용 기술 목록
    used_moves: List[str] = field(default_factory=list)


@dataclass
class SynergyPair:
    """선출 6마리 내부의 팀원 시너지 페어"""
    species_a_ko: str
    species_b_ko: str
    rank_a_to_b: Optional[int] = None
    rank_b_to_a: Optional[int] = None
    is_mutual: bool = False
    score: float = 0.0


@dataclass
class BacklineCandidate:
    """이미 등장한 상대 포켓몬과 시너지가 높은 미등장 뒷라인 후보"""
    species_ko: str
    showdown_id: str
    score: float = 0.0
    matched_revealed: List[Tuple[str, int]] = field(default_factory=list)
    match_directions: Dict[str, str] = field(default_factory=dict)
    meta_rank: Optional[int] = None


@dataclass
class EnemyTeamPreviewBrief:
    """선출 화면(6v6) 상대 파티 시너지 및 주축 코어 분석 결과"""
    enemy_team_ko: List[str]
    synergy_pairs: List[SynergyPair] = field(default_factory=list)
    core_ranking: List[Tuple[str, float]] = field(default_factory=list)
    predicted_lead_core: List[str] = field(default_factory=list)

    def format_console_text(self) -> str:
        """콘솔 출력용 선출 시너지 요약 문자열 생성"""
        if not self.enemy_team_ko:
            return ""
        lines: List[str] = []
        if self.predicted_lead_core:
            core_str = ", ".join(self.predicted_lead_core)
            lines.append(f"   🧩 [상대 주축 시너지 코어]: {core_str}")
        if self.synergy_pairs:
            pair_strs: List[str] = []
            for p in self.synergy_pairs[:4]:
                if p.is_mutual:
                    arrow = "↔"
                elif p.rank_a_to_b is not None:
                    arrow = "→"
                else:
                    arrow = "←"
                r1 = f"#{p.rank_a_to_b}" if p.rank_a_to_b is not None else "-"
                r2 = f"#{p.rank_b_to_a}" if p.rank_b_to_a is not None else "-"
                pair_strs.append(f"{p.species_a_ko}{arrow}{p.species_b_ko}({r1}/{r2})")
            lines.append(f"   🔗 [주요 팀원 시너지]: {' | '.join(pair_strs)}")
        return "\n".join(lines)


class BattleStateTracker:
    """실시간 배틀 시계열 상태 및 랭크업/도구/특성/스피드·내구 역추론 엔진"""

    def __init__(self, adapter: Optional[DataAdapter] = None):
        self.adapter = adapter or DataAdapter()
        self.current_turn: int = 0
        self.current_ally_species: Optional[str] = None
        self.current_enemy_species: Optional[str] = None
        self.ally_memories: Dict[str, PokemonBattleMemory] = {}
        self.enemy_memories: Dict[str, PokemonBattleMemory] = {}
        self.enemy_preview_team: List[str] = []
        self.revealed_enemy_species: List[str] = []
        self.field: FieldInput = FieldInput()
        self.manual_weather_override: bool = False
        # 턴별 중복 랭크 적용 방지용: (turn_index, is_ally, stat_key)
        self._applied_stat_changes: Set[Tuple[int, bool, str]] = set()

    def reset(self) -> None:
        """배틀 세션 초기화"""
        self.current_turn = 0
        self.current_ally_species = None
        self.current_enemy_species = None
        self.ally_memories.clear()
        self.enemy_memories.clear()
        self.enemy_preview_team.clear()
        self.revealed_enemy_species.clear()
        self.field = FieldInput()
        self.manual_weather_override = False
        self._applied_stat_changes.clear()

    def set_enemy_preview_team(self, species_ko_list: List[str]) -> List[str]:
        """선출 화면에서 확정된 상대 6마리 엔트리를 정규화·중복 제거하여 저장합니다."""
        normalized: List[str] = []
        seen: Set[str] = set()
        for sp in species_ko_list:
            clean = self.adapter.normalize_base_species_ko(sp)
            if clean and clean not in seen:
                seen.add(clean)
                normalized.append(clean)
        self.enemy_preview_team = normalized
        return list(self.enemy_preview_team)

    def get_or_create_memory(self, species_ko: str, is_ally: bool) -> PokemonBattleMemory:
        mems = self.ally_memories if is_ally else self.enemy_memories
        clean_name = self.adapter.normalize_base_species_ko(species_ko)
        if clean_name not in mems:
            s_en = self.adapter.to_species_en(clean_name)
            mems[clean_name] = PokemonBattleMemory(
                species_ko=clean_name,
                species_en=s_en,
                is_ally=is_ally,
                current_form_ko=species_ko,
                current_form_en=self.adapter.to_species_en(species_ko),
            )
        return mems[clean_name]

    @staticmethod
    def get_move_priority(move_ko: str, calc_priority: int = 0) -> int:
        """기술명의 우선도 분류 (@smogon/calc 우선도 우선, 0일 때 후공/선공 폴백)"""
        if calc_priority != 0:
            return calc_priority
        if move_ko in _HIGH_PRIORITY_MOVES:
            return 1
        if move_ko in _LOW_PRIORITY_MOVES:
            return -1
        return 0

    @staticmethod
    def format_boosts(boosts: Boosts) -> str:
        """0이 아닌 랭크 변화만 깔끔하게 문자열로 포맷"""
        parts = []
        for attr, label in _STAT_KEY_KO.items():
            val = getattr(boosts, attr, 0)
            if val > 0:
                parts.append(f"{label} +{val}")
            elif val < 0:
                parts.append(f"{label} {val}")
        return ", ".join(parts)

    def apply_stat_change(
        self,
        species_ko: str,
        is_ally: bool,
        stat_key: str,
        delta: int,
        turn_index: Optional[int] = None,
    ) -> Optional[str]:
        """단일 능력치 랭크 변화(-6~+6 클램프) 적용 및 알림 메시지 반환"""
        if not stat_key or delta == 0:
            return None
        mem = self.get_or_create_memory(species_ko, is_ally=is_ally)
        cur_val = getattr(mem.boosts, stat_key, 0)
        new_val = max(-6, min(6, cur_val + delta))
        setattr(mem.boosts, stat_key, new_val)

        if turn_index is not None:
            self._applied_stat_changes.add((turn_index, is_ally, stat_key))

        side_tag = "아군" if is_ally else "상대"
        stat_label = _STAT_KEY_KO.get(stat_key, stat_key)
        sign = f"+{delta}" if delta > 0 else str(delta)
        return f"📊 [랭크 변화] {side_tag} {mem.species_ko} {stat_label} {sign} (현재 {new_val:+d})"

    def apply_move_side_effects(
        self,
        species_ko: str,
        is_ally: bool,
        move_ko: str,
        turn_index: int,
    ) -> List[str]:
        """
        자막으로 일부 랭크 줄을 놓쳤더라도 확정 자가 랭크 기술(스케일샷, 용의춤 등)의
        부가 효과를 중복 없이 보완 적용합니다.
        """
        mem = self.get_or_create_memory(species_ko, is_ally=is_ally)
        if move_ko and move_ko not in mem.used_moves:
            mem.used_moves.append(move_ko)

        effects = _SELF_MOVE_STAT_EFFECTS.get(move_ko, [])
        msgs: List[str] = []
        for stat_key, delta in effects:
            if (turn_index, is_ally, stat_key) in self._applied_stat_changes:
                continue  # 이미 자막에서 해당 턴 랭크 반영 완료
            msg = self.apply_stat_change(
                species_ko=species_ko,
                is_ally=is_ally,
                stat_key=stat_key,
                delta=delta,
                turn_index=turn_index,
            )
            if msg:
                msgs.append(msg)
        return msgs

    def record_turn_order(
        self,
        ally_species_ko: str,
        enemy_species_ko: str,
        first_actor: str,  # "ally" or "enemy"
        ally_move_ko: str = "",
        enemy_move_ko: str = "",
        ally_eff_spe_at_action: int = 0,
        enemy_spe_rank_at_action: int = 0,
        enemy_max_base_spe: int = 0,
        turn_index: int = 1,
        ally_move_priority: int = 0,
        enemy_move_priority: int = 0,
    ) -> Optional[str]:
        """
        실제 교전 행동 순서(누가 먼저 기술 선언을 했는지)를 바탕으로
        상대 0랭크 기본 스피드 상한/하한 및 구애스카프 여부를 역추론합니다.
        """
        if first_actor not in ("ally", "enemy") or ally_eff_spe_at_action <= 0:
            return None

        # 트릭룸 상태에서는 느린 쪽이 선공하므로 일반 스피드 역추론 비활성
        if self.field.is_trick_room:
            return None

        # 우선도 차이 확인 (한쪽이 선공기/후공기를 쓴 경우 스피드 비교 대상에서 제외)
        a_prio = self.get_move_priority(ally_move_ko, calc_priority=ally_move_priority) if ally_move_ko else 0
        e_prio = self.get_move_priority(enemy_move_ko, calc_priority=enemy_move_priority) if enemy_move_ko else 0
        if a_prio != e_prio:
            return None
        # 만약 상대 기술을 모르는 상태에서 아군이 선공기/후공기를 쓴 경우 보수적 제외
        if a_prio != 0 and not enemy_move_ko:
            return None

        e_mem = self.get_or_create_memory(enemy_species_ko, is_ally=False)
        e_mult = get_stat_multiplier(enemy_spe_rank_at_action)
        inferred_enemy_base_bound = int(ally_eff_spe_at_action / e_mult) if e_mult > 0 else ally_eff_spe_at_action

        if first_actor == "ally":
            prev_bound = e_mem.max_possible_base_spe
            narrowed = prev_bound is None or inferred_enemy_base_bound < prev_bound
            if narrowed:
                e_mem.max_possible_base_spe = inferred_enemy_base_bound
            # 아군이 0랭크 이하에서 선공했다면 상대가 구애스카프일 가능성 배제 (단, 아군도 스카프 아닌 경우 기준)
            if enemy_max_base_spe > 0 and inferred_enemy_base_bound < int(enemy_max_base_spe * 1.5):
                e_mem.scarf_possible = False

            if narrowed and enemy_max_base_spe > 0 and e_mem.max_possible_base_spe is not None and e_mem.max_possible_base_spe < enemy_max_base_spe:
                e_mem.speed_inference_note = (
                    f"Turn {turn_index} 선공으로 최속({enemy_max_base_spe})·스카프 배제 (≤{e_mem.max_possible_base_spe})"
                )
                return f"⚡ [스피드 역추론] {e_mem.speed_inference_note}"
        else:
            # 상대가 먼저 행동했더라도 아군이 기술을 쓰지 않았으면(교체·행동불능 등) 스피드 대결 아님
            if not ally_move_ko:
                return None
            # 상대 실스피드는 아군 이상
            if e_mem.min_possible_base_spe is None or inferred_enemy_base_bound > e_mem.min_possible_base_spe:
                e_mem.min_possible_base_spe = inferred_enemy_base_bound
            has_other_item = (
                e_mem.item_status in ("확정 🔥", "소모됨 ❌")
                and e_mem.item_ko != "구애스카프"
            )
            if enemy_max_base_spe > 0 and e_mem.scarf_possible and not has_other_item:
                enemy_max_eff = int(enemy_max_base_spe * e_mult)
                if ally_eff_spe_at_action > enemy_max_eff:
                    e_mem.suspected_scarf = True
                    e_mem.speed_inference_note = f"Turn {turn_index} 추월 당함 ➔ 구애스카프 경계!"
                    return f"🚨 [스피드 경고] {e_mem.speed_inference_note}"

        return None

    def _check_focus_sash_trigger(
        self,
        ally_mem: PokemonBattleMemory,
        enemy_mem: PokemonBattleMemory,
        ally_cur_hp: int,
        ally_max_hp: int,
        enemy_hp_percent: int,
    ) -> List[str]:
        """양측의 만피(100%) ➔ HP 1(1%) 생존 여부 및 기존 도구 충돌을 확인해 기합의띠 발동·소모를 판정합니다."""
        warnings: List[str] = []

        # 1. 아군 기합의띠 발동 감지 (다른 도구 장착 시 오탐 방지, 만피 100% 기준)
        ally_has_other_item = bool(ally_mem.item_ko) and ally_mem.item_ko != "기합의띠"
        if (
            not ally_has_other_item
            and ally_max_hp > 0
            and ally_mem.last_hp == ally_max_hp
            and ally_cur_hp == 1
            and ally_mem.item_status != "소모됨 ❌"
        ):
            ally_mem.item_ko = "기합의띠"
            ally_mem.item_en = "Focus Sash"
            ally_mem.item_status = "소모됨 ❌"
            warnings.append(f"🛡️ [도구 발동] 아군 {ally_mem.species_ko} 기합의띠로 1 생존! (도구 소모됨)")

        # 2. 상대 기합의띠 발동 감지 (타 도구 확정 시 덮어쓰기 방지, 만피 100% 기준)
        enemy_has_other_item = (
            enemy_mem.item_status == "확정 🔥"
            and bool(enemy_mem.item_ko)
            and enemy_mem.item_ko != "기합의띠"
        )
        if (
            not enemy_has_other_item
            and enemy_mem.last_hp_percent == 100
            and enemy_hp_percent == 1
            and enemy_mem.item_status != "소모됨 ❌"
        ):
            enemy_mem.item_ko = "기합의띠"
            enemy_mem.item_en = "Focus Sash"
            enemy_mem.item_status = "소모됨 ❌"
            enemy_mem.scarf_possible = False
            enemy_mem.suspected_scarf = False
            warnings.append(f"⚠️ [도구 발동] 상대 {enemy_mem.species_ko} 기합의띠 발동 확인! (도구 소모됨)")

        return warnings

    def on_active_event(
        self,
        ally_species_ko: str,
        enemy_species_ko: str,
        ally_cur_hp: int,
        ally_max_hp: int,
        enemy_hp_percent: int,
    ) -> List[str]:
        """BATTLE_ACTIVE(교전/기절) 발생 시 실시간 체력 변화 기반 도구 소모 추론"""
        clean_a = self.adapter.normalize_base_species_ko(ally_species_ko)
        clean_e = self.adapter.normalize_base_species_ko(enemy_species_ko)

        a_mem = self.get_or_create_memory(clean_a, is_ally=True)
        e_mem = self.get_or_create_memory(clean_e, is_ally=False)
        if clean_e and clean_e not in self.revealed_enemy_species:
            self.revealed_enemy_species.append(clean_e)

        warnings = self._check_focus_sash_trigger(
            ally_mem=a_mem,
            enemy_mem=e_mem,
            ally_cur_hp=ally_cur_hp,
            ally_max_hp=ally_max_hp,
            enemy_hp_percent=enemy_hp_percent,
        )

        a_mem.last_hp = ally_cur_hp
        e_mem.last_hp_percent = enemy_hp_percent
        return warnings

    def on_turn_update(
        self,
        turn_index: int,
        ally_species_ko: str,
        enemy_species_ko: str,
        ally_cur_hp: int,
        ally_max_hp: int,
        enemy_hp_percent: int,
        is_ally_mega: bool = False,
        is_enemy_mega: bool = False,
        ally_sample: Optional[dict] = None,
        enemy_sample: Optional[dict] = None,
        mega_species_info: Optional[dict] = None,
    ) -> List[str]:
        """
        새로운 커맨드 턴 시작 시 교체, 턴 수 누적, 가속 랭크업, 도구/특성 상태를 갱신합니다.
        """
        warnings = []
        is_new_turn = (turn_index != self.current_turn)
        self.current_turn = turn_index

        clean_a = self.adapter.normalize_base_species_ko(ally_species_ko)
        clean_e = self.adapter.normalize_base_species_ko(enemy_species_ko)

        ally_mem = self.get_or_create_memory(clean_a, is_ally=True)
        enemy_mem = self.get_or_create_memory(clean_e, is_ally=False)
        if clean_e and clean_e not in self.revealed_enemy_species:
            self.revealed_enemy_species.append(clean_e)

        ally_mem.current_form_ko = ally_species_ko
        ally_mem.current_form_en = self.adapter.to_species_en(ally_species_ko)
        enemy_mem.current_form_ko = enemy_species_ko
        enemy_mem.current_form_en = self.adapter.to_species_en(enemy_species_ko)

        # 1. 아군 교체 감지 및 필드 턴 누적
        if self.current_ally_species != clean_a:
            if self.current_ally_species and self.current_ally_species in self.ally_memories:
                prev_mem = self.ally_memories[self.current_ally_species]
                prev_mem.turns_on_field = 0
                prev_mem.boosts = Boosts()
            ally_mem.turns_on_field = 0
            ally_mem.boosts = Boosts()
            self.current_ally_species = clean_a
        elif is_new_turn:
            ally_mem.turns_on_field += 1

        # 2. 상대 교체 감지 및 필드 턴 누적
        if self.current_enemy_species != clean_e:
            if self.current_enemy_species and self.current_enemy_species in self.enemy_memories:
                prev_mem = self.enemy_memories[self.current_enemy_species]
                prev_mem.turns_on_field = 0
                prev_mem.boosts = Boosts()
            enemy_mem.turns_on_field = 0
            enemy_mem.boosts = Boosts()
            self.current_enemy_species = clean_e
        elif is_new_turn:
            enemy_mem.turns_on_field += 1

        # 아군 등록 샘플 기반 도구/특성 로드
        if ally_sample:
            if not ally_mem.ability_ko:
                ally_mem.ability_ko = ally_sample.get("ability", "")
                ally_mem.ability_en = self.adapter.to_ability_en(ally_mem.ability_ko)
                ally_mem.ability_status = "확정"
            if not ally_mem.item_ko:
                ally_mem.item_ko = ally_sample.get("item", "")
                ally_mem.item_en = self.adapter.to_item_en(ally_mem.item_ko)
                ally_mem.item_status = "확정"

        # 3. 메가진화 도구 & 특성 83종 자동 확정 (@smogon/calc 공식 메타데이터 기반)
        if is_enemy_mega or self.adapter.is_mega_species(enemy_species_ko):
            mega_stone_en = (mega_species_info or {}).get("megaStone", "")
            if mega_stone_en:
                mega_stone_ko = self.adapter.to_item_ko(mega_stone_en)
            else:
                mega_stone_ko = f"{clean_e}나이트" if not clean_e.endswith("나이트") else clean_e
            enemy_mem.item_ko = mega_stone_ko
            enemy_mem.item_en = mega_stone_en or self.adapter.to_item_en(mega_stone_ko)
            enemy_mem.item_status = "확정 🔥"
            enemy_mem.scarf_possible = False
            enemy_mem.suspected_scarf = False

            mega_ab_en = (mega_species_info or {}).get("ability", "")
            if mega_ab_en:
                enemy_mem.ability_en = mega_ab_en
                enemy_mem.ability_ko = self.adapter.to_ability_ko(mega_ab_en)
                enemy_mem.ability_status = "확정 🔥"
                if mega_ab_en in _AUTO_WEATHER_ABILITY_MAP and not self.manual_weather_override:
                    w_en, w_label = _AUTO_WEATHER_ABILITY_MAP[mega_ab_en]
                    if self.field.weather != w_en:
                        self.field.weather = w_en
                        warnings.append(
                            f"☀️ [필드 변화] 상대 {enemy_species_ko} 특성 '{enemy_mem.ability_ko}'으로 날씨 {w_label} 발동!"
                        )

        # 4. 상대 특성 '가속(Speed Boost)' 시계열 랭크업 추적 (새 턴 진입 시에만 +1 증분 누적)
        enemy_ability = enemy_mem.ability_ko or (enemy_sample.get("ability", "") if enemy_sample else "")
        if enemy_ability == "가속" or clean_e == "번치코":
            enemy_mem.ability_ko = "가속"
            enemy_mem.ability_en = "Speed Boost"
            if enemy_mem.turns_on_field == 0:
                enemy_mem.ability_status = "대기"
            else:
                if is_new_turn:
                    enemy_mem.boosts.spe = min(6, enemy_mem.boosts.spe + 1)
                boost_cnt = min(6, enemy_mem.turns_on_field)
                enemy_mem.ability_status = f"발동 (+{boost_cnt}랭크 ⚡)"

        # 5. 기합의띠 발동/소모 확인
        warnings.extend(
            self._check_focus_sash_trigger(
                ally_mem=ally_mem,
                enemy_mem=enemy_mem,
                ally_cur_hp=ally_cur_hp,
                ally_max_hp=ally_max_hp,
                enemy_hp_percent=enemy_hp_percent,
            )
        )

        enemy_mem.last_hp_percent = enemy_hp_percent
        ally_mem.last_hp = ally_cur_hp

        return warnings


class BattleAdvisor:
    """배틀 의사결정 브릿지 및 실시간 데미지·스피드·내구 역추론 브리퍼"""

    def __init__(
        self,
        bridge: Optional[CalcBridge] = None,
        adapter: Optional[DataAdapter] = None,
        my_team_path: Optional[Union[str, Path]] = None,
        meta_samples_path: Optional[Union[str, Path]] = None,
        active_team: Optional[str] = None,
        meta_store: Optional[BattleMetaStore] = None,
        use_meta_store: bool = True,
    ):
        self.bridge = bridge
        self._owns_bridge = False
        self.adapter = adapter or DataAdapter()
        self.my_team_path = Path(my_team_path or MY_TEAM_PATH)
        self.meta_samples_path = Path(meta_samples_path) if meta_samples_path else None
        self.active_team: Optional[str] = active_team
        if meta_store is not None:
            self.meta_store: Optional[BattleMetaStore] = meta_store
        elif use_meta_store:
            self.meta_store = BattleMetaStore(adapter=self.adapter, online=False)
        else:
            self.meta_store = None

        self.tracker = BattleStateTracker(self.adapter)

        self._my_team: Dict[str, Any] = {}
        self._meta_samples: Dict[str, Any] = {}
        self._speed_tier_cache: Dict[tuple, Tuple[List[Tuple[str, int, int]], Optional[int]]] = {}
        self._candidate_speed_cache: Dict[Tuple[str, int, int], int] = {}
        self._candidate_max_hp_cache: Dict[Tuple[str, int], int] = {}
        self._move_priority_cache: Dict[str, int] = {}
        self.reload_data()

    def list_teams(self) -> List[str]:
        """my_team.json에 등록된 팀 키 목록(team1, team2 등)을 반환합니다."""
        return [k for k, v in self._my_team.items() if isinstance(v, list)]

    def set_active_team(self, team_name: str) -> None:
        """활성 팀을 지정합니다."""
        if team_name not in self._my_team:
            raise ValueError(f"존재하지 않는 팀입니다: {team_name} (사용 가능: {self.list_teams()})")
        self.active_team = team_name

    def get_move_priority(self, move_ko: str) -> int:
        """기술명의 우선도를 @smogon/calc 우선도와 폴백 테이블로 조회합니다."""
        if not move_ko:
            return 0
        if move_ko in self._move_priority_cache:
            return self._move_priority_cache[move_ko]

        calc_prio = 0
        move_en = self.adapter.to_move_en(move_ko)
        if move_en and move_en != move_ko:
            try:
                bridge = self._get_or_create_bridge()
                dummy = PokemonInput(species="Pikachu", level=50)
                res = bridge.calculate(CalcRequest(attacker=dummy, defender=dummy, move=move_en, gen=0))
                if res.ok:
                    calc_prio = res.move_priority
            except Exception:
                calc_prio = 0

        prio = self.tracker.get_move_priority(move_ko, calc_priority=calc_prio)
        self._move_priority_cache[move_ko] = prio
        return prio

    def reset_session(self) -> None:
        """새 배틀 세션을 위해 상태 추적기를 초기화합니다."""
        self.tracker.reset()

    def reload_data(self) -> None:
        """내 파티 및 선택적 외부 메타 사전을 로드합니다."""
        if self.my_team_path.exists():
            with open(self.my_team_path, "r", encoding="utf-8") as f:
                self._my_team = json.load(f)
        if self.meta_samples_path and self.meta_samples_path.exists():
            with open(self.meta_samples_path, "r", encoding="utf-8") as f:
                self._meta_samples = json.load(f)

    def _get_or_create_bridge(self) -> CalcBridge:
        if self.bridge is not None and self.bridge.is_alive():
            return self.bridge
        if self.bridge is None:
            self.bridge = CalcBridge()
            self._owns_bridge = True
        if not self.bridge.is_alive():
            self.bridge.start()
        return self.bridge

    def close(self) -> None:
        """자체 생성한 브릿지가 있다면 종료합니다."""
        if self._owns_bridge and self.bridge is not None:
            self.bridge.stop()
            self.bridge = None

    def __enter__(self) -> "BattleAdvisor":
        self._get_or_create_bridge()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def find_ally_sample(self, species_ko: str) -> Optional[dict]:
        """내 파티에서 해당 한글 종족명의 샘플을 조회합니다 (active_team 우선 탐색 후 전체 폴백)."""
        clean_name = self.adapter.normalize_base_species_ko(species_ko)

        # 0. active_team이 지정되어 있으면 해당 팀만 우선 탐색
        if self.active_team and self.active_team in self._my_team:
            team_val = self._my_team[self.active_team]
            if isinstance(team_val, list):
                for member in team_val:
                    if isinstance(member, dict) and member.get("name") in (species_ko, clean_name):
                        return member
            elif isinstance(team_val, dict):
                if species_ko in team_val:
                    return team_val[species_ko]
                if clean_name in team_val:
                    return team_val[clean_name]

        # 1. 팀 단위 리스트 구조 (예: {"team1": [ {...}, ... ]}) 탐색
        for key, val in self._my_team.items():
            if isinstance(val, list):
                for member in val:
                    if isinstance(member, dict) and member.get("name") in (species_ko, clean_name):
                        return member
            elif isinstance(val, dict):
                if species_ko in val:
                    return val[species_ko]
                if clean_name in val:
                    return val[clean_name]

        # 2. 기존 개별 종족명 키 구조 호환
        if species_ko in self._my_team and self._my_team[species_ko]:
            entry = self._my_team[species_ko]
            return entry[0] if isinstance(entry, list) else entry
        if clean_name in self._my_team and self._my_team[clean_name]:
            entry = self._my_team[clean_name]
            return entry[0] if isinstance(entry, list) else entry

        return None

    def find_enemy_sample(self, species_ko: str) -> Optional[dict]:
        """상대 메타 샘플에서 해당 한글 종족명의 대표 샘플을 조회합니다."""
        if species_ko in self._meta_samples and self._meta_samples[species_ko]:
            return self._meta_samples[species_ko][0]
        base_name = self.adapter.normalize_base_species_ko(species_ko)
        if base_name in self._meta_samples and self._meta_samples[base_name]:
            return self._meta_samples[base_name][0]
        return None

    def get_enemy_meta(self, species_ko: str) -> Optional[dict]:
        """로컬 싱글 배틀 메타 캐시에서 상대 포켓몬의 통계를 조회합니다 (메가폼 자동 정규화)."""
        if self.meta_store is None:
            return None
        return self.meta_store.get_meta(species_ko, fetch_if_missing=False)

    def set_enemy_preview_team(self, species_ko_list: List[str]) -> List[str]:
        """선출 화면에서 확정된 상대 엔트리를 상태 추적기에 등록합니다."""
        return self.tracker.set_enemy_preview_team(species_ko_list)

    @staticmethod
    def _teammate_rank_weight(rank: int) -> float:
        return max(1.0, float(11 - int(rank)))

    def _get_teammate_rank_map(self, species_ko: str) -> Dict[str, int]:
        """특정 포켓몬의 메타 teammates(1~10위)를 {showdown_id: rank} 딕셔너리로 반환합니다."""
        meta = self.get_enemy_meta(species_ko)
        if not meta or self.meta_store is None:
            return {}
        rank_map: Dict[str, int] = {}
        for tm in meta.get("teammates", []):
            name = str(tm.get("name") or "")
            rk = int(tm.get("rank", 0) or 0)
            if not name or rk <= 0:
                continue
            sid = self.meta_store.resolve_showdown_id(name)
            if sid and sid not in rank_map:
                rank_map[sid] = rk
        return rank_map

    def analyze_enemy_preview(
        self, enemy_team_ko: Optional[List[str]] = None
    ) -> EnemyTeamPreviewBrief:
        """상대 선출 6마리 내부의 teammates 교차 대조로 핵심 시너지 페어·선출 유력 코어를 산출합니다."""
        if enemy_team_ko is not None:
            team_ko: List[str] = []
            seen: Set[str] = set()
            for sp in enemy_team_ko:
                clean = self.adapter.normalize_base_species_ko(sp)
                if clean and clean not in seen:
                    seen.add(clean)
                    team_ko.append(clean)
        else:
            team_ko = list(self.tracker.enemy_preview_team)

        if not team_ko or self.meta_store is None:
            return EnemyTeamPreviewBrief(enemy_team_ko=team_ko)

        sid_by_ko: Dict[str, str] = {
            ko: self.meta_store.resolve_showdown_id(ko) for ko in team_ko
        }
        tm_maps: Dict[str, Dict[str, int]] = {
            ko: self._get_teammate_rank_map(ko) for ko in team_ko
        }
        node_scores: Dict[str, float] = {ko: 0.0 for ko in team_ko}
        pairs: List[SynergyPair] = []

        for i in range(len(team_ko)):
            for j in range(i + 1, len(team_ko)):
                a = team_ko[i]
                b = team_ko[j]
                sid_a = sid_by_ko[a]
                sid_b = sid_by_ko[b]
                r_ab = tm_maps[a].get(sid_b) if sid_b else None
                r_ba = tm_maps[b].get(sid_a) if sid_a else None
                if r_ab is None and r_ba is None:
                    continue

                is_mutual = (r_ab is not None and r_ba is not None)
                base_score = (
                    (self._teammate_rank_weight(r_ab) if r_ab is not None else 0.0)
                    + (self._teammate_rank_weight(r_ba) if r_ba is not None else 0.0)
                )
                score = round(base_score * 1.25, 2) if is_mutual else round(base_score, 2)
                node_scores[a] += score
                node_scores[b] += score
                pairs.append(
                    SynergyPair(
                        species_a_ko=a,
                        species_b_ko=b,
                        rank_a_to_b=r_ab,
                        rank_b_to_a=r_ba,
                        is_mutual=is_mutual,
                        score=score,
                    )
                )

        pairs.sort(key=lambda p: (p.is_mutual, p.score), reverse=True)
        rank_by_ko = {ko: (self.meta_store.get_rank(ko) or 9999) for ko in team_ko}
        core_ranking = sorted(
            [(ko, round(sc, 2)) for ko, sc in node_scores.items()],
            key=lambda item: (-item[1], rank_by_ko[item[0]]),
        )
        predicted_lead_core = [ko for ko, _ in core_ranking[:3]]
        return EnemyTeamPreviewBrief(
            enemy_team_ko=team_ko,
            synergy_pairs=pairs,
            core_ranking=core_ranking,
            predicted_lead_core=predicted_lead_core,
        )

    def predict_enemy_backline(self, max_bring: int = 3) -> List[BacklineCandidate]:
        """이미 등장한 상대 포켓몬과 teammates 시너지가 높은 미등장 뒷라인 유력 후보를 예측합니다."""
        preview = self.tracker.enemy_preview_team
        revealed = self.tracker.revealed_enemy_species
        if (
            not preview
            or not revealed
            or len(revealed) >= max_bring
            or self.meta_store is None
        ):
            return []

        revealed_set = set(revealed)
        unrevealed = [ko for ko in preview if ko not in revealed_set]
        if not unrevealed:
            return []

        tm_revealed: Dict[str, Dict[str, int]] = {
            rev: self._get_teammate_rank_map(rev) for rev in revealed
        }
        sid_revealed: Dict[str, str] = {
            rev: self.meta_store.resolve_showdown_id(rev) for rev in revealed
        }

        candidates: List[BacklineCandidate] = []
        for cand_ko in unrevealed:
            cand_sid = self.meta_store.resolve_showdown_id(cand_ko)
            cand_tm = self._get_teammate_rank_map(cand_ko)
            total_score = 0.0
            matched: List[Tuple[str, int]] = []
            match_directions: Dict[str, str] = {}

            for rev_ko in revealed:
                r_rev_to_cand = tm_revealed[rev_ko].get(cand_sid) if cand_sid else None
                rev_sid = sid_revealed[rev_ko]
                r_cand_to_rev = cand_tm.get(rev_sid) if rev_sid else None

                if r_rev_to_cand is not None:
                    total_score += self._teammate_rank_weight(r_rev_to_cand)
                    matched.append((rev_ko, r_rev_to_cand))
                if r_cand_to_rev is not None:
                    total_score += 0.6 * self._teammate_rank_weight(r_cand_to_rev)
                    if r_rev_to_cand is None:
                        matched.append((rev_ko, r_cand_to_rev))
                if r_rev_to_cand is not None and r_cand_to_rev is not None:
                    total_score += 2.0
                    match_directions[rev_ko] = "mutual"
                elif r_rev_to_cand is not None:
                    match_directions[rev_ko] = "forward"
                elif r_cand_to_rev is not None:
                    match_directions[rev_ko] = "reverse"

            candidates.append(
                BacklineCandidate(
                    species_ko=cand_ko,
                    showdown_id=cand_sid,
                    score=round(total_score, 2),
                    matched_revealed=matched,
                    match_directions=match_directions,
                    meta_rank=self.meta_store.get_rank(cand_ko),
                )
            )

        candidates.sort(key=lambda c: (-c.score, c.meta_rank or 9999))
        return candidates

    @staticmethod
    def _pair_nature_for_spread(evs_dict: Dict[str, Any], meta_natures: List[Dict[str, Any]]) -> str:
        """주어진 SP 분배와 충돌하지 않는 최상위 픽률 성격을 자동 페어링합니다."""
        stat_keys = ("atk", "def", "spa", "spd", "spe")
        invested = {k for k in stat_keys if int(evs_dict.get(k, 0) or 0) >= 16}
        if not invested:
            invested = {k for k in stat_keys if int(evs_dict.get(k, 0) or 0) > 0}

        # Pass 1: 주 투자 능력치를 올리고 다른 투자 능력치를 깎지 않는 최상위 성격
        for nat in meta_natures:
            up = str(nat.get("stat_up") or "")
            down = str(nat.get("stat_down") or "")
            if up in invested and down not in invested:
                return str(nat.get("name") or "Serious")

        # Pass 2: 주 투자 능력치를 깎지 않는 최상위 성격
        for nat in meta_natures:
            down = str(nat.get("stat_down") or "")
            if down not in invested:
                return str(nat.get("name") or "Serious")

        # Pass 3: 최상위 성격 또는 중립 폴백
        if meta_natures:
            return str(meta_natures[0].get("name") or "Serious")
        return "Serious"

    def _resolve_enemy_species_en(self, enemy_species_ko: str, is_enemy_mega: bool = False) -> str:
        """상대 한글 종족명 및 메가진화 여부를 계산기용 정식 영문 종족명으로 변환합니다."""
        s_en = self.adapter.to_species_en(enemy_species_ko)
        mega_flag = is_enemy_mega or self.adapter.is_mega_species(enemy_species_ko)
        if mega_flag and "-mega" not in s_en.lower():
            base_ko = self.adapter.normalize_base_species_ko(enemy_species_ko)
            mega_en = self.adapter.to_species_en(f"메가{base_ko}")
            if mega_en and "-mega" in mega_en.lower():
                s_en = mega_en
        return s_en

    def _get_candidate_base_speed(self, species_en: str, spe_sp: int, nature_en: str) -> int:
        """특정 종족/SP/성격 조합의 0랭크 기본 스피드 실수치를 캐시하여 반환합니다."""
        spe_sign = _nature_sign(nature_en, "spe")
        cache_key = (species_en, int(spe_sp), spe_sign)
        if cache_key in self._candidate_speed_cache:
            return self._candidate_speed_cache[cache_key]

        bridge = self._get_or_create_bridge()
        dummy_atk = PokemonInput(species="Pikachu", level=50)
        dfn = PokemonInput(
            species=species_en,
            level=50,
            nature=nature_en,
            evs=StatSpread(spe=int(spe_sp)),
        )
        res = bridge.calculate(CalcRequest(attacker=dummy_atk, defender=dfn, move="Tackle", gen=0))
        val = int(res.defender_raw_stats.get("spe", 100)) if res.ok else 100
        self._candidate_speed_cache[cache_key] = val
        return val

    def _get_candidate_max_hp(self, species_en: str, hp_sp: int) -> int:
        """특정 종족/HP SP 조합의 최대 HP 실수치를 캐시하여 반환합니다."""
        cache_key = (species_en, int(hp_sp))
        if cache_key in self._candidate_max_hp_cache:
            return self._candidate_max_hp_cache[cache_key]

        bridge = self._get_or_create_bridge()
        dummy_atk = PokemonInput(species="Pikachu", level=50)
        dfn = PokemonInput(
            species=species_en,
            level=50,
            evs=StatSpread(hp=int(hp_sp)),
        )
        res = bridge.calculate(CalcRequest(attacker=dummy_atk, defender=dfn, move="Tackle", gen=0))
        val = int(res.defender_stats.get("hp", 150)) if res.ok else 150
        self._candidate_max_hp_cache[cache_key] = val
        return val

    @staticmethod
    def _axis_signature(axis: str, evs: StatSpread, nature_en: str) -> tuple:
        """축별(물리내구/특수내구/물리공격/특수공격/바디프레스) 중복 판별 시그니처를 반환합니다."""
        if axis == "phys_def":
            return (evs.hp, evs.def_, _nature_sign(nature_en, "def"))
        if axis == "spec_def":
            return (evs.hp, evs.spd, _nature_sign(nature_en, "spd"))
        if axis == "phys_atk":
            return (evs.atk, _nature_sign(nature_en, "atk"))
        if axis == "spec_atk":
            return (evs.spa, _nature_sign(nature_en, "spa"))
        if axis == "body_press_atk":
            return (evs.def_, _nature_sign(nature_en, "def"))
        return (evs.hp, evs.def_, _nature_sign(nature_en, "def"))

    @staticmethod
    def _reference_specs_for_axis(axis: str) -> List[Tuple[str, str, str, StatSpread]]:
        """축별 기본 기준축 3종 (case_id, ref_kind, nature_en, StatSpread)을 반환합니다."""
        if axis == "phys_def":
            return [
                ("ref_none", "무보정", "Serious", StatSpread()),
                ("ref_semi", "준보정", "Serious", StatSpread(hp=32, def_=32)),
                ("ref_max", "극보정", "Impish", StatSpread(hp=32, def_=32)),
            ]
        if axis == "spec_def":
            return [
                ("ref_none", "무보정", "Serious", StatSpread()),
                ("ref_semi", "준보정", "Serious", StatSpread(hp=32, spd=32)),
                ("ref_max", "극보정", "Calm", StatSpread(hp=32, spd=32)),
            ]
        if axis == "phys_atk":
            return [
                ("ref_none", "무보정", "Serious", StatSpread()),
                ("ref_semi", "준보정", "Serious", StatSpread(atk=32)),
                ("ref_max", "극보정", "Adamant", StatSpread(atk=32)),
            ]
        if axis == "spec_atk":
            return [
                ("ref_none", "무보정", "Serious", StatSpread()),
                ("ref_semi", "준보정", "Serious", StatSpread(spa=32)),
                ("ref_max", "극보정", "Modest", StatSpread(spa=32)),
            ]
        if axis == "body_press_atk":
            return [
                ("ref_none", "무보정", "Serious", StatSpread()),
                ("ref_semi", "준보정", "Serious", StatSpread(def_=32)),
                ("ref_max", "극보정", "Impish", StatSpread(def_=32)),
            ]
        return [
            ("ref_none", "무보정", "Serious", StatSpread()),
            ("ref_semi", "준보정", "Serious", StatSpread(hp=32, def_=32)),
            ("ref_max", "극보정", "Impish", StatSpread(hp=32, def_=32)),
        ]

    def _apply_deduction_filters(
        self,
        candidates: List[EnemySpreadCandidate],
        enemy_mem: PokemonBattleMemory,
        axis: str,
    ) -> None:
        """인게임 스피드 역추론 및 물리/특수 내구 역산과 모순되는 후보를 배제 표시합니다."""
        phys_cands = enemy_mem.inferred_phys_bulk_candidates
        spec_cands = enemy_mem.inferred_spec_bulk_candidates
        all_bulk_cands = (phys_cands or set()) | (spec_cands or set())

        require_h32 = bool(all_bulk_cands) and all(lbl.startswith("H32") for lbl in all_bulk_cands)
        require_h2 = bool(all_bulk_cands) and all(lbl.startswith("H2") for lbl in all_bulk_cands)

        for cand in candidates:
            reasons: List[str] = []

            # 1. 스피드 역추론 필터 (메타 후보 대상)
            if cand.source in ("meta", "meta+reference") and cand.base_spe is not None:
                if (
                    enemy_mem.max_possible_base_spe is not None
                    and cand.base_spe > enemy_mem.max_possible_base_spe
                ):
                    reasons.append(f"선공 역추론 배제 (S{cand.base_spe} > {enemy_mem.max_possible_base_spe})")
                elif enemy_mem.min_possible_base_spe is not None:
                    if not enemy_mem.scarf_possible and cand.base_spe < enemy_mem.min_possible_base_spe:
                        reasons.append(f"후공 역추론 배제 (S{cand.base_spe} < {enemy_mem.min_possible_base_spe})")
                    elif enemy_mem.scarf_possible and int(cand.base_spe * 1.5) < enemy_mem.min_possible_base_spe:
                        reasons.append(f"후공 역추론 배제 (스카프 S{int(cand.base_spe * 1.5)} < {enemy_mem.min_possible_base_spe})")

            # 2. 내구 역산 필터 (공유 HP 축 + B/D 축; 순수 공격 기준축은 HP/B/D=0이므로 제외)
            is_def_axis = axis in ("phys_def", "spec_def")
            apply_bulk = is_def_axis or (cand.source in ("meta", "meta+reference"))
            if apply_bulk and all_bulk_cands:
                if require_h32 and cand.evs.hp < 16:
                    reasons.append("내구 역산 배제 (H32 필요)")
                elif require_h2 and cand.evs.hp > 16:
                    reasons.append("내구 역산 배제 (H투자 배제)")

                if (axis == "phys_def" or cand.source in ("meta", "meta+reference")) and phys_cands:
                    has_b0 = any("B0" in lbl for lbl in phys_cands)
                    has_b32 = any("B32" in lbl for lbl in phys_cands)
                    only_b32_plus = all("B32+" in lbl for lbl in phys_cands)
                    if not has_b0 and cand.evs.def_ < 16:
                        reasons.append("물리내구 역산 배제 (B32 필요)")
                    elif only_b32_plus and _nature_sign(cand.nature_en, "def") < 1:
                        reasons.append("물리내구 역산 배제 (B+성격 필요)")
                    elif not has_b32 and cand.evs.def_ > 16:
                        reasons.append("물리내구 역산 배제 (B투자 배제)")

                if (axis == "spec_def" or cand.source in ("meta", "meta+reference")) and spec_cands:
                    has_d0 = any("D0" in lbl for lbl in spec_cands)
                    has_d32 = any("D32" in lbl for lbl in spec_cands)
                    only_d32_plus = all("D32+" in lbl for lbl in spec_cands)
                    if not has_d0 and cand.evs.spd < 16:
                        reasons.append("특수내구 역산 배제 (D32 필요)")
                    elif only_d32_plus and _nature_sign(cand.nature_en, "spd") < 1:
                        reasons.append("특수내구 역산 배제 (D+성격 필요)")
                    elif not has_d32 and cand.evs.spd > 16:
                        reasons.append("특수내구 역산 배제 (D투자 배제)")

            if reasons:
                cand.is_eliminated = True
                cand.elim_reason = " / ".join(reasons)

    def build_enemy_candidates(
        self,
        enemy_species_ko: str,
        axis: str = "phys_def",
        is_enemy_mega: bool = False,
        max_cases: int = 6,
        base_meta_count: int = 3,
        max_meta_rank: int = 6,
    ) -> List[EnemySpreadCandidate]:
        """
        메타 상위 1~3위 + 기준축 3종(무보정/준보정/극보정) = 최대 6케이스 후보를 생성합니다.
        1~3위 중 기준축과 중복되는 케이스가 있으면 최대 6위까지 확장해 고유 케이스를 채웁니다.
        """
        ref_specs = self._reference_specs_for_axis(axis)
        ref_cands: List[EnemySpreadCandidate] = []
        ref_by_sig: Dict[tuple, EnemySpreadCandidate] = {}

        for case_id, ref_kind, nat_en, evs in ref_specs:
            nat_ko = self.adapter.to_nature_ko(nat_en)
            cand = EnemySpreadCandidate(
                case_id=case_id,
                label=f"{ref_kind} ({_format_evs_short(evs)} {nat_ko})",
                source="reference",
                ref_kind=ref_kind,
                nature_en=nat_en,
                nature_ko=nat_ko,
                evs=evs,
            )
            sig = self._axis_signature(axis, evs, nat_en)
            ref_cands.append(cand)
            ref_by_sig[sig] = cand

        meta = self.get_enemy_meta(enemy_species_ko)
        extra_meta_cands: List[EnemySpreadCandidate] = []
        if meta and meta.get("spreads"):
            meta_natures = meta.get("natures", [])
            seen_meta_sigs: Set[tuple] = set()
            target_extra = max(0, min(base_meta_count, max_cases - len(ref_cands)))

            for sp in meta.get("spreads", [])[:max_meta_rank]:
                m_rank = int(sp.get("rank", 0) or 0)
                m_pct = float(sp.get("pct", 0.0) or 0.0)
                evs_dict = sp.get("evs") or {}
                nat_en = self._pair_nature_for_spread(evs_dict, meta_natures)
                nat_ko = self.adapter.to_nature_ko(nat_en)
                evs = _spread_from_dict(evs_dict)
                sig = self._axis_signature(axis, evs, nat_en)

                if sig in ref_by_sig:
                    ref_cand = ref_by_sig[sig]
                    if ref_cand.meta_rank is None:
                        ref_cand.source = "meta+reference"
                        ref_cand.meta_rank = m_rank
                        ref_cand.meta_pct = m_pct
                        ref_cand.nature_en = nat_en
                        ref_cand.nature_ko = nat_ko
                        ref_cand.evs = evs
                        ref_cand.label = (
                            f"{ref_cand.ref_kind}·메타{m_rank}위 "
                            f"({_format_evs_short(evs)} {nat_ko} {m_pct:.1f}%)"
                        )
                    continue

                if sig in seen_meta_sigs:
                    continue
                seen_meta_sigs.add(sig)

                extra_meta_cands.append(
                    EnemySpreadCandidate(
                        case_id=f"meta_{m_rank}",
                        label=f"메타{m_rank}위 ({_format_evs_short(evs)} {nat_ko} {m_pct:.1f}%)",
                        source="meta",
                        meta_rank=m_rank,
                        meta_pct=m_pct,
                        nature_en=nat_en,
                        nature_ko=nat_ko,
                        evs=evs,
                    )
                )
                if len(extra_meta_cands) >= target_extra:
                    break

        # 메타 태그가 있는 후보(순위순) + 나머지 기준축(무보정/준보정/극보정 순) 정렬
        meta_tagged = [c for c in ref_cands if c.meta_rank is not None] + extra_meta_cands
        meta_tagged.sort(key=lambda c: c.meta_rank if c.meta_rank is not None else 999)
        pure_refs = [c for c in ref_cands if c.meta_rank is None]
        candidates = (meta_tagged + pure_refs)[:max_cases]

        species_en = self._resolve_enemy_species_en(enemy_species_ko, is_enemy_mega=is_enemy_mega)
        for cand in candidates:
            if cand.source in ("meta", "meta+reference"):
                cand.base_spe = self._get_candidate_base_speed(
                    species_en=species_en,
                    spe_sp=cand.evs.spe,
                    nature_en=cand.nature_en,
                )

        enemy_mem = self.tracker.get_or_create_memory(enemy_species_ko, is_ally=False)
        self._apply_deduction_filters(candidates, enemy_mem, axis)
        return candidates

    def _translate_ko_desc(self, full_desc: str) -> str:
        """쇼다운 KO 문구를 직관적인 한국어 문구로 번역/정제"""
        if "guaranteed OHKO" in full_desc or "100% chance to OHKO" in full_desc:
            return "💥 확정 1타 (KO)"
        if "chance to OHKO" in full_desc:
            return "🎲 난수 1타 (OHKO 가능)"
        if "guaranteed 2HKO" in full_desc:
            return "⚔️ 확정 2타"
        if "chance to 2HKO" in full_desc:
            return "🎲 난수 2타"
        if "guaranteed 3HKO" in full_desc:
            return "🛡️ 확정 3타"
        if "효과 없음" in full_desc:
            return "❌ 무효 (0배)"
        return ""

    @staticmethod
    def _parse_damage_range(damage_val: Any) -> tuple[int, int]:
        """
        쇼다운 계산기 damage 결과에서 (min_dmg, max_dmg) 추출
        단타(1D 리스트), 다단히트(2D 리스트: Scale Shot 등), 단일 정수 모두 안전 처리
        """
        if not damage_val:
            return (0, 0)
        if isinstance(damage_val, (int, float)):
            v = int(damage_val)
            return (v, v)
        if isinstance(damage_val, list):
            if len(damage_val) == 0:
                return (0, 0)
            # 다단히트: [[min1, ..., max1], [min2, ..., max2], ...]
            if isinstance(damage_val[0], (list, tuple)):
                min_d = sum(int(hit[0]) for hit in damage_val if hit)
                max_d = sum(int(hit[-1]) for hit in damage_val if hit)
                return (min_d, max_d)
            # 단타: [min, ..., max]
            return (int(damage_val[0]), int(damage_val[-1]))
        return (0, 0)

    @staticmethod
    def _parse_damage_range_hits(damage_val: Any, hit_count: int = 0) -> tuple[int, int]:
        """다단히트 기술에서 실측 타수(hit_count)를 반영한 합산 (min_dmg, max_dmg) 추출"""
        if hit_count <= 0 or not isinstance(damage_val, list) or not damage_val:
            return BattleAdvisor._parse_damage_range(damage_val)
        if isinstance(damage_val[0], (list, tuple)):
            min_total = 0
            max_total = 0
            for idx in range(hit_count):
                hit_roll = damage_val[idx] if idx < len(damage_val) else damage_val[-1]
                if hit_roll:
                    min_total += int(hit_roll[0])
                    max_total += int(hit_roll[-1])
            return (min_total, max_total)
        # 단타 리스트가 온 경우 단타×타수 (보통 발생 안 함)
        min1, max1 = BattleAdvisor._parse_damage_range(damage_val)
        return (min1, max1)

    def calc_enemy_speed_specs(
        self,
        species_en: str,
        enemy_boosts: Optional[Boosts] = None,
        enemy_ability: Optional[str] = None,
        enemy_status: Optional[str] = None,
        field: Optional[FieldInput] = None,
        include_scarf: bool = True,
    ) -> Tuple[List[Tuple[str, int, int]], Optional[int]]:
        """
        @smogon/calc 를 통해 상대 종족의 티어별 (라벨, 0랭크 기본스피드, 랭크·도구·특성·필드·상태 반영 최종스피드) 및
        최속 스카프 참고 스피드를 직접 산출합니다 (동일 조건은 캐시에서 반환).
        """
        b = enemy_boosts or Boosts()
        boosts_key = (b.atk, b.def_, b.spa, b.spd, b.spe)
        cache_key = (
            species_en,
            boosts_key,
            enemy_ability or "",
            enemy_status or "",
            (field.weather if field else "") or "",
            (field.terrain if field else "") or "",
            bool(field.enemy_tailwind) if field else False,
            include_scarf,
        )
        if cache_key in self._speed_tier_cache:
            cached_tiers, cached_scarf = self._speed_tier_cache[cache_key]
            return list(cached_tiers), cached_scarf

        bridge = self._get_or_create_bridge()
        dummy_atk = PokemonInput(species="Pikachu", level=50)
        move_en = self.adapter.to_move_en("몸통박치기") or "Tackle"

        configs = [
            ("최속", "Jolly", StatSpread(spe=32), None),
            ("준속", "Serious", StatSpread(spe=32), None),
            ("S0", "Serious", StatSpread(spe=0), None),
        ]
        tiers: List[Tuple[str, int, int]] = []
        for label, nat, evs, item in configs:
            dfn = PokemonInput(
                species=species_en,
                level=50,
                nature=nat,
                evs=evs,
                boosts=enemy_boosts,
                ability=enemy_ability,
                status=enemy_status,
                item=item,
            )
            res = bridge.calculate(CalcRequest(attacker=dummy_atk, defender=dfn, move=move_en, field=field, gen=0))
            if res.ok:
                raw_spe = int(res.defender_raw_stats.get("spe", 100))
                eff_spe = int(res.defender_stats.get("spe", raw_spe))
            else:
                raw_spe, eff_spe = 100, 100
            tiers.append((label, raw_spe, eff_spe))

        scarf_spe: Optional[int] = None
        if include_scarf:
            dfn_scarf = PokemonInput(
                species=species_en,
                level=50,
                nature="Jolly",
                evs=StatSpread(spe=32),
                boosts=enemy_boosts,
                ability=enemy_ability,
                status=enemy_status,
                item="Choice Scarf",
            )
            res_s = bridge.calculate(CalcRequest(attacker=dummy_atk, defender=dfn_scarf, move=move_en, field=field, gen=0))
            if res_s.ok:
                scarf_spe = int(res_s.defender_stats.get("spe", 150))

        self._speed_tier_cache[cache_key] = (list(tiers), scarf_spe)
        return tiers, scarf_spe

    def _build_ally_input(self, ally_species_ko: str, is_ally_mega: bool = False) -> Tuple[Optional[dict], PokemonInput]:
        ally_sample = self.find_ally_sample(ally_species_ko)
        ally_mem = self.tracker.get_or_create_memory(ally_species_ko, is_ally=True)
        if ally_sample:
            ally_input = self.adapter.sample_to_pokemon_input(ally_sample, use_mega=is_ally_mega)
        else:
            s_en = self.adapter.to_species_en(ally_species_ko)
            nature_ko = "명랑" if "Timid" not in s_en else "겁쟁이"
            ally_input = PokemonInput(
                species=s_en,
                level=50,
                nature=self.adapter.to_nature_en(nature_ko),
                evs=StatSpread(hp=2, atk=32, spe=32),
            )
        if ally_mem.item_status == "소모됨 ❌":
            ally_input.item = None
        ally_input.boosts = ally_mem.boosts
        ally_input.status = ally_mem.status
        return ally_sample, ally_input

    def infer_enemy_bulk(
        self,
        ally_species_ko: str,
        enemy_species_ko: str,
        move_ko: str,
        damage_pct: int,
        hit_count: int = 0,
        ally_boosts: Optional[Boosts] = None,
        enemy_boosts: Optional[Boosts] = None,
        is_ally_mega: bool = False,
        is_enemy_mega: bool = False,
    ) -> Optional[str]:
        """
        실제 교전 후 상대방의 HP 감소량(%)과 아군 공격 기술/타수를 바탕으로
        상대의 내구 노력치 프리셋 범위(딜러형 vs H풀 vs HB/HD 막이)를 역추론합니다.
        """
        if damage_pct <= 0 or damage_pct >= 100 or not move_ko:
            return None

        move_en = self.adapter.to_move_en(move_ko)
        if not move_en or move_en == move_ko:
            return None

        bridge = self._get_or_create_bridge()
        _, ally_input = self._build_ally_input(ally_species_ko, is_ally_mega=is_ally_mega)
        if ally_boosts is not None:
            ally_input.boosts = ally_boosts

        enemy_mem = self.tracker.get_or_create_memory(enemy_species_ko, is_ally=False)
        enemy_en = self.adapter.to_species_en(enemy_species_ko)
        if is_enemy_mega and "-mega" not in enemy_en.lower():
            base_ko = self.adapter.normalize_base_species_ko(enemy_species_ko)
            mega_en = self.adapter.to_species_en(f"메가{base_ko}")
            if mega_en and "-mega" in mega_en.lower():
                enemy_en = mega_en

        # 먼저 카테고리(물리 vs 특수) 판별 (현재 필드 위 포켓몬이므로 입장 장판 제외)
        active_field = self.tracker.field.without_entry_hazards()
        probe_def = PokemonInput(
            species=enemy_en,
            level=50,
            boosts=enemy_boosts,
            status=enemy_mem.status,
        )
        probe_res = bridge.calculate(
            CalcRequest(attacker=ally_input, defender=probe_def, move=move_en, field=active_field, gen=0)
        )
        if not probe_res.ok or probe_res.move_category == "Status":
            return None

        is_physical = (probe_res.move_category == "Physical")
        presets = _PHYSICAL_BULK_PRESETS if is_physical else _SPECIAL_BULK_PRESETS

        matched: List[Tuple[str, str, StatSpread]] = []
        tol = 2.5  # 인게임 퍼센트 내림/반올림 및 난수 여유 오차

        for label, nat_ko, evs in presets:
            dfn = PokemonInput(
                species=enemy_en,
                level=50,
                nature=self.adapter.to_nature_en(nat_ko),
                evs=evs,
                boosts=enemy_boosts,
                status=enemy_mem.status,
            )
            if enemy_mem.item_status == "확정 🔥" and enemy_mem.item_en:
                dfn.item = enemy_mem.item_en
            if enemy_mem.ability_status == "확정 🔥" and enemy_mem.ability_en:
                dfn.ability = enemy_mem.ability_en
            res = bridge.calculate(
                CalcRequest(attacker=ally_input, defender=dfn, move=move_en, field=active_field, gen=0)
            )
            if not res.ok:
                continue
            max_hp = int(res.defender_stats.get("hp", 150))
            if hit_count > 0:
                min_d, max_d = self._parse_damage_range_hits(res.damage, hit_count=hit_count)
            elif isinstance(res.damage, list) and res.damage and isinstance(res.damage[0], (list, tuple)):
                # 다단히트 타수 미상 시 최소 2타 ~ 최대 5타 범위 검사
                min_d, _ = self._parse_damage_range_hits(res.damage, hit_count=2)
                _, max_d = self._parse_damage_range_hits(res.damage, hit_count=5)
            else:
                min_d, max_d = self._parse_damage_range(res.damage)

            if max_d <= 0:
                continue
            min_pct = (min_d / float(max_hp)) * 100.0
            max_pct = (max_d / float(max_hp)) * 100.0
            if (min_pct - tol) <= float(damage_pct) <= (max_pct + tol):
                matched.append((label, nat_ko, evs))

        if not matched:
            return None

        # 반대쪽 축(물리 <-> 특수)에서 이미 HP가 좁혀진 경우 HP 접두사(H2 vs H32) 공유 필터링
        other_cands = (
            enemy_mem.inferred_spec_bulk_candidates
            if is_physical
            else enemy_mem.inferred_phys_bulk_candidates
        )
        if other_cands:
            other_hp_tags = {lbl.split(" ")[0] for lbl in other_cands}
            hp_filtered = [m for m in matched if m[0].split(" ")[0] in other_hp_tags]
            if hp_filtered:
                matched = hp_filtered

        # 같은 축 기존 후보와 교집합으로만 좁히기 (불확실한 관측으로 범위가 다시 넓어지지 않게 방지)
        cur_axis_cands = (
            enemy_mem.inferred_phys_bulk_candidates
            if is_physical
            else enemy_mem.inferred_spec_bulk_candidates
        )
        if cur_axis_cands is None:
            if len(matched) == len(presets):
                return None
        else:
            narrowed = [m for m in matched if m[0] in cur_axis_cands]
            if not narrowed:
                return None
            if len(narrowed) >= len(cur_axis_cands):
                # 이미 같거나 더 정밀한 범위가 확정되어 있으므로 덮어쓰기/중복 경고 생략
                return None
            matched = narrowed

        new_axis_set = {m[0] for m in matched}
        cur_hp_tags = {m[0].split(" ")[0] for m in matched}

        # 일치하는 프리셋 범위 요약
        short_names = [m[0].split(" ")[0] + " " + m[0].split(" ")[1] for m in matched]
        range_str = " ~ ".join([short_names[0], short_names[-1]]) if len(short_names) > 1 else short_names[0]
        hits_tag = f" {hit_count}타" if hit_count > 0 else ""
        axis_desc = f"{range_str} ({move_ko}{hits_tag} {damage_pct}% 피해)"

        if is_physical:
            enemy_mem.inferred_phys_bulk_candidates = new_axis_set
            enemy_mem.inferred_phys_bulk_desc = axis_desc
            if enemy_mem.inferred_spec_bulk_candidates:
                synced = {lbl for lbl in enemy_mem.inferred_spec_bulk_candidates if lbl.split(" ")[0] in cur_hp_tags}
                if synced:
                    enemy_mem.inferred_spec_bulk_candidates = synced
        else:
            enemy_mem.inferred_spec_bulk_candidates = new_axis_set
            enemy_mem.inferred_spec_bulk_desc = axis_desc
            if enemy_mem.inferred_phys_bulk_candidates:
                synced = {lbl for lbl in enemy_mem.inferred_phys_bulk_candidates if lbl.split(" ")[0] in cur_hp_tags}
                if synced:
                    enemy_mem.inferred_phys_bulk_candidates = synced

        phys_cands = enemy_mem.inferred_phys_bulk_candidates
        spec_cands = enemy_mem.inferred_spec_bulk_candidates
        enemy_mem.inferred_bulk_candidates = (phys_cands or set()) | (spec_cands or set())

        if enemy_mem.inferred_phys_bulk_desc and enemy_mem.inferred_spec_bulk_desc:
            bulk_desc = f"{enemy_mem.inferred_phys_bulk_desc} / {enemy_mem.inferred_spec_bulk_desc}"
        else:
            bulk_desc = axis_desc

        # 최종 대표 내구 스펙 합성 (양쪽 축이 모두 있으면 HP/B/D 병합, 한쪽만 있으면 해당 축 대표 프리셋)
        if phys_cands and spec_cands:
            p_rep = next((p for p in _PHYSICAL_BULK_PRESETS if p[0] in phys_cands), matched[0])
            s_rep = next((p for p in _SPECIAL_BULK_PRESETS if p[0] in spec_cands), matched[0])
            p_lbl, p_nat, p_evs = p_rep
            s_lbl, s_nat, s_evs = s_rep
            hp_val = max(p_evs.hp, s_evs.hp)
            def_val = min(p_evs.def_, max(0, 66 - hp_val))
            spd_val = min(s_evs.spd, max(0, 66 - hp_val - def_val))
            rem_atk = max(0, 66 - (hp_val + def_val + spd_val))
            rep_evs = StatSpread(hp=hp_val, atk=rem_atk, def_=def_val, spa=0, spd=spd_val, spe=0)
            if "B32+" in p_lbl:
                rep_nat = p_nat
            elif "D32+" in s_lbl:
                rep_nat = s_nat
            else:
                rep_nat = matched[0][1]
        else:
            _, rep_nat, rep_evs = matched[0]

        enemy_mem.inferred_bulk_label = bulk_desc
        enemy_mem.inferred_defender_nature = rep_nat
        enemy_mem.inferred_defender_evs = rep_evs
        enemy_mem.bulk_inference_note = f"🛡️ [내구 역산] 상대 {enemy_species_ko}: {axis_desc}"
        return enemy_mem.bulk_inference_note

    def set_field(self, **kwargs: Any) -> FieldInput:
        """날씨/필드/트릭룸/벽/순풍/스텔스록 등 필드 상태를 수동 지정합니다."""
        for k, v in kwargs.items():
            if not hasattr(self.tracker.field, k):
                raise ValueError(f"알 수 없는 필드 속성입니다: {k}")
            setattr(self.tracker.field, k, v)
            if k == "weather":
                self.tracker.manual_weather_override = True
        return self.tracker.field

    def clear_field(self) -> FieldInput:
        """필드 상태 및 수동 날씨 오버라이드를 초기화합니다."""
        self.tracker.field = FieldInput()
        self.tracker.manual_weather_override = False
        return self.tracker.field

    def set_pokemon_boosts(self, species_ko: str, is_ally: bool = False, **boosts: int) -> Boosts:
        """특정 포켓몬의 능력치 랭크(-6~+6)를 수동 지정합니다."""
        mem = self.tracker.get_or_create_memory(species_ko, is_ally=is_ally)
        alias = {"def": "def_"}
        for k, v in boosts.items():
            attr = alias.get(k, k)
            if not hasattr(mem.boosts, attr):
                raise ValueError(f"알 수 없는 랭크 속성입니다: {k}")
            setattr(mem.boosts, attr, max(-6, min(6, int(v))))
        return mem.boosts

    def set_pokemon_status(self, species_ko: str, is_ally: bool = False, status: Optional[str] = None) -> None:
        """특정 포켓몬의 상태이상('brn', 'par', 'psn', 'tox', 'slp', 'frz', None)을 수동 지정합니다."""
        mem = self.tracker.get_or_create_memory(species_ko, is_ally=is_ally)
        mem.status = status or None

    def set_enemy_override(
        self,
        species_ko: str,
        item_ko: Optional[str] = None,
        ability_ko: Optional[str] = None,
        bulk_preset: Optional[str] = None,
        add_move_ko: Optional[str] = None,
    ) -> PokemonBattleMemory:
        """GUI에서 상대 도구/특성/내구 프리셋/확인된 기술을 수동 보정합니다."""
        mem = self.tracker.get_or_create_memory(species_ko, is_ally=False)

        if item_ko is not None:
            if item_ko == "":
                mem.item_ko = ""
                mem.item_en = ""
                mem.item_status = "추정"
                mem.scarf_possible = True
            else:
                mem.item_ko = item_ko
                mem.item_en = self.adapter.to_item_en(item_ko)
                mem.item_status = "확정 🔥"
                if item_ko != "구애스카프":
                    mem.scarf_possible = False
                    mem.suspected_scarf = False

        if ability_ko is not None:
            if ability_ko == "":
                mem.ability_ko = ""
                mem.ability_en = ""
                mem.ability_status = "추정"
            else:
                mem.ability_ko = ability_ko
                mem.ability_en = self.adapter.to_ability_en(ability_ko)
                mem.ability_status = "확정 🔥"

        if bulk_preset is not None:
            if bulk_preset == "":
                mem.inferred_bulk_label = ""
                mem.inferred_bulk_candidates = None
                mem.inferred_phys_bulk_candidates = None
                mem.inferred_spec_bulk_candidates = None
                mem.inferred_phys_bulk_desc = ""
                mem.inferred_spec_bulk_desc = ""
                mem.inferred_defender_nature = None
                mem.inferred_defender_evs = None
                mem.bulk_inference_note = ""
            else:
                key = " ".join(bulk_preset.strip().split()[:2])
                if key not in _BULK_OVERRIDE_PRESETS:
                    raise ValueError(f"지원하지 않는 내구 프리셋입니다: {bulk_preset} (지원: {list(_BULK_OVERRIDE_PRESETS.keys())})")
                label, nat_ko, evs = _BULK_OVERRIDE_PRESETS[key]
                mem.inferred_bulk_label = f"{key} (수동 지정)"
                mem.inferred_bulk_candidates = {label}
                if " B" in key:
                    mem.inferred_phys_bulk_candidates = {label}
                    mem.inferred_spec_bulk_candidates = None
                    mem.inferred_phys_bulk_desc = mem.inferred_bulk_label
                    mem.inferred_spec_bulk_desc = ""
                else:
                    mem.inferred_phys_bulk_candidates = None
                    mem.inferred_spec_bulk_candidates = {label}
                    mem.inferred_phys_bulk_desc = ""
                    mem.inferred_spec_bulk_desc = mem.inferred_bulk_label
                mem.inferred_defender_nature = nat_ko
                mem.inferred_defender_evs = evs
                mem.bulk_inference_note = f"🛡️ [내구 수동 지정] 상대 {mem.species_ko}: {key}"

        if add_move_ko:
            if add_move_ko not in mem.used_moves:
                mem.used_moves.append(add_move_ko)

        return mem

    def get_battle_snapshot(self) -> dict:
        """GUI 및 외부 소비자용 JSON 직렬화 가능한 배틀 상태 스냅샷을 반환합니다."""
        def _serialize_mem(m: PokemonBattleMemory) -> dict:
            d = asdict(m)
            for set_key in (
                "inferred_bulk_candidates",
                "inferred_phys_bulk_candidates",
                "inferred_spec_bulk_candidates",
            ):
                if d.get(set_key) is not None:
                    d[set_key] = sorted(d[set_key])
            return d

        return {
            "current_turn": self.tracker.current_turn,
            "active_team": self.active_team,
            "active_ally": self.tracker.current_ally_species,
            "active_enemy": self.tracker.current_enemy_species,
            "enemy_preview_team": list(self.tracker.enemy_preview_team),
            "revealed_enemy_species": list(self.tracker.revealed_enemy_species),
            "field": asdict(self.tracker.field),
            "manual_weather_override": self.tracker.manual_weather_override,
            "ally_memories": {k: _serialize_mem(v) for k, v in self.tracker.ally_memories.items()},
            "enemy_memories": {k: _serialize_mem(v) for k, v in self.tracker.enemy_memories.items()},
        }

    def evaluate_turn(
        self,
        ally_species_ko: str,
        enemy_species_ko: str,
        ally_cur_hp: int,
        ally_max_hp: int,
        enemy_hp_percent: int,
        turn_index: Optional[int] = None,
        timestamp_sec: float = 0.0,
        is_ally_mega: bool = False,
        is_enemy_mega: bool = False,
        extra_warnings: Optional[List[str]] = None,
        simulate_ally_mega: bool = False,
    ) -> TurnDecisionBrief:
        """
        한 턴의 실시간 데미지 및 다중 스피드 티어/내구 역추론 의사결정 브리핑을 생성합니다.
        """
        bridge = self._get_or_create_bridge()

        # 1. 아군 샘플 로드 (상대 샘플은 메타 미연동 원칙에 따라 비움)
        ally_sample = self.find_ally_sample(ally_species_ko)
        enemy_sample = self.find_enemy_sample(enemy_species_ko)

        # 메가진화 공식 메타데이터(메가스톤·특성) 조회
        enemy_mega_flag = is_enemy_mega or self.adapter.is_mega_species(enemy_species_ko)
        mega_info: Optional[dict] = None
        if enemy_mega_flag:
            enemy_mega_en = self.adapter.to_species_en(enemy_species_ko)
            if "-mega" not in enemy_mega_en.lower():
                base_ko = self.adapter.normalize_base_species_ko(enemy_species_ko)
                cand_mega_en = self.adapter.to_species_en(f"메가{base_ko}")
                if cand_mega_en and "-mega" in cand_mega_en.lower():
                    enemy_mega_en = cand_mega_en
            if "-mega" in enemy_mega_en.lower():
                mega_info = bridge.get_species_info(enemy_mega_en, gen=0)

        # 2. 실시간 시계열 상태 추적 (교체 감지, 턴수 누적, 가속 랭크업, 도구/특성 상태 갱신)
        turn_num = turn_index if turn_index is not None else 1
        warnings = self.tracker.on_turn_update(
            turn_index=turn_num,
            ally_species_ko=ally_species_ko,
            enemy_species_ko=enemy_species_ko,
            ally_cur_hp=ally_cur_hp,
            ally_max_hp=ally_max_hp,
            enemy_hp_percent=enemy_hp_percent,
            is_ally_mega=is_ally_mega,
            is_enemy_mega=enemy_mega_flag,
            ally_sample=ally_sample,
            enemy_sample=enemy_sample,
            mega_species_info=mega_info,
        )
        if extra_warnings:
            for ew in extra_warnings:
                if ew and ew not in warnings:
                    warnings.append(ew)

        ally_mem = self.tracker.get_or_create_memory(ally_species_ko, is_ally=True)
        enemy_mem = self.tracker.get_or_create_memory(enemy_species_ko, is_ally=False)

        # 아군 PokemonInput 구성 (simulate_ally_mega=True면 상태 오염 없이 메가폼 계산 시뮬레이션)
        use_ally_mega = is_ally_mega or simulate_ally_mega
        _, ally_input = self._build_ally_input(ally_species_ko, is_ally_mega=use_ally_mega)

        # 상대 PokemonInput 구성 (역추론된 내구 스펙 우선 반영, 없으면 기본 스펙)
        if enemy_sample:
            enemy_input = self.adapter.sample_to_pokemon_input(enemy_sample, use_mega=enemy_mega_flag)
        else:
            s_en = self.adapter.to_species_en(enemy_species_ko)
            if enemy_mega_flag and "-mega" not in s_en.lower():
                base_ko = self.adapter.normalize_base_species_ko(enemy_species_ko)
                mega_en = self.adapter.to_species_en(f"메가{base_ko}")
                if mega_en and "-mega" in mega_en.lower():
                    s_en = mega_en
            if enemy_mem.inferred_defender_evs is not None and enemy_mem.inferred_defender_nature:
                enemy_input = PokemonInput(
                    species=s_en,
                    level=50,
                    nature=self.adapter.to_nature_en(enemy_mem.inferred_defender_nature),
                    evs=enemy_mem.inferred_defender_evs,
                )
            else:
                enemy_input = PokemonInput(
                    species=s_en,
                    level=50,
                    nature=self.adapter.to_nature_en("명랑"),
                    evs=StatSpread(hp=2, atk=32, spe=32),
                )
        enemy_input.boosts = enemy_mem.boosts
        enemy_input.status = enemy_mem.status

        # 상대 도구/특성 확정 반영
        if enemy_mem.item_status == "확정 🔥" and enemy_mem.item_en:
            enemy_input.item = enemy_mem.item_en
        else:
            enemy_input.item = None

        if enemy_mem.ability_en and (
            enemy_mem.ability_status in ("확정 🔥", "대기") or "발동" in enemy_mem.ability_status
        ):
            enemy_input.ability = enemy_mem.ability_en

        # 3. 양측 스피드(랭크·도구·특성·필드·상태이상 모두 반영된 @smogon/calc stats.spe) 및 최대 HP 산출
        # 현재 필드 위에 이미 나와 있는 포켓몬의 턴 계산에서는 입장 장판(스텔스록/압정)을 제외
        field_state = self.tracker.field.without_entry_hazards()
        dummy_req = CalcRequest(
            attacker=ally_input,
            defender=enemy_input,
            move=self.adapter.to_move_en("몸통박치기") or "Tackle",
            field=field_state,
            gen=0,
        )
        dummy_res = bridge.calculate(dummy_req)

        ally_spe = int(dummy_res.attacker_stats.get("spe", 100))
        ally_base_spe = int(dummy_res.attacker_raw_stats.get("spe", ally_spe))
        enemy_max_hp = int(dummy_res.defender_stats.get("hp", 150))

        # 상대 다중 스피드 티어 산출 (@smogon/calc 직접 계산: 최속 / 준속 / S0 + 스카프 참고)
        has_confirmed_non_scarf_item = (
            enemy_mem.item_status in ("확정 🔥", "소모됨 ❌")
            and enemy_mem.item_ko != "구애스카프"
        )
        want_scarf_ref = enemy_mem.scarf_possible and not has_confirmed_non_scarf_item
        raw_tiers, scarf_ref = self.calc_enemy_speed_specs(
            species_en=enemy_input.species,
            enemy_boosts=enemy_mem.boosts,
            enemy_ability=enemy_input.ability,
            enemy_status=enemy_mem.status,
            field=field_state,
            include_scarf=want_scarf_ref,
        )
        enemy_max_base = raw_tiers[0][1]
        e_spe_rank = enemy_mem.boosts.spe
        is_trick_room = bool(field_state.is_trick_room)

        speed_tiers: List[SpeedTier] = []
        for lbl, b_spe, eff_spe in raw_tiers:
            elim = False
            elim_reason = ""
            if enemy_mem.max_possible_base_spe is not None and b_spe > enemy_mem.max_possible_base_spe:
                elim = True
                elim_reason = f"선공 역추론 배제 (≤{enemy_mem.max_possible_base_spe})"
            elif enemy_mem.min_possible_base_spe is not None and b_spe < enemy_mem.min_possible_base_spe:
                elim = True
                elim_reason = f"후공 역추론 배제 (≥{enemy_mem.min_possible_base_spe})"

            if is_trick_room:
                if ally_spe < eff_spe:
                    rel = "ally_faster"
                elif ally_spe > eff_spe:
                    rel = "enemy_faster"
                else:
                    rel = "speed_tie"
            else:
                if ally_spe > eff_spe:
                    rel = "ally_faster"
                elif ally_spe < eff_spe:
                    rel = "enemy_faster"
                else:
                    rel = "speed_tie"

            speed_tiers.append(
                SpeedTier(
                    label=lbl,
                    base_spe=b_spe,
                    effective_spe=eff_spe,
                    relation=rel,
                    is_eliminated=elim,
                    elim_reason=elim_reason,
                )
            )

        valid_tiers = [t for t in speed_tiers if not t.is_eliminated] or speed_tiers
        # 대표 상대 스피드: 살아남은 최상위 티어 기준 (기존 테스트 호환)
        enemy_spe = valid_tiers[0].effective_spe
        enemy_base_spe = valid_tiers[0].base_spe

        # 0랭크 대비 선후공 역전 체크 (최속/생존 최고 티어 기준)
        base_faster = (ally_base_spe < enemy_base_spe) if is_trick_room else (ally_base_spe > enemy_base_spe)
        # 실전 비교: 최속 및 준속 모두 대비 상태 판단
        valid_main_tiers = [t for t in valid_tiers if t.label in ("최속", "준속")] or valid_tiers
        all_faster = all(t.relation == "ally_faster" for t in valid_tiers)
        main_slower = all(t.relation == "enemy_faster" for t in valid_main_tiers)

        ally_rank_str = f" [+{ally_mem.boosts.spe}랭크]" if ally_mem.boosts.spe > 0 else (f" [{ally_mem.boosts.spe}랭크]" if ally_mem.boosts.spe < 0 else "")
        enemy_rank_str = f" [+{e_spe_rank}랭크]" if e_spe_rank > 0 else (f" [{e_spe_rank}랭크]" if e_spe_rank < 0 else "")
        tr_tag = " [🔄트릭룸]" if is_trick_room else ""

        if all_faster:
            speed_rel = "ally_faster"
            if enemy_mem.max_possible_base_spe is not None and enemy_mem.max_possible_base_spe < enemy_max_base:
                bound_eff = (
                    valid_tiers[0].effective_spe
                    if enemy_mem.max_possible_base_spe == valid_tiers[0].base_spe
                    else int(enemy_mem.max_possible_base_spe * get_stat_multiplier(e_spe_rank))
                )
                scarf_note = "·스카프 배제" if not enemy_mem.scarf_possible else ""
                speed_desc = (
                    f"선공 🏃 (아군 {ally_spe}{ally_rank_str} vs 상대 ≤{bound_eff}{enemy_rank_str} [최속{scarf_note} ✅]){tr_tag}"
                )
            else:
                speed_desc = (
                    f"선공 🏃 (아군 {ally_spe}{ally_rank_str} vs 최속 {speed_tiers[0].effective_spe}{enemy_rank_str} / 준속 {speed_tiers[1].effective_spe}{enemy_rank_str}){tr_tag}"
                )
        elif main_slower:
            speed_rel = "enemy_faster"
            tier_strs = [f"{t.label} {t.effective_spe}" for t in valid_main_tiers]
            speed_desc = (
                f"후공 🐢 (아군 {ally_spe}{ally_rank_str} vs {' / '.join(tier_strs)}{enemy_rank_str}){tr_tag}"
            )
        else:
            speed_rel = "mixed"
            parts = []
            for t in valid_tiers:
                badge = "선공🏃" if t.relation == "ally_faster" else ("후공🐢" if t.relation == "enemy_faster" else "동속🎲")
                parts.append(f"{t.label} {t.effective_spe}[{badge}]")
            scarf_str = f" | 스카프 {scarf_ref}" if scarf_ref else ""
            speed_desc = f"유동 ⚖️ (아군 {ally_spe}{ally_rank_str} vs {' / '.join(parts)}{enemy_rank_str}{scarf_str}){tr_tag}"

        if enemy_mem.suspected_scarf:
            speed_desc += " 🚨스카프 의심"

        # 선후공 역전 경고
        if base_faster and speed_rel == "enemy_faster":
            rank_reason = f"가속(+{e_spe_rank}랭크 ⚡)" if enemy_mem.ability_ko == "가속" else f"랭크업({enemy_base_spe}➔{enemy_spe})"
            warnings.append(
                f"🚨 [선후공 역전 경고] 상대 {enemy_species_ko} {rank_reason}으로 선공 역전! (아군 선공 ➔ 후공 🐢)"
            )
        elif not base_faster and speed_rel == "ally_faster" and ally_mem.boosts.spe > 0:
            warnings.append(
                f"🏃 [선후공 역전 성공] 아군 {ally_species_ko} 스피드 +{ally_mem.boosts.spe}랭크로 선공 획득!"
            )

        # 상대 잔여 실 HP 추정 (퍼센트 기준)
        enemy_cur_hp = max(1, int(round(enemy_max_hp * (enemy_hp_percent / 100.0)))) if enemy_hp_percent > 0 else 0

        # 상대 도구/특성 요약 문자열
        enemy_item_str = (
            f"{enemy_mem.item_ko} ({enemy_mem.item_status})"
            if (enemy_mem.item_ko and enemy_mem.item_status in ("확정 🔥", "소모됨 ❌"))
            else ""
        )
        enemy_ability_str = (
            f"{enemy_mem.ability_ko} ({enemy_mem.ability_status})"
            if (enemy_mem.ability_ko and enemy_mem.ability_status in ("확정 🔥", "대기", "발동 (+1랭크 ⚡)", "발동 (+2랭크 ⚡)", "발동 (+3랭크 ⚡)", "발동 (+4랭크 ⚡)", "발동 (+5랭크 ⚡)", "발동 (+6랭크 ⚡)"))
            else ""
        )

        # 싱글 배틀 메타 요약 추출 및 축별 6케이스 후보 캐시
        enemy_meta = self.get_enemy_meta(enemy_species_ko)
        enemy_meta_rank: Optional[int] = (
            int(enemy_meta["rank"]) if (enemy_meta and enemy_meta.get("rank") is not None) else None
        )
        enemy_meta_top_items: List[Tuple[str, float]] = [
            (self.adapter.to_item_ko(it["name"]), float(it.get("pct", 0.0)))
            for it in (enemy_meta.get("items", [])[:4] if enemy_meta else [])
        ]
        enemy_meta_top_abilities: List[Tuple[str, float]] = [
            (self.adapter.to_ability_ko(ab["name"]), float(ab.get("pct", 0.0)))
            for ab in (enemy_meta.get("abilities", [])[:3] if enemy_meta else [])
        ]
        enemy_meta_top_moves: List[Tuple[str, float]] = [
            (self.adapter.to_move_ko(mv["name"]), float(mv.get("pct", 0.0)))
            for mv in (enemy_meta.get("moves", [])[:6] if enemy_meta else [])
        ]

        axis_candidates_cache: Dict[str, List[EnemySpreadCandidate]] = {}

        def _get_axis_candidates(axis_name: str) -> List[EnemySpreadCandidate]:
            if axis_name not in axis_candidates_cache:
                axis_candidates_cache[axis_name] = self.build_enemy_candidates(
                    enemy_species_ko=enemy_species_ko,
                    axis=axis_name,
                    is_enemy_mega=enemy_mega_flag,
                )
            return axis_candidates_cache[axis_name]

        # 4. 아군 공격 기술 계산 (아군 ➔ 상대)
        offense_moves: List[MoveCalcBrief] = []
        ally_status_moves: List[str] = []
        ally_moves_ko = ally_sample.get("moves", []) if ally_sample else ["지진", "드래곤클로", "스톤에지", "아이언헤드"]

        defender_with_cur_hp = PokemonInput(
            species=enemy_input.species,
            level=enemy_input.level,
            item=enemy_input.item,
            ability=enemy_input.ability,
            nature=enemy_input.nature,
            evs=enemy_input.evs,
            ivs=enemy_input.ivs,
            boosts=enemy_input.boosts,
            status=enemy_input.status,
            cur_hp=enemy_cur_hp,
        )

        for m_ko in ally_moves_ko:
            m_en = self.adapter.to_move_en(m_ko)
            if not m_en or m_en == m_ko:
                continue
            req = CalcRequest(
                attacker=ally_input,
                defender=defender_with_cur_hp,
                move=m_en,
                field=field_state,
                gen=0,
            )
            res = bridge.calculate(req)
            if not res.ok:
                continue

            self._move_priority_cache[m_ko] = self.tracker.get_move_priority(
                m_ko, calc_priority=res.move_priority
            )

            if res.move_category == "Status":
                ally_status_moves.append(m_ko)
                continue

            min_d, max_d = self._parse_damage_range(res.damage)
            is_ko = (min_d >= enemy_cur_hp) if enemy_cur_hp > 0 else False
            ko_desc = self._translate_ko_desc(res.full_desc or res.desc)
            if not ko_desc and is_ko:
                ko_desc = "💥 확정 1타 (KO)"

            def_axis = "phys_def" if res.move_category == "Physical" else "spec_def"
            case_calcs: List[MoveCaseCalc] = []
            for cand in _get_axis_candidates(def_axis):
                cand_max_hp = self._get_candidate_max_hp(enemy_input.species, cand.evs.hp)
                cand_cur_hp = (
                    max(1, int(round(cand_max_hp * (enemy_hp_percent / 100.0))))
                    if enemy_hp_percent > 0
                    else 0
                )
                cand_dfn = PokemonInput(
                    species=enemy_input.species,
                    level=enemy_input.level,
                    item=enemy_input.item,
                    ability=enemy_input.ability,
                    nature=cand.nature_en,
                    evs=cand.evs,
                    ivs=enemy_input.ivs,
                    boosts=enemy_input.boosts,
                    status=enemy_input.status,
                    cur_hp=cand_cur_hp,
                )
                c_res = bridge.calculate(
                    CalcRequest(
                        attacker=ally_input,
                        defender=cand_dfn,
                        move=m_en,
                        field=field_state,
                        gen=0,
                    )
                )
                if not c_res.ok:
                    continue
                c_min, c_max = self._parse_damage_range(c_res.damage)
                c_is_ko = (c_min >= cand_cur_hp) if cand_cur_hp > 0 else False
                c_ko_desc = self._translate_ko_desc(c_res.full_desc or c_res.desc)
                if not c_ko_desc and c_is_ko:
                    c_ko_desc = "💥 확정 1타 (KO)"
                case_calcs.append(
                    MoveCaseCalc(
                        case_id=cand.case_id,
                        label=cand.label,
                        source=cand.source,
                        meta_rank=cand.meta_rank,
                        meta_pct=cand.meta_pct,
                        ref_kind=cand.ref_kind,
                        nature_ko=cand.nature_ko,
                        evs_summary=_format_evs_short(cand.evs),
                        damage_range=(c_min, c_max),
                        percent_range_str=c_res.move_desc or f"{c_min}~{c_max}",
                        ko_desc=c_ko_desc,
                        is_ko=c_is_ko,
                        is_eliminated=cand.is_eliminated,
                        elim_reason=cand.elim_reason,
                    )
                )

            offense_moves.append(
                MoveCalcBrief(
                    move_ko=m_ko,
                    move_en=m_en,
                    damage_range=(min_d, max_d),
                    percent_range_str=res.move_desc or f"{min_d}~{max_d}",
                    ko_desc=ko_desc,
                    full_desc=res.full_desc or res.desc,
                    category=res.move_category or "Physical",
                    is_ko=is_ko,
                    case_calcs=case_calcs,
                )
            )

        # 5. 자막으로 확인된 상대 공격 기술 피격 계산 (상대 ➔ 아군)
        defense_moves: List[MoveCalcBrief] = []
        enemy_status_moves: List[str] = []
        if enemy_mem.used_moves:
            ally_with_cur_hp = copy.deepcopy(ally_input)
            ally_with_cur_hp.cur_hp = ally_cur_hp
            swapped_field = field_state.swapped()

            for em_ko in enemy_mem.used_moves:
                em_en = self.adapter.to_move_en(em_ko)
                if not em_en or em_en == em_ko:
                    continue
                d_req = CalcRequest(
                    attacker=enemy_input,
                    defender=ally_with_cur_hp,
                    move=em_en,
                    field=swapped_field,
                    gen=0,
                )
                d_res = bridge.calculate(d_req)
                if not d_res.ok:
                    continue

                self._move_priority_cache[em_ko] = self.tracker.get_move_priority(
                    em_ko, calc_priority=d_res.move_priority
                )

                if d_res.move_category == "Status":
                    enemy_status_moves.append(em_ko)
                    continue

                min_d, max_d = self._parse_damage_range(d_res.damage)
                is_ko = (min_d >= ally_cur_hp) if ally_cur_hp > 0 else False
                ko_desc = self._translate_ko_desc(d_res.full_desc or d_res.desc)
                if not ko_desc and is_ko:
                    ko_desc = "💥 확정 1타 (KO)"

                if em_en == "Body Press":
                    atk_axis = "body_press_atk"
                elif d_res.move_category == "Physical":
                    atk_axis = "phys_atk"
                else:
                    atk_axis = "spec_atk"

                def_case_calcs: List[MoveCaseCalc] = []
                for cand in _get_axis_candidates(atk_axis):
                    cand_atk = PokemonInput(
                        species=enemy_input.species,
                        level=enemy_input.level,
                        item=enemy_input.item,
                        ability=enemy_input.ability,
                        nature=cand.nature_en,
                        evs=cand.evs,
                        ivs=enemy_input.ivs,
                        boosts=enemy_input.boosts,
                        status=enemy_input.status,
                    )
                    cd_res = bridge.calculate(
                        CalcRequest(
                            attacker=cand_atk,
                            defender=ally_with_cur_hp,
                            move=em_en,
                            field=swapped_field,
                            gen=0,
                        )
                    )
                    if not cd_res.ok:
                        continue
                    cd_min, cd_max = self._parse_damage_range(cd_res.damage)
                    cd_is_ko = (cd_min >= ally_cur_hp) if ally_cur_hp > 0 else False
                    cd_ko_desc = self._translate_ko_desc(cd_res.full_desc or cd_res.desc)
                    if not cd_ko_desc and cd_is_ko:
                        cd_ko_desc = "💥 확정 1타 (KO)"
                    def_case_calcs.append(
                        MoveCaseCalc(
                            case_id=cand.case_id,
                            label=cand.label,
                            source=cand.source,
                            meta_rank=cand.meta_rank,
                            meta_pct=cand.meta_pct,
                            ref_kind=cand.ref_kind,
                            nature_ko=cand.nature_ko,
                            evs_summary=_format_evs_short(cand.evs),
                            damage_range=(cd_min, cd_max),
                            percent_range_str=cd_res.move_desc or f"{cd_min}~{cd_max}",
                            ko_desc=cd_ko_desc,
                            is_ko=cd_is_ko,
                            is_eliminated=cand.is_eliminated,
                            elim_reason=cand.elim_reason,
                        )
                    )

                defense_moves.append(
                    MoveCalcBrief(
                        move_ko=em_ko,
                        move_en=em_en,
                        damage_range=(min_d, max_d),
                        percent_range_str=d_res.move_desc or f"{min_d}~{max_d}",
                        ko_desc=ko_desc,
                        full_desc=d_res.full_desc or d_res.desc,
                        category=d_res.move_category or "Physical",
                        is_ko=is_ko,
                        case_calcs=def_case_calcs,
                    )
                )

        enemy_candidates = _get_axis_candidates("phys_def")
        predicted_backline = self.predict_enemy_backline(max_bring=3)

        ally_pct = (ally_cur_hp / float(ally_max_hp) * 100.0) if ally_max_hp > 0 else 0.0
        ally_boost_desc = self.tracker.format_boosts(ally_mem.boosts)

        display_ally_ko = (
            self.adapter.to_species_ko(ally_input.species)
            if (simulate_ally_mega and not is_ally_mega and self.adapter.is_mega_species(ally_input.species))
            else ally_species_ko
        )
        display_ally_ability = (
            self.adapter.to_ability_ko(ally_input.ability)
            if (simulate_ally_mega and not is_ally_mega and ally_input.ability)
            else ally_mem.ability_ko
        )

        return TurnDecisionBrief(
            turn_index=turn_index,
            timestamp_sec=timestamp_sec,
            ally_species_ko=display_ally_ko,
            ally_species_en=ally_input.species,
            ally_cur_hp=ally_cur_hp,
            ally_max_hp=ally_max_hp,
            ally_hp_percent=ally_pct,
            ally_speed=ally_spe,
            ally_item=ally_mem.item_ko,
            ally_ability=display_ally_ability,
            ally_boost_desc=ally_boost_desc,
            enemy_species_ko=enemy_species_ko,
            enemy_species_en=enemy_input.species,
            enemy_hp_percent=enemy_hp_percent,
            enemy_cur_hp_est=enemy_cur_hp,
            enemy_max_hp_est=enemy_max_hp,
            enemy_speed=enemy_spe,
            enemy_item=enemy_item_str,
            enemy_ability=enemy_ability_str,
            enemy_bulk_desc=enemy_mem.inferred_bulk_label,
            speed_relation=speed_rel,
            speed_desc=speed_desc,
            speed_tiers=speed_tiers,
            scarf_speed_ref=scarf_ref,
            warning_notes=warnings,
            offense_moves=offense_moves,
            defense_moves=defense_moves,
            ally_status_moves=ally_status_moves,
            enemy_status_moves=enemy_status_moves,
            enemy_meta_rank=enemy_meta_rank,
            enemy_meta_top_items=enemy_meta_top_items,
            enemy_meta_top_abilities=enemy_meta_top_abilities,
            enemy_meta_top_moves=enemy_meta_top_moves,
            enemy_candidates=enemy_candidates,
            predicted_backline=predicted_backline,
        )
