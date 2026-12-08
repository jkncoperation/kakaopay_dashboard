"""매칭·계산 규칙 검증 (지시서 2절)."""
import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.metrics import (build_creative_table, content_key, creative_key,  # noqa: E402
                          key_column, parse_pairs, sheet_name_of_key, summarize,
                          unmatched_db, utm_of_key)
from sources.db_sheet import status_bucket, status_flags  # noqa: E402

D = dt.date(2026, 9, 9)


def ad_row(소재, 광고그룹, 소진, 클릭=0, 상태="진행중", onoff="ON"):
    return {"날짜": D, "소재": 소재, "ON/OFF": onoff, "상태": 상태, "광고그룹": 광고그룹,
            "광고상품": "Fit 배너", "소진비용": 소진, "노출수": 0.0, "클릭수": 클릭,
            "클릭률": 0.0, "도달수": 0.0, "eCPM": 0.0, "CPC": 0.0,
            "시작일": "", "종료일": "", "출처": "test", "수집시각": ""}


def db_row(content, 접수="", 승인=""):
    return {"날짜": D, "utm_source": "kakaopay", "utm_campaign": "kakaopay_adset",
            "utm_content": content, "접수상태": 접수, "승인상태": 승인,
            "구분": status_bucket(접수, 승인), **status_flags(접수, 승인)}


# ---------------------------------------------------------------- 키 매칭
@pytest.mark.parametrize("name,expected", [
    ("채무조정_ad6", ('', 1, 6)),        # 세트번호 없는 접두어는 세트1
    ("채무조정2_ad6", ('', 2, 6)),
    ("채무조정3_ad2", ('', 3, 2)),
    ("채무조정4_ad1", ('', 4, 1)),
    ("카카오페이_ad3", ('', 1, 3)),
    ("2캠페인_채무조정_ad7", ('2nd', 1, 7)),   # 다른 캠페인은 다른 계열
    ("2캠페인_채무조정_ad6", ('2nd', 1, 6)),
    ("2캠페인_채무조정_ad10", ('2nd', 1, 10)),  # 번호만 늘어나는 구조
    ("2캠페인_채무조정_ad100", ('2nd', 1, 100)),
    ("카카오페이_ad1_사진변경", None),   # 규칙에 안 맞음
    ("테스트 소재", None),
])
def test_creative_key(name, expected):
    assert creative_key(name) == expected


@pytest.mark.parametrize("content,expected", [
    ("kakaopay_ad1-6", ('', 1, 6)),
    ("kakaopay_ad2-5", ('', 2, 5)),
    ("kakaopay_ad3-2", ('', 3, 2)),
    ("KAKAOPAY_AD4-11", ('', 4, 11)),
    ("2nd_kakaopay_ad7", ('2nd', 1, 7)),      # 하이픈 없이 번호만
    ("2nd_kakaopay_ad1", ('2nd', 1, 1)),
    ("2ND_KAKAOPAY_AD4", ('2nd', 1, 4)),
    ("2nd_kakaopay_ad10", ('2nd', 1, 10)),    # 소재가 늘면 번호만 커진다 (두 자리)
    ("2nd_kakaopay_ad100", ('2nd', 1, 100)),
    ("naver_ad1-6", None),
    ("", None),
])
def test_content_key(content, expected):
    assert content_key(content) == expected


def test_creative_and_content_keys_agree():
    """채무조정2_ad6 == kakaopay_ad2-6 (세트가 다르면 다른 소재)"""
    assert creative_key("채무조정2_ad6") == content_key("kakaopay_ad2-6")
    assert creative_key("채무조정_ad6") == content_key("kakaopay_ad1-6")
    assert creative_key("채무조정_ad6") != content_key("kakaopay_ad2-6")


def test_2캠페인_소재는_원래_소재와_다른_키다():
    """둘 다 (1, 6) 으로 뭉쳐서, 전환이 지출 큰 쪽으로 몰리고 2nd_ 전환은 통째로 빠졌다."""
    assert creative_key("2캠페인_채무조정_ad7") == content_key("2nd_kakaopay_ad7")
    assert creative_key("채무조정_ad7") == content_key("kakaopay_ad1-7")
    assert creative_key("2캠페인_채무조정_ad7") != creative_key("채무조정_ad7")
    assert content_key("2nd_kakaopay_ad7") != content_key("kakaopay_ad1-7")


