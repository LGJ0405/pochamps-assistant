# 포챔스 배틀 어시스턴트 — Step 4: 싱글 배틀 데이터 API 연동 및 픽률 기반 어드바이저 고도화 가이드

포켓몬 챔피언스(포챔스) 배틀 어시스턴트의 **Step 4: `championsbattledata.com` 싱글 배틀 데이터 API 연동, 로컬 메타 캐시 동기화, 6케이스 노력치 후보 산출 및 역추론 필터링**에 관한 구현 상세 및 검증 정리 문서입니다.

---

## 1. 개요 (Overview)

인게임 대전 시 상대 포켓몬의 스펙이 확정되지 않은 초기 턴에서도 실전 픽률 통계와 기준축을 함께 반영해 정밀한 데미지·KO 판정을 제공하고, 교전 정보가 쌓일수록 모순 후보를 자동 소거합니다. (변수 과다 방지를 위해 현재는 **싱글(Singles) 포맷 전용**으로 동작합니다.)

1. **Showdown ID 정규화 (`src/adapter.py`)**:
   * `DataAdapter.to_showdown_id()`를 통해 한글/영문 종족명을 `championsbattledata.com` 조회용 ID로 변환합니다.
   * 메가진화 폼은 기본형 통계에 합산되므로 `normalize_base_species_en()`으로 기본 ID에 매핑하고, 폼 접미사 차이가 있는 4종(`킬가르도`→`aegislash`, `비비용`→`vivillonfancy`, `파밀리쥐`→`mausholdfour`, `시비꼬`→`squawkabillyyellow`) 별칭을 반영했습니다.
2. **로컬 배틀 메타 캐시 & 동기화 (`src/meta_store.py`)**:
   * `BattleMetaStore`가 `data/battle_meta_singles.json`에 랭킹(262종) 및 포켓몬별 6개 카테고리(`move`, `held_item`, `ability`, `stat_alignment`, `stat_points`, `teammate`)를 저장합니다.
   * `dataVersion` 비교를 통해 동일 버전 재동기화를 즉시 스킵하고, 상위 100위 사전 일괄 갱신 + 100위 밖 포켓몬 온디맨드 조회 + 5일 Cold TTL + 404 네거티브 캐시 + 오프라인·장애 시 기존 캐시(stale) 폴백을 지원합니다.
3. **CLI 배치 동기화 스크립트 (`scripts/sync_battle_meta.py`)**:
   * `--top-n 100`, `--force`, `--species` 옵션으로 상위권 일괄 갱신 또는 특정 포켓몬 온디맨드 프리페치를 실행합니다.
4. **6케이스 후보 산출 및 역추론 필터링 (`src/battle_advisor.py`)**:
   * `BattleAdvisor`가 메타 상위 **1~3위** `stat_points`(충돌 없는 최상위 픽률 성격 자동 페어링) + 기준축 **3종(`무보정`, `준보정`, `극보정`)**을 조합해 **최대 6케이스**를 구성하고, 1~3위 중 기준축과 중복되는 분배가 있으면 **최대 6위까지 확장**합니다.
   * 교전 중 확보된 선후공 스피드 역추론(`max_possible_base_spe`, `min_possible_base_spe`, 스카프 가능성) 및 물리·특수 내구 역산(`H32`/`H2`, `B`/`D`)과 모순되는 후보는 `is_eliminated=True`로 자동 배제합니다.
5. **선출 화면 백그라운드 프리페치 (`src/vision/video_tracker.py`)**:
   * `enable_meta_prefetch=True` 활성화 시 `TEAM_PREVIEW` 6v6 엔트리 확정 직후 캐시에 없거나 만료된 상대 포켓몬만 백그라운드 스레드(`prefetch_preview_meta()`)로 미리 조회합니다.
6. **팀원 시너지(`teammates`) 기반 선출 코어·뒷라인 예측 (`src/battle_advisor.py`)**:
   * 선출 6마리 확정 시 `analyze_enemy_preview()`가 상대 엔트리 내부의 `teammates` 교차 대조(양방향 매칭 가중치)로 핵심 시너지 페어·선출 유력 코어를 산출합니다.
   * 대전 중 이미 등장한 상대 포켓몬(1~2마리)을 기준으로 `predict_enemy_backline()`이 미등장 뒷라인 유력 후보를 실시간 예측하고, 3마리 모두 공개되면 자동 비활성화됩니다.

---

## 2. 데이터 동기화 및 사용 방법 (Setup Guide)

### 2.1 배틀 메타 일괄/온디맨드 동기화
```powershell
# Windows PowerShell
$env:PYTHONIOENCODING = "utf-8"

# 싱글 랭킹 상위 100위 일괄 동기화 (dataVersion 동일 시 자동 스킵)
python scripts/sync_battle_meta.py --top-n 100

# 버전과 무관하게 강제 재수집
python scripts/sync_battle_meta.py --top-n 100 --force

# 100위 밖 특정 포켓몬만 온디맨드 프리페치
python scripts/sync_battle_meta.py --species 킬가르도 시비꼬
```

