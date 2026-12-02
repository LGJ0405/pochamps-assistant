# -*- coding: utf-8 -*-
"""
sync_battle_meta.py
championsbattledata.com 싱글(Singles) 배틀 메타 데이터를 로컬 캐시에 동기화하는 CLI 스크립트

실행:
    python scripts/sync_battle_meta.py --top-n 100
    python scripts/sync_battle_meta.py --force
    python scripts/sync_battle_meta.py --species 킬가르도 시비꼬
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.meta_store import BattleMetaStore, DEFAULT_PREWARM_TOP_N, DEFAULT_SYNC_DELAY_SEC


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Pokémon Champions 싱글 배틀 메타 데이터를 로컬 캐시에 동기화합니다."
    )
    parser.add_argument(
        "--top-n",
        type=int,
        default=DEFAULT_PREWARM_TOP_N,
        help=f"사전 갱신할 싱글 상위 랭킹 수 (기본값: {DEFAULT_PREWARM_TOP_N})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="dataVersion이 동일해도 강제로 재수집합니다.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_SYNC_DELAY_SEC,
        help=f"API 요청 간 대기 시간(초) (기본값: {DEFAULT_SYNC_DELAY_SEC})",
    )
    parser.add_argument(
        "--species",
        nargs="*",
        default=None,
        help="특정 포켓몬(한글/영문)만 온디맨드로 프리페치합니다.",
    )
    parser.add_argument(
        "--cache-path",
        type=str,
        default=None,
        help="사용자 지정 캐시 JSON 경로",
    )
    parser.add_argument(
        "--sync-species",
        action="store_true",
        help="메타 동기화 전에 신규 입국 포켓몬명을 data/ko_to_en.json에 자동 반영합니다.",
    )
    parser.add_argument(
        "--with-icons",
        action="store_true",
        help="--sync-species 사용 시 누락된 미니 아이콘도 함께 다운로드합니다.",
    )
    args = parser.parse_args()

    if args.sync_species:
        from scripts.sync_species import sync_species

        sp_res = sync_species(with_icons=args.with_icons, dry_run=False)
        print(
            f"포켓몬명 동기화 완료: 신규 {sp_res['added_count']}종 "
            f"(전체 {sp_res['total_species']}종)"
        )

    cache_path = Path(args.cache_path) if args.cache_path else None
    store = BattleMetaStore(cache_path=cache_path)

    if args.species:
        print(f"대상 포켓몬 {len(args.species)}종 온디맨드 프리페치 시작...")
        result = store.prefetch_species(
            args.species,
            force=args.force,
            delay_sec=args.delay,
        )
        print(
            f"완료: 신규 수집={len(result['fetched'])}, "
            f"캐시 히트={len(result['cached'])}, "
            f"데이터 없음={len(result['no_data'])}, "
            f"실패={len(result['failed'])}"
        )
        if result["failed"]:
            print(f"실패 목록: {result['failed']}")
            return 1
        return 0

    def _on_progress(idx: int, total: int, sid: str, ok: bool) -> None:
        if idx % 10 == 0 or idx == total or not ok:
            mark = "OK" if ok else "FAIL"
            print(f"  [{idx}/{total}] {sid} ({mark})")

    print(f"싱글 상위 {args.top_n}종 배틀 메타 동기화 시작...")
    summary = store.sync_top_n(
        top_n=args.top_n,
        force=args.force,
        delay_sec=args.delay,
        progress_callback=_on_progress,
    )
    status = summary.get("status")
    print(
        f"결과: status={status}, version={summary.get('data_version')}, "
        f"수집={summary.get('fetched')}, 스킵={summary.get('skipped')}, "
        f"실패={summary.get('failed')}, 캐시 보유={store.cached_count}종"
    )
    print(f"저장 경로: {store.cache_path}")
    if status in ("error", "offline", "partial"):
        if summary.get("error"):
            print(f"오류: {summary['error']}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
