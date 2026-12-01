# -*- coding: utf-8 -*-
"""
meta_store.py
championsbattledata.com 싱글(Singles) 배틀 메타 데이터 로컬 캐시 및 동기화 모듈
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from .adapter import DataAdapter

DEFAULT_BASE_URL = "https://championsbattledata.com"
DEFAULT_FORMAT = "Singles"
DEFAULT_CACHE_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "battle_meta_singles.json"
)
DEFAULT_PREWARM_TOP_N = 100
DEFAULT_COLD_TTL_DAYS = 5
DEFAULT_REQUEST_TIMEOUT = 10.0
DEFAULT_SYNC_DELAY_SEC = 0.12
SCHEMA_VERSION = 1

_STAT_NAME_MAP = {
    "HP": "hp",
    "Attack": "atk",
    "Defense": "def",
    "Sp. Atk": "spa",
    "Sp. Def": "spd",
    "Speed": "spe",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def parse_battle_rows(
    payload: dict[str, Any],
    showdown_id: str,
    rank: Optional[int] = None,
    data_version: str = "",
    fetched_at: Optional[str] = None,
) -> dict[str, Any]:
    """API `/api/battle/{format}/{showdownId}` 응답의 rows를 구조화된 메타 엔트리로 파싱합니다."""
    rows = payload.get("rows") or []
    moves: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    abilities: list[dict[str, Any]] = []
    natures: list[dict[str, Any]] = []
    spreads: list[dict[str, Any]] = []
    teammates: list[dict[str, Any]] = []

    for row in rows:
        if not isinstance(row, dict):
            continue
        cat = row.get("category")
        r_num = _safe_int(row.get("rank"), 999)
        pct = _safe_float(row.get("percentage_value"), 0.0)
        name = str(row.get("name") or "")

        if cat == "move":
            if name:
                moves.append({"rank": r_num, "name": name, "pct": pct})
        elif cat == "held_item":
            if name:
                items.append({"rank": r_num, "name": name, "pct": pct})
        elif cat == "ability":
            if name:
                abilities.append({"rank": r_num, "name": name, "pct": pct})
        elif cat == "stat_alignment":
            if name:
                stat_up = _STAT_NAME_MAP.get(str(row.get("stat_up") or ""), "")
                stat_down = _STAT_NAME_MAP.get(str(row.get("stat_down") or ""), "")
                natures.append(
                    {
                        "rank": r_num,
                        "name": name,
                        "stat_up": stat_up,
                        "stat_down": stat_down,
                        "pct": pct,
                    }
                )
        elif cat == "stat_points":
            evs = {
                "hp": _safe_int(row.get("hp_points"), 0),
                "atk": _safe_int(row.get("attack_points"), 0),
                "def": _safe_int(row.get("defense_points"), 0),
                "spa": _safe_int(row.get("sp_atk_points"), 0),
                "spd": _safe_int(row.get("sp_def_points"), 0),
                "spe": _safe_int(row.get("speed_points"), 0),
            }
            spreads.append({"rank": r_num, "evs": evs, "pct": pct})
        elif cat == "teammate":
            if name:
                teammates.append({"rank": r_num, "name": name})

    moves.sort(key=lambda x: x["rank"])
    items.sort(key=lambda x: x["rank"])
    abilities.sort(key=lambda x: x["rank"])
    natures.sort(key=lambda x: x["rank"])
    spreads.sort(key=lambda x: x["rank"])
    teammates.sort(key=lambda x: x["rank"])

    is_no_data = len(rows) == 0
    return {
        "showdown_id": showdown_id,
        "pokemon": str(payload.get("pokemon") or ""),
        "rank": rank,
        "data_version": data_version,
        "fetched_at": fetched_at or _utc_now_iso(),
        "no_data": is_no_data,
        "moves": moves,
        "items": items,
        "abilities": abilities,
        "natures": natures,
        "spreads": spreads,
        "teammates": teammates,
    }


class BattleMetaStore:
    """championsbattledata.com 싱글 배틀 메타 로컬 캐시 및 동기화 매니저"""

    def __init__(
        self,
        cache_path: Optional[Path] = None,
        adapter: Optional[DataAdapter] = None,
        base_url: str = DEFAULT_BASE_URL,
        format_name: str = DEFAULT_FORMAT,
        session: Optional[requests.Session] = None,
        timeout: float = DEFAULT_REQUEST_TIMEOUT,
        cold_ttl_days: int = DEFAULT_COLD_TTL_DAYS,
        online: bool = True,
    ):
        self.cache_path = Path(cache_path) if cache_path else DEFAULT_CACHE_PATH
        self.adapter = adapter or DataAdapter()
        self.base_url = base_url.rstrip("/")
        self.format_name = format_name
        self.timeout = timeout
        self.cold_ttl_days = cold_ttl_days
        self.online = online

        self._lock = threading.RLock()
        self._session = session or requests.Session()
        if session is None:
            self._session.headers.update(
                {"User-Agent": "pochamps-assistant/1.0 (+meta-sync)"}
            )

        self._data: dict[str, Any] = self._empty_cache()
        self._rank_by_id: dict[str, int] = {}
        self._load()

    def _empty_cache(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "format": self.format_name,
            "data_version": "",
            "generated_at": "",
            "season": "",
            "synced_at": "",
            "prewarm_top_n": DEFAULT_PREWARM_TOP_N,
            "rankings": [],
            "pokemon": {},
        }

    def _rebuild_rank_index(self) -> None:
        rank_map: dict[str, int] = {}
        for item in self._data.get("rankings", []):
            sid = str(item.get("showdown_id") or item.get("showdownId") or "")
            pos = _safe_int(item.get("position"), 0)
            if sid and pos > 0:
                rank_map[sid] = pos
        self._rank_by_id = rank_map

    def _load(self) -> None:
        with self._lock:
            if not self.cache_path.exists():
                self._data = self._empty_cache()
                self._rank_by_id = {}
                return
            try:
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if not isinstance(loaded, dict):
                    raise ValueError("캐시 루트 타입이 dict가 아닙니다.")
                base = self._empty_cache()
                base.update(loaded)
                if not isinstance(base.get("rankings"), list):
                    base["rankings"] = []
                if not isinstance(base.get("pokemon"), dict):
                    base["pokemon"] = {}
                self._data = base
                self._rebuild_rank_index()
            except Exception as e:
                print(
                    f"[BattleMetaStore] 캐시 로드 실패({self.cache_path}): {e} -> 빈 캐시로 초기화합니다."
                )
                self._data = self._empty_cache()
                self._rank_by_id = {}

    def _save(self) -> None:
        with self._lock:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.cache_path.with_suffix(".json.tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.cache_path)

    @property
    def data_version(self) -> str:
        return str(self._data.get("data_version") or "")

    @property
    def season(self) -> str:
        return str(self._data.get("season") or "")

    @property
    def generated_at(self) -> str:
        return str(self._data.get("generated_at") or "")

    @property
    def rankings(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._data.get("rankings", []))

    @property
    def cached_count(self) -> int:
        with self._lock:
            return sum(
                1
                for entry in self._data.get("pokemon", {}).values()
                if isinstance(entry, dict) and not entry.get("no_data")
            )

    def resolve_showdown_id(self, species_ko_or_en: str) -> str:
        """한글/영문 종족명(메가진화 포함)을 기본형 showdownId로 변환합니다."""
        return self.adapter.to_showdown_id(species_ko_or_en, normalize_mega=True)

    def get_rank(self, species_ko_or_en: str) -> Optional[int]:
        """캐시된 싱글 랭킹 순위를 O(1)로 반환합니다."""
        sid = self.resolve_showdown_id(species_ko_or_en)
        if not sid:
            return None
        with self._lock:
            return self._rank_by_id.get(sid)

    def is_entry_stale(self, entry: dict[str, Any]) -> bool:
        """엔트리가 현재 버전 또는 cold_ttl_days 기준으로 오래되었는지 판별합니다."""
        entry_ver = str(entry.get("data_version") or "")
        store_ver = self.data_version
        if entry_ver and store_ver and entry_ver == store_ver:
            return False

        fetched_raw = str(entry.get("fetched_at") or "")
        if not fetched_raw:
            return True
        try:
            fetched_dt = datetime.fromisoformat(fetched_raw.replace("Z", "+00:00"))
            if fetched_dt.tzinfo is None:
                fetched_dt = fetched_dt.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) - fetched_dt >= timedelta(
                days=self.cold_ttl_days
            )
        except ValueError:
            return True

    def get_meta(
        self, species_ko_or_en: str, fetch_if_missing: bool = False
    ) -> Optional[dict[str, Any]]:
        """포켓몬 배틀 메타를 조회합니다. (메가진화는 기본형 통계로 자동 정규화)"""
        sid = self.resolve_showdown_id(species_ko_or_en)
        if not sid:
            return None

        with self._lock:
            entry = self._data.get("pokemon", {}).get(sid)

        if isinstance(entry, dict) and not entry.get("no_data"):
            if fetch_if_missing and self.online and self.is_entry_stale(entry):
                refreshed = self.fetch_pokemon(sid, save=True)
                if refreshed is not None:
                    return refreshed
            return copy.deepcopy(entry)

        if isinstance(entry, dict) and entry.get("no_data"):
            if fetch_if_missing and self.online and self.is_entry_stale(entry):
                return self.fetch_pokemon(sid, save=True)
            return None

        if fetch_if_missing and self.online:
            return self.fetch_pokemon(sid, save=True)
        return None

    def fetch_rankings(self) -> dict[str, Any]:
        """원격 랭킹 목록을 조회합니다."""
        url = f"{self.base_url}/api/rankings"
        resp = self._session.get(
            url, params={"format": self.format_name}, timeout=self.timeout
        )
        resp.raise_for_status()
        return resp.json()

    def fetch_pokemon(
        self,
        showdown_id: str,
        data_version: Optional[str] = None,
        save: bool = True,
    ) -> Optional[dict[str, Any]]:
        """단일 showdownId의 배틀 데이터를 조회하여 캐시에 저장합니다."""
        sid = str(showdown_id or "").strip().lower()
        if not sid:
            return None

        with self._lock:
            existing = self._data.get("pokemon", {}).get(sid)
            rank = self._rank_by_id.get(sid)

        if not self.online:
            if isinstance(existing, dict) and not existing.get("no_data"):
                return copy.deepcopy(existing)
            return None

        url = f"{self.base_url}/api/battle/{self.format_name}/{sid}"
        try:
            resp = self._session.get(url, timeout=self.timeout)
            if resp.status_code == 404:
                neg_entry = {
                    "showdown_id": sid,
                    "pokemon": "",
                    "rank": rank,
                    "data_version": data_version or self.data_version,
                    "fetched_at": _utc_now_iso(),
                    "no_data": True,
                    "moves": [],
                    "items": [],
                    "abilities": [],
                    "natures": [],
                    "spreads": [],
                    "teammates": [],
                }
                with self._lock:
                    self._data["pokemon"][sid] = neg_entry
                if save:
                    self._save()
                return None

            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError("배틀 데이터 응답이 dict 형식이 아닙니다.")

            entry = parse_battle_rows(
                payload=payload,
                showdown_id=sid,
                rank=rank,
                data_version=data_version or self.data_version,
            )
            with self._lock:
                self._data["pokemon"][sid] = entry
            if save:
                self._save()

            if entry.get("no_data"):
                return None
            return copy.deepcopy(entry)

        except Exception:
            # 일시적인 네트워크/서버 오류 시 기존 유효 캐시를 절대 덮어쓰지 않음
            if isinstance(existing, dict) and not existing.get("no_data"):
                return copy.deepcopy(existing)
            return None

    def sync_top_n(
        self,
        top_n: int = DEFAULT_PREWARM_TOP_N,
        force: bool = False,
        delay_sec: float = DEFAULT_SYNC_DELAY_SEC,
        progress_callback: Optional[Callable[[int, int, str, bool], None]] = None,
    ) -> dict[str, Any]:
        """싱글 랭킹 상위 top_n 포켓몬의 배틀 데이터를 일괄 동기화합니다."""
        if not self.online:
            return {
                "status": "offline",
                "fetched": 0,
                "skipped": 0,
                "failed": 0,
                "total_targets": 0,
                "data_version": self.data_version,
            }

        try:
            remote = self.fetch_rankings()
        except Exception as e:
            return {
                "status": "error",
                "error": str(e),
                "fetched": 0,
                "skipped": 0,
                "failed": 0,
                "total_targets": 0,
                "data_version": self.data_version,
            }

        remote_version = str(remote.get("dataVersion") or "")
        remote_generated_at = str(remote.get("generatedAt") or "")
        remote_season = str(remote.get("season") or "")
        raw_rankings = remote.get("rankings") or []

        norm_rankings: list[dict[str, Any]] = []
        for r in raw_rankings:
            if not isinstance(r, dict):
                continue
            sid = str(r.get("showdownId") or r.get("showdown_id") or "").strip().lower()
            pos = _safe_int(r.get("position"), 0)
            if not sid or pos <= 0:
                continue
            norm_rankings.append(
                {
                    "position": pos,
                    "name": str(r.get("name") or ""),
                    "slug": str(r.get("slug") or ""),
                    "showdown_id": sid,
                }
            )
        norm_rankings.sort(key=lambda x: x["position"])

        with self._lock:
            rankings_changed = norm_rankings != self._data.get("rankings", [])
            self._data["rankings"] = norm_rankings
            self._rebuild_rank_index()
            top_targets = norm_rankings[: max(0, top_n)]

            to_fetch: list[str] = []
            for item in top_targets:
                sid = item["showdown_id"]
                existing = self._data.get("pokemon", {}).get(sid)
                if (
                    force
                    or not isinstance(existing, dict)
                    or not remote_version
                    or existing.get("data_version") != remote_version
                ):
                    to_fetch.append(sid)

            same_version = bool(remote_version) and self.data_version == remote_version

        if not to_fetch and same_version:
            if rankings_changed or not self.cache_path.exists():
                self._save()
            return {
                "status": "up_to_date",
                "fetched": 0,
                "skipped": len(top_targets),
                "failed": 0,
                "total_targets": len(top_targets),
                "data_version": remote_version,
            }

        fetched = 0
        failed = 0
        skipped = len(top_targets) - len(to_fetch)

        try:
            total = len(to_fetch)
            for idx, sid in enumerate(to_fetch, start=1):
                url = f"{self.base_url}/api/battle/{self.format_name}/{sid}"
                ok = False
                try:
                    resp = self._session.get(url, timeout=self.timeout)
                    if resp.status_code == 404:
                        with self._lock:
                            self._data["pokemon"][sid] = {
                                "showdown_id": sid,
                                "pokemon": "",
                                "rank": self._rank_by_id.get(sid),
                                "data_version": remote_version,
                                "fetched_at": _utc_now_iso(),
                                "no_data": True,
                                "moves": [],
                                "items": [],
                                "abilities": [],
                                "natures": [],
                                "spreads": [],
                                "teammates": [],
                            }
                        fetched += 1
                        ok = True
                    else:
                        resp.raise_for_status()
                        payload = resp.json()
                        if not isinstance(payload, dict):
                            raise ValueError("응답이 dict가 아닙니다.")
                        with self._lock:
                            rank = self._rank_by_id.get(sid)
                            entry = parse_battle_rows(
                                payload=payload,
                                showdown_id=sid,
                                rank=rank,
                                data_version=remote_version,
                            )
                            self._data["pokemon"][sid] = entry
                        fetched += 1
                        ok = True
                except Exception:
                    failed += 1
                    ok = False

                if progress_callback is not None:
                    progress_callback(idx, total, sid, ok)

                if delay_sec > 0 and idx < total:
                    time.sleep(delay_sec)

            with self._lock:
                self._data["prewarm_top_n"] = top_n
                if remote_generated_at:
                    self._data["generated_at"] = remote_generated_at
                if remote_season:
                    self._data["season"] = remote_season
                if failed == 0:
                    self._data["data_version"] = remote_version
                    self._data["synced_at"] = _utc_now_iso()
        finally:
            self._save()

        return {
            "status": "synced" if failed == 0 else "partial",
            "fetched": fetched,
            "skipped": skipped,
            "failed": failed,
            "total_targets": len(top_targets),
            "data_version": remote_version,
        }

    def prefetch_species(
        self,
        species_list: list[str],
        force: bool = False,
        delay_sec: float = 0.05,
    ) -> dict[str, list[str]]:
        """지정된 포켓몬 목록 중 캐시에 없거나 만료된 항목만 온디맨드로 조회해 저장합니다."""
        fetched: list[str] = []
        cached: list[str] = []
        no_data: list[str] = []
        failed: list[str] = []

        unique_sids: list[str] = []
        seen: set[str] = set()
        for sp in species_list:
            sid = self.resolve_showdown_id(sp)
            if sid and sid not in seen:
                seen.add(sid)
                unique_sids.append(sid)

        to_fetch: list[str] = []
        with self._lock:
            for sid in unique_sids:
                existing = self._data.get("pokemon", {}).get(sid)
                if (
                    not force
                    and isinstance(existing, dict)
                    and not self.is_entry_stale(existing)
                ):
                    if existing.get("no_data"):
                        no_data.append(sid)
                    else:
                        cached.append(sid)
                else:
                    to_fetch.append(sid)

        if not to_fetch:
            return {
                "fetched": fetched,
                "cached": cached,
                "no_data": no_data,
                "failed": failed,
            }

        if not self.online:
            failed.extend(to_fetch)
            return {
                "fetched": fetched,
                "cached": cached,
                "no_data": no_data,
                "failed": failed,
            }

        try:
            total = len(to_fetch)
            for idx, sid in enumerate(to_fetch, start=1):
                url = f"{self.base_url}/api/battle/{self.format_name}/{sid}"
                try:
                    resp = self._session.get(url, timeout=self.timeout)
                    if resp.status_code == 404:
                        with self._lock:
                            self._data["pokemon"][sid] = {
                                "showdown_id": sid,
                                "pokemon": "",
                                "rank": self._rank_by_id.get(sid),
                                "data_version": self.data_version,
                                "fetched_at": _utc_now_iso(),
                                "no_data": True,
                                "moves": [],
                                "items": [],
                                "abilities": [],
                                "natures": [],
                                "spreads": [],
                                "teammates": [],
                            }
                        no_data.append(sid)
                    else:
                        resp.raise_for_status()
                        payload = resp.json()
                        if not isinstance(payload, dict):
                            raise ValueError("응답이 dict가 아닙니다.")
                        with self._lock:
                            rank = self._rank_by_id.get(sid)
                            entry = parse_battle_rows(
                                payload=payload,
                                showdown_id=sid,
                                rank=rank,
                                data_version=self.data_version,
                            )
                            self._data["pokemon"][sid] = entry
                        if entry.get("no_data"):
                            no_data.append(sid)
                        else:
                            fetched.append(sid)
                except Exception:
                    failed.append(sid)

                if delay_sec > 0 and idx < total:
                    time.sleep(delay_sec)
        finally:
            self._save()

        return {
            "fetched": fetched,
            "cached": cached,
            "no_data": no_data,
            "failed": failed,
        }
