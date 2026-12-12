"""币圈流动性：美联储净流动性 vs BTC。

净流动性 = 美联储总资产(WALCL) − 财政部一般账户(WTREGEN) − 隔夜逆回购(RRPONTSYD)。
和 pages/1_宏观定调.py 的流动性图同一个公式、同一批 FRED 序列，区别是这页把对手方
从 SPY 换成加密资产，并且强制把滚动相关性画出来——净流动性和 BTC 的吻合度分时期
差别极大（2020-21 高度同步，2022 缩表后水平值反向），只看双轴图会看出假信号。
"""

import os
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests as _requests
import streamlit as st
from plotly.subplots import make_subplots

from api_client import fetch_close_series, fetch_fomc_odds, fetch_inflation_rates

st.set_page_config(page_title="币圈流动性", layout="wide", page_icon="💧")

# WALCL / WTREGEN 单位是百万美元，除 1000 换成十亿；RRPONTSYD 本身就是十亿。
FRED_SERIES = ("WALCL", "WTREGEN", "RRPONTSYD")

BENCHMARKS = {
    "BTC-USD": "比特币",
    "ETH-USD": "以太坊",
    "COIN": "Coinbase",
    "MSTR": "MicroStrategy",
    "SPY": "标普500",
    "QQQ": "纳指100",
}


def _get_fred_key() -> str:
    key = os.environ.get("FRED_API_KEY", "")
    if not key:
        try:
            key = st.secrets.get("FRED_API_KEY", "")
        except Exception:
            pass
    return key or ""


def _fetch_fred_series(series_id: str, start_date, api_key: str) -> pd.Series:
    url = "https://api.stlouisfed.org/fred/series/observations"
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "observation_start": start_date.strftime("%Y-%m-%d"),
    }
    for attempt in range(3):
        try:
            r = _requests.get(url, params=params, timeout=30)
            r.raise_for_status()
            break
        except _requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    dates, values = [], []
    for obs in r.json().get("observations", []):
        # FRED 缺失值是 "."，两个字段都解析成功才 append，否则索引和值会错位。
        try:
            d = pd.Timestamp(obs["date"])
            v = float(obs["value"])
        except (ValueError, KeyError):
            continue
        dates.append(d)
        values.append(v)
    return pd.Series(values, index=pd.DatetimeIndex(dates), name=series_id)


@st.cache_data(ttl=3600 * 4, show_spinner=False)
def load_net_liquidity(years: int, api_key: str) -> tuple:
    """返回 (日频 DataFrame[fed/tga/rrp/net]，各序列最后更新日期 dict)。

    Fed 资产和 TGA 是周三频，RRP 是日频。统一 reindex 到日历日再 ffill，所以两次
    周报之间净流动性只跟着 RRP 动。
    """
    start = datetime.now() - timedelta(days=int(365.25 * years) + 30)
    raw, errs = {}, []
    for sid in FRED_SERIES:
        try:
            s = _fetch_fred_series(sid, start, api_key)
        except Exception as e:
            errs.append(f"{sid}: {str(e).replace(api_key, '***')[:200]}")
            continue
        if s.empty:
            errs.append(f"{sid}: 返回空")
        else:
            raw[sid] = s
    # 抛异常而不是返回空表：st.cache_data 不缓存异常，一次网络抖动不会把页面卡死 4 小时
    if errs:
        raise RuntimeError("；".join(errs))

    asof = {sid: raw[sid].index.max() for sid in raw}
    idx = pd.date_range(max(s.index.min() for s in raw.values()),
                        max(s.index.max() for s in raw.values()), freq="D")
    df = pd.DataFrame(index=idx)
    df["fed"] = raw["WALCL"].reindex(idx).ffill() / 1000.0
    df["tga"] = raw["WTREGEN"].reindex(idx).ffill() / 1000.0
    df["rrp"] = raw["RRPONTSYD"].reindex(idx).ffill()
    df["net"] = df["fed"] - df["tga"] - df["rrp"]
    return df.dropna(), asof


