"""카카오 로컬 API: 키워드로 장소 검색 (DESIGN_v2.md 3-3).

GET https://dapi.kakao.com/v2/local/search/keyword.json  (헤더 Authorization: KakaoAK {REST API 키})
- 제주 본섬 범위(rect)로 제한, 결과는 질문 처리에만 쓰고 저장하지 않는다.
- 키(.env KAKAO_REST_API_KEY)가 없으면 available() = False → 호출하는 쪽이 정류소 이름 검색으로 대신한다.

확인용:  python -I -X utf8 scripts/kakao.py "제주대학교병원"
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

URL = "https://dapi.kakao.com/v2/local/search/keyword.json"
JEJU_RECT = "126.08,33.10,126.98,33.58"  # 제주 본섬 대략 경계 (경도1,위도1,경도2,위도2)


def _key() -> str:
    return (os.getenv("KAKAO_REST_API_KEY") or "").strip()


def available() -> bool:
    return bool(_key())


def search(query: str, size: int = 5, near: tuple[float, float] | None = None) -> list[dict]:
    """장소 후보 목록. near=(위도, 경도)를 주면 그 근처(20km) 거리순."""
    params = {"query": query, "size": max(1, min(size, 15))}
    if near:
        params.update({"y": near[0], "x": near[1], "radius": 20000, "sort": "distance"})
    else:
        params["rect"] = JEJU_RECT
    r = requests.get(URL, params=params, headers={"Authorization": f"KakaoAK {_key()}"}, timeout=10)
    if r.status_code == 429:
        raise RuntimeError("카카오 API 쿼터 초과(429)")
    r.raise_for_status()
    out = []
    for d in r.json().get("documents", []):
        out.append({
            "name": d.get("place_name", ""), "category": d.get("category_name", ""),
            "address": d.get("road_address_name") or d.get("address_name", ""),
            "lat": float(d["y"]), "lon": float(d["x"]),
            "distance_m": int(d["distance"]) if d.get("distance") else None,
            "source": "kakao",
        })
    return out


if __name__ == "__main__":
    if not available():
        print("KAKAO_REST_API_KEY가 .env에 없습니다.")
        sys.exit(1)
    for q in sys.argv[1:] or ["제주대학교병원"]:
        for x in search(q):
            print(x)
