"""매칭·계산 규칙. 순수 함수 - Streamlit/시트에 의존하지 않는다."""
from __future__ import annotations

import re

import pandas as pd

BUCKETS = ["진행불가", "접수", "미팅", "승인"]

# 채무조정3_ad2 → 접두어 '채무조정', 세트 3, 소재 2 / 세트번호 없으면 세트1
RX_CREATIVE = re.compile(r"^(.*?)(\d*)_ad(\d+)$")

# 전환 utm_content 한 덩어리로 읽는다. 계열은 kakaopay 앞이나 뒤에 붙고,
# 세트번호는 하이픈이 있을 때만 앞 숫자다.
#
#   kakaopay_ad1-6            ->  계열 ''         세트 1  소재 6
#   kakaopay_ad3-14           ->  계열 ''         세트 3  소재 14
#   2nd_kakaopay_ad7          ->  계열 '2nd'      세트 1  소재 7
#   2nd_kakaopay_ad2-3        ->  계열 '2nd'      세트 2  소재 3
#   kakaopay_topboard_ad1-11  ->  계열 'topboard' 세트 1  소재 11
#
# **반드시 앵커(^...$)로 읽는다.** 전에는 'kakaopay_ad(\d+)-(\d+)' 를 search 로 찾아서
# '2nd_kakaopay_ad2-3' 의 가운데만 집어 계열 '' 로 읽었다. 그러면 2캠페인 전환이
# 원래 캠페인 소재에 붙는다. 전체 1,881건으로 대조해 앵커 때문에 깨지는 값이 없음을 확인했다.
RX_CONTENT = re.compile(
    r"^(?:(?P<pre>[a-z0-9]+)_)?kakaopay(?:_(?P<sub>[a-z0-9]+))?"
    r"_ad(?P<a>\d+)(?:-(?P<b>\d+))?$", re.I)

# 소재명 앞머리 → (utm 계열, utm 에서 계열이 놓이는 자리). 같은 번호라도 캠페인이
# 다르면 다른 소재다. 이게 없으면 전부 한 키로 뭉쳐 전환이 지출 큰 쪽으로만 몰린다.
#
#   채무조정_ad7          <->  kakaopay_ad1-7             (계열 없음)
#   2캠페인_채무조정_ad7   <->  2nd_kakaopay_ad7           계열이 kakaopay '앞'
#   탑보드_ad11           <->  kakaopay_topboard_ad1-11   계열이 kakaopay '뒤'
#
# 실제로 '채무조정_adN' · '2캠페인_채무조정_adN' · '탑보드_adN' 이 나란히 돌고 있다.
FAMILIES = (
    ('2캠페인', '2nd', 'pre'),
    ('탑보드', 'topboard', 'sub'),
)
FAMILY_SLOT = {계열: 자리 for _, 계열, 자리 in FAMILIES}
# 계열 → 시트 소재명 앞머리 (세트번호는 1이면 붙이지 않는다)
FAMILY_STEM = {'': '채무조정', '2nd': '2캠페인_채무조정', 'topboard': '탑보드'}


def _family_of_name(prefix: str) -> str:
    p = prefix.strip()
    for 앞머리, 계열, _ in FAMILIES:
        if p.startswith(앞머리):
            return 계열
    return ''


def creative_key(name) -> tuple[str, int, int] | None:
    """광고 소재명 → (계열, 세트번호, 소재번호). 규칙에 안 맞으면 None."""
    m = RX_CREATIVE.match(str(name or "").strip())
    if not m:
        return None
    return _family_of_name(m[1]), (int(m[2]) if m[2] else 1), int(m[3])


def content_key(utm_content) -> tuple[str, int, int] | None:
    """전환 utm_content → (계열, 세트번호, 소재번호). 규칙에 안 맞으면 None."""
    m = RX_CONTENT.match(str(utm_content or "").strip())
    if not m:
        return None
    계열 = "_".join(x.lower() for x in (m["pre"], m["sub"]) if x)
    if m["b"]:
        return 계열, int(m["a"]), int(m["b"])
    return 계열, 1, int(m["a"])


def utm_of_key(key: tuple[str, int, int]) -> str:
    """(계열, 세트, 번호) → 전환 utm_content 형태. content_key 로 되읽으면 같은 키다."""
    계열, 세트, 번호 = key
    꼬리 = f"ad{세트}-{번호}"
    if FAMILY_SLOT.get(계열) == "pre":
        return f"{계열}_kakaopay_{꼬리}"
    if 계열:
        return f"kakaopay_{계열}_{꼬리}"
    return f"kakaopay_{꼬리}"