@st.cache_data(ttl=3600 * 4, show_spinner=False)
def load_repo_stress(years: int, api_key: str) -> pd.DataFrame:
    """日频 DataFrame[spread_bp/srf]：SOFR − 准备金利率（bp），美联储隔夜回购用量（十亿美元）。

    准备金利率 2021-07-29 起从 IOER 改名 IORB，两段拼起来；SRF 没人用的日子 FRED 记 0。
    """
    start = datetime.now() - timedelta(days=int(365.25 * years) + 30)
    sofr = _fetch_fred_series("SOFR", start, api_key)
    iorb = _fetch_fred_series("IORB", start, api_key)
    if start < datetime(2021, 7, 29):
        iorb = pd.concat([_fetch_fred_series("IOER", start, api_key)[:"2021-07-28"], iorb])
    srf = _fetch_fred_series("RPONTTLD", start, api_key)
    if sofr.empty or iorb.empty or srf.empty:
        raise RuntimeError("SOFR / IORB / RPONTTLD 有返回空")
    iorb = iorb.reindex(iorb.index.union(sofr.index)).ffill().reindex(sofr.index)
    df = pd.DataFrame({"spread_bp": (sofr - iorb) * 100, "srf": srf.reindex(sofr.index).fillna(0.0)})
    return df.dropna()


with st.sidebar:
    st.header("🛠️ 维护")
    if st.button("🔄 清除本页缓存"):
        load_net_liquidity.clear()
        load_repo_stress.clear()
        fetch_close_series.clear()
        fetch_fomc_odds.clear()
        st.rerun()
    st.markdown("---")
    _k = _get_fred_key()
    if _k:
        st.success(f"FRED Key 已就位（...{_k[-4:]}）")
    else:
        st.error("未检测到 FRED_API_KEY")

st.title("💧 币圈流动性")
st.caption("净流动性 = 美联储总资产 − 财政部账户(TGA) − 隔夜逆回购(RRP)。"
           "市场上真正能买风险资产的钱。")

api_key = _get_fred_key()
if not api_key:
    st.error("拿不到 FRED_API_KEY。放进环境变量，或写进 `.streamlit/secrets.toml`。")
    st.stop()

c1, c2, c3, c4 = st.columns([1.4, 1, 1.3, 1.3])
with c1:
    labels = [f"{t}  |  {cn}" for t, cn in BENCHMARKS.items()]
    picked = st.selectbox("对比标的", labels)
    ticker = picked.split("  |  ")[0].strip()
with c2:
    years = st.selectbox("回看年数", [2, 3, 5, 10], index=3)
with c3:
    chg_win = st.slider("变化窗口（周）", 4, 26, 13,
                        help="算「净流动性变化」和「价格涨幅」用的回看周数。水平值容易被共同趋势带偏，变化率才是有信号的口径。")
with c4:
    roll_win = st.slider("滚动相关窗口（周）", 26, 156, 52, step=13,
                         help="下方相关性曲线的样本长度。52 周 = 一年。")

try:
    with st.spinner("拉 FRED 数据…"):
        liq, asof = load_net_liquidity(years, api_key)
except Exception as e:
    st.error(f"FRED 没拉全，刷新重试：{e}")
    st.stop()
if liq.empty:
    st.error("FRED 三个序列没有重叠日期。")
    st.stop()

px = fetch_close_series(ticker, years)
if px.empty:
    st.error(f"拿不到 {ticker} 的价格。")
    st.stop()
if (pd.Timestamp.now() - px.index.max()).days > 4:
    st.warning(f"{ticker} 联网更新失败，用本地数据，截至 {px.index.max():%Y-%m-%d}。")

df = liq.join(px.rename("price"), how="inner").dropna()
df = df[df.index >= df.index.max() - pd.Timedelta(days=int(365.25 * years))]
if len(df) < 120:
    st.error("重叠数据不足，换个更长的回看年数。")
    st.stop()

