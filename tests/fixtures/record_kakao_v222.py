"""v2.2.2 시험용 카카오 응답 기록 (tests/test_v222.py가 가짜 카카오로 돌려준다).

실제 카카오를 부른다(.env의 KAKAO_REST_API_KEY). 장소 이름·주소·좌표만 남긴다 (공개 장소).
만든 kakao_v222.json은 카카오 검색 결과라 이 컴퓨터에만 둔다 (.gitignore, kakao.py: 결과를 저장하지 않음).
    python -X utf8 tests/fixtures/record_kakao_v222.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import busdb  # noqa: E402
import kakao  # noqa: E402

KEYWORD = ["제주한라병원", "한라병원", "제주관광대학교", "제주 관광대학교", "만장굴", "스타벅스", "맘스터치 이도점",
           "제주시 남성로 7, 1", "제주시 남성로 7", "광양9길 10", "펩렙제주"] + busdb.typo_variants("펩렙제주")
ADDRESS = ["제주시 남성로 7", "광양9길 10", "펩렙제주", "만장굴"]
KEEP = ("name", "address", "category", "lat", "lon", "building", "source")


def main():
    if not kakao.available():
        sys.exit("KAKAO_REST_API_KEY가 .env에 없습니다")
    out = {"keyword": {}, "address": {}}
    for q in KEYWORD:
        out["keyword"][q] = [{k: p.get(k) for k in KEEP} for p in kakao.search(q, size=15, by_distance=False)]
    for q in ADDRESS:
        out["address"][q] = [{k: p.get(k) for k in KEEP} for p in kakao.address(q)]
    path = Path(__file__).with_name("kakao_v222.json")
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for kind, d in out.items():
        for q, xs in d.items():
            print(kind, q, len(xs), xs[0]["name"] if xs else "-")


if __name__ == "__main__":
    main()
