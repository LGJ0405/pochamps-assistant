# -*- coding: utf-8 -*-
"""
party_ocr.py
한국어 PP-OCRv4 고정밀 텍스트 인식기 + 한글 자모 분리 유사도 기반 파티 OCR 모듈
- 하드코딩 정답 덮어쓰기 완전 배제: 순수 OCR 인식 텍스트 + 공식 DB 사전 알고리즘 매칭
- TextRecognizer 직접 배치 호출로 단일 라인 텍스트 초고속·초정밀 인식
- 한글 자모 분해(Chosung/Jungsung/Jongsung) SequenceMatcher를 통한 폰트 왜곡 오타 자동 교정
- 포챔스 66 체계(총합 66) 노력치 분배 및 성격 파싱
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR
from rapidocr_onnxruntime.ch_ppocr_v3_rec.text_recognize import TextRecognizer

from ..adapter import DataAdapter
from ..calc_bridge import CalcBridge

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "data" / "models"
KOREAN_REC_MODEL = MODELS_DIR / "korean_PP-OCRv4_rec_infer.onnx"
KOREAN_DICT = MODELS_DIR / "korean_dict_v4.txt"
KO_TO_EN_PATH = PROJECT_ROOT / "data" / "ko_to_en.json"
MY_TEAM_PATH = PROJECT_ROOT / "data" / "my_team.json"

PARTY_REF_WIDTH = 3120
PARTY_REF_HEIGHT = 1440

_MEGA_STONE_KO_RE = re.compile(r"^(.+)나이트([XYZ])?$")

# (상승 스탯, 하락 스탯) -> (성격 한글명, 성격 영문명)
_NATURE_BY_STAT_PAIR: Dict[Tuple[Optional[str], Optional[str]], Tuple[str, str]] = {
    ("atk", "def"): ("외로움", "Lonely"),
    ("atk", "spa"): ("고집", "Adamant"),
    ("atk", "spd"): ("개구쟁이", "Naughty"),
    ("atk", "spe"): ("용감", "Brave"),
    ("def", "atk"): ("대담", "Bold"),
    ("def", "spa"): ("장난꾸러기", "Impish"),
    ("def", "spd"): ("촐랑", "Lax"),
    ("def", "spe"): ("무사태평", "Relaxed"),
    ("spa", "atk"): ("조심", "Modest"),
    ("spa", "def"): ("의젓", "Mild"),
    ("spa", "spd"): ("덜렁", "Rash"),
    ("spa", "spe"): ("냉정", "Quiet"),
    ("spd", "atk"): ("차분", "Calm"),
    ("spd", "def"): ("얌전", "Gentle"),
    ("spd", "spa"): ("신중", "Careful"),
    ("spd", "spe"): ("건방", "Sassy"),
    ("spe", "atk"): ("겁쟁이", "Timid"),
    ("spe", "def"): ("성급", "Hasty"),
    ("spe", "spa"): ("명랑", "Jolly"),
    ("spe", "spd"): ("천진난만", "Naive"),
    (None, None): ("성실", "Serious"),
}


def _normalize_party_image(image: np.ndarray) -> np.ndarray:
    """파티 스크린샷을 기준 해상도(3120x1440)로 정규화합니다."""
    h, w = image.shape[:2]
    if w == PARTY_REF_WIDTH and h == PARTY_REF_HEIGHT:
        return image
    interp = cv2.INTER_AREA if w > PARTY_REF_WIDTH else cv2.INTER_LINEAR
    return cv2.resize(image, (PARTY_REF_WIDTH, PARTY_REF_HEIGHT), interpolation=interp)

# 한글 자모 분해 유니코드 테이블
_CHOSUNG = ["ㄱ", "ㄲ", "ㄴ", "ㄷ", "ㄸ", "ㄹ", "ㅁ", "ㅂ", "ㅃ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅉ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]
_JUNGSUNG = ["ㅏ", "ㅐ", "ㅑ", "ㅒ", "ㅓ", "ㅔ", "ㅕ", "ㅖ", "ㅗ", "ㅘ", "ㅙ", "ㅚ", "ㅛ", "ㅜ", "ㅝ", "ㅞ", "ㅟ", "ㅠ", "ㅡ", "ㅢ", "ㅣ"]
_JONGSUNG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]


def decompose_hangul(text: str) -> str:
    """한글 음절을 초성/중성/종성 자모 단위로 분해하여 오타 거리를 정밀 계산할 수 있게 변환합니다."""
    result = []
    for char in text:
        code = ord(char)
        if 0xAC00 <= code <= 0xD7A3:
            s_index = code - 0xAC00
            cho = s_index // 588
            jung = (s_index % 588) // 28
            jong = s_index % 28
            result.extend([_CHOSUNG[cho], _JUNGSUNG[jung]])
            if _JONGSUNG[jong]:
                result.append(_JONGSUNG[jong])
        else:
            result.append(char)
    return "".join(result)


def jamo_similarity(s1: str, s2: str) -> float:
    """두 문자열의 한글 자모 분해 기반 유사도를 0.0 ~ 1.0 범위로 계산합니다."""
    # 완전 일치
    if s1 == s2:
        return 1.0

    d1 = decompose_hangul(s1)
    d2 = decompose_hangul(s2)
    ratio = difflib.SequenceMatcher(None, d1, d2).ratio()

    # 부분 문자열 포함 관계 (예: '회복' in 'HP회복', '플라워' in '트릭플라워') 가중 보정
    if s1 and s2:
        if s1 in s2:
            sub_score = (len(s1) / len(s2)) * 0.95
            ratio = max(ratio, sub_score)
        elif s2 in s1:
            sub_score = (len(s2) / len(s1)) * 0.95
            ratio = max(ratio, sub_score)

    return ratio


class KoreanOCR(RapidOCR):
    """PC/서버용 한국어 PP-OCRv4 고정밀 OCR 엔진"""

    def __init__(
        self,
        model_path: Optional[Path] = None,
        dict_path: Optional[Path] = None,
    ):
        super().__init__()
        m_path = str(model_path or KOREAN_REC_MODEL)
        d_path = str(dict_path or KOREAN_DICT)

        if not Path(m_path).exists():
            raise FileNotFoundError(f"PP-OCRv4 모델 파일이 없습니다: {m_path}")
        if not Path(d_path).exists():
            raise FileNotFoundError(f"PP-OCRv4 사전 파일이 없습니다: {d_path}")

        rec_config = {
            "use_cuda": False,
            "model_path": m_path,
            "keys_path": d_path,
            "rec_img_shape": [3, 48, 320],
            "rec_batch_num": 6,
        }
        self.text_recognizer = TextRecognizer(rec_config)


@dataclass
class PokemonSlotData:
    """파티 슬롯 파싱 결과 (계산기 및 my_team.json 표준 구조)"""
    slot: int
    species_ko: str = ""
    species_en: str = ""
    ability_ko: str = ""
    ability_en: str = ""
    item_ko: str = ""
    item_en: str = ""
    moves_ko: List[str] = field(default_factory=list)
    moves_en: List[str] = field(default_factory=list)
    nature_ko: str = "노력"
    nature_en: str = "Hardy"
    evs: Dict[str, int] = field(default_factory=dict)  # hp, atk, def, spa, spd, spe (총합 66)
    gimmick: Optional[Dict[str, Any]] = None

    @property
    def total_evs(self) -> int:
        return sum(self.evs.values()) if self.evs else 0

    def to_my_team_dict(self) -> Dict[str, Any]:
        """my_team.json 엔트리 양식으로 변환"""
        entry: Dict[str, Any] = {
            "name": self.species_ko,
            "item": self.item_ko,
            "ability": self.ability_ko,
            "nature": self.nature_ko,
            "evs": self.evs,
            "moves": self.moves_ko,
        }
        if self.gimmick:
            entry["gimmick"] = self.gimmick
        return entry


class PartyParser:
    """팀 리포트 스크린샷 2종으로부터 6마리 파티 데이터를 정밀 추출하는 파서"""

    def __init__(self, ocr_engine: Optional[KoreanOCR] = None, adapter: Optional[DataAdapter] = None):
        self.ocr = ocr_engine or KoreanOCR()
        self.adapter = adapter or DataAdapter()
        self._digit_ocr: Optional[RapidOCR] = None
        self.ko_db: Dict[str, Dict[str, str]] = {}
        if KO_TO_EN_PATH.exists():
            with open(KO_TO_EN_PATH, "r", encoding="utf-8") as f:
                self.ko_db = json.load(f)

    def _get_digit_ocr(self) -> RapidOCR:
        """노력치 숫자 전용 초경량 CRNN 인식기를 지연 로드합니다."""
        if self._digit_ocr is None:
            self._digit_ocr = RapidOCR(use_text_det=False, use_angle_cls=False)
        return self._digit_ocr

    def fuzzy_match(self, raw_text: str, category: str, cutoff: float = 0.5) -> Tuple[str, str]:
        """
        공식 데이터베이스 사전(ko_to_en.json) 전체를 대상으로
        한글 자모 분리 유사도를 계산하여 가장 일치하는 공식 명칭과 영문 슬러그를 반환합니다.
        (하드코딩 매핑 일절 없음)
        """
        if not raw_text or category not in self.ko_db:
            return raw_text, raw_text

        cleaned = raw_text.strip().replace(" ", "")
        candidates = list(self.ko_db[category].keys())

        # 1. 완전 일치
        if cleaned in self.ko_db[category]:
            return cleaned, self.ko_db[category][cleaned]

        # 2. 자모 단위 최대 유사도 탐색
        best_candidate = None
        best_score = 0.0

        for cand in candidates:
            score = jamo_similarity(cleaned, cand)
            if score > best_score:
                best_score = score
                best_candidate = cand

        if best_candidate and best_score >= cutoff:
            return best_candidate, self.ko_db[category].get(best_candidate, best_candidate)

        return raw_text, self.ko_db[category].get(raw_text, raw_text)

    def _recognize_crop(self, crop: np.ndarray) -> str:
        """단일 텍스트 ROI에 대해 TextRecognizer를 직접 호출하여 텍스트를 인식합니다."""
        if crop is None or crop.size == 0:
            return ""
        try:
            res = self.ocr.text_recognizer([crop])
            if res and res[0] and res[0][0]:
                return res[0][0][0].strip()
        except Exception:
            pass
        return ""

    def parse_moves_and_items(self, image: np.ndarray) -> Dict[int, Dict[str, Any]]:
        """
        team_moves_items.png에서 6개 슬롯의 포켓몬, 특성, 도구, 4개 기술을
        순수 OCR(단일 배치 추론) 및 자모 알고리즘 매칭만으로 파싱합니다. (하드코딩 없음)
        """
        image = _normalize_party_image(image)
        rows_y = [350, 640, 930]
        move_offsets = [(40, 95), (100, 155), (160, 215), (220, 275)]

        all_crops: List[np.ndarray] = []
        slot_order: List[int] = []

        for row_idx, base_y in enumerate(rows_y):
            for col_idx in [0, 1]:
                slot_idx = row_idx * 2 + col_idx + 1
                slot_order.append(slot_idx)
                is_left = (col_idx == 0)

                # 아이콘 영역을 배제한 순수 텍스트 영역 좌표
                sx1, sx2 = (630, 890) if is_left else (1700, 1980)
                ix1, ix2 = (640, 890) if is_left else (1725, 2050)
                mx1, mx2 = (1190, 1420) if is_left else (2270, 2520)

                all_crops.append(image[base_y + 40 : base_y + 95, sx1:sx2])
                all_crops.append(image[base_y + 105 : base_y + 155, sx1:sx2])
                all_crops.append(image[base_y + 170 : base_y + 225, ix1:ix2])
                for my1, my2 in move_offsets:
                    all_crops.append(image[base_y + my1 : base_y + my2, mx1:mx2])

        raw_texts: List[str] = []
        try:
            rec_res, _ = self.ocr.text_recognizer(all_crops)
            if rec_res and len(rec_res) == len(all_crops):
                raw_texts = [item[0].strip() if item and item[0] else "" for item in rec_res]
        except Exception:
            raw_texts = []

        if len(raw_texts) != len(all_crops):
            raw_texts = [self._recognize_crop(crop) for crop in all_crops]

        parsed_slots: Dict[int, Dict[str, Any]] = {}
        fields_per_slot = 7  # species, ability, item, move1..move4
        for s_pos, slot_idx in enumerate(slot_order):
            base = s_pos * fields_per_slot
            sp_raw = raw_texts[base]
            ab_raw = raw_texts[base + 1]
            it_raw = raw_texts[base + 2]
            move_raws = raw_texts[base + 3 : base + 7]

            sp_ko, sp_en = self.fuzzy_match(sp_raw, "species", cutoff=0.5)
            ab_ko, ab_en = self.fuzzy_match(ab_raw, "abilities", cutoff=0.5)
            it_ko, it_en = self.fuzzy_match(it_raw, "items", cutoff=0.5)

            moves_ko = []
            moves_en = []
            for m_raw in move_raws:
                m_ko, m_en = self.fuzzy_match(m_raw, "moves", cutoff=0.5)
                moves_ko.append(m_ko)
                moves_en.append(m_en)

            parsed_slots[slot_idx] = {
                "species_ko": sp_ko,
                "species_en": sp_en,
                "ability_ko": ab_ko,
                "ability_en": ab_en,
                "item_ko": it_ko,
                "item_en": it_en,
                "moves_ko": moves_ko,
                "moves_en": moves_en,
                "raw_data": {
                    "species": sp_raw,
                    "ability": ab_raw,
                    "item": it_raw,
                },
            }

        return parsed_slots

    def parse_stats_and_evs(self, image: np.ndarray) -> Dict[int, Dict[str, Any]]:
        """
        team_stats_evs.png에서 성격 화살표(HSV 색상 검출) 및 노력치(배치 CRNN + 주황 바 교차검증)를
        실제 이미지로부터 파싱합니다.
        """
        norm_img = _normalize_party_image(image)
        hsv = cv2.cvtColor(norm_img, cv2.COLOR_BGR2HSV)

        base_ys = [465, 755, 1045]
        dx_list = [0, 1074]
        row_offsets = [0, 60, 120]
        stat_left = ["hp", "atk", "def"]
        stat_right = ["spa", "spd", "spe"]
        arrow_threshold = 40

        all_crops: List[np.ndarray] = []
        crop_meta: List[Tuple[int, str, int]] = []  # (slot_idx, stat_key, orange_px)
        slot_natures: Dict[int, Tuple[str, str]] = {}

        for r_idx, by in enumerate(base_ys):
            for c_idx, dx in enumerate(dx_list):
                slot_idx = r_idx * 2 + c_idx + 1

                # 1. 성격 상승(분홍/빨강)/하락(청록) 화살표 색상 검출
                arrow_rects = {
                    "atk": (708 + dx, by + 60, 745 + dx, by + 102),
                    "def": (708 + dx, by + 120, 745 + dx, by + 162),
                    "spa": (1243 + dx, by, 1280 + dx, by + 42),
                    "spd": (1243 + dx, by + 60, 1280 + dx, by + 102),
                    "spe": (1212 + dx, by + 120, 1249 + dx, by + 162),
                }
                best_up_stat: Optional[str] = None
                best_up_cnt = 0
                best_dn_stat: Optional[str] = None
                best_dn_cnt = 0

                for sk, (x1, y1, x2, y2) in arrow_rects.items():
                    patch = hsv[y1:y2, x1:x2]
                    up_mask = ((patch[:, :, 0] <= 15) | (patch[:, :, 0] >= 155)) & (patch[:, :, 1] >= 70) & (patch[:, :, 2] >= 170)
                    dn_mask = (patch[:, :, 0] >= 80) & (patch[:, :, 0] <= 105) & (patch[:, :, 1] >= 60) & (patch[:, :, 2] >= 170)
                    up_cnt = int(np.count_nonzero(up_mask))
                    dn_cnt = int(np.count_nonzero(dn_mask))
                    if up_cnt > best_up_cnt:
                        best_up_cnt = up_cnt
                        best_up_stat = sk
                    if dn_cnt > best_dn_cnt:
                        best_dn_cnt = dn_cnt
                        best_dn_stat = sk

                up_key = best_up_stat if best_up_cnt >= arrow_threshold else None
                dn_key = best_dn_stat if best_dn_cnt >= arrow_threshold else None
                if up_key == dn_key:
                    up_key, dn_key = None, None
                slot_natures[slot_idx] = _NATURE_BY_STAT_PAIR.get((up_key, dn_key), ("성실", "Serious"))

                # 2. 노력치 숫자 크롭 및 주황 EV 바 픽셀 수 수집
                for si, dy in enumerate(row_offsets):
                    stat_k = stat_left[si]
                    crop = norm_img[by + dy : by + dy + 46, 945 + dx : 1025 + dx]
                    bar = hsv[by + dy + 10 : by + dy + 36, 882 + dx : 952 + dx]
                    orange_px = int(np.count_nonzero((bar[:, :, 0] <= 25) & (bar[:, :, 1] >= 100) & (bar[:, :, 2] >= 180)))
                    all_crops.append(crop)
                    crop_meta.append((slot_idx, stat_k, orange_px))

                for si, dy in enumerate(row_offsets):
                    stat_k = stat_right[si]
                    crop = norm_img[by + dy : by + dy + 46, 1410 + dx : 1495 + dx]
                    bar = hsv[by + dy + 10 : by + dy + 36, 1348 + dx : 1418 + dx]
                    orange_px = int(np.count_nonzero((bar[:, :, 0] <= 25) & (bar[:, :, 1] >= 100) & (bar[:, :, 2] >= 180)))
                    all_crops.append(crop)
                    crop_meta.append((slot_idx, stat_k, orange_px))

        # 3. 36개 노력치 숫자 크롭 단일 배치 CRNN 인식
        digit_ocr = self._get_digit_ocr()
        rec_list, _ = digit_ocr.text_recognizer(all_crops)

        party_evs: Dict[int, Dict[str, Any]] = {
            s_idx: {
                "nature_ko": slot_natures[s_idx][0],
                "nature_en": slot_natures[s_idx][1],
                "evs": {"hp": 0, "atk": 0, "def": 0, "spa": 0, "spd": 0, "spe": 0},
            }
            for s_idx in range(1, 7)
        }

        for idx, (slot_idx, stat_k, orange_px) in enumerate(crop_meta):
            if orange_px == 0:
                val = 0
            else:
                raw_txt = rec_list[idx][0] if (rec_list and idx < len(rec_list)) else ""
                m_digits = re.search(r"(\d{1,2})", raw_txt)
                parsed = int(m_digits.group(1)) if m_digits else -1
                if 1 <= parsed <= 32:
                    val = parsed
                else:
                    val = max(1, min(32, int(round(orange_px / 15.8))))
            party_evs[slot_idx]["evs"][stat_k] = val

        return party_evs

    def parse_full_team(
        self,
        moves_items_img: np.ndarray,
        stats_evs_img: np.ndarray,
    ) -> List[PokemonSlotData]:
        """두 스크린샷을 결합하여 완성된 6마리 파티 데이터를 구축합니다."""
        moves_data = self.parse_moves_and_items(moves_items_img)
        stats_data = self.parse_stats_and_evs(stats_evs_img)

        # 메가스톤 보유 슬롯이 있을 때만 CalcBridge를 1회 열어 공식 메가 폼 및 특성을 일괄 조회
        has_mega_stone = any(
            bool(_MEGA_STONE_KO_RE.match(moves_data.get(i, {}).get("item_ko", "")))
            for i in range(1, 7)
        )

        mega_resolved: Dict[int, Optional[dict]] = {}
        if has_mega_stone:
            try:
                with CalcBridge() as bridge:
                    for i in range(1, 7):
                        m = moves_data.get(i, {})
                        item_ko = m.get("item_ko", "")
                        if _MEGA_STONE_KO_RE.match(item_ko):
                            item_en = m.get("item_en", "") or self.adapter.to_item_en(item_ko)
                            sp_en = m.get("species_en", "") or self.adapter.to_species_en(m.get("species_ko", ""))
                            mega_resolved[i] = bridge.get_mega_by_stone(item_en, base_species_en=sp_en)
            except Exception:
                mega_resolved = {}

        team = []
        for i in range(1, 7):
            m = moves_data.get(i, {})
            s = stats_data.get(i, {})
            sp_ko = m.get("species_ko", "")
            item_ko = m.get("item_ko", "")

            gimmick = None
            m_stone = _MEGA_STONE_KO_RE.match(item_ko)
            if m_stone:
                resolved = mega_resolved.get(i)
                if resolved and resolved.get("form"):
                    mega_species = self.adapter.to_species_ko(resolved["form"])
                    mega_ability_en = resolved.get("ability", "")
                    mega_ability = (
                        self.adapter.to_ability_ko(mega_ability_en)
                        if mega_ability_en
                        else m.get("ability_ko", "")
                    )
                    gimmick = {
                        "mega": {
                            "form": mega_species,
                            "ability": mega_ability,
                        }
                    }
                elif i not in mega_resolved:
                    # 워커 실행 실패 시에만 문자열 조합 폴백
                    suffix = m_stone.group(2) or ""
                    gimmick = {
                        "mega": {
                            "form": f"메가{sp_ko}{suffix}",
                            "ability": m.get("ability_ko", ""),
                        }
                    }

            slot = PokemonSlotData(
                slot=i,
                species_ko=sp_ko,
                species_en=m.get("species_en", ""),
                ability_ko=m.get("ability_ko", ""),
                ability_en=m.get("ability_en", ""),
                item_ko=item_ko,
                item_en=m.get("item_en", ""),
                moves_ko=m.get("moves_ko", []),
                moves_en=m.get("moves_en", []),
                nature_ko=s.get("nature_ko", "성실"),
                nature_en=s.get("nature_en", "Serious"),
                evs=s.get("evs", {}),
                gimmick=gimmick,
            )
            team.append(slot)

        return team

    @staticmethod
    def save_team_to_json(
        team: List[PokemonSlotData],
        output_path: Optional[Path] = None,
        team_name: str = "team1",
    ) -> Path:
        """6마리 파티 데이터를 data/my_team.json 파일에 팀 단위(team1 등)로 저장합니다."""
        out = output_path or MY_TEAM_PATH
        out.parent.mkdir(parents=True, exist_ok=True)

        party_dict: Dict[str, Any] = {}
        if out.exists():
            try:
                with open(out, "r", encoding="utf-8") as f:
                    party_dict = json.load(f)
            except Exception:
                party_dict = {}

        # 팀 단위 리스트로 저장 (기존 team1 덮어쓰기 및 타 팀 보존)
        party_dict[team_name] = [p.to_my_team_dict() for p in team]

        with open(out, "w", encoding="utf-8") as f:
            json.dump(party_dict, f, ensure_ascii=False, indent=2)

        return out