last = df.iloc[-1]
net_t = last["net"] / 1000.0
prev = df["net"].asof(df.index[-1] - pd.Timedelta(weeks=chg_win))
delta_b = last["net"] - prev if pd.notna(prev) else np.nan

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("净流动性", f"{net_t:.2f} 万亿",
          f"{delta_b:+,.0f}B / {chg_win}周" if pd.notna(delta_b) else None)
m2.metric("美联储总资产", f"{last['fed'] / 1000.0:.2f} 万亿",
          help=f"WALCL，最新 {asof['WALCL'].date()}")
m3.metric("财政部账户 TGA", f"{last['tga']:,.0f}B",
          help=f"WTREGEN，最新 {asof['WTREGEN'].date()}。TGA 涨 = 财政部从市场抽钱")
m4.metric("隔夜逆回购 RRP", f"{last['rrp']:,.0f}B",
          help=f"RRPONTSYD，最新 {asof['RRPONTSYD'].date()}。RRP 涨 = 钱趴在美联储不出来")
m5.metric(f"{BENCHMARKS[ticker]}", f"{last['price']:,.0f}",
          f"{df['price'].iloc[-1] / df['price'].asof(df.index[-1] - pd.Timedelta(weeks=chg_win)) - 1:+.1%} / {chg_win}周")

if last["rrp"] < 50:
    st.info(f"RRP 已经基本归零（{last['rrp']:,.1f}B，2022 年峰值超过 2.5 万亿）。"
            "第三项现在没有信息量，公式实际退化成「美联储总资产 − TGA」。")

# ---- 周频重采样：FRED 本来就是周报，日频算相关性等于在放大 ffill 的噪音 ----
w = df.resample("W-FRI").last().dropna()
net_chg = w["net"].diff(chg_win)
px_chg = w["price"].pct_change(chg_win, fill_method=None)
roll_corr = net_chg.rolling(roll_win).corr(px_chg)

corr_level = w["net"].corr(np.log(w["price"]))
corr_chg = net_chg.corr(px_chg)

fig = make_subplots(
    rows=2, cols=1, shared_xaxes=True, row_heights=[0.68, 0.32],
    vertical_spacing=0.05,
    specs=[[{"secondary_y": True}], [{"secondary_y": False}]],
)
x = df.index.to_pydatetime()
fig.add_trace(go.Scatter(x=x, y=df["net"] / 1000.0, name="净流动性（左轴，万亿）",
                         fill="tozeroy", line=dict(color="#2ecc71", width=1.6),
                         fillcolor="rgba(46,204,113,0.14)"),
              row=1, col=1, secondary_y=False)
fig.add_trace(go.Scatter(x=x, y=df["price"], name=f"{BENCHMARKS[ticker]}（右轴，对数）",
                         line=dict(color="#f5a623", width=2)),
              row=1, col=1, secondary_y=True)

xw = w.index.to_pydatetime()
fig.add_trace(go.Scatter(x=xw, y=roll_corr, name=f"{roll_win}周滚动相关",
                         line=dict(color="#4da3ff", width=2)), row=2, col=1)
fig.add_hline(y=0, line=dict(color="#666", width=1, dash="dot"), row=2, col=1)
fig.add_hrect(y0=0.5, y1=1.0, fillcolor="rgba(46,204,113,0.10)", line_width=0, row=2, col=1)
fig.add_hrect(y0=-1.0, y1=-0.5, fillcolor="rgba(231,76,60,0.10)", line_width=0, row=2, col=1)

fig.update_layout(
    height=720, plot_bgcolor="#111", paper_bgcolor="#111",
    font=dict(color="#ddd", size=13),
    legend=dict(orientation="h", y=1.05, x=0),
    margin=dict(l=60, r=60, t=40, b=40), hovermode="x unified",
)
fig.update_yaxes(title_text="净流动性（万亿美元）", gridcolor="#222",
                 row=1, col=1, secondary_y=False)
fig.update_yaxes(title_text=f"{BENCHMARKS[ticker]} 价格", type="log",
                 showgrid=False, row=1, col=1, secondary_y=True)
