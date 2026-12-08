"""카카오 로컬 API: 키워드로 장소 검색 (DESIGN_v2.md 3-3), 좌표 → 주소 (v2.2 reverse), 주소 → 위치 (v2.2.2 address).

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


def search(query: str, size: int = 5, near: tuple[float, float] | None = None, by_distance: bool = True) -> list[dict]:
    """장소 후보 목록. near=(위도, 경도)를 주면 그 근처(20km) 거리순.
    by_distance=False(v2.2 이름 검색 칸): 제주 범위에서 이름이 잘 맞는 순, near는 거리 값(distance_m)만."""
    params = {"query": query, "size": max(1, min(size, 15))}
    if near and by_distance:
        params.update({"y": near[0], "x": near[1], "radius": 20000, "sort": "distance"})
    else:
        params["rect"] = JEJU_RECT
        if near:
            params.update({"y": near[0], "x": near[1]})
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


ADDRESS_URL = "https://dapi.kakao.com/v2/local/search/address.json"


def address(query: str, size: int = 3) -> list[dict]:
    """주소 글 → 위치 (카카오 주소 검색, v2.2.2 tasks/prd-questions-time-lang-v2.2.2.md 4-2절).
    [{name: 도로명(없으면 지번) 주소, address, building, lat, lon, source}] — 제주 밖 결과는 뺀다."""
    r = requests.get(ADDRESS_URL, params={"query": query, "size": max(1, min(size, 30))},
                     headers={"Authorization": f"KakaoAK {_key()}"}, timeout=10)
    if r.status_code == 429:
        raise RuntimeError("카카오 API 쿼터 초과(429)")
    r.raise_for_status()
    out = []
    for d in r.json().get("documents", []):
        ra = d.get("road_address") or {}
        addr = ra.get("address_name") or d.get("address_name", "")
        if not addr.startswith("제주"):
            continue
        out.append({"name": _short(addr) or addr, "address": addr, "building": (ra.get("building_name") or "").strip() or None,
                    "category": "주소", "lat": float(d["y"]), "lon": float(d["x"]), "distance_m": None, "source": "kakao_address"})
    return out


REVERSE_URL = "https://dapi.kakao.com/v2/local/geo/coord2address.json"


def _short(addr: str | None) -> str | None:
    """'제주특별자치도 제주시 문연로 6' → '제주시 문연로 6' (화면 이름표용)."""
    if not addr:
        return None
    return addr.replace("제주특별자치도 ", "", 1).strip() or None


def reverse(lat: float, lon: float) -> dict:
    """좌표 → 주소 (카카오 좌표→주소 변환, v2.2 /api/address). 결과가 없으면(바다·산) road·jibun 모두 None.
    {road, jibun, building, region}: road·jibun은 '제주특별자치도 '를 뗀 것, region은 '제주시 연동'처럼 시·동."""
    r = requests.get(REVERSE_URL, params={"x": f"{lon:.6f}", "y": f"{lat:.6f}"},
                     headers={"Authorization": f"KakaoAK {_key()}"}, timeout=6)
    if r.status_code == 429:
        raise RuntimeError("카카오 API 쿼터 초과(429)")
    r.raise_for_status()
    docs = r.json().get("documents") or []
    if not docs:
        return {"road": None, "jibun": None, "building": None, "region": None}
    d = docs[0]
    ra, ad = d.get("road_address") or {}, d.get("address") or {}
    region = " ".join(x for x in (ad.get("region_2depth_name") or ra.get("region_2depth_name"),
                                  ad.get("region_3depth_name") or ra.get("region_3depth_name")) if x) or None
    return {"road": _short(ra.get("address_name")), "jibun": _short(ad.get("address_name")),
            "building": (ra.get("building_name") or "").strip() or None, "region": region}


if __name__ == "__main__":
    if not available():
        print("KAKAO_REST_API_KEY가 .env에 없습니다.")
        sys.exit(1)
    for q in sys.argv[1:] or ["제주대학교병원"]:
        for x in search(q):
            print(x)
