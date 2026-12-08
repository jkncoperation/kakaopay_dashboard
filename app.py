"""리턴찬스 광고 대시보드 - 카카오페이 · 메타 · 카카오(메인/서브).

    streamlit run app.py

맨 위에서 매체를 고른다. 매체마다 데이터 출처와 집계 단위가 달라 화면을 나눠 뒀고,
지표 열(지출·전환수·전환단가·진행불가·접수·미팅·승인·CPM·CTR·CPC·제출율)은 같다.

    카카오페이   다운로드 파일 ─▶ 광고 시트(당일/마감) ─┐  세트 → 소재
    메타         Marketing API ───────────────────────┤  캠페인 → 세트 → 소재
    카카오 메인   Moment API (802036) ────────────────┤  캠페인 → 세트 → 소재
    카카오 서브   Moment API (928346) ────────────────┤  캠페인 → 세트 → 소재
                                 전환(DB) 시트 ───────┴─▶ 소재명·번호로 매칭해 집계

카카오 메인·서브는 전환 시트에서 모두 utm_source=kakao 다. 계정을 가르는 건 소재명뿐이라,
각 계정의 소재명 목록으로 전환을 나눠 갖는다(`kakao_conv_for`).

    카카오 서브   자기 소재명 목록에 '있는' 전환        (목록을 만든다 - 6회 호출)
    카카오 메인   다른 계정 목록에 '없는' 나머지 전환   (캠페인 21개라 목록을 안 만든다)

이렇게 하면 두 계정이 전환을 빠짐없이 한 번씩 나눠 가진다. 어느 쪽 소재도 아닌 전환은
메인 쪽 '미매칭' 에 남아 눈에 띈다. 누가 '나머지' 를 가져갈지는 `kakao_primary` 로 정한다.

로컬에서는 `config.json` + `service_account.json`, Streamlit Cloud 에서는 Secrets 를 쓴다.
코드 경로는 하나다.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from core.metrics import (BUCKETS, ad_metrics, build_creative_table,  # noqa: E402
                          parse_pairs, stage_cell, summarize, unmatched_db)
from core.util import slot_key, today_kst  # noqa: E402
from parsers.adcenter_file import parse_adcenter_file  # noqa: E402
from sources import (ad_sheet, conversion_fixes, db_sheet, gsheets,  # noqa: E402
                     kakao_api, meta_api, meta_table)

st.set_page_config(page_title="리턴찬스 광고 대시보드", page_icon="📊", layout="wide")

def money(v) -> str:
    return "-" if v is None or pd.isna(v) else f"{v:,.0f}원"


# ================================================================ 설정
def _local_config() -> dict:
    p = HERE / "config.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def conf(key: str, default=None):
    """Secrets 우선, 없으면 config.json. 클라우드와 로컬이 같은 코드로 돌게 한다."""
    try:
        v = st.secrets.get(key, None)
        if v not in (None, ""):
            return v
    except Exception:
        pass
    v = _local_config().get(key)
    return v if v not in (None, "") else default


SA_REQUIRED = ["type", "project_id", "private_key", "client_email", "token_uri"]


def sa_info():
    """Secrets 의 서비스 계정 정보. 없으면 None (그때는 service_account.json 파일을 쓴다).

    구글 라이브러리는 항목이 빠져도 'MalformedError' 라고만 해서 원인을 알 수 없다.
    Secrets 를 부분만 붙여넣는 실수가 잦아 여기서 먼저 걸러 낸다.
    """
    try:
        if "gcp_service_account" not in st.secrets:
            return None
        info = dict(st.secrets["gcp_service_account"])
    except Exception:
        return None

    missing = [k for k in SA_REQUIRED if not str(info.get(k, "")).strip()]
    cut = [k for k in ("private_key", "private_key_id", "client_id")
           if str(info.get(k, "")).strip() in ("...", "…")]
    if not missing and "BEGIN PRIVATE KEY" not in str(info.get("private_key", "")):
        cut.append("private_key")
    if missing or cut:
        st.error("Secrets 의 `[gcp_service_account]` 가 온전하지 않습니다.")
        if missing:
            st.write("빠진 항목: " + ", ".join(f"`{k}`" for k in missing))
        if cut:
            st.write("값이 잘린 항목: " + ", ".join(f"`{k}`" for k in sorted(set(cut))))
        st.info("**`cloud_secrets.txt` 파일 전체**를 복사해 붙여넣어 주세요 "
                "(`private_key` 는 `-----BEGIN PRIVATE KEY-----` 로 시작하는 1,700자쯤 되는 값입니다).\n\n"
                "Manage app > Settings > Secrets 에서 고친 뒤 저장하면 앱이 다시 시작됩니다.")
        st.stop()
    return info


def require_setup() -> None:
    """시트 주소가 있어야 시작할 수 있다."""
    if conf("ad_sheet_id"):
        return
    st.title("리턴찬스 광고 대시보드")
    st.error("광고 시트가 연결되지 않았습니다.")
    st.markdown(
        "이 앱은 구글 시트에 기록된 광고·전환 데이터를 읽습니다.\n\n"
        "- **Streamlit Cloud**: Manage app > Settings > Secrets 에 `cloud_secrets.txt` 내용 붙여넣기\n"
        "- **내 PC**: `config.json` 의 `ad_sheet_id` 를 채우고 `service_account.json` 을 이 폴더에 두기")
    st.stop()


def gate() -> None:
    """`app_password` 가 설정돼 있으면 비밀번호를 받는다. 없으면 잠그지 않는다."""
    pw_set = conf("app_password", "")
    if not pw_set or st.session_state.get("auth"):
        return
    st.title("리턴찬스 광고 대시보드")
    pw = st.text_input("비밀번호", type="password")
    if pw and pw == pw_set:
        st.session_state["auth"] = True
        st.rerun()
    elif pw:
        st.error("비밀번호가 다릅니다.")
    st.stop()


# ================================================================ 데이터
def _ad_args() -> dict:
    return {"today_ws": conf("ad_worksheet_today", ad_sheet.TODAY_WORKSHEET),
            "closed_ws": conf("ad_worksheet_closed", ad_sheet.CLOSED_WORKSHEET),
            "creds_info": sa_info()}


@st.cache_data(ttl=120, show_spinner="시트에서 불러오는 중…")
def load_ad(start=None, end=None) -> pd.DataFrame:
    return ad_sheet.read_split(conf("ad_sheet_id"), start=start, end=end, **_ad_args())


# 전환 시트는 매체와 무관하게 한 장이다. 예전엔 카카오페이용·메타용으로 따로 내려받아
# 같은 15,000행을 두 번 받았다. 한 번 받아 두고 매체별로 걸러 쓴다.
# slot 이 캐시 키다. 2분마다 새로 받으므로 전환 최신성은 그대로.
CONV_SLOT_MIN = 2


@st.cache_data(ttl=600, show_spinner="전환 시트 불러오는 중…")
def load_conv_all(slot: str) -> pd.DataFrame:
    return db_sheet.from_service_account(
        sheet_id=conf("db_sheet_id", db_sheet.DEFAULT_SHEET_ID), creds_info=sa_info(),
        keep_sources=None)                   # 전 매체를 한 번에


def sheet_guard(fn, *args, **kwargs):
    """시트 읽기 실패를 '무한로딩' 이 아니라 읽을 수 있는 오류로 바꾼다.

    gspread 에 timeout 을 걸어 두었으니(sources/gsheets.TIMEOUT) 응답이 없으면 예외로
    떨어진다. 그 예외를 그대로 두면 빨간 트레이스백만 나와 무엇을 해야 할지 알 수 없다.
    캐시를 비우고 새로고침하면 대개 풀리므로 그 안내까지 함께 띄운다.
    """
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        st.error(f"구글 시트를 읽지 못했습니다: {type(exc).__name__}: {exc}")
        st.caption("응답이 느리거나 끊긴 경우입니다. 아래 버튼으로 다시 시도해 보세요. "
                   "계속되면 구글 시트 공유 설정(서비스 계정 권한)을 확인해 주세요.")
        if st.button("캐시 비우고 다시 시도", key=f"retry_{id(fn)}"):
            st.cache_data.clear()
            gsheets.invalidate()
            st.rerun()
        st.stop()


def _in_range(d: pd.DataFrame, start, end) -> pd.DataFrame:
    if start is not None:
        d = d[d["날짜"].notna() & (d["날짜"] >= start)]
    if end is not None:
        d = d[d["날짜"].notna() & (d["날짜"] <= end)]
    return d


def load_db(start=None, end=None) -> pd.DataFrame:
    """카카오페이 전환. 공용 전환 표에서 걸러 쓴다."""
    d = load_conv_all(slot_key(CONV_SLOT_MIN))
    src = d["utm_source"].astype(str).str.strip().str.lower()
    d = _in_range(d[src.isin(db_sheet.KAKAOPAY_SOURCES)], start, end)
    # utm_content 가 누락·오기된 날은 conversion_fixes.json 으로 바로잡는다 (적힌 날짜·소재만).
    # 보고 있는 기간을 넘겨야 다른 날 보정분이 끼어들지 않는다.
    d = conversion_fixes.apply(d, start=start, end=end)
    return d.reset_index(drop=True)


# slot 은 쓰지 않지만 캐시 키에 들어간다. 정각 10분 슬롯이 바뀌면 자동으로 다시 부른다.
# ttl 은 슬롯이 어긋날 때를 대비한 보험.
@st.cache_data(ttl=1800, show_spinner="메타에서 불러오는 중…")
def load_meta_ads(start, end, slot: str) -> pd.DataFrame:
    return meta_api.fetch(start, end, token=conf("meta_token"),
                          account=conf("meta_account_id"))


def load_meta_conv(start, end) -> pd.DataFrame:
    """메타 전환. 카카오페이와 같은 공용 전환 표를 쓴다(두 번 내려받지 않는다)."""
    c = meta_api.conversions(load_conv_all(slot_key(CONV_SLOT_MIN)))
    return _in_range(c, start, end).reset_index(drop=True)


# 카카오모먼트는 소재 하나당 리포트를 한 번씩 불러야 해서(묶음 조회가 없다) 메타보다
# 훨씬 느리다. 캐시를 30분 두고, 슬롯은 10분으로 메타와 같이 맞춘다.
@st.cache_data(ttl=1800, show_spinner=False)
def load_kakao_ads(account: int, start, end, slot: str, scan_all: bool) -> pd.DataFrame:
    df = kakao_api.fetch(account, start, end, token=conf("kakao_token"), scan_all=scan_all)
    # attrs 는 캐시를 거치면 사라질 수 있어 열로 들고 가지 않고 따로 돌려준다.
    return df, df.attrs.get("누락", [])


def load_kakao_conv(start, end) -> pd.DataFrame:
    """카카오 전환. 카카오페이·메타와 같은 공용 전환 표를 쓴다."""
    c = kakao_api.conversions(load_conv_all(slot_key(CONV_SLOT_MIN)))
    return _in_range(c, start, end).reset_index(drop=True)


# 소재명 목록은 구조라서 자주 바뀌지 않는다. 6시간 캐시. 리포트를 안 부르므로 싸다
# (서브 계정 6회). 전환을 어느 계정 것으로 볼지 가르는 데만 쓴다.
@st.cache_data(ttl=21600, show_spinner=False)
def load_kakao_index(account: int) -> set:
    return kakao_api.creative_index(account, token=conf("kakao_token"))


def kakao_primary(accts: dict) -> int:
    """소재명 목록을 만들지 않고 '나머지' 를 가져갈 계정. 캠페인이 많은 쪽을 둔다."""
    이름 = conf("kakao_primary", "카카오 메인")
    return int(accts.get(이름) or next(iter(accts.values())))


def kakao_conv_for(account: int, accts: dict, conv: pd.DataFrame):
    """그 계정 몫의 전환만 남긴다. (전환, 다른계정이름들) 을 돌려준다."""
    primary = kakao_primary(accts)
    indexes = {a: load_kakao_index(a) for a in accts.values() if a != primary}
    mine = kakao_api.split_conversions(conv, account, primary, indexes)
    남 = set()
    for a, names in indexes.items():
        if a != account:
            남 |= names
    return mine, 남


def available_dates() -> list[str]:
    df = sheet_guard(load_ad)
    return sorted({str(d) for d in df["날짜"].dropna()}, reverse=True) if len(df) else []


def panel_upload() -> None:
    """광고센터 다운로드 파일을 받아 구글 시트에 기록한다.

    오늘 날짜는 당일 탭, 지난 날짜는 마감 탭. 올린 파일에 든 날짜만 건드린다.
    """
    st.caption("광고센터 소재 화면 우측 상단 **다운로드** 로 받은 파일(xlsx/csv). "
               "**당일 날짜의 데이터만 올려야 합니다.**")
    files = st.file_uploader("광고센터 파일", type=["xlsx", "xls", "csv"],
                             accept_multiple_files=True, key="files")
    if not files:
        return
    fixed = st.date_input("파일명에 날짜가 없을 때 쓸 날짜", value=today_kst(), key="fixed_date",
                          help="파일명의 `_20260909_20260909` 를 우선 씁니다.")
    if not st.button("시트에 올리기", type="primary", key="upload"):
        return

    frames, msgs = [], []
    for f in files:
        try:
            res = parse_adcenter_file(f, filename=f.name)
            if res["start"] is None:                 # 파일명에 날짜가 없으면 지정한 날짜로
                f.seek(0)
                res = parse_adcenter_file(f, filename=f.name, date=fixed)
            frames.append(res["df"])
            msgs.append(f"읽음: {f.name} -> {res['start']} · {len(res['df'])}행 · "
                        f"소진 {res['df']['소진비용'].sum():,.0f}원")
            msgs += [f"   ! {w}" for w in res["warnings"]]
        except Exception as exc:
            msgs.append(f"실패: {f.name} - {exc}")
    if not frames:
        st.error("읽을 수 있는 파일이 없습니다.")
        st.code("\n".join(msgs), language=None)
        return

    try:
        r = ad_sheet.upsert_upload(pd.concat(frames, ignore_index=True),
                                   conf("ad_sheet_id"), **_ad_args())
    except Exception as exc:
        st.error(f"시트에 쓰지 못했습니다: {exc}")
        st.caption("서비스 계정이 시트의 **편집자**로 공유돼 있어야 합니다.")
        return
    st.success(f"시트 반영 완료 · 당일 탭 {r['today']}행 / 마감 탭 {r['closed']}행 "
               f"(날짜 {', '.join(r['dates'])})")
    st.code("\n".join(msgs), language=None)
    st.cache_data.clear()


# 열이 14개라 화면보다 넓어질 수 있다. Streamlit 표는 넘치면 좌우 스크롤이 생기므로,
# 긴 세트명이 가로를 다 먹지 않도록 폭만 잡아 준다.
TABLE_CONFIG = {
    "날짜": st.column_config.TextColumn("날짜", width="small"),
    "광고그룹": st.column_config.TextColumn("광고그룹", width="medium"),
    # 가장 긴 소재명이 '채무조정6_ad16' 처럼 한글 4자 + _ad16 이라 small 로는 잘린다.
    "소재": st.column_config.TextColumn("소재", width=160, pinned=True),
    "지출": st.column_config.NumberColumn(format="%,d", width="small"),
    "전환수": st.column_config.NumberColumn(width="small"),
    "전환단가": st.column_config.TextColumn(width="small"),
    "진행불가": st.column_config.TextColumn(width="small"),
    "접수": st.column_config.TextColumn(width="medium"),
    "미팅": st.column_config.TextColumn(width="medium"),
    "승인": st.column_config.TextColumn(width="medium"),
    "CPM": st.column_config.NumberColumn(format="%,d", width="small"),
    "CTR": st.column_config.TextColumn(width="small"),
    "CPC": st.column_config.NumberColumn(format="%,d", width="small"),
    "제출율": st.column_config.TextColumn(width="small"),
}


SUM_COLS = ["지출", "전환수", "노출", "클릭", *BUCKETS]


def totals(g: pd.DataFrame) -> dict:
    """소재별 표를 한 줄로 합친 값. 세트별·일별·합계행이 모두 이걸 쓴다."""
    return {c: (float(g[c].sum()) if len(g) else 0.0) for c in SUM_COLS}


def stage_row(head: dict, v: dict) -> dict:
    """앞쪽 이름칸(head) + 공통 지표. 어느 표든 열 구성이 같아진다.

    진행불가  건수 / 비율
    접수·미팅·승인  건수 / 비율 / 영업단가(지출 ÷ 그 단계 건수)
    CPM · CTR · CPC · 제출율  맨 오른쪽
    """
    spend, conv = float(v["지출"]), int(v["전환수"])
    return {**head,
            "지출": spend,
            "전환수": conv,
            "전환단가": f"{round(spend / conv):,}" if conv else "-",
            "진행불가": stage_cell(v["진행불가"], conv, spend, with_price=False),
            "접수": stage_cell(v["접수"], conv, spend),
            "미팅": stage_cell(v["미팅"], conv, spend),
            "승인": stage_cell(v["승인"], conv, spend),
            **ad_metrics(spend, float(v["노출"]), float(v["클릭"]), conv)}


def creative_table(g: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame([
        stage_row({"광고그룹": r["광고그룹"], "소재": r["소재"],
                   "ON/OFF": r["ONOFF"], "상태": r["상태"]}, r)
        for _, r in g.iterrows()])


def group_table(g: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame([
        stage_row({"광고그룹": name}, totals(part))
        for name, part in g.groupby("광고그룹", sort=False)])


def daily_table(ad: pd.DataFrame, db: pd.DataFrame, override: dict,
                exclude) -> pd.DataFrame:
    """날짜별로 같은 집계를 돌리고 맨 아래에 합계 한 줄을 붙인다."""
    rows, acc = [], {c: 0.0 for c in SUM_COLS}
    for d in sorted({x for x in ad["날짜"] if pd.notna(x)}):
        gd = build_creative_table(ad[ad["날짜"] == d], db[db["날짜"] == d],
                                  db_override=override, exclude_groups=exclude)
        v = totals(gd)
        rows.append(stage_row({"날짜": str(d)}, v))
        for c in SUM_COLS:
            acc[c] += v[c]
    if rows:
        rows.append(stage_row({"날짜": "합계"}, acc))
    return pd.DataFrame(rows)


METRIC_HELP = ("진행불가는 `건수 / 비율`, 접수·미팅·승인은 `건수 / 비율 / 영업단가` 입니다. "
               "비율은 전환수 대비, 영업단가는 지출 ÷ 그 단계 건수. "
               "CPM = 지출÷노출×1000 · CTR = 클릭÷노출 · CPC = 지출÷클릭 · 제출율 = 전환수÷클릭")


def drilldown(g: pd.DataFrame) -> None:
    """세트별로 보여 주다가, 세트를 누르면 그 세트의 소재로 들어간다."""
    st.session_state.setdefault("set_focus", None)
    st.session_state.setdefault("set_ver", 0)          # 되돌아올 때 표 선택을 비우려고
    names = list(dict.fromkeys(g["광고그룹"]))          # group_table 행 순서와 같다

    focus = st.session_state["set_focus"]
    if focus in names:
        c1, c2 = st.columns([1, 5])
        if c1.button("← 세트 목록", key="back_to_sets"):
            st.session_state["set_focus"] = None
            st.session_state["set_ver"] += 1           # 눌러 둔 행을 잊게 한다
            st.rerun()
        view = g[g["광고그룹"] == focus]
        v = totals(view)
        c2.markdown(f"**{focus}** — 소재 {len(view)}개 · 지출 {v['지출']:,.0f}원 · "
                    f"전환수 {int(v['전환수'])}건"
                    + (f" · 전환단가 {round(v['지출'] / v['전환수']):,}원" if v["전환수"] else ""))
        st.dataframe(creative_table(view).drop(columns=["광고그룹"]),
                     width="stretch", hide_index=True, column_config=TABLE_CONFIG)
        st.caption(METRIC_HELP)
        return

    st.caption("세트를 클릭하면 그 세트의 소재별로 들어갑니다.")
    ev = st.dataframe(group_table(g), width="stretch", hide_index=True,
                      column_config=TABLE_CONFIG, on_select="rerun",
                      selection_mode="single-row", key=f"sets{st.session_state['set_ver']}")
    picked = list(getattr(getattr(ev, "selection", None), "rows", []) or [])
    if picked and picked[0] < len(names):
        st.session_state["set_focus"] = names[picked[0]]
        st.rerun()
    st.caption(METRIC_HELP)


META_CONFIG = {
    "캠페인": st.column_config.TextColumn("캠페인", width=220),
    "광고세트": st.column_config.TextColumn("광고세트", width=180),
    "소재": st.column_config.TextColumn("소재", width=200, pinned=True),
    **{k: v for k, v in TABLE_CONFIG.items() if k not in ("날짜", "광고그룹", "소재")},
}


def meta_rows(items: list[tuple[str, dict]], head: str) -> pd.DataFrame:
    """(이름, 합계) 목록 -> 카카오페이와 같은 지표 열을 가진 표."""
    return pd.DataFrame([stage_row({head: name}, v) for name, v in items])


def meta_panel(g: pd.DataFrame, conv: pd.DataFrame, ns: str = "meta",
               key=meta_api.match_key, extra_known: set | None = None,
               um_help: str = "") -> None:
    """캠페인 -> 광고세트 -> 소재 3단 드릴다운.

    메타·카카오는 캠페인/세트/소재가 따로라 카카오페이(세트 -> 소재)보다 한 단 깊다.
    누른 자리를 session_state 에 담아 두고, 되돌아올 때 표 선택을 비운다.

    ns: 매체별 이름공간. 메타에서 캠페인을 눌러 둔 상태가 카카오 화면에 따라오면 안 된다.
    key: 소재명 -> 전환 매칭 키 (카카오는 꼬리표를 뗀다).
    """
    kc, ks, kv = f"{ns}_camp", f"{ns}_set", f"{ns}_ver"
    st.session_state.setdefault(kc, None)
    st.session_state.setdefault(ks, None)
    st.session_state.setdefault(kv, 0)
    camp, aset = st.session_state[kc], st.session_state[ks]

    def back(col, to_camp, to_set, label, btn_key):
        if col.button(label, key=f"{ns}_{btn_key}"):
            st.session_state[kc] = to_camp
            st.session_state[ks] = to_set
            st.session_state[kv] += 1
            st.rerun()

    def pick(table: pd.DataFrame, names: list[str], on_pick, tbl_key: str):
        ev = st.dataframe(table, width="stretch", hide_index=True, column_config=META_CONFIG,
                          on_select="rerun", selection_mode="single-row",
                          key=f"{ns}_{tbl_key}{st.session_state[kv]}")
        rows = list(getattr(getattr(ev, "selection", None), "rows", []) or [])
        if rows and rows[0] < len(names):
            on_pick(names[rows[0]])
            st.rerun()

    # 3단: 소재
    if camp and aset:
        c1, c2 = st.columns([1, 5])
        back(c1, camp, None, "← 광고세트", "back2")
        view = g[(g["캠페인"] == camp) & (g["광고세트"] == aset)]
        v = meta_table.totals(view)
        c2.markdown(f"**{camp}** › **{aset}** — 소재 {len(view)}개 · 지출 {v['지출']:,.0f}원 · "
                    f"전환수 {int(v['전환수'])}건")
        st.dataframe(meta_rows(meta_table.roll_up(view, ["소재"]), "소재"),
                     width="stretch", hide_index=True, column_config=META_CONFIG)
        st.caption(METRIC_HELP)
        return

    # 2단: 광고세트
    if camp:
        c1, c2 = st.columns([1, 5])
        back(c1, None, None, "← 캠페인", "back1")
        view = g[g["캠페인"] == camp]
        v = meta_table.totals(view)
        c2.markdown(f"**{camp}** — 광고세트 {view['광고세트'].nunique()}개 · "
                    f"지출 {v['지출']:,.0f}원 · 전환수 {int(v['전환수'])}건")
        st.caption("광고세트를 클릭하면 그 세트의 소재로 들어갑니다.")
        items = meta_table.roll_up(view, ["광고세트"])
        pick(meta_rows(items, "광고세트"), [n for n, _ in items],
             lambda n: st.session_state.__setitem__(ks, n), "sets")
        st.caption(METRIC_HELP)
        return

    # 1단: 캠페인
    st.caption("캠페인을 클릭하면 광고세트 → 소재로 들어갑니다. 지출이 있는 캠페인만 나옵니다.")
    items = meta_table.roll_up(g, ["캠페인"])
    pick(meta_rows(items, "캠페인"), [n for n, _ in items],
         lambda n: st.session_state.__setitem__(kc, n), "camps")
    st.caption(METRIC_HELP)

    um = meta_table.unmatched(g, conv, key=key, extra_known=extra_known)
    if len(um):
        with st.expander(f"광고 소재와 매칭되지 않은 전환 {len(um)}건"):
            st.caption(um_help or "소재명(utm_content)이 광고의 소재명과 다릅니다. "
                                  "이름을 바꿨거나 삭제된 소재입니다.")
            st.dataframe(um[["날짜", "utm_campaign", "utm_content", "구분"]],
                         width="stretch", hide_index=True)


# ================================================================ 화면
def kakaopay_view(dates: list[str]) -> None:
    """카카오페이 - 광고 시트 + 전환 시트. 탭 네 개."""
    dmin, dmax = min(dates), max(dates)
    today = today_kst()

    mode = st.radio("조회 모드", ["당일", "일별", "기간"], horizontal=True, index=0)
    if mode == "당일":
        d0 = d1 = today
    elif mode == "일별":
        d0 = d1 = dt.date.fromisoformat(st.selectbox("날짜", dates, index=0))
    else:
        lo, hi = dt.date.fromisoformat(dmin), dt.date.fromisoformat(dmax)
        rng = st.date_input("기간", (lo, hi), min_value=lo, max_value=max(hi, today))
        d0, d1 = (rng if isinstance(rng, tuple) and len(rng) == 2 else (lo, hi))

    ad, db = sheet_guard(load_ad, d0, d1), sheet_guard(load_db, d0, d1)
    if ad.empty:
        st.warning(f"{d0} ~ {d1} 구간에 광고 데이터가 없습니다. (보유: {dmin} ~ {dmax})")
        st.stop()

    with st.sidebar:
        st.header("보정")
        st.caption("전환수 직접 지정 — 한 줄에 `소재명 건수` (시트 집계보다 우선)")
        override = parse_pairs(st.text_area("전환수지정", height=80, label_visibility="collapsed",
                                            placeholder="채무조정_ad6 12"))
        # 기본은 아무것도 숨기지 않는다. '테스트' 자동 제외를 기본으로 두던 때,
        # 이름에 그 말이 든 운영 세트(논타겟 테스트 필요 세트 등)가 통째로 빠져
        # 전환 64건과 지출 171만원이 화면에서 사라졌다.
        숨김 = st.checkbox("이름에 '테스트' 가 든 세트 빼기", value=False,
                         help="운영 세트 이름에도 '테스트' 가 들어갈 수 있어 기본은 전부 보여 줍니다.")
        groups = sorted(ad["광고그룹"].dropna().unique().tolist())
        if 숨김:
            groups = [x for x in groups if "테스트" not in x]
        picked = st.multiselect("광고 세트", groups, default=groups)
        st.divider()
        st.caption(f"광고 데이터 보유: {dmin} ~ {dmax} ({len(dates)}일)")

    ad = ad[ad["광고그룹"].isin(picked)]
    g = build_creative_table(ad, db, db_override=override,
                             exclude_groups=("테스트",) if 숨김 else ())
    if g.empty:
        st.warning("선택한 조건에 해당하는 소재가 없습니다.")
        st.stop()
    s = summarize(g)
    um = unmatched_db(g, db)

    c = st.columns(5)
    c[0].metric("지출", money(s["지출"]))
    c[1].metric("총 전환수", f"{s['총전환수']}건")
    c[2].metric("전환단가", money(s["전환단가"]))
    c[3].metric("접수", f"{s['접수']}건")
    c[4].metric("미팅", f"{s['미팅']}건")
    st.caption(f"{d0}" + (f" ~ {d1}" if d1 != d0 else "") +
               f" · 세트 {g['광고그룹'].nunique()}개 · 소재 {len(g)}개" +
               (f" · ⚠ 소재와 매칭 안 된 전환 {len(um)}건" if len(um) else "") +
               (" · 이 기간에 들어온 전환 없음" if db.empty else ""))

    tabs = st.tabs(["소재별", "세트별", "일별 추이", "매칭 안 된 전환"])

    with tabs[0]:
        st.dataframe(creative_table(g), width="stretch", hide_index=True,
                     column_config=TABLE_CONFIG)
        st.caption(METRIC_HELP)

    with tabs[1]:
        drilldown(g)

    with tabs[2]:
        if d0 == d1:
            st.info("기간 모드에서 이틀 이상 선택하면 일별 추이가 나옵니다.")
        else:
            st.dataframe(daily_table(ad, db, override,
                                     ("테스트",) if 숨김 else ()),
                         width="stretch", hide_index=True, column_config=TABLE_CONFIG)
            st.caption("맨 아래 **합계** 는 기간 전체를 합친 값입니다. "
                       "사이드바의 전환수 직접 지정은 날짜마다 그대로 적용됩니다.")

    with tabs[3]:
        if um.empty:
            st.success("모든 전환이 광고 소재와 매칭되었습니다.")
        else:
            st.warning(f"{len(um)}건이 현재 소재 목록과 매칭되지 않았습니다. "
                       "utm_content 오타이거나, 삭제된 소재 또는 선택하지 않은 세트의 전환일 수 있습니다.")
            st.dataframe(um[["날짜", "utm_campaign", "utm_content", "접수상태", "승인상태", "구분"]],
                         width="stretch", hide_index=True)


# API 로 직접 가져오는 매체들. 모두 캠페인 -> 세트 -> 소재 3단이고 지표 열이 같다.
#   ns          session_state 이름공간 (메타에서 눌러 둔 캠페인이 카카오에 따라오면 안 된다)
#   매칭키      소재명 -> 전환 매칭 키. 카카오는 `_메인` 같은 꼬리표를 떼야 붙는다.
API_CHANNELS = {
    "메타":       {"ns": "meta",   "kind": "meta"},
    "카카오 메인": {"ns": "kkmain", "kind": "kakao"},
    "카카오 서브": {"ns": "kksub",  "kind": "kakao"},
}

KAKAO_UM_HELP = (
    "**이 계정의 전환 중** 지출 조회 범위에 없는 소재로 들어온 것입니다. 다른 카카오 계정의 "
    "전환은 이미 걸러져 여기 나오지 않습니다. 대개 그 기간에 지출이 없던 소재이거나, "
    "꺼진 캠페인의 소재입니다 — 위 **꺼진 캠페인까지 확인** 을 켜면 집계에 들어옵니다.")


def api_view(label: str) -> None:
    """메타 / 카카오 메인 / 카카오 서브 - API + 전환 시트. 캠페인 → 광고세트 → 소재 3단."""
    spec = API_CHANNELS[label]
    ns, kind = spec["ns"], spec["kind"]
    today = today_kst()

    mode = st.radio("조회 모드", ["당일", "일별", "기간"], horizontal=True, index=0,
                    key=f"{ns}_mode")
    if mode == "당일":
        d0 = d1 = today
    elif mode == "일별":
        d0 = d1 = st.date_input("날짜", value=today, max_value=today, key=f"{ns}_day")
    else:
        rng = st.date_input("기간", (today - dt.timedelta(days=13), today),
                            max_value=today, key=f"{ns}_range")
        d0, d1 = (rng if isinstance(rng, tuple) and len(rng) == 2
                  else (today - dt.timedelta(days=13), today))

    scan_all = False
    if kind == "kakao":
        scan_all = st.checkbox(
            "꺼진 캠페인까지 확인 (느림)", value=False, key=f"{ns}_scan",
            help="카카오는 소재 하나당 리포트를 한 번씩 불러야 해서 느립니다. 기본은 "
                 "켜져 있는 캠페인만 봅니다. 지난 날짜에 이미 끝난 캠페인의 지출까지 "
                 "보려면 켜 주세요 (계정에 따라 10분 이상 걸릴 수 있습니다).")

    slot = slot_key(10)                  # 지출과 전환을 같은 시점 기준으로 맞춘다
    try:
        if kind == "meta":
            with st.spinner("메타에서 불러오는 중…"):
                ads = load_meta_ads(d0, d1, slot)
            conv, key = load_meta_conv(d0, d1), meta_api.match_key
            extra_known = None
        else:
            accts = kakao_api.accounts(conf("kakao_accounts", {}))
            account = accts.get(label)
            if not account:
                st.error(f"{label} 의 광고계정 ID 를 찾을 수 없습니다.")
                return
            with st.spinner("카카오모먼트에서 불러오는 중… "
                            "(소재 하나씩 조회해야 해서 시간이 걸립니다)"):
                ads, 누락 = load_kakao_ads(account, d0, d1, slot, scan_all)
            if 누락:
                줄 = [f"- {m['광고세트']}: 세트 {m['세트지출']:,.0f}원 / "
                     f"소재 합계 {m['소재합계']:,.0f}원 (차이 {m['누락']:,.0f}원)"
                     for m in 누락[:5]]
                st.warning("세트 지출이 소재 합계보다 큽니다. 삭제된 소재의 지출일 수 "
                           "있습니다:\n\n" + "\n".join(줄))
            전체전환 = load_kakao_conv(d0, d1)
            conv, extra_known = kakao_conv_for(account, accts, 전체전환)
            key = kakao_api.match_key
            st.caption(f"카카오 전환 {len(전체전환)}건 중 **이 계정 몫 {len(conv)}건** "
                       f"(계정은 소재명으로 가릅니다)")
    except (meta_api.MetaError, kakao_api.KakaoError) as exc:
        st.error(str(exc))
        return
    except Exception as exc:
        st.error(f"{label} 데이터를 가져오지 못했습니다: {exc}")
        return

    if ads.empty:
        st.info(f"{d0}" + (f" ~ {d1}" if d1 != d0 else "") +
                f" 구간에 지출이 있는 {label} 광고가 없습니다."
                + ("" if scan_all or kind != "kakao"
                   else " (켜져 있는 캠페인만 확인했습니다. 위 체크박스로 꺼진 캠페인까지 볼 수 있습니다.)"))
        return

    # 꼬리표를 뗀 뒤 서로 다른 소재가 한 키로 합쳐지면 전환이 엉뚱한 곳에 붙을 수 있다.
    if kind == "kakao":
        bad = kakao_api.key_collisions(ads["소재"].unique())
        if bad:
            줄 = [f"- {' / '.join(v)}" for v in list(bad.values())[:5]]
            st.warning("소재명 꼬리표를 떼면 겹치는 이름이 있습니다. "
                       "전환이 한쪽으로 몰릴 수 있습니다:\n\n" + "\n".join(줄))

    g = meta_table.build(ads, conv, key=key)
    v = meta_table.totals(g)
    c = st.columns(5)
    c[0].metric("지출", money(v["지출"]))
    c[1].metric("총 전환수", f"{int(v['전환수'])}건")
    c[2].metric("전환단가", money(round(v["지출"] / v["전환수"]) if v["전환수"] else None))
    c[3].metric("접수", f"{int(v['접수'])}건")
    c[4].metric("미팅", f"{int(v['미팅'])}건")
    st.caption(f"{d0}" + (f" ~ {d1}" if d1 != d0 else "") +
               f" · 캠페인 {g['캠페인'].nunique()}개 · 광고세트 {g['광고세트'].nunique()}개 · "
               f"소재 {len(g)}개  |  지출 기준 **{slot}** (10분 정각) · "
               f"전환 기준 **{slot_key(CONV_SLOT_MIN)}** ({CONV_SLOT_MIN}분). "
               "위 **새로고침** 을 누르면 곧바로 다시 불러옵니다."
               + ("" if kind != "kakao" else
                  ("  |  꺼진 캠페인까지 확인했습니다." if scan_all
                   else "  |  **켜져 있는 캠페인만** 확인했습니다 (위 체크박스로 전체 확인).")
                  ))
    meta_panel(g, conv, ns=ns, key=key, extra_known=extra_known,
               um_help=KAKAO_UM_HELP if kind == "kakao" else "")


def main() -> None:
    require_setup()
    gate()
    st.title("리턴찬스 광고 대시보드")

    c1, c2 = st.columns([1, 4])
    if c1.button("새로고침", type="primary",
                 help="구글 시트와 메타 API 를 지금 다시 읽습니다"):
        st.cache_data.clear()
        st.rerun()
    today_df = sheet_guard(load_ad, today_kst(), today_kst())
    c2.caption(
        (f"카카오페이 오늘({today_kst()}) 데이터: **{len(today_df)}개 소재 · "
         f"지출 {today_df['소진비용'].sum():,.0f}원**" if len(today_df)
         else "카카오페이 오늘 데이터가 아직 없습니다.")
        + " · 매 10분 정각에 데이터가 업데이트됩니다.")

    # 매체를 맨 위에서 고른다. 카카오페이(시트)와 메타(API)는 데이터 출처·집계 단위가
    # 달라서, 한 탭 줄에 섞으면 소재별/세트별이 어느 매체 것인지 헷갈린다.
    channel = st.segmented_control("매체", ["카카오페이", *API_CHANNELS, "세트 순위"],
                                   default="카카오페이", key="channel") or "카카오페이"

    if channel == "세트 순위":            # 전 매체 라이브 세트를 예상승인단가 순으로 (set_ranking/)
        from set_ranking.view import render
        render()
        return
    if channel in API_CHANNELS:
        api_view(channel)
        return

    dates = available_dates()
    with st.expander("데이터 넣기", expanded=not dates):
        panel_upload()
    if not dates:
        st.info("아직 광고 데이터가 없습니다. 위 **데이터 넣기** 에서 광고센터 다운로드 파일을 올려 주세요.")
        st.stop()
    kakaopay_view(dates)


if __name__ == "__main__":
    main()
