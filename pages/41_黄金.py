"""黄金：金价 1968 年起 vs 美元指数 / 通胀 / 利率。

所有数字由后端 /api/v1/macro/gold 算好（阶段涨跌幅、36 月相关、实际利率），页面只画图和格式化。
"""

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from api_client import fetch_gold_macro

st.set_page_config(page_title="黄金", layout="wide", page_icon="🥇")

with st.sidebar:
    if st.button("🔄 清除本页缓存"):
        st.cache_data.clear()
        st.rerun()

st.title("🥇 黄金")
st.caption("金价的大行情看美元有没有受伤：美元脱钩、通胀稀释、印钞贬值、储备被冻结。")

d = fetch_gold_macro()
if not d.get("success"):
    st.error(f"黄金数据拉取失败：{d.get('error')}")
    st.stop()

raw = d["monthly"]
m = pd.DataFrame({k: v for k, v in raw.items() if k != "dates"}, index=pd.to_datetime(raw["dates"])).astype(float)
latest = d["latest"]
episodes = d["episodes"]
crises = d["crises"]

GOLD_COLOR = "#b8860b"


def month_start(s: str) -> pd.Timestamp:
    return pd.Timestamp(f"{s}-01")


def pct(v) -> str:
    return "—" if v is None or pd.isna(v) else f"{v * 100:+.0f}%"


def add_bands(fig, rows, label_row=1):
    for ep in episodes:
        bull = ep["kind"] == "bull"
        for r in rows:
            kwargs = dict(
                x0=month_start(ep["start"]),
                x1=month_start(ep["end"]),
                fillcolor="gold" if bull else "gray",
                opacity=0.22 if bull else 0.12,
                line_width=0,
                row=r,
                col=1,
            )
            if r == label_row:
                kwargs.update(annotation_text=ep["label"], annotation_position="top left", annotation_font_size=10)
            fig.add_vrect(**kwargs)


def bull_only(fig, rows):
    for ep in episodes:
        if ep["kind"] != "bull":
            continue
        for r in rows:
            fig.add_vrect(
                x0=month_start(ep["start"]), x1=month_start(ep["end"]),
                fillcolor="gold", opacity=0.22, line_width=0, row=r, col=1,
            )


# ── 8a 指标卡 ──
cards = [
    ("金价", f"${latest['gold']:,.0f}", None, f"数据日期 {latest['gold_date']}"),
    ("距高点", f"{latest['drawdown'] * 100:.1f}%", None,
     f"高点 ${latest['gold_peak']:,.0f}（{latest['gold_peak_date']}）"),
    ("DXY", f"{latest['dxy']:.2f}", f"{latest['dxy_chg_60d'] * 100:+.1f}%（60 日）",
     f"数据日期 {latest['dxy_date']}"),
    ("10Y TIPS", f"{latest['tips10']:.2f}%", None, f"数据日期 {latest['tips10_date']}"),
    ("36 月相关", f"{latest['corr36']:+.2f}", None, "金价与 DXY 月度对数涨跌的 36 个月滚动相关"),
]
for col, (label, value, delta, tip) in zip(st.columns(5), cards):
    col.metric(label, value, delta=delta, help=tip)

# ── 8b 图一：金价 vs DXY ──
st.subheader("金价 vs 美元指数（DXY）")
flip_dxy = st.toggle("DXY 倒置", value=False)
dxy_label = "DXY（倒置）" if flip_dxy else "DXY"
fig1 = make_subplots(
    rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3],
    specs=[[{"secondary_y": True}], [{}]], vertical_spacing=0.04,
)
fig1.add_trace(go.Scatter(x=m.index, y=m["gold"], name="金价（月均，对数轴）",
                          line=dict(color=GOLD_COLOR, width=2)), row=1, col=1, secondary_y=False)
fig1.add_trace(go.Scatter(x=m.index, y=m["dxy"], name=dxy_label,
                          line=dict(color="seagreen", width=1.5)), row=1, col=1, secondary_y=True)

crisis_x, crisis_y, crisis_text = [], [], []
for c in crises:
    t = month_start(c["start"])
    v = m["dxy"].get(t)
    if v is None or pd.isna(v):
        continue
    crisis_x.append(t)
    crisis_y.append(float(v))
    crisis_text.append(c["label"])
fig1.add_trace(go.Scatter(x=crisis_x, y=crisis_y, mode="markers+text", text=crisis_text,
                          textposition="top center", textfont=dict(size=10, color="red"),
                          marker=dict(color="red", size=9), name="只伤经济的危机"),
               row=1, col=1, secondary_y=True)

fig1.add_trace(go.Scatter(x=m.index, y=m["corr36"], name="36 月相关",
                          line=dict(color="purple", width=1.5)), row=2, col=1)
fig1.add_hline(y=0, line_dash="dot", line_color="gray", row=2, col=1)
add_bands(fig1, rows=[1, 2])

fig1.update_yaxes(type="log", title_text="金价（美元/盎司）", row=1, col=1, secondary_y=False)
fig1.update_yaxes(title_text=dxy_label, autorange="reversed" if flip_dxy else True,
                  row=1, col=1, secondary_y=True)
fig1.update_yaxes(title_text="36 月相关", row=2, col=1)
fig1.update_xaxes(tickformat="%Y")
fig1.update_layout(height=650, hovermode="x unified", legend=dict(orientation="h", y=-0.08),
                   margin=dict(t=30, b=10))
st.plotly_chart(fig1, use_container_width=True)
st.caption(("绿线倒置，越往上美元越弱。" if flip_dxy else "绿线是 DXY，越往上美元越强。")
           + "黄色是牛市，灰色是熊市，红点是只伤经济的危机。")