fig.update_yaxes(title_text="相关系数", range=[-1.05, 1.05], gridcolor="#222", row=2, col=1)
fig.update_xaxes(gridcolor="#222", row=1, col=1)
fig.update_xaxes(gridcolor="#222", row=2, col=1)
st.plotly_chart(fig, width="stretch")

k1, k2 = st.columns(2)
k1.metric(f"水平值相关（净流动性 vs log 价格，近 {years} 年）", f"{corr_level:+.2f}",
          help="两条线一起长期向上就会很高，多半是共同趋势造成的假象，别当信号用。")
k2.metric(f"变化率相关（{chg_win} 周环比）", f"{corr_chg:+.2f}",
          help="去掉趋势后的真实同步程度。这个才是判断「流动性驱动」是否成立的口径。")

st.markdown("---")
st.subheader("美元指数 DXY")
dxy = fetch_close_series("DX-Y.NYB", years + 1)
if dxy.empty:
    st.warning("拿不到美元指数（DX-Y.NYB）。")
else:
    dxy_ma = dxy.rolling(200).mean()
    dxy = dxy[dxy.index >= df.index.min()]
    dxy_ma = dxy_ma.reindex(dxy.index)
    dxy_w = dxy.resample("W-FRI").last()
    dxy_chg = dxy_w.pct_change(chg_win, fill_method=None)
    dxy_corr = dxy_chg.corr(px_chg.reindex(dxy_chg.index))

    d1, d2, d3 = st.columns(3)
    d1.metric("美元指数", f"{dxy.iloc[-1]:.2f}",
              f"{dxy_chg.iloc[-1]:+.1%} / {chg_win}周" if pd.notna(dxy_chg.iloc[-1]) else None,
              help=f"ICE 美元指数，最新 {dxy.index[-1].date()}。涨 = 美元变强")
    d2.metric("距 200 日均线", f"{dxy.iloc[-1] / dxy_ma.iloc[-1] - 1:+.1%}",
              help="在均线上方 = 美元处于强势趋势")
    d3.metric(f"DXY 与{BENCHMARKS[ticker]}变化率相关（{chg_win}周）", f"{dxy_corr:+.2f}",
              help="负数 = 美元走强时该标的通常走弱")

    fig3 = make_subplots(specs=[[{"secondary_y": True}]])
    xd = dxy.index.to_pydatetime()
    fig3.add_trace(go.Scatter(x=xd, y=dxy, name="美元指数（左轴）",
                              line=dict(color="#1abc9c", width=2)), secondary_y=False)
    fig3.add_trace(go.Scatter(x=xd, y=dxy_ma, name="200 日均线",
                              line=dict(color="#888", width=1.2, dash="dash")), secondary_y=False)
    fig3.add_trace(go.Scatter(x=x, y=df["price"], name=f"{BENCHMARKS[ticker]}（右轴，对数）",
                              line=dict(color="#f5a623", width=1.4), opacity=0.6), secondary_y=True)
    fig3.update_layout(
        height=380, plot_bgcolor="#111", paper_bgcolor="#111",
        font=dict(color="#ddd", size=13),
        legend=dict(orientation="h", y=1.12, x=0),
        margin=dict(l=60, r=60, t=30, b=40), hovermode="x unified",
    )
    fig3.update_yaxes(title_text="DXY", gridcolor="#222", secondary_y=False)
    fig3.update_yaxes(title_text=f"{BENCHMARKS[ticker]} 价格", type="log",
                      showgrid=False, secondary_y=True)
    fig3.update_xaxes(gridcolor="#222")
    st.plotly_chart(fig3, width="stretch")

st.markdown("---")
st.subheader("三个分项谁在推动")
fig2 = make_subplots(specs=[[{"secondary_y": True}]])
fig2.add_trace(go.Scatter(x=x, y=df["fed"] / 1000.0, name="美联储总资产（左轴，万亿）",
                          line=dict(color="#9b59b6", width=2)), secondary_y=False)