def sheet_name_of_key(key: tuple[str, int, int]) -> str | None:
    """(계열, 세트, 번호) → 광고 시트 소재명. 아는 계열만 돌려준다."""
    계열, 세트, 번호 = key
    앞머리 = FAMILY_STEM.get(계열)
    if 앞머리 is None:
        return None
    return f"{앞머리}{'' if 세트 == 1 else 세트}_ad{번호}"


def key_column(series: pd.Series, fn) -> pd.Series:
    """키 열을 object dtype 으로 고정한다. 키가 튜플이라 반드시 거쳐야 한다.

    pandas 가 문자열(pyarrow) 열에 map 을 걸면 결과가 비었을 때 문자열 dtype 을 그대로
    유지한다. 그 열에 튜플이 든 집합으로 isin 을 하면 pyarrow 가 **집합 쪽 튜플**을
    스칼라로 바꾸려다 ArrowTypeError 로 죽는다. 값이 아니라 집합을 변환하다 터지므로
    행이 0개여도 터진다.

        pd.Series([], dtype='string[pyarrow]').map(content_key).isin({('', 1, 6)})
        -> ArrowTypeError: Expected bytes, got a 'int' object

    전환이 아직 0건인 시간대에 카카오페이 화면이 통째로 죽던 원인이다.
    """
    return pd.Series([fn(v) for v in series], index=series.index, dtype=object)


def parse_pairs(text: str) -> dict[str, float]:
    """'채무조정_ad6 12' 여러 줄 → {'채무조정_ad6': 12.0}"""
    out: dict[str, float] = {}
    for line in (text or "").splitlines():
        parts = line.replace(":", " ").replace("\t", " ").replace(",", "").split()
        if len(parts) >= 2:
            try:
                out[parts[0].strip()] = float(parts[1].replace("원", "").replace("건", ""))
            except ValueError:
                continue
    return out


def build_creative_table(ad: pd.DataFrame, db: pd.DataFrame,
                         db_override: dict[str, float] | None = None,
                         exclude_groups=()) -> pd.DataFrame:
    """소재별 집계표.

    ad: parsers 표준 스키마 (날짜/소재/광고그룹/소진비용/…)
    db: sources.db_sheet 표준 스키마 (날짜/utm_content/진행불가·접수·미팅·승인 플래그)
    exclude_groups: 이름에 이 조각이 든 광고그룹을 뺀다. **기본은 아무것도 빼지 않는다.**

        전에는 ('테스트',) 가 기본이었다. 내부 테스트 세트를 가리려던 것인데, 운영 세트
        이름에 그 말이 들어가면서 실제 데이터를 숨기게 됐다. 2026-12-08 기준 '테스트' 가
        든 광고그룹은 둘 다 운영 중이었다.

            논타겟 테스트 필요 세트 / 15:00 - 23:00        171만원 · 소재 19종 · 당일 집행
            서브 캠페인2 / 테스트 소재 / 야간 17:00~23:00   26만원

        그 탓에 전환 64건(kakaopay_ad12-2 62건·ad12-1 2건)과 지출 171만원이 기본 화면에서
        통째로 빠지고, 그 전환은 '미매칭' 으로 보였다. 숨기는 쪽을 기본으로 두면 안 된다.
    """
    db_override = db_override or {}

    a = ad.copy()
    if exclude_groups:
        pat = "|".join(re.escape(x) for x in exclude_groups)
        a = a[~a["광고그룹"].astype(str).str.contains(pat, na=False)]

    # 소재명이 곧 소재의 정체다. 세트명은 바뀔 수 있으므로(예: '채무조정 세트' →
    # '채무조정 세트 / 07~24 / 납입금 절감') 소재명으로 묶고 가장 최근 세트명을 붙인다.
    # 세트로 묶으면 이름이 바뀐 날 기준으로 같은 소재가 두 행으로 갈라지고,
    # 중복키 규칙에 걸려 한쪽 전환수가 0이 되면서 미전환 지출이 부풀려진다.
    a = a.sort_values("날짜")
    g = (a.groupby("소재", as_index=False)
           .agg(광고그룹=("광고그룹", "last"), 지출=("소진비용", "sum"),
                노출=("노출수", "sum"), 클릭=("클릭수", "sum"),
                상태=("상태", "last"), ONOFF=("ON/OFF", "last")))
    g = g[["광고그룹", "소재", "지출", "노출", "클릭", "상태", "ONOFF"]]
    g["key"] = key_column(g["소재"], creative_key)
    g["세트번호"] = g["key"].map(lambda k: k[1] if k else None)

    # ---- 전환 매칭
    d = db.copy()
    d["key"] = key_column(d["utm_content"], content_key)
    matched = d.dropna(subset=["key"])
    cnt = matched.groupby("key").size().to_dict()
    # 구분은 배타가 아니다(미팅확정은 접수에도 포함). 그래서 라벨로 세지 않고
    # 각 구분의 0/1 플래그를 더한다.
    sums = {b: (matched.groupby("key")[b].sum().to_dict() if b in matched else {})
            for b in BUCKETS}

    g["전환수"] = g["key"].map(lambda k: int(cnt.get(k, 0)))
    for b in BUCKETS:
        g[b] = g["key"].map(lambda k, b=b: int(sums[b].get(k, 0)))

    # 같은 (세트, 번호) 소재가 둘 이상이면 지출이 큰 쪽에만 전환을 배정
    if len(g):
        dup = g["key"].notna() & (g.groupby("key")["소재"].transform("size") > 1)
        if dup.any():
            rank = g.groupby("key")["지출"].rank(method="first", ascending=False)
            loser = dup & (rank > 1)
            for col in ["전환수", *BUCKETS]:
                g.loc[loser, col] = 0

    # ---- 수동 보정 (시트 집계보다 우선)
    g["전환수"] = [int(db_override.get(n, v)) for n, v in zip(g["소재"], g["전환수"])]
    g["전환단가"] = [round(s / n) if n > 0 else None for s, n in zip(g["지출"], g["전환수"])]

    return g.sort_values(["광고그룹", "지출"], ascending=[True, False]).reset_index(drop=True)