# ── 8c 图二：金价 vs 通胀利率 ──
st.subheader("金价 vs 通胀与利率")
show_spx = st.toggle("叠加标普 500（SPY）", value=True) and "spx" in m
fig2 = make_subplots(rows=4, cols=1, shared_xaxes=True, row_heights=[0.4, 0.2, 0.2, 0.2],
                     specs=[[{"secondary_y": True}], [{}], [{}], [{}]], vertical_spacing=0.03)
fig2.add_trace(go.Scatter(x=m.index, y=m["gold"], name="金价（对数轴）",
                          line=dict(color=GOLD_COLOR, width=2)), row=1, col=1)
if show_spx:
    fig2.add_trace(go.Scatter(x=m.index, y=m["spx"], name="标普 500（右轴，对数）",
                              line=dict(color="lightgray", width=1.5)), row=1, col=1, secondary_y=True)
    fig2.update_yaxes(type="log", title_text="标普 500", showgrid=False, row=1, col=1, secondary_y=True)
fig2.add_trace(go.Scatter(x=m.index, y=m["cpi_yoy"], name="CPI 同比（%）",
                          line=dict(color="crimson", width=1.5)), row=2, col=1)
fig2.add_trace(go.Scatter(x=m.index, y=m["fed_funds"], name="联邦基金利率（%）",
                          line=dict(color="royalblue", width=1.5)), row=3, col=1)
fig2.add_trace(go.Scatter(x=m.index, y=m["gs10"], name="10 年美债（%）",
                          line=dict(color="royalblue", width=1.5, dash="dash")), row=3, col=1)
fig2.add_trace(go.Scatter(x=m.index, y=m["real_short"], name="短端实际利率（基金利率 − CPI 同比）",
                          line=dict(color="purple", width=1.5)), row=4, col=1)
fig2.add_trace(go.Scatter(x=m.index, y=m["tips10"], name="10Y TIPS 收益率",
                          line=dict(color="darkorange", width=1.5)), row=4, col=1)
fig2.add_hline(y=0, line_dash="dot", line_color="gray", row=4, col=1)
bull_only(fig2, rows=[1, 2, 3, 4])

fig2.update_yaxes(type="log", title_text="美元/盎司", row=1, col=1, secondary_y=False)
fig2.update_yaxes(title_text="CPI 同比 %", row=2, col=1)
fig2.update_yaxes(title_text="利率 %", row=3, col=1)
fig2.update_yaxes(title_text="实际利率 %", row=4, col=1)
fig2.update_xaxes(tickformat="%Y")
fig2.update_layout(height=800, hovermode="x unified", legend=dict(orientation="h", y=-0.06),
                   margin=dict(t=30, b=10))
st.plotly_chart(fig2, use_container_width=True)
st.caption("紫线往回看（基金利率 − 过去一年 CPI），橙线是市场往前看的实际利率。"
           + ("灰线是标普 500 指数月均（SPY 1993 才上市，跟踪的是同一个指数；不含分红）。" if show_spx else ""))

# ── 8d 图三：2003 起金价 vs 10Y TIPS ──
st.subheader("2003 起 金价 vs 10Y TIPS")
flip_tips = st.toggle("TIPS 倒置", value=False)
tips_suffix = "（倒置）" if flip_tips else ""
m3 = m.loc["2003-01-01":]
fig3 = make_subplots(specs=[[{"secondary_y": True}]])
fig3.add_trace(go.Scatter(x=m3.index, y=m3["gold"], name="金价（对数轴）",
                          line=dict(color=GOLD_COLOR, width=2)), secondary_y=False)
fig3.add_trace(go.Scatter(x=m3.index, y=m3["tips10"], name=f"10Y TIPS{tips_suffix}",
                          line=dict(color="darkorange", width=1.5)), secondary_y=True)
fig3.add_shape(type="line", x0=pd.Timestamp("2022-03-01"), x1=pd.Timestamp("2022-03-01"),
               y0=0, y1=1, yref="paper", line=dict(dash="dot", color="gray"))
fig3.add_annotation(x=pd.Timestamp("2022-03-01"), y=1, yref="paper", text="俄罗斯储备被冻结",
                    showarrow=False, xanchor="right", yanchor="top")
fig3.update_yaxes(type="log", title_text="金价（美元/盎司）", secondary_y=False)
fig3.update_yaxes(title_text=f"10Y TIPS %{tips_suffix}", autorange="reversed" if flip_tips else True,
                  secondary_y=True)
fig3.update_xaxes(tickformat="%Y")
fig3.update_layout(height=420, hovermode="x unified", legend=dict(orientation="h", y=-0.12),
                   margin=dict(t=30, b=10))
st.plotly_chart(fig3, use_container_width=True)
st.caption(("2022 前两线同步" if flip_tips else "2022 前两线反向")
           + "；之后实际利率升到 2% 以上，金价反而翻倍。")

# ── 8e 两张表 ──
st.subheader("牛熊阶段")
ep_rows = []
for ep in episodes:
    ep_rows.append({
        "阶段": ep["label"],
        "区间": f"{ep['start']} → {ep['end']}",
        "金价": pct(ep["gold_chg"]),
        "DXY": pct(ep["dxy_chg"]),
        "标普 500": pct(ep.get("spx_chg")),
        "背景": ep["background"],
    })
st.dataframe(pd.DataFrame(ep_rows), hide_index=True, use_container_width=True)

st.subheader("只伤经济的危机")
cr_rows = []
for c in crises:
    cr_rows.append({
        "事件": c["label"],
        "区间": f"{c['start']} → {c['end']}",
        "金价": pct(c["gold_chg"]),
        "DXY": pct(c["dxy_chg"]),
        "标普 500": pct(c.get("spx_chg")),
    })
st.dataframe(pd.DataFrame(cr_rows), hide_index=True, use_container_width=True)
