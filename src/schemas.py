# -*- coding: utf-8 -*-
"""
schemas.py
데미지 계산 요청/응답 데이터 구조 (Pydantic 또는 dataclass)
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class StatSpread:
    """포챔스 실수치(SP, 총합 66) 또는 노력치(EV) 분배"""
    hp: int = 0
    atk: int = 0
    def_: int = 0  # 'def'는 예약어라 def_로 표기
    spa: int = 0
    spd: int = 0
    spe: int = 0

    def to_dict(self) -> dict:
        """@smogon/calc 호환 딕셔너리 변환"""
        return {
            "hp": self.hp,
            "atk": self.atk,
            "def": self.def_,
            "spa": self.spa,
            "spd": self.spd,
            "spe": self.spe,
        }


@dataclass
class Boosts:
    """능력치 변화 랭크 (-6 ~ +6)"""
    atk: int = 0
    def_: int = 0
    spa: int = 0
    spd: int = 0
    spe: int = 0

    def to_dict(self) -> dict:
        return {
            "atk": self.atk,
            "def": self.def_,
            "spa": self.spa,
            "spd": self.spd,
            "spe": self.spe,
        }


@dataclass
class PokemonInput:
    """계산에 필요한 포켓몬 정보 (메가진화/리전폼은 species에 'Garchomp-Mega', 'Ninetales-Alola' 형태로 직접 지정)"""
    species: str
    level: int = 50
    item: Optional[str] = None
    ability: Optional[str] = None
    nature: Optional[str] = None
    evs: Optional[StatSpread] = None
    ivs: Optional[StatSpread] = None
    boosts: Optional[Boosts] = None
    status: Optional[str] = None   # 'brn', 'par', 'psn', 'tox', 'slp', 'frz'
    cur_hp: Optional[int] = None   # 현재 HP (백분율 또는 실수)

    def to_dict(self) -> dict:
        """JSON 직렬화용 딕셔너리"""
        d: dict = {"species": self.species, "level": self.level}
        if self.item:
            d["item"] = self.item
        if self.ability:
            d["ability"] = self.ability
        if self.nature:
            d["nature"] = self.nature
        if self.evs:
            d["evs"] = self.evs.to_dict()
        if self.ivs:
            d["ivs"] = self.ivs.to_dict()
        if self.boosts:
            d["boosts"] = self.boosts.to_dict()
        if self.status:
            d["status"] = self.status
        if self.cur_hp is not None:
            d["curHP"] = self.cur_hp
        return d


@dataclass
class FieldInput:
    """필드 상태 (날씨, 필드, 스크린 등)"""
    weather: Optional[str] = None        # 'Sun', 'Rain', 'Sand', 'Hail', 'Snow'
    terrain: Optional[str] = None        # 'Electric', 'Grassy', 'Misty', 'Psychic'
    is_gravity: bool = False
    is_trick_room: bool = False
    # 방어 측(상대) 조건
    is_reflect: bool = False
    is_light_screen: bool = False
    is_aurora_veil: bool = False
    enemy_tailwind: bool = False
    # 스텔스록, 압정 등은 방어 측
    is_stealth_rock: bool = False
    spikes: int = 0                      # 0~3
    # 공격 측(아군) 조건
    ally_reflect: bool = False
    ally_light_screen: bool = False
    ally_aurora_veil: bool = False
    ally_tailwind: bool = False
    ally_stealth_rock: bool = False
    ally_spikes: int = 0

    def to_dict(self) -> dict:
        d: dict = {}
        if self.weather:
            d["weather"] = self.weather
        if self.terrain:
            d["terrain"] = self.terrain
        if self.is_gravity:
            d["isGravity"] = True
        if self.is_trick_room:
            d["isTrickRoom"] = True

        # 공격 측 사이드
        attacker_side: dict = {}
        if self.ally_reflect:
            attacker_side["isReflect"] = True
        if self.ally_light_screen:
            attacker_side["isLightScreen"] = True
        if self.ally_aurora_veil:
            attacker_side["isAuroraVeil"] = True
        if self.ally_tailwind:
            attacker_side["isTailwind"] = True
        if self.ally_stealth_rock:
            attacker_side["isSR"] = True
        if self.ally_spikes:
            attacker_side["spikes"] = self.ally_spikes
        if attacker_side:
            d["attackerSide"] = attacker_side

        # 방어 측 사이드
        defender_side: dict = {}
        if self.is_reflect:
            defender_side["isReflect"] = True
        if self.is_light_screen:
            defender_side["isLightScreen"] = True
        if self.is_aurora_veil:
            defender_side["isAuroraVeil"] = True
        if self.enemy_tailwind:
            defender_side["isTailwind"] = True
        if self.is_stealth_rock:
            defender_side["isSR"] = True
        if self.spikes:
            defender_side["spikes"] = self.spikes
        if defender_side:
            d["defenderSide"] = defender_side
        return d

    def swapped(self) -> "FieldInput":
        """공격 측과 방어 측 사이드 조건을 맞바꾼 사본을 반환합니다 (피격 계산용)."""
        return FieldInput(
            weather=self.weather,
            terrain=self.terrain,
            is_gravity=self.is_gravity,
            is_trick_room=self.is_trick_room,
            is_reflect=self.ally_reflect,
            is_light_screen=self.ally_light_screen,
            is_aurora_veil=self.ally_aurora_veil,
            enemy_tailwind=self.ally_tailwind,
            is_stealth_rock=self.ally_stealth_rock,
            spikes=self.ally_spikes,
            ally_reflect=self.is_reflect,
            ally_light_screen=self.is_light_screen,
            ally_aurora_veil=self.is_aurora_veil,
            ally_tailwind=self.enemy_tailwind,
            ally_stealth_rock=self.is_stealth_rock,
            ally_spikes=self.spikes,
        )

    def without_entry_hazards(self) -> "FieldInput":
        """현재 필드 위에 이미 나와 있는 포켓몬의 턴 계산용으로 입장 장판(스텔스록/압정)만 제외한 사본을 반환합니다."""
        return FieldInput(
            weather=self.weather,
            terrain=self.terrain,
            is_gravity=self.is_gravity,
            is_trick_room=self.is_trick_room,
            is_reflect=self.is_reflect,
            is_light_screen=self.is_light_screen,
            is_aurora_veil=self.is_aurora_veil,
            enemy_tailwind=self.enemy_tailwind,
            is_stealth_rock=False,
            spikes=0,
            ally_reflect=self.ally_reflect,
            ally_light_screen=self.ally_light_screen,
            ally_aurora_veil=self.ally_aurora_veil,
            ally_tailwind=self.ally_tailwind,
            ally_stealth_rock=False,
            ally_spikes=0,
        )


@dataclass
class CalcRequest:
    """데미지 계산 요청"""
    attacker: PokemonInput
    defender: PokemonInput
    move: str
    field: Optional[FieldInput] = None
    gen: int = 0
    is_crit: bool = False

    def to_dict(self) -> dict:
        d = {
            "attacker": self.attacker.to_dict(),
            "defender": self.defender.to_dict(),
            "move": self.move,
            "gen": self.gen,
        }
        if self.field:
            field_dict = self.field.to_dict()
            if field_dict:
                d["field"] = field_dict
        if self.is_crit:
            d["moveOptions"] = {"isCrit": True}
        return d


@dataclass
class CalcResult:
    """데미지 계산 응답"""
    ok: bool
    damage: list | None = None
    desc: str = ""
    full_desc: str = ""
    move_desc: str = ""
    move_category: str = ""  # 'Physical', 'Special', 'Status'
    move_bp: int = 0
    move_type: str = ""
    move_priority: int = 0
    attacker_species: str = ""
    attacker_ability: str = ""
    attacker_stats: dict = field(default_factory=dict)
    attacker_raw_stats: dict = field(default_factory=dict)
    defender_species: str = ""
    defender_ability: str = ""
    defender_stats: dict = field(default_factory=dict)
    defender_raw_stats: dict = field(default_factory=dict)
    error: str = ""

    @classmethod
    def from_worker_response(cls, data: dict) -> "CalcResult":
        """worker.js 응답 JSON → CalcResult"""
        if not data.get("ok"):
            return cls(ok=False, error=data.get("error", "Unknown error"))
        r = data["result"]
        m = r.get("move", {})
        atk_meta = r.get("attacker", {})
        dfn_meta = r.get("defender", {})
        return cls(
            ok=True,
            damage=r.get("damage"),
            desc=r.get("desc", ""),
            full_desc=r.get("fullDesc", ""),
            move_desc=r.get("moveDesc", ""),
            move_category=m.get("category", ""),
            move_bp=m.get("bp", 0),
            move_type=m.get("type", ""),
            move_priority=int(m.get("priority", 0)),
            attacker_species=atk_meta.get("species", ""),
            attacker_ability=atk_meta.get("ability", ""),
            attacker_stats=atk_meta.get("stats", {}),
            attacker_raw_stats=atk_meta.get("rawStats", {}),
            defender_species=dfn_meta.get("species", ""),
            defender_ability=dfn_meta.get("ability", ""),
            defender_stats=dfn_meta.get("stats", {}),
            defender_raw_stats=dfn_meta.get("rawStats", {}),
        )