### 2.2 캐시 갱신 정책 요약

| 구분 | 대상 범위 | 갱신 조건 | 오프라인 / 장애 시 동작 |
| :--- | :--- | :--- | :--- |
| **사전 일괄 갱신** | 싱글 랭킹 상위 100위 | `GET /api/rankings`의 `dataVersion` 변경 시 | 기존 로컬 캐시 유지 (`BattleAdvisor` 기본 `online=False`) |
| **온디맨드 조회** | 100위 밖 선출 포켓몬 | 미캐시 또는 `fetched_at` 기준 5일(`cold_ttl_days`) 경과 시 | 네트워크 오류 시 기존 유효 캐시(stale) 보존 및 폴백 반환 |
| **네거티브 캐시** | 데이터 미등록(404 / 빈 rows) | `no_data=True` 기록 후 5일 TTL 내 재요청 생략 | — |

---

## 3. 시스템 아키텍처 (Architecture)

```mermaid
sequenceDiagram
    autonumber
    box rgba(59, 130, 246, 0.1) 동기화 & 비전 [sync / vision]
        participant API as championsbattledata.com<br/>[/api/rankings & /api/battle]
        participant CLI as sync_battle_meta.py<br/>& BattleVideoTracker
        participant STR as BattleMetaStore<br/>[data/battle_meta_singles.json]
    end
    box rgba(16, 185, 129, 0.1) 어드바이저 & 계산 [battle_advisor & calc]
        participant ADV as BattleAdvisor<br/>[6케이스 & 역추론 필터]
        participant CLC as CalcBridge & @smogon/calc<br/>[Gen 0]
    end

    CLI->>API: GET /api/rankings?format=Singles
    API-->>CLI: 262종 랭킹 + dataVersion
    CLI->>STR: 상위 100종 일괄 저장 [동일 버전 시 스킵]
    Note over CLI,STR: 선출 화면 확정 시 100위 밖 포켓몬 백그라운드 프리페치
    ADV->>STR: get_meta [로컬 캐시 전용, 메가폼 기본형 정규화]
    STR-->>ADV: spreads[66 SP], natures, items, abilities, moves
    ADV->>ADV: 기준축 3종 + 메타 1~3위 조합 [중복 시 최대 6위 확장]
    ADV->>ADV: 스피드·스카프·물리/특수 내구 역추론 모순 후보 배제
    ADV->>CLC: 생존 후보별 데미지·KO 판정 계산 요청
    CLC-->>ADV: TurnDecisionBrief [case_calcs 포함] 반환
```

### 3.1 프로젝트 파일 구조
> `✨ NEW`: Step 4에서 신규 생성된 파일  
> `🔄 UPDATED`: Step 4에서 확장 및 개선된 파일

```text
pochamps-assistant/
├── data/
│   └── battle_meta_singles.json  # [✨ NEW] 싱글 상위 100위+온디맨드 로컬 메타 캐시 (Git 제외)
├── docs/
│   └── STEP4_GUIDE.md            # [✨ NEW] 본 문서 (Step 4 배틀 데이터 연동 가이드)
├── scripts/
│   └── sync_battle_meta.py       # [✨ NEW] 싱글 배틀 메타 일괄/온디맨드 동기화 CLI 스크립트
├── src/
│   ├── vision/
│   │   └── video_tracker.py      # [🔄 UPDATED] TEAM_PREVIEW 확정 시 선택적 백그라운드 프리페치 훅 추가
│   ├── adapter.py                # [🔄 UPDATED] to_showdown_id() 및 4종 폼 별칭(_SHOWDOWN_ID_ALIASES) 추가
│   ├── meta_store.py             # [✨ NEW] BattleMetaStore 로컬 캐시, dataVersion 증분 동기화 및 폴백 관리
│   └── battle_advisor.py         # [🔄 UPDATED] 6케이스 후보 산출·성격 페어링·역추론 필터링 연동
├── .gitignore                    # [🔄 UPDATED] data/battle_meta_*.json 제외 규칙 추가
├── README.md                     # [🔄 UPDATED] Step 4 실행 명령 및 문서 목록 추가
└── test_meta_store.py            # [✨ NEW] 메타 캐시·6케이스 확장·역추론 필터링 오프라인 단위 테스트
```

### 3.2 6케이스 후보 산출·중복 확장 및 역추론 필터링 규칙
1. **5개 계산 축별 기준 3종 (`무보정` / `준보정` / `극보정`)**:
   * `phys_def` / `spec_def`: 무투자(`0`) / `H32 B32` 또는 `H32 D32` 중립 / `H32 B32+` (`Impish`) 또는 `H32 D32+` (`Calm`)
   * `phys_atk` / `spec_atk` / `body_press_atk`: 무투자(`0`) / 공격·특공·방어 `32` 중립 / `32+` (`Adamant`/`Modest`/`Impish`)