def test_2캠페인_전환이_제_소재에_붙는다():
    """실제 사례: 10/29 '2nd_kakaopay_ad7' 11건이 미매칭이었다."""
    ad = pd.DataFrame({
        "날짜": [dt.date(2026, 10, 29)] * 2,
        "광고그룹": ["메인 캠페인"] * 2,
        "소재": ["채무조정_ad7", "2캠페인_채무조정_ad7"],
        "소진비용": [0.0, 304650.0], "노출수": [0.0, 1000.0], "클릭수": [0.0, 10.0],
        "상태": ["운영중"] * 2, "ON/OFF": ["ON"] * 2})
    db = pd.DataFrame({
        "날짜": [dt.date(2026, 10, 29)] * 3,
        "utm_content": ["2nd_kakaopay_ad7", "2nd_kakaopay_ad7", "kakaopay_ad1-7"],
        "진행불가": [0, 0, 0], "접수": [1, 0, 1], "미팅": [0, 0, 0], "승인": [0, 0, 0]})
    g = build_creative_table(ad, db)
    둘 = dict(zip(g["소재"], g["전환수"]))
    assert 둘["2캠페인_채무조정_ad7"] == 2
    assert 둘["채무조정_ad7"] == 1
    assert unmatched_db(g, db).empty


# ---------------------------------------------------------------- 상태 분류
@pytest.mark.parametrize("접수,승인,expected", [
    ("자산과다", "", "진행불가"),
    ("소득 증빙 불가", "", "진행불가"),      # 공백 제거 후 비교
    ("장기 연체", "", "진행불가"),
    ("접수완료", "", "접수"),
    ("미팅보류", "", "접수"),
    ("미팅확정", "", "미팅"),
    ("미팅 확정v2", "", "미팅"),
    ("미팅 확정v3", "", "미팅"),
    ("접수완료", "승인예정", "승인"),        # 승인 열이 최우선
    ("미팅확정", "승인완료", "승인"),
    ("", "", "미분류"),
    ("기타메모", "", "미분류"),
])
def test_status_bucket(접수, 승인, expected):
    """표시용 라벨 - 뒷단계가 우선"""
    assert status_bucket(접수, 승인) == expected


@pytest.mark.parametrize("접수,승인,expected", [
    # 미팅확정은 접수에도 포함된다 (깔때기: 뒷단계는 앞단계를 포함)
    ("미팅확정", "", {"진행불가": 0, "접수": 1, "미팅": 1, "승인": 0}),
    ("미팅 확정v2", "", {"진행불가": 0, "접수": 1, "미팅": 1, "승인": 0}),
    ("미팅 확정v3", "승인완료", {"진행불가": 0, "접수": 1, "미팅": 1, "승인": 1}),
    ("접수완료", "", {"진행불가": 0, "접수": 1, "미팅": 0, "승인": 0}),
    ("장기 연체", "", {"진행불가": 1, "접수": 0, "미팅": 0, "승인": 0}),
    ("", "", {"진행불가": 0, "접수": 0, "미팅": 0, "승인": 0}),
])
def test_status_flags_are_cumulative(접수, 승인, expected):
    assert status_flags(접수, 승인) == expected


