# -*- coding: utf-8 -*-
"""
test_step1_calc.py
Step 1 계산 엔진 통합 테스트

실행:
    python -m pytest test_step1_calc.py -v
"""

import json
import sys
from pathlib import Path

# 프로젝트 루트를 path에 추가
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.schemas import PokemonInput, StatSpread, CalcRequest, FieldInput
from src.calc_bridge import CalcBridge


def test_basic_damage_calc():
    """기본 데미지 계산: 한카리아스(지진) → 메타그로스"""
    attacker = PokemonInput(
        species="Garchomp",
        level=50,
        item="Life Orb",
        ability="Rough Skin",
        nature="Jolly",
        evs=StatSpread(hp=2, atk=32, def_=0, spa=0, spd=0, spe=32),
    )
    defender = PokemonInput(
        species="Metagross",
        level=50,
        ability="Clear Body",
        nature="Adamant",
        evs=StatSpread(hp=32, atk=32, def_=2, spa=0, spd=0, spe=0),
    )
    request = CalcRequest(attacker=attacker, defender=defender, move="Earthquake")

    with CalcBridge() as bridge:
        result = bridge.calculate(request)

    assert result.ok, f"계산 실패: {result.error}"
    assert result.damage is not None, "데미지 결과가 없습니다"
    assert len(result.desc) > 0, "설명이 비어 있습니다"
    print(f"\n✅ 기본 데미지 계산 성공")
    print(f"   {result.desc}")


def test_field_weather_calc():
    """날씨 효과: 리자몽(불대문자, 맑음) → 메타그로스"""
    attacker = PokemonInput(
        species="Charizard",
        level=50,
        ability="Blaze",
        nature="Timid",
        evs=StatSpread(hp=2, spa=32, spe=32),
    )
    defender = PokemonInput(
        species="Metagross",
        level=50,
        ability="Clear Body",
        nature="Adamant",
        evs=StatSpread(hp=32, def_=16, spd=18),
    )
    field = FieldInput(weather="Sun")
    request = CalcRequest(
        attacker=attacker,
        defender=defender,
        move="Fire Blast",
        field=field,
    )

    with CalcBridge() as bridge:
        result = bridge.calculate(request)

    assert result.ok, f"계산 실패: {result.error}"
    print(f"\n✅ 날씨 효과 데미지 계산 성공")
    print(f"   {result.desc}")


def test_dict_based_calc():
    """딕셔너리 기반 직접 계산"""
    req = {
        "attacker": {
            "species": "Pikachu",
            "level": 50,
            "item": "Light Ball",
            "ability": "Static",
            "nature": "Docile",
            "evs": {"atk": 32, "spa": 32, "spe": 2},
        },
        "defender": {
            "species": "Garchomp",
            "level": 50,
            "ability": "Rough Skin",
            "nature": "Jolly",
            "evs": {"hp": 32, "def": 32, "spd": 2},
        },
        "move": "Thunderbolt",
    }

    with CalcBridge() as bridge:
        result = bridge.calculate_dict(req)

    assert result["ok"], f"계산 실패: {result.get('error')}"
    print(f"\n✅ 딕셔너리 기반 계산 성공")
    print(f"   {result['result']['desc']}")


def test_speed_comparison():
    """스피드 비교: 한카리아스 vs 망나뇽 (포챔스 66 실수치 분배)"""
    garchomp = PokemonInput(
        species="Garchomp",
        level=50,
        nature="Jolly",
        evs=StatSpread(hp=2, atk=32, spe=32),
    )
    dragonite = PokemonInput(
        species="Dragonite",
        level=50,
        nature="Adamant",
        evs=StatSpread(hp=32, atk=32, def_=2),
    )

    # 양쪽 다 attacker로 써서 스탯을 뽑아낸다
    request = CalcRequest(
        attacker=garchomp,
        defender=dragonite,
        move="Dragon Claw",  # 아무 기술이나 OK
    )

    with CalcBridge() as bridge:
        result = bridge.calculate(request)

    assert result.ok, f"계산 실패: {result.error}"
    atk_spe = result.attacker_stats.get("spe", 0)
    def_spe = result.defender_stats.get("spe", 0)
    print(f"\n✅ 스피드 비교")
    print(f"   한카리아스 스피드: {atk_spe}")
    print(f"   망나뇽 스피드:    {def_spe}")
    assert atk_spe > def_spe, "한카리아스가 망나뇽보다 빨라야 합니다"
    print(f"   → 한카리아스 선공!")