2. **성격 3단계 자동 페어링 (`_pair_nature_for_spread`)**:
   * Pass 1: 주 투자 능력치(16 SP 이상)를 올리고(`stat_up`) 다른 투자 능력치를 깎지 않는(`stat_down`) 최상위 픽률 성격
   * Pass 2: 주 투자 능력치를 깎지 않는 최상위 픽률 성격
   * Pass 3: 최상위 픽률 성격 또는 중립(`Serious`) 폴백
3. **중복 통합 및 최대 6위 확장 (`build_enemy_candidates`)**:
   * 메타 1~3위 분배가 기준축과 동일 시그니처이면 별도 슬롯을 소모하지 않고 기준축에 `meta+reference`로 병합(예: `극보정·메타1위`)한 뒤, 다음 순위(최대 6위)를 끌어와 최대 6개 고유 케이스를 채웁니다.
   * 예: 아머까오(`phys_def`)는 1위(`H32 B32 D2`)·4위(`H32 B32 S2`)가 모두 `극보정`과 중복되어 **5위(`meta_5`)까지 확장**해 총 6개 케이스를 구성합니다.

---

## 4. 트러블슈팅 이력 (Troubleshooting History)

| 번호 | 증상 | 원인 | 해결 방법 |
| :--- | :--- | :--- | :--- |
| **1** | `/api/pokemon/{id}` 호출 시 통계 행 대신 CSV 경로 인덱스만 반환 | `championsbattledata.com`에서 실제 파싱된 통계 JSON은 별도 배틀 엔드포인트에서 제공됨 | `GET /api/battle/Singles/{showdownId}` 엔드포인트를 사용해 6개 카테고리(`move`, `held_item`, `ability`, `stat_alignment`, `stat_points`, `teammate`) 수집 |
| **2** | 메가진화 ID(`charizardmegay` 등) 조회 시 404 Not Found 반환 | 메가진화 사용 통계가 별도 폼이 아닌 기본형(`charizard` 등)에 합산 저장되어 있음 | `DataAdapter.to_showdown_id()`에서 `normalize_base_species_en()`으로 기본형 조회 후, 메가진화 특성은 `@smogon/calc` 공식 메타데이터로 자동 결합 |
| **3** | 262종 랭킹 중 4종(`킬가르도`, `비비용`, `파밀리쥐`, `시비꼬`)이 `ko_to_en.json` 기본 ID와 불일치 | API가 기본 폼 슬러그 대신 대표 폼 접미사(`vivillonfancy`, `mausholdfour`, `squawkabillyyellow`) 또는 통합명(`aegislash`) 사용 | `src/adapter.py`에 `_SHOWDOWN_ID_ALIASES` 매핑 4건을 추가해 262종 + 메가 83종 100% 매핑 달성 |
| **4** | `stat_points`(66 SP 분배)와 `stat_alignment`(성격)가 분리 제공되어 단일 조합이 없음 | API 통계가 분배 순위와 성격 순위를 독립 카테고리로 집계 | 주 투자 능력치(16 SP 이상)와 충돌하지 않으며 상승 스탯이 일치하는 최상위 픽률 성격을 `_pair_nature_for_spread()`로 자동 페어링 |
| **5** | 대전 평가 중 네트워크 지연/오류 시 턴 브리핑 블로킹 또는 기존 캐시 손상 우려 | 매 턴 원격 API를 호출하거나 실패 응답으로 정상 캐시를 덮어쓸 경우 실시간성 저하 | `BattleAdvisor`는 기본 `online=False`로 로컬 캐시만 조회하고, 저장 시 임시 파일(`os.replace`) 원자적 교체 및 장애 시 기존 유효 캐시(stale) 보존 |

---

## 5. 테스트 및 검증 방법 (Testing)

```powershell
# Windows PowerShell
$env:PYTHONIOENCODING = "utf-8"

# 1. Step 4 오프라인 단위 테스트 (모의 세션 기반 9개 시나리오)
python test_meta_store.py

# 2. 전체 단위·비전 회귀 테스트 (Step 1~4 전체 33건)
pytest test_step1_calc.py test_step2_data_link.py test_battle_state.py test_party_ocr.py test_step3_1_vision.py test_step3_2_vision.py test_meta_store.py -v

# 3. 실전 배틀 녹화 영상 통합 검증 (메타 요약 + 6케이스 후보 데미지·역추론 필터링)
python test_step3_3_vision.py tests/battle_play_v4.mp4
```

* **검증 결과**:
  * `sync_battle_meta.py --top-n 100`: `version=20261125155029000`, 상위 100종 수집 실패 0건, 재실행 시 `up_to_date` 즉시 스킵.
  * 전체 `pytest`: **33 passed** (`test_meta_store.py` 9건 + 기존 회귀 24건).
  * `test_step3_3_vision.py tests/battle_play_v4.mp4`: 6v6 선출, 6개 커맨드 턴, 7건 상태 이벤트 통과 (한카리아스 `#1`, 메가리자몽Y `#8`, 밀로틱 `#68` 메타 및 6케이스 후보 계산 확인).