# ---------------------------------------------------------------- 집계
def test_basic_aggregation_and_db_price():
    ad = pd.DataFrame([ad_row("채무조정_ad6", "세트1", 51000, 480),
                       ad_row("채무조정_ad2", "세트1", 26400, 300),
                       ad_row("채무조정2_ad9", "세트2", 12000, 95)])
    db = pd.DataFrame([db_row("kakaopay_ad1-6", "접수완료"),
                       db_row("kakaopay_ad1-6", "", "승인예정"),
                       db_row("kakaopay_ad1-2", "자산과다")])
    g = build_creative_table(ad, db)
    by = g.set_index("소재")
    assert by.loc["채무조정_ad6", "전환수"] == 2
    assert by.loc["채무조정_ad6", "전환단가"] == 25500        # 51000 / 2
    assert by.loc["채무조정_ad6", "승인"] == 1
    assert by.loc["채무조정_ad2", "진행불가"] == 1
    assert by.loc["채무조정2_ad9", "전환수"] == 0
    assert pd.isna(by.loc["채무조정2_ad9", "전환단가"])       # 0건은 '-' 로 표시

    s = summarize(g)
    assert s["총전환수"] == 3
    assert s["지출"] == 89400
    assert s["전환단가"] == round(89400 / 3)                 # 총소진÷총DB


def test_zero_db_creatives_are_kept():
    """DB 0건 미전환 소재도 표에 남아야 한다."""
    ad = pd.DataFrame([ad_row("채무조정_ad6", "세트1", 51000),
                       ad_row("채무조정_ad7", "세트1", 0)])
    g = build_creative_table(ad, pd.DataFrame([db_row("kakaopay_ad1-6")]))
    assert set(g["소재"]) == {"채무조정_ad6", "채무조정_ad7"}


def test_duplicate_key_assigns_db_to_higher_spend():
    """채무조정_ad3 vs 카카오페이_ad3 처럼 같은 (세트1, 3) 키면 소진 큰 쪽만."""
    ad = pd.DataFrame([ad_row("채무조정_ad3", "세트1", 4800),
                       ad_row("카카오페이_ad3", "세트1", 0)])
    db = pd.DataFrame([db_row("kakaopay_ad1-3", "접수완료"),
                       db_row("kakaopay_ad1-3", "접수완료")])
    g = build_creative_table(ad, db).set_index("소재")
    assert g.loc["채무조정_ad3", "전환수"] == 2
    assert g.loc["카카오페이_ad3", "전환수"] == 0
    assert summarize(build_creative_table(ad, db))["총전환수"] == 2   # 중복 계산 금지


def test_db_override_wins_over_sheet():
    ad = pd.DataFrame([ad_row("채무조정_ad6", "세트1", 50000)])
    db = pd.DataFrame([db_row("kakaopay_ad1-6", "접수완료")])
    g = build_creative_table(ad, db, db_override={"채무조정_ad6": 5})
    assert g.loc[0, "전환수"] == 5
    assert g.loc[0, "전환단가"] == 10000


빈DB = ["날짜", "utm_source", "utm_campaign", "utm_content", "접수", "승인", "구분"]


def test_기본은_어떤_세트도_숨기지_않는다():
    """운영 세트 이름에 '테스트' 가 들어가면서 자동 제외가 실제 데이터를 숨겼다.

    2026-12-08: '논타겟 테스트 필요 세트' 가 통째로 빠져 전환 64건과 지출 171만원이
    기본 화면에서 사라지고, 그 전환은 '미매칭' 으로 보였다.
    """
    ad = pd.DataFrame([ad_row("채무조정_ad6", "채무조정 세트 / 07~24 / 납입금 절감", 1000),
                       ad_row("채무조정12_ad1", "논타겟 테스트 필요 세트 / 15:00 - 23:00", 9999)])
    g = build_creative_table(ad, pd.DataFrame(columns=빈DB))
    assert "채무조정12_ad1" in set(g["소재"])
    assert summarize(g)["지출"] == 10999


def test_요청하면_그_조각이_든_세트를_뺀다():
    ad = pd.DataFrame([ad_row("채무조정_ad6", "채무조정 세트 / 07~24 / 납입금 절감", 1000),
                       ad_row("카카오페이_ad1", "테스트 세트", 9999)])
    g = build_creative_table(ad, pd.DataFrame(columns=빈DB), exclude_groups=("테스트",))
    assert "카카오페이_ad1" not in set(g["소재"])
    assert summarize(g)["지출"] == 1000