fig2.add_trace(go.Scatter(x=x, y=df["tga"], name="TGA（右轴，十亿）",
                          line=dict(color="#e74c3c", width=1.8)), secondary_y=True)
fig2.add_trace(go.Scatter(x=x, y=df["rrp"], name="RRP（右轴，十亿）",
                          line=dict(color="#3498db", width=1.8)), secondary_y=True)
fig2.update_layout(
    height=380, plot_bgcolor="#111", paper_bgcolor="#111",
    font=dict(color="#ddd", size=13),
    legend=dict(orientation="h", y=1.12, x=0),
    margin=dict(l=60, r=60, t=30, b=40), hovermode="x unified",
)
fig2.update_yaxes(title_text="万亿美元", gridcolor="#222", secondary_y=False)
fig2.update_yaxes(title_text="十亿美元", showgrid=False, secondary_y=True)
fig2.update_xaxes(gridcolor="#222")
st.plotly_chart(fig2, width="stretch")

st.markdown("---")
st.subheader("资金面松紧：SOFR − 准备金利率 / SRF 用量")
try:
    rs = load_repo_stress(years, api_key)
except Exception as e:
    st.warning(f"资金面数据没拉到：{str(e).replace(api_key, '***')[:200]}")
    rs = pd.DataFrame()
if not rs.empty:
    rs = rs[rs.index >= rs.index.max() - pd.Timedelta(days=int(365.25 * years))]
    last_rs = rs.iloc[-1]
    recent = rs.iloc[-60:]
    srf_30 = rs.loc[rs.index > rs.index.max() - pd.Timedelta(days=30), "srf"]
    r1, r2, r3 = st.columns(3)
    r1.metric("SOFR − 准备金利率", f"{last_rs['spread_bp']:+.0f}bp",
              help=f"最新 {rs.index[-1].date()}。> 0 = 市场借隔夜钱比美联储给准备金的利率还贵")
    r2.metric("近 60 个交易日利差 > 0", f"{(recent['spread_bp'] > 0).sum()} 天",
              help="月末冒头是常态；不在月末也持续为正，才说明准备金真的偏紧")
    r3.metric("SRF 近 30 天最大单日", f"{srf_30.max():,.1f}B",
              help=f"RPONTTLD，最新一天 {last_rs['srf']:,.1f}B。拿国债找美联储借一晚，利率是政策区间上限")

    fig4 = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.62, 0.38],
                         vertical_spacing=0.06)
    xr = rs.index.to_pydatetime()
    fig4.add_trace(go.Scatter(x=xr, y=rs["spread_bp"], name="SOFR − 准备金利率（bp）",
                              line=dict(color="#e67e22", width=1.4)), row=1, col=1)
    fig4.add_hline(y=0, line=dict(color="#666", width=1, dash="dot"), row=1, col=1)
    fig4.add_trace(go.Bar(x=xr, y=rs["srf"], name="SRF 用量（十亿美元）",
                          marker_color="#e74c3c"), row=2, col=1)
    fig4.update_layout(
        height=520, plot_bgcolor="#111", paper_bgcolor="#111",
        font=dict(color="#ddd", size=13),
        legend=dict(orientation="h", y=1.08, x=0),
        margin=dict(l=60, r=60, t=30, b=40), hovermode="x unified", bargap=0,
    )
    fig4.update_yaxes(title_text="bp", range=[-25, 40], gridcolor="#222", row=1, col=1)
    fig4.update_yaxes(title_text="十亿美元", gridcolor="#222", row=2, col=1)
    fig4.update_xaxes(gridcolor="#222")
    st.plotly_chart(fig4, width="stretch")
    st.caption("准备金不够时银行抢隔夜现金，利差转正，再贵到政策区间上限就有人去借 SRF。"
               "这种情况持续下去，美联储为了守住利率区间只能买短债往体系里补钱（2019-09 回购危机后就是这样），"
               "所以它是净流动性见底的先行信号。只看全市场缺不缺现金，看不到单家银行的风险："
               "2023-03 硅谷银行倒闭时两条线都没动。纵轴截在 40bp，2019-09 那次冲到 315bp，悬停看数值。")


