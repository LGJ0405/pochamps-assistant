# -*- coding: utf-8 -*-
"""
test_meta_store.py
배틀 메타 API 캐시(BattleMetaStore), 6케이스 후보 확장·필터링(BattleAdvisor) 및
선출 프리페치 훅(BattleVideoTracker) 오프라인 단위 테스트
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.adapter import DataAdapter
from src.battle_advisor import BattleAdvisor
from src.meta_store import BattleMetaStore, parse_battle_rows
from src.vision.video_tracker import BattleVideoTracker


class _FakeResponse:
    def __init__(self, status_code: int, payload: Optional[Dict[str, Any]] = None):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> Dict[str, Any]:
        if self._payload is None:
            raise ValueError("Empty JSON")
        return self._payload


class _FakeSession:
    def __init__(self):
        self.headers: Dict[str, str] = {}
        self.calls: List[str] = []
        self.rankings_payload: Dict[str, Any] = {}
        self.battle_responses: Dict[str, Any] = {}

    def get(self, url: str, params: Optional[Dict[str, Any]] = None, timeout: float = 10.0):
        self.calls.append(url)
        if url.endswith("/api/rankings"):
            if isinstance(self.rankings_payload, Exception):
                raise self.rankings_payload
            return _FakeResponse(200, self.rankings_payload)
        if "/api/battle/" in url:
            sid = url.rsplit("/", 1)[-1]
            handler = self.battle_responses.get(sid)
            if handler is None:
                return _FakeResponse(404, {"error": "Pokemon not found"})
            if callable(handler):
                handler = handler()
            if isinstance(handler, Exception):
                raise handler
            if isinstance(handler, _FakeResponse):
                return handler
            return _FakeResponse(200, handler)
        return _FakeResponse(404, {"error": "Unknown route"})


def _make_battle_payload(
    pokemon: str,
    spreads: List[Dict[str, Any]],
    natures: List[tuple[str, str, str, float]],
    items: Optional[List[tuple[str, float]]] = None,
    abilities: Optional[List[tuple[str, float]]] = None,
    moves: Optional[List[tuple[str, float]]] = None,
    teammates: Optional[List[str]] = None,
) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for idx, sp in enumerate(spreads, start=1):
        row = {
            "pokemon": pokemon,
            "category": "stat_points",
            "rank": idx,
            "percentage_value": sp["pct"],
            "hp_points": sp.get("hp", 0),
            "attack_points": sp.get("atk", 0),
            "defense_points": sp.get("def", 0),
            "sp_atk_points": sp.get("spa", 0),
            "sp_def_points": sp.get("spd", 0),
            "speed_points": sp.get("spe", 0),
        }
        rows.append(row)
    for idx, (nat, up, down, pct) in enumerate(natures, start=1):
        rows.append(
            {
                "pokemon": pokemon,
                "category": "stat_alignment",
                "rank": idx,
                "name": nat,
                "stat_up": up,
                "stat_down": down,
                "percentage_value": pct,
            }
        )
    for idx, (name, pct) in enumerate(items or [("Leftovers", 50.0)], start=1):
        rows.append(
            {
                "pokemon": pokemon,
                "category": "held_item",
                "rank": idx,
                "name": name,
                "percentage_value": pct,
            }
        )
    for idx, (name, pct) in enumerate(abilities or [("Rough Skin", 99.0)], start=1):
        rows.append(
            {
                "pokemon": pokemon,
                "category": "ability",
                "rank": idx,
                "name": name,
                "percentage_value": pct,
            }
        )
    for idx, (name, pct) in enumerate(moves or [("Earthquake", 75.0)], start=1):
        rows.append(
            {
                "pokemon": pokemon,
                "category": "move",
                "rank": idx,
                "name": name,
                "percentage_value": pct,
            }
        )
    for idx, tm_name in enumerate(teammates or ["Primarina"], start=1):
        rows.append({"pokemon": pokemon, "category": "teammate", "rank": idx, "name": tm_name})
    return {"pokemon": pokemon, "rows": rows}


def test_showdown_id_mapping_all_species_and_aliases():
    adapter = DataAdapter()
    assert adapter.to_showdown_id("한카리아스") == "garchomp"
    assert adapter.to_showdown_id("Rotom-Wash") == "rotomwash"
    assert adapter.to_showdown_id("메가리자몽Y") == "charizard"
    assert adapter.to_showdown_id("메가한카리아스Z") == "garchomp"
    assert adapter.to_showdown_id("메가니움") == "meganium"
    assert adapter.to_showdown_id("킬가르도") == "aegislash"
    assert adapter.to_showdown_id("Aegislash-Blade") == "aegislash"
    assert adapter.to_showdown_id("비비용") == "vivillonfancy"
    assert adapter.to_showdown_id("파밀리쥐") == "mausholdfour"
    assert adapter.to_showdown_id("시비꼬") == "squawkabillyyellow"
    assert adapter.to_showdown_id("메가리자몽Y", normalize_mega=False) == "charizardmegay"
    assert adapter.to_showdown_id("") == ""


def test_parse_battle_rows_and_cache_persistence():
    payload = {
        "pokemon": "Garchomp",
        "rows": [
            {"category": "move", "rank": 2, "name": "Stealth Rock", "percentage_value": 39.5},
            {"category": "move", "rank": 1, "name": "Earthquake", "percentage_value": 75.1},
            {"category": "held_item", "rank": 1, "name": "Garchompite Z", "percentage_value": 32.3},
            {"category": "ability", "rank": 1, "name": "Rough Skin", "percentage_value": 99.1},
            {
                "category": "stat_alignment",
                "rank": 1,
                "name": "Modest",
                "stat_up": "Sp. Atk",
                "stat_down": "Attack",
                "percentage_value": 4.8,
            },
            {
                "category": "stat_points",
                "rank": 1,
                "hp_points": 2,
                "attack_points": None,
                "sp_atk_points": 32,
                "speed_points": 32,
                "percentage_value": 18,
            },
            {"category": "teammate", "rank": 1, "name": "Primarina"},
        ],
    }
    entry = parse_battle_rows(payload, showdown_id="garchomp", rank=1, data_version="v1")
    assert entry["no_data"] is False
    assert [m["name"] for m in entry["moves"]] == ["Earthquake", "Stealth Rock"]
    assert entry["natures"][0]["stat_up"] == "spa"
    assert entry["natures"][0]["stat_down"] == "atk"
    assert entry["spreads"][0]["evs"] == {
        "hp": 2,
        "atk": 0,
        "def": 0,
        "spa": 32,
        "spd": 0,
        "spe": 32,
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        cache_path = Path(tmpdir) / "meta.json"
        session = _FakeSession()
        session.rankings_payload = {
            "dataVersion": "v1",
            "generatedAt": "2026-11-26T00:00:00Z",
            "season": "Current",
            "rankings": [{"position": 1, "name": "Garchomp", "slug": "garchomp", "showdownId": "garchomp"}],
        }
        session.battle_responses["garchomp"] = payload
        store = BattleMetaStore(cache_path=cache_path, session=session, online=True)
        res = store.sync_top_n(top_n=1, delay_sec=0)
        assert res["status"] == "synced"
        assert cache_path.exists()

        reloaded = BattleMetaStore(cache_path=cache_path, online=False)
        assert reloaded.data_version == "v1"
        assert reloaded.get_rank("한카리아스") == 1
        meta = reloaded.get_meta("한카리아스", fetch_if_missing=False)
        assert meta is not None
        assert meta["moves"][0]["name"] == "Earthquake"


def test_sync_top_n_version_skip_partial_retry_and_negative_cache():
    with tempfile.TemporaryDirectory() as tmpdir:
        cache_path = Path(tmpdir) / "meta.json"
        session = _FakeSession()
        flaky_calls = {"count": 0}

        def _flaky_handler():
            flaky_calls["count"] += 1
            if flaky_calls["count"] == 1:
                return _FakeResponse(500, {"error": "Server error"})
            return _make_battle_payload(
                "Lucario",
                [{"hp": 2, "atk": 32, "spe": 32, "pct": 30.0}],
                [("Jolly", "Speed", "Sp. Atk", 60.0)],
            )

        session.rankings_payload = {
            "dataVersion": "v1",
            "season": "Current",
            "rankings": [
                {"position": 1, "name": "Garchomp", "slug": "garchomp", "showdownId": "garchomp"},
                {"position": 2, "name": "Primarina", "slug": "primarina", "showdownId": "primarina"},
                {"position": 3, "name": "MissingMon", "slug": "missingmon", "showdownId": "missingmon"},
                {"position": 4, "name": "Lucario", "slug": "lucario", "showdownId": "lucario"},
                {"position": 5, "name": "Charizard", "slug": "charizard", "showdownId": "charizard"},
            ],
        }
        session.battle_responses["garchomp"] = _make_battle_payload(
            "Garchomp", [{"hp": 2, "atk": 32, "spe": 32, "pct": 32.7}], [("Jolly", "Speed", "Sp. Atk", 30.6)]
        )
        session.battle_responses["primarina"] = _make_battle_payload(
            "Primarina", [{"hp": 32, "spa": 32, "spd": 2, "pct": 25.0}], [("Modest", "Sp. Atk", "Attack", 50.0)]
        )
        session.battle_responses["missingmon"] = None  # 404
        session.battle_responses["lucario"] = _flaky_handler

        store = BattleMetaStore(cache_path=cache_path, session=session, online=True)

        # 1차: lucario 500 오류 -> partial, missingmon은 404 네거티브 캐시
        r1 = store.sync_top_n(top_n=4, delay_sec=0)
        assert r1["status"] == "partial"
        assert r1["failed"] == 1
        assert store.data_version == ""
        assert store.get_meta("missingmon", fetch_if_missing=False) is None

        # 2차: 실패한 lucario만 재시도 -> synced
        r2 = store.sync_top_n(top_n=4, delay_sec=0)
        assert r2["status"] == "synced"
        assert r2["fetched"] == 1
        assert r2["skipped"] == 3
        assert store.data_version == "v1"

        # 3차: 동일 버전 -> up_to_date, /api/battle/ 추가 요청 0건
        calls_before = len(session.calls)
        r3 = store.sync_top_n(top_n=4, delay_sec=0)
        assert r3["status"] == "up_to_date"
        assert r3["fetched"] == 0
        assert [c for c in session.calls[calls_before:] if "/api/battle/" in c] == []

        # 4차: 버전 변경 -> 상위 4종 전부 재수집
        session.rankings_payload["dataVersion"] = "v2"
        r4 = store.sync_top_n(top_n=4, delay_sec=0)
        assert r4["status"] == "synced"
        assert r4["fetched"] == 4
        assert store.data_version == "v2"


def test_prefetch_species_cold_ttl_and_offline_stale_fallback():
    with tempfile.TemporaryDirectory() as tmpdir:
        cache_path = Path(tmpdir) / "meta.json"
        session = _FakeSession()
        session.battle_responses["squawkabillyyellow"] = _make_battle_payload(
            "Squawkabilly-Yellow",
            [{"hp": 32, "atk": 2, "spe": 32, "pct": 36.6}],
            [("Jolly", "Speed", "Sp. Atk", 60.0)],
        )
        session.battle_responses["charizard"] = _make_battle_payload(
            "Charizard",
            [{"hp": 2, "spa": 32, "spe": 32, "pct": 21.8}],
            [("Modest", "Sp. Atk", "Attack", 46.2)],
        )

        store = BattleMetaStore(cache_path=cache_path, session=session, cold_ttl_days=5, online=True)
        res = store.prefetch_species(["시비꼬", "메가리자몽Y", "리자몽", "unknownmon"], delay_sec=0)
        assert set(res["fetched"]) == {"squawkabillyyellow", "charizard"}
        assert res["no_data"] == ["unknownmon"]

        # charizard를 10일 전으로 만료시키고 네트워크 오류 유발 -> 기존 유효 캐시 유지 및 폴백 반환
        old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        store._data["pokemon"]["charizard"]["fetched_at"] = old_ts
        store._data["pokemon"]["charizard"]["data_version"] = "old_ver"
        store._data["data_version"] = "new_ver"
        session.battle_responses["charizard"] = requests.ConnectionError("network down")

        fallback = store.get_meta("메가리자몽Y", fetch_if_missing=True)
        assert fallback is not None
        assert fallback["pokemon"] == "Charizard"

        # online=False에서는 네트워크 호출 0건
        calls_before = len(session.calls)
        store_off = BattleMetaStore(cache_path=cache_path, session=session, online=False)
        assert store_off.get_meta("garchomp", fetch_if_missing=True) is None
        off_res = store_off.prefetch_species(["garchomp"])
        assert off_res["failed"] == ["garchomp"]
        assert len(session.calls) == calls_before


def _build_mock_advisor(tmpdir: str) -> BattleAdvisor:
    cache_path = Path(tmpdir) / "meta_singles.json"
    cache_payload = {
        "schema_version": 1,
        "format": "Singles",
        "data_version": "v_test",
        "rankings": [
            {"position": 1, "name": "Garchomp", "slug": "garchomp", "showdown_id": "garchomp"},
            {"position": 3, "name": "Hippowdon", "slug": "hippowdon", "showdown_id": "hippowdon"},
            {"position": 13, "name": "Corviknight", "slug": "corviknight", "showdown_id": "corviknight"},
        ],
        "pokemon": {
            "corviknight": parse_battle_rows(
                _make_battle_payload(
                    "Corviknight",
                    [
                        {"hp": 32, "def": 32, "spd": 2, "pct": 35.7},
                        {"hp": 32, "def": 2, "spd": 32, "pct": 7.0},
                        {"hp": 32, "def": 30, "spd": 4, "pct": 6.0},
                        {"hp": 32, "def": 32, "spe": 2, "pct": 5.0},
                        {"hp": 32, "def": 28, "spe": 6, "pct": 3.0},
                    ],
                    [("Impish", "Defense", "Sp. Atk", 58.2), ("Careful", "Sp. Def", "Sp. Atk", 8.8)],
                ),
                showdown_id="corviknight",
                rank=13,
                data_version="v_test",
            ),
            "hippowdon": parse_battle_rows(
                _make_battle_payload(
                    "Hippowdon",
                    [
                        {"hp": 32, "def": 2, "spd": 32, "pct": 25.9},
                        {"hp": 32, "def": 32, "spd": 2, "pct": 14.3},
                        {"hp": 32, "def": 12, "spd": 22, "pct": 13.5},
                        {"hp": 32, "def": 22, "spd": 12, "pct": 5.8},
                    ],
                    [("Impish", "Defense", "Sp. Atk", 68.2), ("Careful", "Sp. Def", "Sp. Atk", 24.4)],
                ),
                showdown_id="hippowdon",
                rank=3,
                data_version="v_test",
            ),
            "garchomp": parse_battle_rows(
                _make_battle_payload(
                    "Garchomp",
                    [
                        {"hp": 2, "atk": 32, "spe": 32, "pct": 32.7},
                        {"hp": 2, "spa": 32, "spe": 32, "pct": 18.0},
                        {"atk": 32, "def": 2, "spe": 32, "pct": 5.1},
                        {"hp": 32, "def": 32, "spd": 2, "pct": 3.4},
                        {"atk": 32, "spd": 2, "spe": 32, "pct": 2.1},
                    ],
                    [
                        ("Jolly", "Speed", "Sp. Atk", 30.6),
                        ("Adamant", "Attack", "Sp. Atk", 23.8),
                        ("Timid", "Speed", "Attack", 18.0),
                        ("Impish", "Defense", "Sp. Atk", 14.9),
                    ],
                    items=[("Garchompite Z", 32.3), ("Choice Scarf", 21.7), ("Focus Sash", 16.8)],
                ),
                showdown_id="garchomp",
                rank=1,
                data_version="v_test",
            ),
        },
    }
    cache_path.write_text(json.dumps(cache_payload, ensure_ascii=False), encoding="utf-8")
    store = BattleMetaStore(cache_path=cache_path, online=False)
    return BattleAdvisor(meta_store=store)


def test_six_case_dedup_expansion_and_nature_pairing():
    with tempfile.TemporaryDirectory() as tmpdir:
        adv = _build_mock_advisor(tmpdir)
        try:
            c_corv = adv.build_enemy_candidates("아머까오", axis="phys_def")
            assert len(c_corv) == 6
            assert any(c.source == "meta+reference" and c.ref_kind == "극보정" and c.meta_rank == 1 for c in c_corv)
            assert any(c.meta_rank == 5 for c in c_corv)

            c_hip = adv.build_enemy_candidates("하마돈", axis="phys_def")
            assert len(c_hip) == 6
            assert any(c.source == "meta+reference" and c.ref_kind == "극보정" and c.meta_rank == 2 for c in c_hip)

            c_gar = adv.build_enemy_candidates("한카리아스", axis="phys_atk")
            assert any(c.source == "meta+reference" and c.ref_kind == "준보정" and c.meta_rank == 1 for c in c_gar)
            assert any(c.source == "meta+reference" and c.ref_kind == "무보정" and c.meta_rank == 4 for c in c_gar)
            meta2 = next(c for c in c_gar if c.meta_rank == 2)
            assert meta2.nature_en == "Timid"
        finally:
            adv.close()

        adv_off = BattleAdvisor(use_meta_store=False)
        try:
            c_off = adv_off.build_enemy_candidates("한카리아스", axis="phys_def")
            assert len(c_off) == 3
            assert [c.ref_kind for c in c_off] == ["무보정", "준보정", "극보정"]
        finally:
            adv_off.close()


def test_deduction_filtering_speed_bulk_and_scarf():
    with tempfile.TemporaryDirectory() as tmpdir:
        adv = _build_mock_advisor(tmpdir)
        try:
            b1 = adv.evaluate_turn(
                ally_species_ko="한카리아스",
                enemy_species_ko="한카리아스",
                ally_cur_hp=185,
                ally_max_hp=185,
                enemy_hp_percent=100,
                turn_index=1,
            )
            assert b1.enemy_meta_rank == 1
            assert all(len(m.case_calcs) == len(b1.enemy_candidates) for m in b1.offense_moves)

            adv.tracker.record_turn_order(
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
            adv.infer_enemy_bulk(
                ally_species_ko="한카리아스",
                enemy_species_ko="한카리아스",
                move_ko="스케일샷",
                damage_pct=40,
                hit_count=2,
            )
            adv.set_enemy_override("한카리아스", add_move_ko="지진")

            b2 = adv.evaluate_turn(
                ally_species_ko="한카리아스",
                enemy_species_ko="한카리아스",
                ally_cur_hp=185,
                ally_max_hp=185,
                enemy_hp_percent=60,
                turn_index=2,
            )
            elim_ids = {c.case_id for c in b2.enemy_candidates if c.is_eliminated}
            assert {"meta_1", "meta_3", "ref_none"}.issubset(elim_ids)
            alive_refs = {c.ref_kind for c in b2.enemy_candidates if not c.is_eliminated}
            assert "준보정" in alive_refs and "극보정" in alive_refs

            # defense_moves에도 내구 역산과 모순되는 딜러 메타 후보(meta_1 등)가 배제되어야 함
            def_elim_ids = {c.case_id for c in b2.defense_moves[0].case_calcs if c.is_eliminated}
            assert "ref_semi" in def_elim_ids  # 준보정·메타1위 (H2 A32 S32) 배제

            # min_possible_base_spe + scarf_possible 상호작용 검증 (아머까오: S0=87, 스카프 시 130)
            corv_mem = adv.tracker.get_or_create_memory("아머까오", is_ally=False)
            corv_mem.min_possible_base_spe = 140
            corv_mem.scarf_possible = True
            c_scarf_on = adv.build_enemy_candidates("아머까오", axis="phys_def")
            meta1_on = next(c for c in c_scarf_on if c.meta_rank == 1)
            assert meta1_on.is_eliminated is True  # 87 * 1.5 = 130 < 140

            corv_mem.min_possible_base_spe = 110
            corv_mem.scarf_possible = True
            c_scarf_ok = adv.build_enemy_candidates("아머까오", axis="phys_def")
            meta1_ok = next(c for c in c_scarf_ok if c.meta_rank == 1)
            assert meta1_ok.is_eliminated is False  # 87 * 1.5 = 130 >= 110

            corv_mem.scarf_possible = False
            c_scarf_off = adv.build_enemy_candidates("아머까오", axis="phys_def")
            meta1_off = next(c for c in c_scarf_off if c.meta_rank == 1)
            assert meta1_off.is_eliminated is True  # 스카프 불가 시 87 < 110
        finally:
            adv.close()


def test_video_tracker_preview_prefetch_hook():
    with tempfile.TemporaryDirectory() as tmpdir:
        cache_path = Path(tmpdir) / "meta.json"
        session = _FakeSession()
        session.battle_responses["garchomp"] = _make_battle_payload(
            "Garchomp", [{"hp": 2, "atk": 32, "spe": 32, "pct": 32.7}], [("Jolly", "Speed", "Sp. Atk", 30.6)]
        )
        session.battle_responses["squawkabillyyellow"] = _make_battle_payload(
            "Squawkabilly-Yellow",
            [{"hp": 32, "atk": 2, "spe": 32, "pct": 36.6}],
            [("Jolly", "Speed", "Sp. Atk", 60.0)],
        )
        store = BattleMetaStore(cache_path=cache_path, session=session, online=True)
        store.fetch_pokemon("garchomp", save=True)
        calls_after_seed = len(session.calls)

        adv = BattleAdvisor(meta_store=store)
        try:
            # enable_meta_prefetch=False -> 호출 0건
            tracker_off = BattleVideoTracker(
                cropper=object(),
                preview_matcher=object(),
                battle_matcher=object(),
                ocr=object(),
                enable_subtitle_ocr=False,
                enable_meta_prefetch=False,
            )
            tracker_off.advisor = adv
            assert tracker_off.prefetch_preview_meta(["한카리아스", "시비꼬"], async_run=False) is None
            assert len(session.calls) == calls_after_seed

            # enable_meta_prefetch=True -> 이미 캐시된 garchomp 제외, squawkabillyyellow 1건만 백그라운드 조회
            tracker_on = BattleVideoTracker(
                cropper=object(),
                preview_matcher=object(),
                battle_matcher=object(),
                ocr=object(),
                enable_subtitle_ocr=False,
                enable_meta_prefetch=True,
            )
            tracker_on.advisor = adv
            th = tracker_on.prefetch_preview_meta(["한카리아스", "시비꼬"], async_run=True)
            assert th is not None
            th.join(timeout=5.0)
            assert store.get_meta("시비꼬", fetch_if_missing=False) is not None
            assert len(session.calls) == calls_after_seed + 1

            # 중복 호출 시 추가 네트워크 요청 없음
            assert tracker_on.prefetch_preview_meta(["한카리아스", "시비꼬"], async_run=False) is None
            assert len(session.calls) == calls_after_seed + 1

            tracker_on.reset_session()
            assert len(tracker_on._meta_prefetched_sids) == 0
        finally:
            adv.close()


def _build_synergy_mock_advisor(tmpdir: str) -> BattleAdvisor:
    cache_path = Path(tmpdir) / "meta_synergy.json"
    team_specs = [
        ("Garchomp", "garchomp", 1, ["Charizard", "Primarina", "Mimikyu"]),
        ("Charizard", "charizard", 8, ["Garchomp", "Mimikyu", "Hippowdon"]),
        ("Primarina", "primarina", 2, ["Garchomp"]),
        ("Mimikyu", "mimikyu", 4, ["Charizard"]),
        ("Milotic", "milotic", 68, ["Scizor"]),
        ("Scizor", "scizor", 40, []),
    ]
    rankings = [
        {"position": rk, "name": name, "slug": sid, "showdown_id": sid}
        for name, sid, rk, _ in team_specs
    ]
    pokemon = {
        sid: parse_battle_rows(
            _make_battle_payload(
                name,
                [{"hp": 2, "atk": 32, "spe": 32, "pct": 30.0}],
                [("Jolly", "Speed", "Sp. Atk", 50.0)],
                teammates=tms,
            ),
            showdown_id=sid,
            rank=rk,
            data_version="v_syn",
        )
        for name, sid, rk, tms in team_specs
    }
    cache_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "format": "Singles",
                "data_version": "v_syn",
                "rankings": rankings,
                "pokemon": pokemon,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return BattleAdvisor(meta_store=BattleMetaStore(cache_path=cache_path, online=False))


def test_enemy_preview_synergy_analysis():
    with tempfile.TemporaryDirectory() as tmpdir:
        adv = _build_synergy_mock_advisor(tmpdir)
        try:
            enemy_6 = ["한카리아스", "리자몽", "누리레느", "따라큐", "밀로틱", "핫삼"]
            adv.set_enemy_preview_team(enemy_6)
            brief = adv.analyze_enemy_preview()
            assert brief.enemy_team_ko == enemy_6
            assert brief.synergy_pairs
            top_pair = brief.synergy_pairs[0]
            assert top_pair.is_mutual is True
            assert {top_pair.species_a_ko, top_pair.species_b_ko} == {"한카리아스", "리자몽"}
            assert "한카리아스" in brief.predicted_lead_core
            assert "리자몽" in brief.predicted_lead_core
            console_txt = brief.format_console_text()
            assert "상대 주축 시너지 코어" in console_txt
            assert "주요 팀원 시너지" in console_txt
            assert "←" in console_txt  # 역방향 단방향 페어(밀로틱←핫삼 또는 리자몽←따라큐) 화살표 확인
        finally:
            adv.close()


def test_enemy_backline_prediction_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        adv = _build_synergy_mock_advisor(tmpdir)
        try:
            enemy_6 = ["한카리아스", "리자몽", "누리레느", "따라큐", "밀로틱", "핫삼"]
            adv.set_enemy_preview_team(enemy_6)

            # Turn 1: 한카리아스 1마리 공개 -> 양방향 1순위 시너지인 리자몽이 뒷라인 1위
            b1 = adv.evaluate_turn(
                ally_species_ko="한카리아스",
                enemy_species_ko="한카리아스",
                ally_cur_hp=185,
                ally_max_hp=185,
                enemy_hp_percent=100,
                turn_index=1,
            )
            assert b1.predicted_backline
            assert b1.predicted_backline[0].species_ko == "리자몽"
            assert b1.predicted_backline[0].match_directions.get("한카리아스") == "mutual"
            b1_txt = b1.format_console_text()
            assert "뒷라인 유력 후보" in b1_txt
            assert "한카리아스↔#" in b1_txt

            # Turn 2: 리자몽(메가리자몽Y) 2마리째 공개 -> 남은 4마리 중 따라큐 1위
            b2 = adv.evaluate_turn(
                ally_species_ko="마스카나",
                enemy_species_ko="메가리자몽Y",
                ally_cur_hp=151,
                ally_max_hp=151,
                enemy_hp_percent=100,
                turn_index=2,
                is_enemy_mega=True,
            )
            assert b2.predicted_backline
            assert len(b2.predicted_backline) == 4
            assert b2.predicted_backline[0].species_ko == "따라큐"

            # Turn 3: 밀로틱 3마리째 공개 -> 싱글 3마리 모두 확인되어 뒷라인 예측 비활성([])
            b3 = adv.evaluate_turn(
                ally_species_ko="마스카나",
                enemy_species_ko="밀로틱",
                ally_cur_hp=151,
                ally_max_hp=151,
                enemy_hp_percent=100,
                turn_index=3,
            )
            assert b3.predicted_backline == []

            snap = adv.get_battle_snapshot()
            snap_json = json.dumps(snap, ensure_ascii=False)
            assert "enemy_preview_team" in snap_json
            assert snap["revealed_enemy_species"] == ["한카리아스", "리자몽", "밀로틱"]
        finally:
            adv.close()


if __name__ == "__main__":
    test_showdown_id_mapping_all_species_and_aliases()
    test_parse_battle_rows_and_cache_persistence()
    test_sync_top_n_version_skip_partial_retry_and_negative_cache()
    test_prefetch_species_cold_ttl_and_offline_stale_fallback()
    test_six_case_dedup_expansion_and_nature_pairing()
    test_deduction_filtering_speed_bulk_and_scarf()
    test_video_tracker_preview_prefetch_hook()
    test_enemy_preview_synergy_analysis()
    test_enemy_backline_prediction_lifecycle()
    print("✅ test_meta_store.py 전체 단위 테스트 통과!")