def test_세트12_전환이_붙는다():
    """utm_campaign=kakaopay_adset12 · utm_content=kakaopay_ad12-1 <-> 채무조정12_ad1"""
    ad = pd.DataFrame([ad_row("채무조정12_ad1", "논타겟 테스트 필요 세트 / 15:00 - 23:00", 90410),
                       ad_row("채무조정12_ad2", "논타겟 테스트 필요 세트 / 15:00 - 23:00", 1573610)])
    db = pd.DataFrame([db_row("kakaopay_ad12-1", "접수완료"), db_row("kakaopay_ad12-2")])
    g = build_creative_table(ad, db)
    assert dict(zip(g["소재"], g["전환수"])) == {"채무조정12_ad1": 1, "채무조정12_ad2": 1}
    assert unmatched_db(g, db).empty


def test_unmatched_db_listed():
    ad = pd.DataFrame([ad_row("채무조정_ad6", "세트1", 1000)])
    db = pd.DataFrame([db_row("kakaopay_ad1-6"), db_row("kakaopay_ad9-9")])
    g = build_creative_table(ad, db)
    um = unmatched_db(g, db)
    assert len(um) == 1 and um.loc[0, "utm_content"] == "kakaopay_ad9-9"


def test_parse_pairs():
    assert parse_pairs("채무조정_ad2 26400\n채무조정2_ad6: 1,200원\n쓰레기") == \
        {"채무조정_ad2": 26400.0, "채무조정2_ad6": 1200.0}


def test_db_columns_have_no_duplicates():
    """원본 상태값과 집계 플래그가 같은 이름을 쓰면 열이 조용히 덮어써진다."""
    from sources.db_sheet import BUCKETS, DB_COLUMNS
    assert len(DB_COLUMNS) == len(set(DB_COLUMNS)), f"중복 열: {DB_COLUMNS}"
    assert "접수상태" in DB_COLUMNS and "승인상태" in DB_COLUMNS
    for b in BUCKETS:
        assert b in DB_COLUMNS


def test_meeting_counts_in_both_meeting_and_received():
    """미팅확정 1건은 미팅에도, 접수에도 잡혀야 한다."""
    ad = pd.DataFrame([ad_row("채무조정_ad6", "세트1", 50000)])
    db = pd.DataFrame([db_row("kakaopay_ad1-6", "미팅 확정v2"),
                       db_row("kakaopay_ad1-6", "접수완료"),
                       db_row("kakaopay_ad1-6", "자산과다")])
    g = build_creative_table(ad, db)
    r = g.iloc[0]
    assert r["전환수"] == 3
    assert r["미팅"] == 1
    assert r["접수"] == 2          # 미팅확정 + 접수완료
    assert r["진행불가"] == 1
    assert summarize(g)["접수"] == 2


# ---------------------------------------------------------------- 표시용 지표
def test_stage_cell_format():
    from core.metrics import stage_cell
    # 건수 / 비율 / 영업단가(지출 ÷ 그 단계 건수)
    assert stage_cell(3, 20, 600000) == "3 / 15.0% / 200,000"
    assert stage_cell(1, 8, 100000) == "1 / 12.5% / 100,000"
    # 진행불가는 단가가 의미 없어 건수/비율만
    assert stage_cell(5, 20, 600000, with_price=False) == "5 / 25.0%"
    # 0건은 그냥 0
    assert stage_cell(0, 20, 600000) == "0"
    # 전환수가 0이면 비율을 낼 수 없다
    assert stage_cell(2, 0, 100000) == "2 / - / 50,000"


def test_ad_metrics():
    from core.metrics import ad_metrics
    m = ad_metrics(spend=378600, impressions=546662, clicks=1262, conversions=18)
    assert m["CPM"] == round(378600 / 546662 * 1000)          # 693
    assert m["CTR"] == "0.23%"                                 # 1262/546662, 두 자리
    assert m["제출율"] == "1.4%"                                # 18/1262
    zero = ad_metrics(spend=0, impressions=0, clicks=0, conversions=0)
    assert zero["CPM"] is None and zero["CTR"] == "-" and zero["제출율"] == "-"