def _render_inflation_rates(years: int) -> None:
    """通胀 / 利率图。数据在后端 /api/v1/macro/inflation_rates（FRED），窗口跟随页面「回看年数」。"""
    d = fetch_inflation_rates()
    if not d.get("success"):
        st.error(f"后端没返回通胀利率数据：{d.get('error')}")
        return
    lt = d["latest"]
    st.caption(f"FRED · CPI 同比截至 {lt['cpi_month']}（近三月年化截至 {lt['core_3m_month']}）· "
               f"PCE 截至 {lt['pce_month']} · 基金利率 {lt['fed_date']} · 2 年期 {lt['dgs2_date']} · "
               f"WTI {lt['wti_date']}")

    def _frame(block: dict) -> pd.DataFrame:
        f = pd.DataFrame(block)
        f.index = pd.to_datetime(f.pop("dates"))
        return f.astype(float)

    start = pd.Timestamp.today() - pd.DateOffset(years=years)
    cpi = _frame(d["cpi"]).loc[start:]
    dy = _frame(d["daily"]).loc[start:]
    layout = dict(
        height=420, xaxis_tickformat="%Y-%m", legend=dict(orientation="h", y=1.12, x=0),
        margin=dict(l=60, r=60, t=70, b=40), hovermode="x unified",
        plot_bgcolor="#111", paper_bgcolor="#111", font=dict(color="#ddd", size=13),
    )

    f1 = make_subplots(specs=[[{"secondary_y": True}]])
    for col, name, color in (("headline", "整体 CPI", "#e74c3c"), ("core", "核心 CPI", "#3498db"),
                             ("core_pce", "核心 PCE", "#2ecc71")):
        s = cpi[col].dropna()
        f1.add_trace(go.Scatter(x=s.index, y=s, name=name, line=dict(color=color, width=2)),
                     secondary_y=False)
    s = cpi["core_3m"].dropna()
    f1.add_trace(go.Scatter(x=s.index, y=s, name="核心 CPI 近三月年化",
                            line=dict(color="#3498db", width=1.2, dash="dash"), opacity=0.7),
                 secondary_y=False)
    f1.add_hline(y=2, line=dict(color="#666", dash="dot"), secondary_y=False)
    s = dy["wti"].dropna()
    f1.add_trace(go.Scatter(x=s.index, y=s, name="WTI", line=dict(color="#999", width=1.2), opacity=0.6),
                 secondary_y=True)
    f1.update_yaxes(title_text="同比 %", gridcolor="#222", secondary_y=False)
    f1.update_yaxes(title_text="美元/桶", secondary_y=True, showgrid=False)
    f1.update_xaxes(gridcolor="#222")
    f1.update_layout(
        title=f"通胀　整体 CPI {lt['headline']:.2f}% · 核心 CPI {lt['core']:.2f}% · "
              f"核心 PCE {lt['core_pce']:.2f}% · 核心 CPI 近三月年化 {lt['core_3m']:.2f}%（{lt['core_3m_month'][5:]} 月）"
              f" · WTI {lt['wti']:.0f}", **layout)
    st.plotly_chart(f1, width="stretch")
    st.caption("核心 = 去掉食品和能源；整体和核心差得多，说明是油价在推。美联储 2% 目标按 PCE 定（虚线），"
               "CPI 早两周公布，用来提前看。同比是一年的平均，近三月年化看的是最近的涨速。"
               "2025-10 停摆没发 CPI，2026-10 的同比和 2026-01 的近三月年化算不出来，图上留空。")

    f2 = go.Figure()
    s = dy["fed_upper"].dropna()
    f2.add_trace(go.Scatter(x=s.index, y=s, name="联邦基金利率上限",
                            line=dict(color="#ddd", width=2, shape="hv")))
    s = dy["dgs2"].dropna()
    f2.add_trace(go.Scatter(x=s.index, y=s, name="2 年期美债", line=dict(color="#f39c12", width=2)))
    s = dy["real"].dropna()
    f2.add_trace(go.Scatter(x=s.index, y=s, name="实际利率（上限 − 核心 PCE）",
                            line=dict(color="#2ecc71", width=1.5, dash="dash")))
    s = cpi["core_pce"].dropna()
    f2.add_trace(go.Scatter(x=s.index, y=s, name="核心 PCE 同比", line=dict(color="#e74c3c", width=1.5)))
    f2.add_hline(y=0, line=dict(color="#666", dash="dot"))
    f2.update_yaxes(title_text="%", gridcolor="#222")
    f2.update_xaxes(gridcolor="#222")
    f2.update_layout(title=f"利率　基金上限 {lt['fed_upper']:.2f}% · 2 年期 {lt['dgs2']:.2f}% · "
                           f"实际 {lt['real']:.2f}% · 核心 PCE {lt['core_pce']:.2f}%", **layout)
    st.plotly_chart(f2, width="stretch")
    st.caption("2 年期在基金利率上方，市场在押继续加息。实际利率越高，对经济的刹车越重；低于 0 等于没踩刹车。"
               "白线和红线的差就是绿虚线。")


