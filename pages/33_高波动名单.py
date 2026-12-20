"""高波动名单：月末一年波动排进大公司前 20% → 建议半仓。

名单、门槛、百分位、建议全在后端 high_vol_list.py 算，这页只负责展示。
"""

import pandas as pd
import streamlit as st

from api_client import fetch_high_vol

st.set_page_config(page_title="高波动名单", layout="wide", page_icon="🌪️")

BOOK_NAMES = {"real": "实盘账本", "report": "周报账本"}
with st.sidebar:
    book = st.radio("账本", list(BOOK_NAMES), format_func=BOOK_NAMES.get)
    if st.button("🔄 强制刷新"):
        fetch_high_vol(book, refresh=True)
        st.rerun()

st.title("🌪️ 高波动名单 · 持仓风控")
st.caption(
    "每个月末，过去一年股价波动排进大公司（市值 ≥ 100 亿美元）前 20% 的票进名单，建议降到半仓、多出来的换 SPY；"
    "跌回去就恢复满仓。1999–2023 年回测：中途进过名单的票，照常拿满 3 年后腰斩 13.5%（2015 年后起步），"
    "减半仓降到 7.1%；平均收益基本不变。**按月末状态操作**，「最新」一列只是预览。"
    "研究见 `research/2026-12-20-中道波动/`。"
)

d = fetch_high_vol(book)
if not d.get("success"):
    st.error(f"取数失败：{d.get('error')}")
    st.stop()


def pct(v) -> str:
    return "" if v is None or pd.isna(v) else f"{v * 100:.1f}%"


def yes(v) -> str:
    return "" if v is None or pd.isna(v) else ("✅ 在" if v else "—")


def bn(v) -> str:
    return "" if v is None or pd.isna(v) else f"${v / 1000:,.1f}B"


def months(v) -> str:
    return "" if v is None or pd.isna(v) else str(int(v))


def red_rows(flags: pd.Series):
    def _style(row):
        bg = "background-color: rgba(231, 76, 60, 0.18)" if flags.loc[row.name] == True else ""
        return [bg] * len(row)
    return _style


c1, c2, c3, c4 = st.columns(4)
c1.metric("月末日期", d["as_of_month_end"])
c2.metric("门槛（一年波动）", pct(d["threshold"]))
c3.metric("名单票数", f"{d['n_flagged']} / {d['pool_size']}")
c4.metric("数据截至", d["latest_date"])

st.subheader("我的持仓")
holdings = d.get("holdings") or []
if not holdings:
    st.info("这个账本当前没有持仓")
else:
    h = pd.DataFrame(holdings)
    na = h["status"] == "not_applicable"
    hv = pd.DataFrame({
        "代码": h["ticker"],
        "仓位": h["sleeve"],
        "权重": h["weight"].map(pct),
        "一年波动": h["vol"].map(pct),
        "排名百分位": h["pct"].map(pct),
        "月末在名单": h["flag"].map(yes),
        "最新预览": h["flag_latest"].map(yes),
        "连续月数": h["months_on"].map(months),
        "建议": h["action"].where(~na, h["reason"]),
    })
    st.dataframe(hv.style.apply(red_rows(h["flag"]), axis=1), hide_index=True, width="stretch")

rows = pd.DataFrame(d.get("rows") or [])
if rows.empty:
    st.warning("接口没返回大公司名单")
    st.stop()


def brief(tickers: list[str]) -> pd.DataFrame:
    sub = rows[rows["ticker"].isin(tickers)]
    return pd.DataFrame({
        "代码": sub["ticker"],
        "名称": sub["name"],
        "行业": sub["sector"],
        "一年波动": sub["vol"].map(pct),
    })


st.subheader("本月变动")
l, r = st.columns(2)
with l:
    st.markdown(f"**本月新进**（{len(d.get('entered') or [])}）")
    st.dataframe(brief(d.get("entered") or []), hide_index=True, width="stretch")
with r:
    st.markdown(f"**本月出名单**（{len(d.get('exited') or [])}）")
    st.dataframe(brief(d.get("exited") or []), hide_index=True, width="stretch")

st.subheader("全名单")
f1, f2, f3 = st.columns([1, 2, 1])
q = f1.text_input("查代码").strip().upper()
sectors = f2.multiselect("行业", sorted(rows["sector"].dropna().unique()))
show_all = f3.checkbox("显示全部大公司", value=False)

view = rows if show_all else rows[rows["flag"] == True]
if q:
    view = view[view["ticker"].str.upper().str.contains(q, regex=False)]
if sectors:
    view = view[view["sector"].isin(sectors)]
view = view.sort_values("vol", ascending=False)

st.caption(f"{len(view)} 只")
table = pd.DataFrame({
    "代码": view["ticker"],
    "名称": view["name"],
    "行业": view["sector"],
    "市值": view["mcap"].map(bn),
    "一年波动": view["vol"].map(pct),
    "百分位": view["pct"].map(pct),
    "月末在名单": view["flag"].map(yes),
    "最新预览": view["flag_latest"].map(yes),
    "连续月数": view["months_on"].map(months),
    "进名单月末": view["entered"].fillna(""),
})
st.dataframe(table.style.apply(red_rows(view["flag"]), axis=1), hide_index=True, width="stretch")