def test_ctr_keeps_two_digits():
    """CTR 은 0.2% 대라 소수 한 자리면 0.24% 와 0.21% 를 구분 못 한다."""
    from core.metrics import ad_metrics
    a = ad_metrics(spend=1, impressions=100000, clicks=240, conversions=0)
    b = ad_metrics(spend=1, impressions=100000, clicks=210, conversions=0)
    assert a["CTR"] == "0.24%" and b["CTR"] == "0.21%"
    assert a["CTR"] != b["CTR"]


def test_cpc_added_after_ctr():
    """CPC = 지출 / 클릭수. 열 순서는 CPM, CTR, CPC, 제출율."""
    from core.metrics import ad_metrics
    m = ad_metrics(spend=378600, impressions=546662, clicks=1262, conversions=18)
    assert m["CPC"] == round(378600 / 1262)                 # 300
    assert list(m) == ["CPM", "CTR", "CPC", "제출율"]
    assert ad_metrics(spend=1000, impressions=100, clicks=0, conversions=0)["CPC"] is None


def test_summary_splits_received_and_meeting():
    """헤드라인은 '접수 이상' 하나가 아니라 접수·미팅 둘로 나뉜다."""
    ad = pd.DataFrame([ad_row("채무조정_ad6", "세트1", 50000)])
    db = pd.DataFrame([db_row("kakaopay_ad1-6", "미팅확정"),
                       db_row("kakaopay_ad1-6", "접수완료"),
                       db_row("kakaopay_ad1-6", "자산과다")])
    s = summarize(build_creative_table(ad, db))
    assert s["접수"] == 2 and s["미팅"] == 1
    assert "접수이상" not in s and "미전환소재지출" not in s

# ------------------------------------------------- 진행불가 + 승인이 겹칠 때
def test_진행불가면_승인으로_세지_않는다():
    """'접수' 열과 '승인' 열이 따로라서, 승인까지 갔다가 진행불가로 바뀌면
    접수 열만 덮어써지고 승인 열에 '승인 완료' 가 남는다. 그걸 세면 승인이 부풀려진다.

    실제 사례: 2026-10-06 kakaopay_ad1-6 (접수=소득미비 / 승인=승인 완료)
    """
    f = status_flags("소득미비", "승인 완료")
    assert f["진행불가"] == 1
    assert f["승인"] == 0, "진행불가인 건이 승인으로 세어지고 있다"


def test_정상_승인은_그대로_센다():
    """진행불가가 아닌 승인은 영향받지 않는다."""
    for b in ("승인 완료", "승인 예정"):
        f = status_flags("미팅 확정", b)
        assert f == {"진행불가": 0, "접수": 1, "미팅": 1, "승인": 1}, (b, f)


접수값 = ["", "접수완료", "담보접수", "미팅 확정", "미팅 확정v2", "미팅 확정v3",
         "소득미비", "채무미비", "자산과다", "장기 연체", "협의중", "관리", "예약"]
승인값 = ["", "승인 예정", "승인 완료"]


def test_진행불가와_승인은_절대_함께_서지_않는다():
    """상태값 조합을 전수로 돌려 본다."""
    for a in 접수값:
        for b in 승인값:
            f = status_flags(a, b)
            assert not (f["진행불가"] and f["승인"]), (a, b, f)


def test_미팅은_항상_접수에_포함된다():
    for a in 접수값:
        for b in 승인값:
            f = status_flags(a, b)
            assert f["미팅"] <= f["접수"], (a, b, f)


def test_승인은_접수_미팅으로_올려주지_않는다():
    """지금 동작을 못 박아 둔다 - 승인은 '승인' 열만 보고, 접수·미팅을 자동으로 채우지 않는다.

    그래서 '접수완료 + 승인완료' 같은 행은 승인 1건 / 미팅 0건이 된다. 실제 데이터에는
    그런 행이 없어서 지금은 수치에 영향이 없다. 생기면 접수·미팅이 과소 집계되므로,
    그때 승인도 누적으로 올릴지 정해야 한다.
    """
    f = status_flags("접수완료", "승인 완료")
    assert (f["접수"], f["미팅"], f["승인"]) == (1, 0, 1)


