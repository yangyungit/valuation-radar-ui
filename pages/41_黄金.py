"""黄金：金价 1968 年起 vs 美元指数 / 通胀 / 利率。

所有数字由后端 /api/v1/macro/gold 算好（阶段涨跌幅、36 月相关、实际利率），页面只画图和格式化。
央行购金来自 /api/v1/macro/cb_gold（IMF 各国官方黄金储备，1950 起）。
"""

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from api_client import fetch_cb_gold, fetch_gold_macro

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

# ── 8d2 央行购金 ──
st.subheader("央行购金")
cb = fetch_cb_gold()
if not cb.get("success"):
    st.warning(f"央行购金数据拉取失败：{cb.get('error')}")
else:
    cl = cb["latest"]
    cb_cards = [
        ("全球官方持有", f"{cl['world']:,.0f} 吨", f"IMF 统计，截至 {cl['month']}，不含 BIS"),
        (f"{cl['ytd_year']} 年至今净买", f"{cl['ytd']:+,.0f} 吨", f"上一年全年 {cl['prev_year']:+,.0f} 吨"),
        ("近 12 个月净买", f"{cl['net_12m']:+,.0f} 吨", "最近几个月部分国家未报，会被低估"),
    ]
    wg = cb.get("wgc")
    if wg:
        wq = wg["last_quarter"]
        cb_cards.append((f"含未公开估算 {wq[:4]} 年至今", f"{wg['annual']['net'][-1]:+,.0f} 吨",
                         f"世界黄金协会估算，截至 {wq}，含没向 IMF 报的买盘；上一年全年 {wg['annual']['net'][-2]:+,.0f} 吨"))
    for col, (label, value, tip) in zip(st.columns(len(cb_cards)), cb_cards):
        col.metric(label, value, help=tip)

    ca = cb["annual"]
    a_x = [pd.Timestamp(f"{y}-07-01") for y in ca["years"]]
    fig_a = make_subplots(specs=[[{"secondary_y": True}]])
    bar_w = 300 * 86400000
    fig_a.add_trace(go.Bar(x=a_x, y=ca["net"], name="央行年度净买卖（吨，公开报告）", width=bar_w,
                           marker_color=["#2e8b57" if v >= 0 else "#c0392b" for v in ca["net"]],
                           customdata=ca["years"], hovertemplate="%{customdata} 公开报告：%{y:+,.0f} 吨<extra></extra>"),
                    secondary_y=False)
    if wg:
        imf = dict(zip(ca["years"], ca["net"]))
        rows_w = [(y, w, imf[y]) for y, w in zip(wg["annual"]["years"], wg["annual"]["net"]) if y in imf]
        up = [r for r in rows_w if r[1] > r[2]]
        down = [r for r in rows_w if r[1] <= r[2]]
        fig_a.add_trace(go.Bar(x=[pd.Timestamp(f"{y}-07-01") for y, _, _ in up], y=[w - i for _, w, i in up],
                               base=[i for _, _, i in up], width=bar_w, marker_color="#e69138",
                               name="未公开部分（世界黄金协会估算）", customdata=[[y, w] for y, w, _ in up],
                               hovertemplate="%{customdata[0]} 未公开：%{y:+,.0f} 吨，合计 %{customdata[1]:,.0f} 吨<extra></extra>"),
                        secondary_y=False)
        fig_a.add_trace(go.Scatter(x=[pd.Timestamp(f"{y}-07-01") for y, _, _ in down], y=[w for _, w, _ in down],
                                   mode="markers", name="协会估算低于公开报告的年份",
                                   marker=dict(symbol="line-ew", size=16, line=dict(color="#e69138", width=3)),
                                   customdata=[y for y, _, _ in down],
                                   hovertemplate="%{customdata} 协会估算合计：%{y:,.0f} 吨<extra></extra>"),
                        secondary_y=False)
    fig_a.add_trace(go.Scatter(x=m.index, y=m["gold"], name="金价（右轴，对数）",
                               line=dict(color=GOLD_COLOR, width=1.5)), secondary_y=True)
    fig_a.update_yaxes(title_text="吨", secondary_y=False)
    fig_a.update_yaxes(type="log", title_text="美元/盎司", showgrid=False, secondary_y=True)
    fig_a.update_xaxes(tickformat="%Y")
    fig_a.update_layout(height=420, hovermode="x unified", legend=dict(orientation="h", y=-0.12), barmode="overlay",
                        margin=dict(t=30, b=10))
    st.plotly_chart(fig_a, use_container_width=True)
    st.caption(f"1951 起每年官方黄金持有量变化，绿色净买、红色净卖；{ca['years'][-1]} 年只到 {cl['month']}。"
               "1967-68 伦敦黄金总库为守 35 美元大量抛金，之后到 2008 年大体以卖为主（1999 起有欧洲央行售金协议），"
               "2009 年起转为净买。叠在绿柱上的橙色是世界黄金协会估算的没向 IMF 报的买盘（2010 起），绿加橙是协会估算的总买入，"
               "2022 年起每年多出 500-800 吨。橙色短横线是协会估算比公开报告还少的年份（2015、2017、2020），"
               "两边记账时间不同：IMF 按报上来的月份算，中国 2015 年一次补报 604 吨全记在当年，协会按估计的实际买入时间算。")

    cm = pd.DataFrame(cb["monthly"], index=pd.to_datetime(cb["monthly"]["months"])).loc["2000-01-01":]
    fig_m = go.Figure()
    fig_m.add_trace(go.Bar(x=cm.index, y=cm["net"], name="月度净买卖（吨）",
                           marker_color=["#bbbbbb" if p else ("#2e8b57" if v >= 0 else "#c0392b")
                                         for v, p in zip(cm["net"], cm["partial"])]))
    fig_m.add_trace(go.Scatter(x=cm.index, y=cm["net_12m"], name="滚动 12 个月合计（吨）", yaxis="y2",
                               line=dict(color="royalblue", width=1.5)))
    y2_vals = list(cm["net_12m"].dropna())
    if wg:
        wqd = wg["quarterly"]
        fig_m.add_trace(go.Scatter(x=pd.to_datetime(wqd["dates"]), y=wqd["net_4q"], name="含未公开估算，滚动 4 季合计（吨）",
                                   yaxis="y2", customdata=wqd["quarters"], line=dict(color="#e69138", width=2),
                                   hovertemplate="%{customdata}：%{y:+,.0f} 吨<extra></extra>"))
        y2_vals += [v for v in wqd["net_4q"] if v is not None]
    for t, text in [("2009-04-01", "中国一次性补报 454 吨"), ("2015-06-01", "中国一次性补报 604 吨")]:
        fig_m.add_annotation(x=pd.Timestamp(t), y=cm["net"].get(pd.Timestamp(t)), text=text,
                             showarrow=True, arrowhead=0, ax=60, ay=-10, font=dict(size=10))
    lo, hi = min(cm["net"].min(), 0) * 1.15, cm["net"].max() * 1.15
    k = max(max(y2_vals) / hi, min(y2_vals) / lo if lo < 0 else 0) * 1.05
    fig_m.update_layout(height=380, hovermode="x unified", legend=dict(orientation="h", y=-0.15),
                        margin=dict(t=30, b=10), xaxis=dict(tickformat="%Y"),
                        yaxis=dict(title="月度（吨）", range=[lo, hi]),
                        yaxis2=dict(title="12 个月合计（吨）", overlaying="y", side="right", showgrid=False,
                                    range=[lo * k, hi * k]))
    st.plotly_chart(fig_m, use_container_width=True)
    st.caption("2000 起逐月，更早看上面的年度图。灰色柱是报数国家明显少于平时的月份，后续补报会改。"
               "橙线是世界黄金协会含未公开买盘的估算（季度，2010 起），和蓝线的差就是没报的部分。")

    mv = cb["movers"]
    rows_mv = mv["buyers"] + [x for x in mv["sellers"] if x["chg"] < 0]
    rows_mv = sorted(rows_mv, key=lambda x: x["chg"])
    fig_mv = go.Figure(go.Bar(
        x=[x["chg"] for x in rows_mv], y=[x["name"] for x in rows_mv], orientation="h",
        marker_color=["#2e8b57" if x["chg"] >= 0 else "#c0392b" for x in rows_mv],
        customdata=[[x["holding"], x["last"]] for x in rows_mv],
        hovertemplate="%{y}：%{x:+,.0f} 吨<br>现持有 %{customdata[0]:,.0f} 吨（%{customdata[1]}）<extra></extra>",
    ))
    fig_mv.update_layout(height=520, margin=dict(t=30, b=10), xaxis_title="吨",
                         title=dict(text=f"{mv['since']} 末以来各国增减持（俄罗斯储备被冻结后）", font=dict(size=14)))
    st.plotly_chart(fig_mv, use_container_width=True)
    st.caption("只算各国向 IMF 公开报告的数字。世界黄金协会估算的央行需求还含大量未公开买盘"
               "（2026 Q3 估算 321 吨，公开报告的只有 120 吨），所以这里看得了方向和历史，看不了总量。"
               "俄罗斯 2025-11 后不再向 IMF 报数，之后的售金不在图里。")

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
