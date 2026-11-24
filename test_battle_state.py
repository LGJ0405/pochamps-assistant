# -*- coding: utf-8 -*-
"""
test_battle_state.py
배틀 상태 엔진(BattleStateTracker) 단위 테스트:
1. 번치코 가속(Speed Boost) 시계열 턴 경과별 스피드 +1랭크 누적 및 선후공 역전 감지 검증
2. 포켓몬 교체 시 랭크업 초기화 검증
3. 메가진화 도구/특성 자동 확정 (갸라도스나이트, 틀깨기) 검증
4. 기합의띠(Focus Sash) 발동 및 소모 추론 검증
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.battle_advisor import BattleAdvisor
from src.vision.battle_ocr import BattleSubtitleOCR
from src.vision.video_tracker import BattleVideoTracker, _PendingTurnContext


def test_speed_boost_and_speed_reversal():
    """번치코 가속 특성으로 인한 턴 경과별 스피드 랭크업 및 선후공 역전 검증"""
    print("\n============================================================")
    print(" [검증 1] 번치코 가속(Speed Boost) 턴 경과별 스피드 랭크업 & 선후공 역전")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()

    try:
        # Turn 1: 한카리아스 vs 번치코 (첫 턴: 번치코 0랭크, 스피드 145 vs 한카리아스 154)
        brief_t1 = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="번치코",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=100,
            turn_index=1,
            timestamp_sec=71.4,
        )
        print("📌 Turn 1 결과:")
        print(brief_t1.format_console_text())

        assert brief_t1.speed_relation == "ally_faster", f"Turn 1 선공 실패: {brief_t1.speed_relation}"
        assert brief_t1.ally_speed == 154
        assert brief_t1.enemy_speed == 145
        assert len(brief_t1.warning_notes) == 0, "Turn 1에 역전 경고가 없어야 함"

        # Turn 2: 한카리아스 vs 번치코 (2턴째: 1턴 종료 후 가속 +1랭크 발동, 스피드 145 * 1.5 = 217)
        brief_t2 = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="번치코",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=100,
            turn_index=2,
            timestamp_sec=91.3,
        )
        print("\n📌 Turn 2 결과 (가속 +1랭크 발동):")
        print(brief_t2.format_console_text())

        assert brief_t2.speed_relation == "enemy_faster", f"Turn 2 후공 역전 실패: {brief_t2.speed_relation}"
        assert brief_t2.ally_speed == 154
        assert brief_t2.enemy_speed == 217
        assert any("선후공 역전 경고" in w for w in brief_t2.warning_notes), "선후공 역전 경고 누락!"

        # Turn 3: 상대가 갸라도스로 교체 등장 -> 랭크업 리셋 확인
        brief_t3 = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="갸라도스",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=47,
            turn_index=3,
            timestamp_sec=160.7,
        )
        print("\n📌 Turn 3 결과 (상대 갸라도스 교체 등장):")
        print(brief_t3.format_console_text())

        assert brief_t3.speed_relation == "ally_faster", f"Turn 3 선공 실패: {brief_t3.speed_relation}"
        assert brief_t3.enemy_speed == 146
        enemy_mem = advisor.tracker.get_or_create_memory("갸라도스", is_ally=False)
        assert enemy_mem.boosts.spe == 0, "교체된 갸라도스는 스피드 0랭크여야 함"

        print("\n✅ 번치코 가속 시계열 스피드 랭크업 및 선후공 역전 감지 검증 통과!")

    finally:
        advisor.close()


def test_mega_and_focus_sash_deduction():
    """메가진화 도구/특성 확정 및 기합의띠 발동/소모 추론 검증"""
    print("\n============================================================")
    print(" [검증 2] 메가진화 도구/특성 확정 & 기합의띠(Focus Sash) 발동/소모 추론")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()

    try:
        # Turn 4: 메가갸라도스 등장
        brief_t4 = advisor.evaluate_turn(
            ally_species_ko="아머까오",
            enemy_species_ko="메가갸라도스",
            ally_cur_hp=131,
            ally_max_hp=205,
            enemy_hp_percent=31,
            turn_index=4,
            timestamp_sec=200.4,
            is_enemy_mega=True,
        )
        print("📌 Turn 4 결과 (메가갸라도스):")
        print(brief_t4.format_console_text())

        gyarados_mem = advisor.tracker.get_or_create_memory("갸라도스", is_ally=False)
        assert "갸라도스나이트" in gyarados_mem.item_ko
        assert gyarados_mem.item_status == "확정 🔥"
        assert gyarados_mem.ability_ko == "틀깨기"
        assert gyarados_mem.ability_status == "확정 🔥"

        # BATTLE_ACTIVE: 아군 한카리아스가 만피 상태에서 공격을 맞고 HP 1로 생존
        active_warnings = advisor.tracker.on_active_event(
            ally_species_ko="한카리아스",
            enemy_species_ko="갑주무사",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=75,
        )
        active_warnings_2 = advisor.tracker.on_active_event(
            ally_species_ko="한카리아스",
            enemy_species_ko="갑주무사",
            ally_cur_hp=1,
            ally_max_hp=185,
            enemy_hp_percent=63,
        )
        print("\n📌 교전 이벤트 (한카리아스 HP 185 ➔ 1):")
        for w in active_warnings_2:
            print(f"   {w}")

        garchomp_mem = advisor.tracker.get_or_create_memory("한카리아스", is_ally=True)
        assert garchomp_mem.item_status == "소모됨 ❌", "기합의띠 소모 상태가 되어야 함"

        # Turn 10: 한카리아스 vs 갑주무사 (기합의띠 소모 확인 브리핑)
        brief_t10 = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="갑주무사",
            ally_cur_hp=1,
            ally_max_hp=185,
            enemy_hp_percent=40,
            turn_index=10,
            timestamp_sec=351.2,
        )
        print("\n📌 Turn 10 결과 (기합의띠 소모 후):")
        print(brief_t10.format_console_text())

        print("\n✅ 메가진화 도구/특성 확정 및 기합의띠 발동/소모 추론 검증 통과!")

    finally:
        advisor.close()


def test_multi_speed_tier_and_bulk_inference():
    """다중 스피드 티어 비교, 아군 선공 역추론, 스케일샷 랭크업 및 2타 내구 역산 검증"""
    print("\n============================================================")
    print(" [검증 3] 다중 스피드 티어 / 선후공 역추론 / 내구 범위 역산")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()

    try:
        # Turn 1: 아군 준속 한카리아스(154) vs 상대 한카리아스 (미확정 -> 최속 169 / 준속 154 / S0 122)
        b1 = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="한카리아스",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=100,
            turn_index=1,
            timestamp_sec=36.3,
        )
        print("📌 Turn 1 결과 (미확정 동족전):")
        print(b1.format_console_text())

        assert b1.speed_relation == "mixed"
        assert [t.effective_spe for t in b1.speed_tiers] == [169, 154, 122]

        # Turn 1 교전 결과 반영: 아군(154)이 스케일샷 2타 선공 명중 -> 40% 피해 (100% -> 60%), 상대 스텔스록
        order_msg = advisor.tracker.record_turn_order(
            ally_species_ko="한카리아스",
            enemy_species_ko="한카리아스",
            first_actor="ally",
            ally_move_ko="스케일샷",
            enemy_move_ko="스텔스록",
            ally_eff_spe_at_action=b1.ally_speed,
            enemy_spe_rank_at_action=0,
            enemy_max_base_spe=169,
            turn_index=1,
        )
        stat_msgs = advisor.tracker.apply_move_side_effects("한카리아스", is_ally=True, move_ko="스케일샷", turn_index=1)
        bulk_msg = advisor.infer_enemy_bulk(
            ally_species_ko="한카리아스",
            enemy_species_ko="한카리아스",
            move_ko="스케일샷",
            damage_pct=40,
            hit_count=2,
        )

        extra = [m for m in ([order_msg] + stat_msgs + [bulk_msg]) if m]

        # Turn 2: 아군 231 [+1랭크], 상대 최속·스카프 배제(≤154), 상대 내구 H32 B32~H32 B32+ 반영
        b2 = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="한카리아스",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=60,
            turn_index=2,
            timestamp_sec=60.5,
            extra_warnings=extra,
        )
        print("\n📌 Turn 2 결과 (선공 역추론 + +1랭크 + 내구 역산 반영):")
        print(b2.format_console_text())

        assert b2.ally_speed == 231, f"스케일샷 +1랭크 스피드 기대값 231, 실제: {b2.ally_speed}"
        assert b2.speed_relation == "ally_faster"
        assert "최속" in b2.speed_desc and "배제" in b2.speed_desc
        assert "H32 B32" in b2.enemy_bulk_desc
        assert b2.enemy_max_hp_est == 215, f"H32 반영 시 최대 HP 215여야 함, 실제: {b2.enemy_max_hp_est}"

        print("\n✅ 다중 스피드 티어·역추론·내구 역산 통합 검증 통과!")

    finally:
        advisor.close()


def test_mega_normalization_and_auto_metadata():
    """메가니움 오탐 방지, 메가리자몽Y 폼체인지 랭크 보존 및 스톤·특성·날씨 자동 확정 검증"""
    print("\n============================================================")
    print(" [검증 4] 메가종족 정규화 / 메가리자몽Y 도구·특성·날씨 자동 확정")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()

    try:
        # 1. 메가니움: 이름에 '메가'가 포함되지만 메가진화 폼이 아님
        assert not advisor.adapter.is_mega_species("메가니움")
        assert advisor.adapter.normalize_base_species_ko("메가니움") == "메가니움"
        meganium_mem = advisor.tracker.get_or_create_memory("메가니움", is_ally=False)
        assert meganium_mem.species_ko == "메가니움"

        # 2. 리자몽(Turn 1, 랭크 +1) -> 메가리자몽Y(Turn 2) 진화 시 랭크 보존 및 가뭄/Sun 확정
        advisor.evaluate_turn(
            ally_species_ko="마스카나",
            enemy_species_ko="리자몽",
            ally_cur_hp=151,
            ally_max_hp=151,
            enemy_hp_percent=100,
            turn_index=1,
            timestamp_sec=10.0,
        )
        advisor.set_pokemon_boosts("리자몽", is_ally=False, spa=1)

        brief_mega = advisor.evaluate_turn(
            ally_species_ko="마스카나",
            enemy_species_ko="메가리자몽Y",
            ally_cur_hp=151,
            ally_max_hp=151,
            enemy_hp_percent=100,
            turn_index=2,
            timestamp_sec=25.0,
            is_enemy_mega=True,
        )
        print("📌 메가리자몽Y 브리핑:")
        print(brief_mega.format_console_text())

        zard_mem = advisor.tracker.get_or_create_memory("리자몽", is_ally=False)
        assert zard_mem.species_ko == "리자몽"
        assert zard_mem.boosts.spa == 1, f"메가진화 후 랭크가 유지되어야 함: {zard_mem.boosts}"
        assert zard_mem.item_ko == "리자몽나이트Y"
        assert zard_mem.item_status == "확정 🔥"
        assert zard_mem.ability_ko == "가뭄"
        assert zard_mem.ability_status == "확정 🔥"
        assert advisor.tracker.field.weather == "Sun"
        assert "리자몽나이트Y" in brief_mega.enemy_item
        assert "가뭄" in brief_mega.enemy_ability

        print("\n✅ 메가종족 정규화 및 메가리자몽Y 자동 메타데이터·날씨 확정 검증 통과!")

    finally:
        advisor.close()


def test_field_trick_room_overrides_and_defense_calc():
    """트릭룸 선후공 반전, 급소 내구 역산 제외, active_team, 상대 기술 피격 계산, 오버라이드/스냅샷 검증"""
    print("\n============================================================")
    print(" [검증 5] 트릭룸 / 급소 제외 / 멀티팀 / 피격계산 / GUI 오버라이드")
    print("============================================================")

    # 1. 멀티 팀(active_team) 테스트용 임시 JSON 생성
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_team_path = Path(tmpdir) / "my_team.json"
        teams_data = {
            "team1": [
                {
                    "name": "한카리아스",
                    "item": "기합의띠",
                    "ability": "까칠한피부",
                    "nature": "고집",
                    "evs": {"hp": 2, "atk": 32, "def": 0, "spa": 0, "spd": 0, "spe": 32},
                    "moves": ["지진", "스케일샷", "암석봉인", "스텔스록"],
                }
            ],
            "team2": [
                {
                    "name": "한카리아스",
                    "item": "구애스카프",
                    "ability": "까칠한피부",
                    "nature": "명랑",
                    "evs": {"hp": 2, "atk": 32, "def": 0, "spa": 0, "spd": 0, "spe": 32},
                    "moves": ["역린", "지진", "스톤에지", "아이언헤드"],
                }
            ],
        }
        tmp_team_path.write_text(json.dumps(teams_data, ensure_ascii=False), encoding="utf-8")

        adv_team = BattleAdvisor(my_team_path=tmp_team_path, active_team="team2")
        try:
            assert adv_team.list_teams() == ["team1", "team2"]
            s2 = adv_team.find_ally_sample("한카리아스")
            assert s2 is not None and s2["item"] == "구애스카프"
            adv_team.set_active_team("team1")
            s1 = adv_team.find_ally_sample("한카리아스")
            assert s1 is not None and s1["item"] == "기합의띠"
        finally:
            adv_team.close()

    # 2. 트릭룸 + 상태이상 + 상대 기술 피격 계산 + 수동 오버라이드 + 메가 시뮬레이션 + 급소 제외
    advisor = BattleAdvisor()
    advisor.reset_session()

    try:
        # 트릭룸 ON: 아군 아머까오(스피드 87) vs 상대 한카리아스 -> 트릭룸이므로 아군 선공 판정
        advisor.set_field(is_trick_room=True)
        advisor.set_enemy_override(
            "한카리아스",
            item_ko="구애머리띠",
            ability_ko="까칠한피부",
            bulk_preset="H32 B32",
            add_move_ko="스톤에지",
        )
        brief_tr = advisor.evaluate_turn(
            ally_species_ko="아머까오",
            enemy_species_ko="한카리아스",
            ally_cur_hp=205,
            ally_max_hp=205,
            enemy_hp_percent=100,
            turn_index=1,
            timestamp_sec=12.0,
        )
        print("📌 트릭룸 + 피격계산 브리핑:")
        print(brief_tr.format_console_text())

        assert brief_tr.speed_relation == "ally_faster"
        assert "트릭룸" in brief_tr.speed_desc
        assert any(m.move_ko == "스톤에지" for m in brief_tr.defense_moves), "상대 확인 기술 피격 계산 누락"

        # 아군 메가진화 시뮬레이션 (팬텀 -> 메가팬텀 시뮬레이션 시 상태 비오염 확인)
        brief_sim = advisor.evaluate_turn(
            ally_species_ko="팬텀",
            enemy_species_ko="한카리아스",
            ally_cur_hp=147,
            ally_max_hp=147,
            enemy_hp_percent=100,
            turn_index=2,
            timestamp_sec=20.0,
            is_ally_mega=False,
            simulate_ally_mega=True,
        )
        assert brief_sim.ally_species_en == "Gengar-Mega"
        assert brief_sim.ally_ability == "그림자밟기"
        gengar_mem = advisor.tracker.get_or_create_memory("팬텀", is_ally=True)
        assert gengar_mem.current_form_ko == "팬텀"

        # 상태이상(마비) 반영 시 스피드 감소 확인
        advisor.clear_field()
        advisor.set_pokemon_status("팬텀", is_ally=True, status="par")
        brief_par = advisor.evaluate_turn(
            ally_species_ko="팬텀",
            enemy_species_ko="한카리아스",
            ally_cur_hp=147,
            ally_max_hp=147,
            enemy_hp_percent=100,
            turn_index=3,
            timestamp_sec=30.0,
        )
        assert brief_par.ally_speed < 176, f"마비 시 스피드가 감소해야 함: {brief_par.ally_speed}"

        # 급소 발생 시 내구 역산 제외 검증
        tracker = BattleVideoTracker(
            cropper=None,
            enable_subtitle_ocr=False,
        )
        tracker.advisor = advisor
        advisor.set_enemy_override("밀로틱", bulk_preset="")  # 초기화
        pending_crit = _PendingTurnContext(
            turn_index=3,
            ally_species_ko="팬텀",
            enemy_species_ko="밀로틱",
            ally_slug="gengar",
            enemy_slug="milotic",
            ally_eff_spe=brief_par.ally_speed,
            enemy_spe_rank=0,
            enemy_max_base_spe=146,
            enemy_hp_start_pct=100,
            ally_move_ko="섀도볼",
            had_critical=True,
        )
        crit_notes = tracker._finalize_pending_turn(
            pending=pending_crit,
            next_ally_ko="팬텀",
            next_enemy_ko="밀로틱",
            next_enemy_hp_pct=45,
        )
        milotic_mem = advisor.tracker.get_or_create_memory("밀로틱", is_ally=False)
        assert any("급소 발생" in n for n in crit_notes)
        assert milotic_mem.inferred_bulk_label == "", "급소 턴에는 내구 역산이 적용되면 안 됨"

        # JSON 직렬화 스냅샷 검증
        snap = advisor.get_battle_snapshot()
        snap_json = json.dumps(snap, ensure_ascii=False)
        assert "current_turn" in snap and "enemy_memories" in snap and len(snap_json) > 10

        print("\n✅ 트릭룸 / 급소 제외 / 멀티팀 / 피격계산 / GUI 오버라이드 검증 통과!")

    finally:
        advisor.close()


def test_stealth_rock_subtitle_and_active_ko_calc():
    """스텔스록 설치/입장 피격 자막 구분 및 현재 필드 포켓몬 계산 시 입장 장판 제외 검증"""
    print("\n============================================================")
    print(" [검증 6] 스텔스록 자막 구분 & 현재 턴 KO 계산 입장 장판 제외")
    print("============================================================")

    sub_ocr = BattleSubtitleOCR()
    ev_ally_sr = sub_ocr.parse_subtitle_lines(
        ["'우리'편'주변에'", "뾰족한바위가떠다니기시작했다!"],
        ally_species_ko="한카리아스",
        enemy_species_ko="한카리아스",
    )
    assert len(ev_ally_sr) == 1
    assert ev_ally_sr[0].event_type == "stealth_rock"
    assert ev_ally_sr[0].is_ally is True

    ev_enemy_sr = sub_ocr.parse_subtitle_lines(
        ["상대편 주변에", "뾰족한바위가떠다니기시작했다!"],
        ally_species_ko="한카리아스",
        enemy_species_ko="한카리아스",
    )
    assert len(ev_enemy_sr) == 1
    assert ev_enemy_sr[0].event_type == "stealth_rock"
    assert ev_enemy_sr[0].is_ally is False

    ev_sr_dmg = sub_ocr.parse_subtitle_lines(
        ["'마스카나에게'", "뾰족한바위가박혔다!"],
        ally_species_ko="마스카나",
        enemy_species_ko="리자몽",
    )
    assert len(ev_sr_dmg) == 1
    assert ev_sr_dmg[0].event_type == "stealth_rock_damage"
    assert ev_sr_dmg[0].is_ally is True

    advisor = BattleAdvisor()
    advisor.reset_session()
    try:
        advisor.set_field(is_stealth_rock=True, ally_stealth_rock=True)
        brief = advisor.evaluate_turn(
            ally_species_ko="마스카나",
            enemy_species_ko="리자몽",
            ally_cur_hp=151,
            ally_max_hp=151,
            enemy_hp_percent=100,
            turn_index=1,
            timestamp_sec=10.0,
        )
        print("📌 스텔스록 설정 상태에서 현재 턴 마스카나 vs 리자몽(HP 100%) 브리핑:")
        print(brief.format_console_text())

        # 필드 스냅샷에는 장판 상태가 그대로 보존되어야 함
        assert advisor.tracker.field.is_stealth_rock is True
        assert advisor.tracker.field.ally_stealth_rock is True
        snap = advisor.get_battle_snapshot()
        assert snap["field"]["is_stealth_rock"] is True
        assert snap["field"]["ally_stealth_rock"] is True

        # 이미 나와 있는 HP 100% 리자몽에 대해 스텔스록 50%가 합산되지 않아야 함
        moves_by_ko = {m.move_ko: m for m in brief.offense_moves}
        foul_play = moves_by_ko["속임수"]
        triple_axel = moves_by_ko["트리플악셀"]
        assert foul_play.is_ko is False, f"속임수가 스텔스록 합산으로 확정1타 오판됨: {foul_play}"
        assert "확정 2타" in foul_play.ko_desc, f"속임수 판정 오류: {foul_play.ko_desc}"
        assert triple_axel.is_ko is False, f"트리플악셀 판정 오류: {triple_axel}"
        assert "난수 1타" in triple_axel.ko_desc, f"트리플악셀 판정 오류: {triple_axel.ko_desc}"

        print("\n✅ 스텔스록 자막 구분 및 현재 턴 KO 계산 입장 장판 제외 검증 통과!")
    finally:
        advisor.close()


def test_move_priority_cache_preserves_low_priority():
    """드래곤테일 등 후공기가 evaluate_turn 캐싱 후에도 우선도 -1을 유지하는지 검증"""
    print("\n============================================================")
    print(" [검증 7] 후공기 우선도 캐시 오염 방지 검증")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()
    try:
        advisor.set_enemy_override("한카리아스", add_move_ko="드래곤테일")
        brief = advisor.evaluate_turn(
            ally_species_ko="마스카나",
            enemy_species_ko="한카리아스",
            ally_cur_hp=151,
            ally_max_hp=151,
            enemy_hp_percent=100,
            turn_index=1,
            timestamp_sec=10.0,
        )
        assert any(m.move_ko == "드래곤테일" for m in brief.defense_moves)
        assert advisor.get_move_priority("드래곤테일") == -1, (
            f"드래곤테일 우선도가 0으로 오염됨: {advisor.get_move_priority('드래곤테일')}"
        )
        assert advisor.get_move_priority("불릿펀치") > 0
        assert advisor.get_move_priority("지진") == 0
        assert advisor.get_move_priority("질풍날개") == 0
        print("\n✅ 후공기 우선도 캐시 오염 방지 검증 통과!")
    finally:
        advisor.close()


def test_focus_sash_strict_conditions():
    """기합의띠 비보유 포켓몬, 비만피 생존, 메가스톤 확정 상대에 대한 오탐 방지 검증"""
    print("\n============================================================")
    print(" [검증 8] 기합의띠 발동·소모 엄격 판정 검증")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()
    try:
        # 1. 아군 아머까오(울퉁불퉁멧) 만피 205 -> HP 1 생존 시 도구 덮어쓰기/소모 금지
        advisor.evaluate_turn(
            ally_species_ko="아머까오",
            enemy_species_ko="메가갸라도스",
            ally_cur_hp=205,
            ally_max_hp=205,
            enemy_hp_percent=100,
            turn_index=1,
            is_enemy_mega=True,
        )
        w_non_sash = advisor.tracker.on_active_event(
            ally_species_ko="아머까오",
            enemy_species_ko="메가갸라도스",
            ally_cur_hp=1,
            ally_max_hp=205,
            enemy_hp_percent=1,
        )
        corv_mem = advisor.tracker.get_or_create_memory("아머까오", is_ally=True)
        gyar_mem = advisor.tracker.get_or_create_memory("갸라도스", is_ally=False)
        assert len(w_non_sash) == 0, f"오탐 경고가 발생함: {w_non_sash}"
        assert corv_mem.item_ko == "울퉁불퉁멧"
        assert corv_mem.item_status != "소모됨 ❌"
        assert gyar_mem.item_ko == "갸라도스나이트"
        assert gyar_mem.item_status == "확정 🔥"

        # 2. 아군 한카리아스(기합의띠) 비만피(180/185) -> HP 1 생존 시 소모 처리 안 됨
        advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="밀로틱",
            ally_cur_hp=180,
            ally_max_hp=185,
            enemy_hp_percent=100,
            turn_index=2,
        )
        w_chip = advisor.tracker.on_active_event(
            ally_species_ko="한카리아스",
            enemy_species_ko="밀로틱",
            ally_cur_hp=1,
            ally_max_hp=185,
            enemy_hp_percent=1,
        )
        chomp_mem = advisor.tracker.get_or_create_memory("한카리아스", is_ally=True)
        milotic_mem = advisor.tracker.get_or_create_memory("밀로틱", is_ally=False)
        assert chomp_mem.item_status != "소모됨 ❌", "비만피 생존인데 기합의띠 소모로 오판됨"
        # 미확정 상대 밀로틱은 100% -> 1% 생존이므로 기합의띠 소모 및 스카프 배제 확정
        assert milotic_mem.item_ko == "기합의띠"
        assert milotic_mem.item_status == "소모됨 ❌"
        assert milotic_mem.scarf_possible is False
        assert any("기합의띠" in w for w in w_chip)

        # 3. 아군 한카리아스 만피(185/185) -> HP 1 생존 시 정상 소모 처리
        advisor.tracker.on_active_event(
            ally_species_ko="한카리아스",
            enemy_species_ko="한카리아스",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=100,
        )
        w_full = advisor.tracker.on_active_event(
            ally_species_ko="한카리아스",
            enemy_species_ko="한카리아스",
            ally_cur_hp=1,
            ally_max_hp=185,
            enemy_hp_percent=50,
        )
        assert chomp_mem.item_status == "소모됨 ❌"
        assert any("기합의띠" in w for w in w_full)

        print("\n✅ 기합의띠 발동·소모 엄격 판정 검증 통과!")
    finally:
        advisor.close()


def test_speed_boost_incremental_and_manual_preserve():
    """가속 랭크다운 상쇄(+1 증분 누적) 및 같은 턴 수동 보정 보존 검증"""
    print("\n============================================================")
    print(" [검증 9] 가속 증분 누적 및 수동 랭크 보정 보존 검증")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()
    try:
        advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="번치코",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=100,
            turn_index=1,
        )
        # 1턴 중 암석봉인으로 상대 번치코 스피드 -1랭크
        advisor.tracker.apply_stat_change("번치코", is_ally=False, stat_key="spe", delta=-1, turn_index=1)
        blaz_mem = advisor.tracker.get_or_create_memory("번치코", is_ally=False)
        assert blaz_mem.boosts.spe == -1

        # 2턴 진입 시 가속 +1 누적 -> -1 + 1 = 0랭크로 상쇄되어야 함
        b2 = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="번치코",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=80,
            turn_index=2,
        )
        assert blaz_mem.boosts.spe == 0, f"가속 +1 상쇄 실패: {blaz_mem.boosts.spe}"
        assert b2.enemy_speed == 145

        # 같은 2턴에 GUI에서 수동으로 +3랭크 보정 후 재평가해도 덮어써지지 않아야 함
        advisor.set_pokemon_boosts("번치코", is_ally=False, spe=3)
        b2_re = advisor.evaluate_turn(
            ally_species_ko="한카리아스",
            enemy_species_ko="번치코",
            ally_cur_hp=185,
            ally_max_hp=185,
            enemy_hp_percent=80,
            turn_index=2,
        )
        assert blaz_mem.boosts.spe == 3, f"수동 보정 랭크가 덮어써짐: {blaz_mem.boosts.spe}"
        assert b2_re.enemy_speed > 300
        print("\n✅ 가속 증분 누적 및 수동 랭크 보정 보존 검증 통과!")
    finally:
        advisor.close()


def test_mixed_physical_and_special_bulk_inference():
    """물리 + 특수 혼합 공격 시 내구 후보 축 분리 및 HP 축 공유 병합 검증"""
    print("\n============================================================")
    print(" [검증 10] 물리·특수 내구 역산 분리 및 HP 축 공유 검증")
    print("============================================================")

    advisor = BattleAdvisor()
    advisor.reset_session()
    try:
        # 1. 한카리아스 스케일샷 2타 40% 피해 -> 물리 H32 B32 ~ H32 B32+
        note_phys = advisor.infer_enemy_bulk(
            ally_species_ko="한카리아스",
            enemy_species_ko="한카리아스",
            move_ko="스케일샷",
            damage_pct=40,
            hit_count=2,
        )
        assert note_phys is not None
        mem = advisor.tracker.get_or_create_memory("한카리아스", is_ally=False)
        assert mem.inferred_phys_bulk_candidates is not None
        assert all(lbl.startswith("H32") for lbl in mem.inferred_phys_bulk_candidates)

        # 2. 팬텀 섀도볼 25% 피해 -> 특수 H32 D32 ~ H32 D32+ (H2 D0 자동 배제 및 B32/D32 병합)
        note_spec = advisor.infer_enemy_bulk(
            ally_species_ko="팬텀",
            enemy_species_ko="한카리아스",
            move_ko="섀도볼",
            damage_pct=25,
        )
        assert note_spec is not None
        assert mem.inferred_spec_bulk_candidates is not None
        assert all(lbl.startswith("H32") for lbl in mem.inferred_spec_bulk_candidates)
        assert mem.inferred_defender_evs is not None
        assert mem.inferred_defender_evs.hp == 32
        assert mem.inferred_defender_evs.def_ == 32
        assert mem.inferred_defender_evs.spd == 2
        assert (
            mem.inferred_defender_evs.hp
            + mem.inferred_defender_evs.def_
            + mem.inferred_defender_evs.spd
        ) == 66

        snap = advisor.get_battle_snapshot()
        snap_json = json.dumps(snap, ensure_ascii=False)
        assert "inferred_phys_bulk_candidates" in snap_json
        assert "inferred_spec_bulk_candidates" in snap_json
        print("\n✅ 물리·특수 내구 역산 분리 및 HP 축 공유 검증 통과!")
    finally:
        advisor.close()


def test_subtitle_resolve_mega_xyz_and_porygon_z():
    """다중 메가(X/Y/Z) 및 폴리곤Z/메가니움 자막 아군·상대 판별 검증"""
    print("\n============================================================")
    print(" [검증 11] 다중 메가·폴리곤Z·메가니움 자막 아군/상대 판별 검증")
    print("============================================================")

    assert BattleSubtitleOCR._resolve_is_ally(False, "리자몽의 화염방사!", "마스카나", "메가리자몽Y") is False
    assert BattleSubtitleOCR._resolve_is_ally(False, "한카리아스의 지진!", "마스카나", "메가한카리아스Z") is False
    assert BattleSubtitleOCR._resolve_is_ally(False, "폴리곤Z의 트라이어택!", "마스카나", "폴리곤Z") is False
    assert BattleSubtitleOCR._resolve_is_ally(False, "메가니움의 기가드레인!", "마스카나", "메가니움") is False
    assert BattleSubtitleOCR._resolve_is_ally(False, "마스카나의 트릭플라워!", "마스카나", "메가리자몽Y") is True
    print("\n✅ 자막 아군/상대 판별 검증 통과!")


if __name__ == "__main__":
    print("=" * 60)
    print("  포챔스 배틀 어시스턴트 - 배틀 상태 엔진(BattleStateTracker) 단위 테스트")
    print("=" * 60)

    test_speed_boost_and_speed_reversal()
    test_mega_and_focus_sash_deduction()
    test_multi_speed_tier_and_bulk_inference()
    test_mega_normalization_and_auto_metadata()
    test_field_trick_room_overrides_and_defense_calc()
    test_stealth_rock_subtitle_and_active_ko_calc()
    test_move_priority_cache_preserves_low_priority()
    test_focus_sash_strict_conditions()
    test_speed_boost_incremental_and_manual_preserve()
    test_mixed_physical_and_special_bulk_inference()
    test_subtitle_resolve_mega_xyz_and_porygon_z()

    print("\n" + "=" * 60)
    print("  🎉 모든 배틀 상태 추적 및 동적 추론 테스트 통과!")
    print("=" * 60)