# ---------------------------------------------------------------- pyarrow 문자열 열
def _ad_one():
    return pd.DataFrame({
        "날짜": [dt.date(2026, 11, 11)],
        "광고그룹": ["메인 캠페인"], "소재": ["채무조정_ad6"],
        "소진비용": [100000.0], "노출수": [1000.0], "클릭수": [10.0],
        "상태": ["운영중"], "ON/OFF": ["ON"]})


def _빈전환(dtype):
    """전환 0건. utm_content 열의 dtype 을 지정해서 만든다."""
    return pd.DataFrame({
        "날짜": pd.Series([], dtype="object"),
        "utm_content": pd.Series([], dtype=dtype),
        "진행불가": pd.Series([], dtype="int64"), "접수": pd.Series([], dtype="int64"),
        "미팅": pd.Series([], dtype="int64"), "승인": pd.Series([], dtype="int64")})


@pytest.mark.parametrize("dtype", ["object", "string", "string[pyarrow]"])
def test_전환이_0건이어도_죽지_않는다(dtype):
    """실제 사고: 전환 0건인 시간대에 카카오페이 화면이 통째로 죽었다.

    pandas 가 문자열 열에 map 을 걸면 결과가 비었을 때 문자열 dtype 을 유지한다.
    그 열에 튜플이 든 집합으로 isin 을 하면 pyarrow 가 집합 쪽 튜플을 스칼라로
    바꾸려다 ArrowTypeError 로 죽는다 - 행이 0개여도 터진다.
    """
    ad, db = _ad_one(), _빈전환(dtype)
    g = build_creative_table(ad, db)          # 여기서 키 열이 만들어진다
    assert int(g["전환수"].sum()) == 0
    um = unmatched_db(g, db)                  # 터지던 자리
    assert um.empty


@pytest.mark.parametrize("dtype", ["object", "string", "string[pyarrow]"])
def test_키_열은_언제나_object_dtype(dtype):
    """키가 튜플이라 object 여야 한다. 문자열 dtype 이면 isin 에서 죽는다."""
    빈 = pd.Series([], dtype=dtype)
    assert key_column(빈, content_key).dtype == object
    찬 = pd.Series(["kakaopay_ad1-6", "이상한값"], dtype=dtype)
    키 = key_column(찬, content_key)
    assert 키.dtype == object
    assert list(키) == [('', 1, 6), None]
    키.isin({('', 1, 6)})                     # 예외가 나지 않아야 한다


@pytest.mark.parametrize("dtype", ["object", "string", "string[pyarrow]"])
def test_전환이_있어도_dtype_에_상관없이_붙는다(dtype):
    ad = _ad_one()
    db = pd.DataFrame({
        "날짜": [dt.date(2026, 11, 11)] * 2,
        "utm_content": pd.Series(["kakaopay_ad1-6", "알수없는값"], dtype=dtype),
        "진행불가": [0, 0], "접수": [1, 1], "미팅": [0, 0], "승인": [0, 0]})
    g = build_creative_table(ad, db)
    assert int(g["전환수"].sum()) == 1
    assert len(unmatched_db(g, db)) == 1      # '알수없는값' 하나만 미매칭


# ---------------------------------------------------------------- 계열 (캠페인 묶음)
@pytest.mark.parametrize("소재명, utm", [
    ("채무조정_ad6", "kakaopay_ad1-6"),
    ("채무조정3_ad14", "kakaopay_ad3-14"),
    ("2캠페인_채무조정_ad7", "2nd_kakaopay_ad7"),          # 세트번호 없는 형태
    ("2캠페인_채무조정2_ad3", "2nd_kakaopay_ad2-3"),        # 계열 + 세트번호
    ("탑보드_ad11", "kakaopay_topboard_ad1-11"),         # 계열이 kakaopay 뒤
    ("탑보드_ad12", "kakaopay_topboard_ad1-12"),
])
def test_계열별_소재명과_utm_이_같은_키(소재명, utm):
    assert creative_key(소재명) == content_key(utm)