def summarize(g: pd.DataFrame) -> dict:
    """합계 지표. 전체 전환단가는 총지출÷총전환수 (개별 단가 평균 금지)."""
    spend = float(g["지출"].sum()) if len(g) else 0.0
    total = int(g["전환수"].sum()) if len(g) else 0
    return {
        "지출": spend,
        "총전환수": total,
        "전환단가": round(spend / total) if total else None,
        # 접수는 미팅확정을 포함한다(깔때기). 미팅은 그중 미팅까지 간 건수.
        "접수": int(g["접수"].sum()) if len(g) else 0,
        "미팅": int(g["미팅"].sum()) if len(g) else 0,
        "클릭": float(g["클릭"].sum()) if len(g) else 0.0,
    }


def unmatched_db(g: pd.DataFrame, db: pd.DataFrame) -> pd.DataFrame:
    """광고 소재 목록에 없는 전환 (utm_content 오타·삭제된 소재 등)."""
    d = db.copy()
    d["key"] = key_column(d["utm_content"], content_key)
    known = set(g["key"].dropna()) if len(g) else set()
    return d[~d["key"].isin(known)].reset_index(drop=True)


# ---------------------------------------------------------------- 표시용 지표
def rate(part, whole, digits: int = 1) -> str:
    return f"{part / whole:.{digits}%}" if whole else "-"


def stage_cell(count: int, total: int, spend: float, with_price: bool = True) -> str:
    """상태 단계를 '건수 / 비율 / 영업단가' 한 칸으로.

    영업단가 = 지출 / 그 단계 건수. 진행불가는 단가가 의미 없어 건수/비율만.
    """
    n = int(count or 0)
    if n == 0:
        return "0"
    cell = f"{n} / {rate(n, total)}"
    if with_price:
        cell += f" / {round(spend / n):,}" if spend else " / -"
    return cell


def ad_metrics(spend: float, impressions: float, clicks: float, conversions: int) -> dict:
    """광고 효율 지표.

    CPM = 지출/노출*1000 · CTR = 클릭/노출 · CPC = 지출/클릭 · 제출율 = 전환/클릭
    """
    return {
        "CPM": round(spend / impressions * 1000) if impressions else None,
        # CTR 은 0.2% 대라 소수 한 자리면 자릿수를 잃는다
        "CTR": rate(clicks, impressions, digits=2),
        "CPC": round(spend / clicks) if clicks else None,
        "제출율": rate(conversions, clicks),
    }