def test_special_order_mega_tatsugiri():
    """메가싸리용 특성 '특상(Special Order)' 사전 매핑, 메가폼 특성 조회, 특공 +1 랭크 검증"""
    from src.adapter import DataAdapter

    adapter = DataAdapter()
    assert adapter.to_ability_en("특상") == "Special Order"
    assert adapter.to_ability_ko("Special Order") == "특상"

    with CalcBridge() as bridge:
        for mega_form in ("Tatsugiri-Curly-Mega", "Tatsugiri-Droopy-Mega", "Tatsugiri-Stretchy-Mega"):
            info = bridge.get_species_info(mega_form, gen=0)
            assert info is not None and info.get("ability") == "Special Order", f"{mega_form} 특성 불일치: {info}"

        mega_res = bridge.get_mega_by_stone("Tatsugirinite", base_species_en="Tatsugiri", gen=0)
        assert mega_res is not None
        assert mega_res.get("form") == "Tatsugiri-Curly-Mega"
        assert mega_res.get("ability") == "Special Order"

        req_on = {
            "attacker": {
                "species": "Tatsugiri-Curly-Mega",
                "level": 50,
                "nature": "Timid",
                "evs": {"hp": 2, "spa": 32, "spe": 32},
            },
            "defender": {
                "species": "Garchomp",
                "level": 50,
                "nature": "Jolly",
                "evs": {"hp": 32, "atk": 32, "spe": 2},
            },
            "move": "Surf",
            "gen": 0,
        }
        res_on = bridge.calculate_dict(req_on)
        assert res_on.get("ok"), f"계산 실패: {res_on.get('error')}"
        r_on = res_on["result"]
        assert r_on["attacker"]["ability"] == "Special Order"
        raw_spa = r_on["attacker"]["rawStats"]["spa"]
        assert r_on["attacker"]["stats"]["spa"] == int(raw_spa * 1.5)
        assert "+1" in r_on["desc"]

        req_off = {
            **req_on,
            "attacker": {**req_on["attacker"], "abilityOn": False},
        }
        res_off = bridge.calculate_dict(req_off)
        assert res_off.get("ok"), f"계산 실패: {res_off.get('error')}"
        r_off = res_off["result"]
        assert r_on["damage"][-1] > r_off["damage"][-1]


def test_toxic_boost_2x_champions():
    """Champions(Gen 0) 독폭주(Toxic Boost): 독/맹독 상태 물리 기술 2배 배율 검증"""
    base_attacker = {
        "species": "Zangoose",
        "level": 50,
        "ability": "Toxic Boost",
        "nature": "Adamant",
        "evs": {"hp": 2, "atk": 32, "spe": 32},
    }
    defender = {
        "species": "Garchomp",
        "level": 50,
        "nature": "Jolly",
        "evs": {"hp": 32, "atk": 32, "spe": 2},
    }

    with CalcBridge() as bridge:
        res_clean = bridge.calculate_dict({
            "attacker": base_attacker,
            "defender": defender,
            "move": "Body Slam",
            "gen": 0,
        })
        assert res_clean.get("ok"), f"계산 실패: {res_clean.get('error')}"
        clean_max = res_clean["result"]["damage"][-1]

        res_hp = bridge.calculate_dict({
            "attacker": {**base_attacker, "ability": "Huge Power"},
            "defender": defender,
            "move": "Body Slam",
            "gen": 0,
        })
        assert res_hp.get("ok"), f"계산 실패: {res_hp.get('error')}"
        hp_damage = res_hp["result"]["damage"]

        for st in ("tox", "psn"):
            res_tb = bridge.calculate_dict({
                "attacker": {**base_attacker, "status": st},
                "defender": defender,
                "move": "Body Slam",
                "gen": 0,
            })
            assert res_tb.get("ok"), f"계산 실패: {res_tb.get('error')}"
            r_tb = res_tb["result"]
            assert r_tb["attacker"]["ability"] == "Toxic Boost"
            assert "Toxic Boost" in r_tb["desc"]
            assert "Huge Power" not in r_tb["desc"]
            assert r_tb["damage"] == hp_damage
            ratio = r_tb["damage"][-1] / clean_max
            assert 1.95 <= ratio <= 2.05, f"독폭주({st}) 배율 이상: {ratio:.3f}"

        # 객기(Facade): 위력 2배(70->140) x 독폭주 2배 = 약 4배 대비 확인 (정상 상태 객기 대비)
        res_facade_clean = bridge.calculate_dict({
            "attacker": base_attacker,
            "defender": defender,
            "move": "Facade",
            "gen": 0,
        })
        res_facade_tox = bridge.calculate_dict({
            "attacker": {**base_attacker, "status": "tox"},
            "defender": defender,
            "move": "Facade",
            "gen": 0,
        })
        assert res_facade_clean.get("ok") and res_facade_tox.get("ok")
        facade_ratio = res_facade_tox["result"]["damage"][-1] / res_facade_clean["result"]["damage"][-1]
        assert 3.9 <= facade_ratio <= 4.1, f"독폭주+객기 배율 이상: {facade_ratio:.3f}"

        # 특수 기술(Ice Beam) 및 비독 상태이상(par)에서는 미적용
        res_special_clean = bridge.calculate_dict({
            "attacker": base_attacker,
            "defender": defender,
            "move": "Ice Beam",
            "gen": 0,
        })
        res_special_tox = bridge.calculate_dict({
            "attacker": {**base_attacker, "status": "tox"},
            "defender": defender,
            "move": "Ice Beam",
            "gen": 0,
        })
        assert res_special_tox["result"]["damage"] == res_special_clean["result"]["damage"]

        res_par = bridge.calculate_dict({
            "attacker": {**base_attacker, "status": "par"},
            "defender": defender,
            "move": "Body Slam",
            "gen": 0,
        })
        assert res_par["result"]["damage"] == res_clean["result"]["damage"]


if __name__ == "__main__":
    print("=" * 60)
    print("  포챔스 배틀 어시스턴트 - Step 1 계산 엔진 테스트 (Gen 0 포챔스 모드)")
    print("=" * 60)
    test_basic_damage_calc()   # 기본 데미지 계산
    test_field_weather_calc()   # 날씨 데미지 계산
    test_dict_based_calc()      # 딕셔너리 기반 계산
    test_speed_comparison()     # 스피드 선공 계산
    print("\n" + "=" * 60)
    print("  Step 1 모든 테스트 통과! 🎉")
    print("=" * 60)