def _render_fomc_odds() -> None:
    """议息概率。数据在后端 /api/v1/macro/fomc_odds（联邦基金期货 + Kalshi）。"""
    d = fetch_fomc_odds()
    if not d.get("success"):
        fetch_fomc_odds.clear()
        st.error(f"后端没返回议息概率：{d.get('error')}")
        return
    lt, ms = d["latest"], d["meetings"]
    st.caption(f"当前目标区间 {lt['range']}% · 有效联邦基金利率 {lt['effr']:.2f}%（{lt['effr_date']}）· "
               f"期货收盘 {lt['futures_date']} · Kalshi 取于 {lt['kalshi_time']}")

    def _fmt_cum(p):
        if not p:
            return "—"
        return " · ".join(f"{k}bp {v:.0f}%" for k, v in sorted(p.items(), key=lambda kv: -kv[1]))

    nxt = ms[0]
    k0 = nxt["kalshi"] or {}
    top = max(nxt["cum_probs"].items(), key=lambda kv: kv[1]) if nxt["cum_probs"] else None
    c1, c2, c3 = st.columns(3)
    c1.metric("下次议息", nxt["date"])
    c2.metric("期货口径", f"{top[0]}bp {top[1]:.1f}%" if top else "—",
              help="联邦基金期货按 CME FedWatch 的算法换算，和 FedWatch 页面同口径")
    c3.metric("Kalshi 口径", f"加 25 {k0.get('加 25', 0):.1f}%",
              help=" · ".join(f"{k} {v:.1f}%" for k, v in k0.items()))

    rows = []
    for m in ms:
        k = m["kalshi"] or {}
        rows.append({
            "议息日": m["date"],
            "期货隐含会后利率 %": m["implied_rate"],
            "本次预期变动 bp": m["change_bp"],
            "累计变动（期货）": _fmt_cum(m["cum_probs"]),
            **{f"Kalshi {lab}": k.get(lab) for lab in ("降 50+", "降 25", "不动", "加 25", "加 50+")},
        })
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption("两个口径不完全一样：期货只能算出预期利率，再按离哪两个 25bp 档近线性分概率；"
               "Kalshi 是直接押每次会议结果，能看到加 50bp 这种尾部。"
               "累计变动是相对当前有效联邦基金利率。半年以后的期货成交稀，远端数字只当方向参考。")

    layout = dict(height=380, plot_bgcolor="#111", paper_bgcolor="#111", font=dict(color="#ddd", size=13),
                  legend=dict(orientation="h", y=1.12, x=0), margin=dict(l=60, r=60, t=60, b=40),
                  hovermode="x unified")
    hist = d.get("history") or {}
    fh = hist.get("futures")
    if fh and fh["dates"]:
        f = go.Figure()
        for (m, ys), color in zip(fh["series"].items(), ("#f5a623", "#e74c3c", "#9b59b6")):
            f.add_trace(go.Scatter(x=fh["dates"], y=ys, name=f"{m} 会后", line=dict(color=color, width=2)))
        for bp, txt in ((0, "现在"), (25, "+1 次"), (50, "+2 次"), (75, "+3 次")):
            f.add_hline(y=bp, line=dict(color="#555", width=1, dash="dot"),
                        annotation_text=txt, annotation_position="right")
        f.update_yaxes(title_text="比现在高多少 bp", gridcolor="#222", zeroline=False)
        f.update_xaxes(gridcolor="#222")
        f.update_layout(title="期货：市场预期的会后利率走势", **layout)
        st.plotly_chart(f, width="stretch")
        st.caption(f"纵轴是期货隐含的会后利率减去现在的有效联邦基金利率 {lt['effr']:.2f}%。"
                   "线在 25 和 50 之间的位置就是概率：比如 41 = 加两次 64%、加一次 36%。"
                   f"会前利率按 {fh['base']}算。")
    else:
        st.warning("期货走势没算出来，看后端日志。")

    kh = hist.get("kalshi") or []
    if kh:
        colors = {"降 50+": "#1f6f43", "降 25": "#2ecc71", "不动": "#bbb", "加 25": "#f5a623", "加 50+": "#e74c3c"}
        for tab, k in zip(st.tabs([f"Kalshi · {k['date']} 议息" for k in kh]), kh):
            with tab:
                f = go.Figure()
                for lab, color in colors.items():
                    f.add_trace(go.Scatter(x=k["dates"], y=k[lab], name=lab, line=dict(color=color, width=2)))
                f.update_yaxes(title_text="概率 %", range=[0, 100], gridcolor="#222")
                f.update_xaxes(gridcolor="#222")
                f.update_layout(title=f"Kalshi：{k['date']} 议息各结果的概率走势", **layout)
                st.plotly_chart(f, width="stretch")
        st.caption("每天收盘时的买卖价中点，五个结果加起来归一到 100%。某一档当天没报价也没成交就沿用前一天。")