@pytest.mark.parametrize("a, b", [
    # 번호가 같아도 캠페인이 다르면 다른 소재다
    ("탑보드_ad11", "채무조정_ad11"),
    ("탑보드_ad12", "채무조정_ad12"),
    ("2캠페인_채무조정_ad7", "채무조정_ad7"),
    ("2캠페인_채무조정2_ad3", "채무조정2_ad3"),
])
def test_계열이_다르면_키도_다르다(a, b):
    assert creative_key(a) != creative_key(b)


@pytest.mark.parametrize("a, b", [
    ("kakaopay_topboard_ad1-11", "kakaopay_ad1-11"),
    ("2nd_kakaopay_ad2-3", "kakaopay_ad2-3"),
    ("2nd_kakaopay_ad7", "kakaopay_ad1-7"),
])
def test_계열이_다른_utm_은_섞이지_않는다(a, b):
    """앵커 없이 search 로 읽던 때는 '2nd_kakaopay_ad2-3' 의 가운데만 집어
    계열 '' 로 읽었다. 그러면 2캠페인 전환이 원래 캠페인 소재에 붙는다."""
    assert content_key(a) != content_key(b)


@pytest.mark.parametrize("utm", [
    "kakaopay_ad1-6", "kakaopay_ad3-14", "2nd_kakaopay_ad7",
    "2nd_kakaopay_ad2-3", "kakaopay_topboard_ad1-11",
])
def test_키를_utm_으로_되돌려도_같은_키(utm):
    """conversion_fixes 가 만들어 넣는 값이 집계에서 되읽혀야 한다."""
    k = content_key(utm)
    assert content_key(utm_of_key(k)) == k


@pytest.mark.parametrize("utm", ["naver_ad1-6", "kakaopay_adset", "kakaopay", "", "탑보드_ad11"])
def test_규칙에_안_맞는_값은_키가_없다(utm):
    """시트 소재명('탑보드_ad11')은 kakaopay 가 없어 utm 규칙에 걸리지 않는다."""
    assert content_key(utm) is None


def test_키에서_시트_소재명을_만든다():
    assert sheet_name_of_key(('', 1, 6)) == '채무조정_ad6'
    assert sheet_name_of_key(('', 3, 14)) == '채무조정3_ad14'
    assert sheet_name_of_key(('2nd', 1, 5)) == '2캠페인_채무조정_ad5'
    assert sheet_name_of_key(('2nd', 2, 3)) == '2캠페인_채무조정2_ad3'
    assert sheet_name_of_key(('topboard', 1, 11)) == '탑보드_ad11'
    assert sheet_name_of_key(('모르는계열', 1, 1)) is None


def test_탑보드_전환이_채무조정으로_가지_않는다():
    """실제 사고: 'kakaopay_topboard_ad1-11/12' 가 미매칭이고, 같은 번호의
    '탑보드_adN' 과 '채무조정_adN' 이 한 키로 뭉쳐 지출 큰 쪽이 전환을 가져갔다."""
    ad = pd.DataFrame({
        "날짜": [dt.date(2026, 11, 19)] * 2,
        "광고그룹": ["탑보드 신규 세트", "메인 캠페인"],
        "소재": ["탑보드_ad11", "채무조정_ad11"],
        "소진비용": [54382.0, 0.0], "노출수": [500.0, 0.0], "클릭수": [5.0, 0.0],
        "상태": ["운영중"] * 2, "ON/OFF": ["ON"] * 2})
    db = pd.DataFrame({
        "날짜": [dt.date(2026, 11, 19)] * 2,
        "utm_content": ["kakaopay_topboard_ad1-11", "kakaopay_ad1-11"],
        "진행불가": [0, 0], "접수": [1, 0], "미팅": [0, 0], "승인": [0, 0]})
    g = build_creative_table(ad, db)
    둘 = dict(zip(g["소재"], g["전환수"]))
    assert 둘["탑보드_ad11"] == 1        # topboard utm 만
    assert 둘["채무조정_ad11"] == 1      # 일반 utm 만
    assert unmatched_db(g, db).empty