st.markdown("---")
st.subheader("通胀与利率")
_render_inflation_rates(years)

st.markdown("---")
st.subheader("议息概率")
_render_fomc_odds()

with st.expander("这页怎么读 / 数据口径"):
    st.markdown(f"""
**公式**：净流动性 = 美联储总资产 − 财政部账户 − 隔夜逆回购。
美联储印的钱有两个去处会被"锁住"——躺在财政部账户里（TGA），或者被货币基金塞回美联储吃利息（RRP）。
减掉这两块，剩下的才是能追风险资产的钱。

**FRED 序列**（对应 TradingView 的 USCBBS / WDTGCAL / RRPONTSYD）

| 项 | FRED 代码 | 频率 | 原始单位 |
|---|---|---|---|
| 美联储总资产 | `WALCL` | 周三 | 百万美元 |
| 财政部账户 | `WTREGEN` | 周三 | 百万美元 |
| 隔夜逆回购 | `RRPONTSYD` | 每日 | 十亿美元 |

前两项是周报，日频曲线是往后填平的；两次周报之间只有 RRP 在动。

**资金面那一节**：`SOFR`（隔夜回购利率，每日，%）减 `IORB`（准备金利率，2021-07-28 前叫 `IOER`）；
SRF 用量是 `RPONTTLD`（美联储隔夜回购操作总额，每日，十亿美元，2021-07 前是临时回购操作）。

**别把水平值相关当信号**：2020-21 放水期净流动性和 BTC 一起往上冲，水平值相关性能到 +0.7 以上，
但那是两条趋势线的巧合。2022 缩表开始后，同样口径变成负相关（BTC 涨、净流动性跌）。
所以主图下面强制放了滚动相关，看清楚当下到底还同不同步。

**当前口径下**：近 {years} 年水平值相关 {corr_level:+.2f}，{chg_win} 周变化率相关 {corr_chg:+.2f}。

**缓存**：FRED 数据缓存 4 小时，价格缓存 4 小时。左侧可手动清。
""")
