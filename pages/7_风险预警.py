"""风险预警 · 流动性/风险偏好条带

把几个「风险偏好温度计」摆在同一条时间轴上，每个指标一条红/绿条带，
月线跌破自己的均线（月 MA）就标红，自己看哪些破位了。

- 标普 SPY 跌破月 MA10：大盘趋势总闸（月频，纯前端 yfinance）。
- 熊市闸门（SPY 日线 MA100）：与「科技龙头」页同源，橙=减半，依赖后端 API。
- GBDT 急跌/慢跌概率：后端 horsemen_daily_*，SPY 日线上标出触发日，SPX / NDX 双 tab，NDX 版用 QQQ，仅参考。
- 其余（BTC 月 MA10，HYG÷LQD、ARKK÷SPY、SMH÷SPY 月 MA24）：月频 MA 交叉，纯前端 yfinance。
- 涨跌线 vs SPY、高收益债利差 + DFF：日频，后端 ad_line / hy_spread 接口。
- 美股融资余额同比 vs SPY：月频，后端 margin_debt 接口（FINRA），固定从 1997 年画起。
"""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots
import yfinance as yf
from _yf_session import new_yf_session

st.set_page_config(page_title="风险预警", layout="wide")

st.title("⚠️ 风险预警 · 流动性 / 风险偏好条带")
st.caption(
    "从上到下：**标普 SPY 跌破月 MA10**（大盘趋势总闸）→ **熊市闸门（SPY 日线 MA100）**（后端减半信号）→ "
    "**风险偏好内部**（BTC 跌破自己月 MA10，HYG÷LQD、ARKK÷SPY、SMH÷SPY 跌破自己月 MA24 = 🔴）→ "
    "**防守腿池宽度**（page 8 带鱼池非科技，宽度 <40% 报警）。绿 = 安全，"
    "哪些破位了自己看，结合自己的判断操作。"
)

with st.expander("📖 每个指标是什么、公式怎么算（点开）", expanded=False):
    st.markdown(
        """
| 指标 | 含义 | 公式 | 破红条件 |
|---|---|---|---|
| **标普 SPY（月MA10）** | 大盘趋势总闸。SPY 月末收盘跌破自己 10 个月均线 = 大盘中期转弱、risk-off，最宏观的一道闸 | `SPY月末收盘` | `SPY < MA10(SPY)` |
| **BTC** | 加密资产是全市场风险偏好的最前沿，退潮先从这里开始 | `月末收盘价` | `BTC < MA10(BTC)` |
| **HYG÷LQD**（信用利差） | HYG=高收益垃圾债，LQD=投资级债。比值下行 = 垃圾债跑输投资级 = 信用利差走阔 = 钱在往安全资产躲。比 BTC 更纯净地反映风险偏好 | `HYG月末收盘 ÷ LQD月末收盘` | `比值 < MA24(比值)` |
| **ARKK÷SPY**（高 beta 科技 RS） | ARKK=高成长/高 beta 科技篮子。相对 SPY 的强度下行 = 高风险科技开始跑输大盘 = 资金撤离激进仓位 | `ARKK月末收盘 ÷ SPY月末收盘` | `比值 < MA24(比值)` |
| **SMH÷SPY**（半导体 RS） | SMH=半导体 ETF，全球周期与 AI 资本开支的领先指标。相对 SPY 走弱 = 半导体动能退潮 | `SMH月末收盘 ÷ SPY月末收盘` | `比值 < MA24(比值)` |
| **防守池宽度** | page 8（FCF%单仓）带鱼池非科技成员中，月末收盘在自身通道上方的占比。单票破线是噪声，全池同破 = 系统性下跌 | `收盘 > MA6×(1−0.25·σ12) 的成员数 ÷ 有效成员数` | `宽度 < 40%`（回到 ≥50% 才解除，滞回） |

**MA 交叉通用算法**：日线拉取 → resample 到月末收盘 → 算 N 个月滚动均线 `MA_N`。当月收盘（或比值）< MA_N → 该月标红；MA 未成形的头 N-1 个月记 ⚪（数据不足）。

**熊市闸门（SPY 日线 MA100）** 与「科技龙头」页同源，后端算：
- 🟠 **橙**：SPY 日收盘连续 5 个交易日 < MA100 → 减仓一半；连续 5 个交易日收回 MA100 上方才解除。
- 和最上面「SPY 月 MA10」的区别：这条是日线、反应快一个月左右；月 MA10 是慢闸。
"""
    )

_MA_WIN = 4  # 月 MA4（默认）


@st.cache_data(ttl=3600 * 4, show_spinner=False)
def _monthly_close(ticker: str, years: int = 15) -> pd.Series:
    """日线拉取后 resample 到月末收盘。失败返回空 Series。"""
    try:
        h = yf.Ticker(ticker, session=new_yf_session()).history(
            period=f"{years}y", auto_adjust=True,
        )
    except Exception:
        return pd.Series(dtype=float)
    if h is None or h.empty or "Close" not in h:
        return pd.Series(dtype=float)
    s = pd.to_numeric(h["Close"], errors="coerce").dropna()
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s.index = idx
    return s.resample("ME").last().dropna()


def _ratio(a: pd.Series, b: pd.Series) -> pd.Series:
    df = pd.concat([a, b], axis=1, sort=True).dropna()
    if df.empty:
        return pd.Series(dtype=float)
    return df.iloc[:, 0] / df.iloc[:, 1]


def _red_mask(s: pd.Series, direction: str, win: int = _MA_WIN) -> pd.Series:
    """月线 vs MA_win → 红布尔（float 1/0，MA 未成形的头 win-1 月为 NaN 不算）。"""
    s = s.dropna()
    if s.empty:
        return pd.Series(dtype=float)
    ma = s.rolling(win).mean()
    red = (s < ma) if direction == "below" else (s > ma)
    return red.astype(float).where(ma.notna())


def _segs(mask: pd.Series) -> list:
    """红布尔 Series → 连续红段 [(月首日, 月末日)]，矩形填满整月宽度。"""
    m = (mask == 1).fillna(False)
    if not bool(m.any()):
        return []
    flip = m.ne(m.shift()).cumsum()
    out = []
    for _gid, grp in m.groupby(flip):
        if bool(grp.iloc[0]):
            d0, d1 = grp.index[0], grp.index[-1]
            out.append((d0.replace(day=1), d1))
    return out


def _bool_segs(s: pd.Series) -> list:
    """日频布尔 Series → 连续 True 段 [(首日, 末日)]。"""
    _flip = s.ne(s.shift()).cumsum()
    return [
        (_grp.index[0], _grp.index[-1])
        for _gid, _grp in s.groupby(_flip)
        if bool(_grp.iloc[0])
    ]


def _build_ma_chart(name: str, s: pd.Series, win: int, x_lo, x_hi, key: str):
    """单指标月线 + MA 折线图，红段（跌破 MA）用背景色标出。"""
    s = s.dropna()
    if s.empty:
        return
    ma = s.rolling(win).mean()
    mask = _red_mask(s, "below", win)
    fig = go.Figure()
    for _s0, _s1 in _segs(mask):
        fig.add_vrect(x0=_s0, x1=_s1, fillcolor="rgba(231,76,60,0.18)", line_width=0, layer="below")
    fig.add_trace(go.Scatter(
        x=s.index, y=s.values, mode="lines", name=name,
        line=dict(color="#ddd", width=1.3),
    ))
    fig.add_trace(go.Scatter(
        x=ma.index, y=ma.values, mode="lines", name=f"MA{win}",
        line=dict(color="#f39c12", width=1.3, dash="dot"),
    ))
    fig.update_layout(
        height=220,
        margin=dict(l=50, r=20, t=30, b=28),
        plot_bgcolor="#1a1a1a", paper_bgcolor="#1a1a1a",
        font=dict(color="#ddd"),
        title=dict(text=f"{name} · 月线 & MA{win}", font=dict(size=13, color="#ddd")),
        legend=dict(orientation="h", y=1.18, x=0, font=dict(size=10)),
        xaxis=dict(
            showgrid=True, gridcolor="rgba(255,255,255,0.06)",
            range=[x_lo, x_hi], tickformat="%Y", dtick="M12",
            ticks="outside", tickfont=dict(size=10, color="#999"),
        ),
        yaxis=dict(
            showgrid=True, gridcolor="rgba(255,255,255,0.06)",
            tickfont=dict(size=10, color="#999"),
        ),
    )
    st.plotly_chart(fig, use_container_width=True, key=key)


def _build_ribbon(tracks: list, x_lo, x_hi, key: str):
    """多轨红/绿条带图。tracks=[(label, red_mask, desc)]，i=0 在最上。"""
    n = len(tracks)
    fig = go.Figure()
    for i, (_label, mask, _desc) in enumerate(tracks):
        _yb = n - 1 - i
        _y0, _y1 = _yb + 0.12, _yb + 0.88
        fig.add_shape(
            type="rect", xref="x", yref="y",
            x0=x_lo, x1=x_hi, y0=_y0, y1=_y1,
            fillcolor="rgba(46,204,113,0.12)", line_width=0, layer="below",
        )
        for _s0, _s1 in _segs(mask):
            fig.add_shape(
                type="rect", xref="x", yref="y",
                x0=_s0, x1=_s1, y0=_y0, y1=_y1,
                fillcolor="rgba(231,76,60,0.60)", line_width=0, layer="below",
            )
    fig.add_trace(go.Scatter(
        x=[x_lo, x_hi], y=[0, n], mode="markers",
        marker=dict(opacity=0), showlegend=False, hoverinfo="skip",
    ))
    fig.update_layout(
        height=60 + n * 48,
        margin=dict(l=110, r=20, t=10, b=28),
        plot_bgcolor="#1a1a1a", paper_bgcolor="#1a1a1a",
        font=dict(color="#ddd"), showlegend=False,
        xaxis=dict(
            showgrid=True, gridcolor="rgba(255,255,255,0.06)",
            range=[x_lo, x_hi], tickformat="%Y", dtick="M12",
            ticks="outside", tickfont=dict(size=11, color="#999"),
        ),
        yaxis=dict(
            range=[0, n], showgrid=False, zeroline=False,
            tickmode="array",
            tickvals=[n - 1 - i + 0.5 for i in range(n)],
            ticktext=[t[0] for t in tracks],
            tickfont=dict(size=12, color="#ddd"),
        ),
    )
    st.plotly_chart(fig, use_container_width=True, key=key)


with st.spinner("📊 拉取各指标月线..."):
    btc = _monthly_close("BTC-USD")
    hyg = _monthly_close("HYG")
    lqd = _monthly_close("LQD")
    arkk = _monthly_close("ARKK")
    smh = _monthly_close("SMH")
    spy = _monthly_close("SPY")

# (显示名, 月线 series, 方向, MA 窗口, 说明)。direction=below → 跌破 MA 红
INDICATORS = [
    ("标普SPY(MA10)", spy, "below", 10, "大盘趋势总闸"),
    ("BTC", btc, "below", 10, "加密风险偏好退潮"),
    ("HYG÷LQD", _ratio(hyg, lqd), "below", 24, "信用利差走阔"),
    ("ARKK÷SPY", _ratio(arkk, spy), "below", 24, "高 beta 科技跑输"),
    ("SMH÷SPY", _ratio(smh, spy), "below", 24, "半导体动能退潮"),
]

reds = {name: _red_mask(s, d, w) for name, s, d, w, _ in INDICATORS}
_avail = {name: (not r.empty) for name, r in reds.items()}
if not any(_avail.values()):
    st.error("⚠️ 所有指标月线都没拉到（yfinance 可能被限流），稍后点侧栏刷新重试。")
    st.stop()

_missing = [name for name, ok in _avail.items() if not ok]
if _missing:
    st.warning(f"⚠️ 以下指标未拉到，已跳过：{', '.join(_missing)}")

red_df = pd.DataFrame({name: reds[name] for name in reds if _avail[name]}).sort_index()

with st.sidebar:
    if st.button("🔄 强制刷新（清月线 + 后端缓存）"):
        from api_client import compute_macro_regime_api as _cmr, fetch_ad_line as _fad, \
            fetch_hy_spread as _fhy, fetch_margin_debt as _fmd

        _monthly_close.clear()
        _cmr.clear()
        _fmd.clear()
        _fad.clear()
        _fhy.clear()
        st.rerun()

_win = st.radio("时间跨度", ["5Y", "10Y", "全部"], index=1, horizontal=True, key="risk_win")
_x_hi = red_df.index.max()
if _win == "全部":
    _x_lo = red_df.index.min()
else:
    _x_lo = _x_hi - pd.DateOffset(years=int(_win[:-1]))
    _x_lo = max(_x_lo, red_df.index.min())

# ── 当前状态卡
_last = red_df.index[-1]
_cur_bits = []
for name, _, _, _, _ in INDICATORS:
    if not _avail[name]:
        continue
    v = reds[name].reindex(red_df.index).iloc[-1]
    dot = "🔴" if v == 1 else ("🟢" if v == 0 else "⚪")
    _cur_bits.append(f"{name} {dot}")
st.markdown(
    f"#### 当前（{_last.strftime('%Y-%m')}，当月未走完）　"
    "<span style='font-size:13px;color:#888;'>各指标破位状态：</span>",
    unsafe_allow_html=True,
)
st.caption("　".join(_cur_bits) + "　（🔴破位/退潮 · 🟢安全 · ⚪数据不足）")

# ── 第 1 条：标普 SPY 跌破月 MA10（大盘趋势总闸，最上面）
_spy_name = "标普SPY(MA10)"
if _avail[_spy_name]:
    st.markdown("#### 🅢 标普 SPY · 月 MA10 趋势闸")
    _build_ribbon(
        [(_spy_name, reds[_spy_name], "大盘趋势总闸")],
        _x_lo, _x_hi, key="risk_spy_ribbon",
    )

# ── 第 2 条：熊市闸门条带（与「科技龙头」页同源，后端 bear_gate_daily）
# 橙 = SPY 连续 5 日收盘 < MA100（连续 5 日收回才关）→ 减仓一半
_BG_QUIET = 100
_danger_half = None
_cal = None
_chain_regime = None
df_prices = None
try:
    from api_client import (
        get_global_data,
        compute_macro_regime_api,
    )

    with st.spinner("📊 加载熊市闸门（后端）..."):
        df_prices = get_global_data(["SPY", "QQQ"], years=10)
        _chain_regime = compute_macro_regime_api(z_window=750)

    if df_prices is not None and not df_prices.empty:
        _cal = pd.DatetimeIndex(df_prices.index).sort_values()
        _bg_raw = (_chain_regime or {}).get("bear_gate_daily", {}) or {}
        if _bg_raw:
            _bear_gate = (
                pd.Series(list(_bg_raw.values()), index=pd.to_datetime(list(_bg_raw.keys()), errors="coerce"))
                .dropna().sort_index().astype(bool)
                .reindex(_cal, method="ffill").fillna(False).astype(bool)
            )
        else:
            _bear_gate = None
        _danger_half = _bear_gate
except Exception:
    _danger_half = None
    _cal = None

if _danger_half is not None and _cal is not None and bool(_danger_half.any()):
    st.markdown(
        "#### ⚠️ 熊市闸门条带 "
        "<span style='font-size:13px; color:#888; font-weight:normal;'>"
        "(橙 = SPY 跌破 MA100，减仓一半；绿 = 满仓)</span>",
        unsafe_allow_html=True,
    )

    # 条带占上半部(y 0.42~1)，下半部留给逐段日期标注
    _BAND_Y0 = 0.42
    _rib = go.Figure()
    _rib.add_shape(
        type="rect", xref="x", yref="paper",
        x0=_cal[0], x1=_cal[-1], y0=_BAND_Y0, y1=1,
        fillcolor="rgba(46,204,113,0.10)", line_width=0, layer="below",
    )
    for _seg_list, _fill, _txt_color in [
        (_bool_segs(_danger_half), "rgba(230,126,34,0.55)", "#E67E22"),
    ]:
        for _s0, _s1 in _seg_list:
            _rib.add_shape(
                type="rect", xref="x", yref="paper",
                x0=_s0, x1=_s1, y0=_BAND_Y0, y1=1,
                fillcolor=_fill, line_width=0, layer="below",
            )
            _rib.add_annotation(
                x=_s0, y=_BAND_Y0 - 0.06, xref="x", yref="paper",
                text=_s0.strftime("%y/%m/%d"),
                showarrow=False, textangle=45,
                xanchor="right", yanchor="top",
                font=dict(size=9, color=_txt_color),
            )
            _rib.add_annotation(
                x=_s1, y=_BAND_Y0 - 0.06, xref="x", yref="paper",
                text=_s1.strftime("%y/%m/%d"),
                showarrow=False, textangle=45,
                xanchor="left", yanchor="top",
                font=dict(size=9, color=_txt_color),
            )
    _rib.add_trace(go.Scatter(
        x=[_cal[0], _cal[-1]], y=[0.5, 0.5], mode="markers",
        marker=dict(opacity=0), showlegend=False, hoverinfo="skip",
    ))
    _rib.update_layout(
        height=130,
        margin=dict(l=20, r=20, t=10, b=28),
        plot_bgcolor="#1a1a1a", paper_bgcolor="#1a1a1a",
        font=dict(color="#ddd"),
        showlegend=False,
        xaxis=dict(
            showgrid=True, gridcolor="rgba(255,255,255,0.06)",
            range=[_cal[0], _cal[-1]],
            tickformat="%Y", dtick="M12",
            showticklabels=True, ticks="outside",
            tickfont=dict(size=11, color="#999"),
        ),
        yaxis=dict(visible=False, range=[0, 1]),
    )
    st.plotly_chart(_rib, use_container_width=True, key="risk_danger_ribbon")

    if bool(_danger_half.iloc[-1]):
        _dz_status_txt = "<span style='color:#E67E22; font-weight:bold;'>减仓区（SPY &lt; MA100）</span>"
    else:
        _dz_status_txt = "<span style='color:#2ECC71; font-weight:bold;'>满仓</span>"
    _dz_half_1y = int(_danger_half.iloc[-252:].sum())
    st.caption(
        f"当前：{_dz_status_txt} · 近一年 橙(减半) {_dz_half_1y} 天 / "
        f"共 {min(len(_danger_half), 252)} 天 · 绿=满仓",
        unsafe_allow_html=True,
    )
    st.caption(
        "<span style='color:#E67E22;'>▼</span> 下方急跌概率图 SPY 线上的橙色下三角 = MA100："
        f"闸门连续 ≥ {_BG_QUIET} 个交易日全绿后，第一次变橙的那天。"
        "闸门的判定线是 SPY 自己的 100 日均线（每天在动），连续 5 天收盘在均线下方才变橙，"
        "连续 5 天收回均线上方才变绿。长时间没开过之后的第一次打开，往往是一轮下跌的开头；"
        "刚关上不久又打开的不算首开，不标。悬停可看后 60 个交易日 SPY 最低跌幅。",
        unsafe_allow_html=True,
    )
else:
    st.info("熊市闸门暂不可用（后端 bear_gate_daily 未拉到）。")

# ── GBDT 急跌概率：寂静后首峰读法（后端 horsemen_daily_quiet_spike，与熊市闸门同一次 API 调用）
st.markdown("#### 🤖 急跌概率 — 寂静后首峰（仅参考，不驱动仓位）")
st.caption(
    "急跌模型学「未来 20 交易日 SPY 最低点 ≤ -8%」，历史概率为 walk-forward。"
    "原 0.50 规则 10 年报 24 次中 6 次，假警几乎全挤在大崩盘后一年的余震期，改用新读法："
    "概率在 0.15 以下安静 ≥ 50 个交易日后第一次冲过 0.15 就报警，但距上次真警不满 250 个交易日（约一年，挡大跌后的余震）不报；"
    "报警后 60 个交易日 SPY 最低点 ≤ -8% 算真。假警后 60 日内每天照样算寂静（冲过 0.50 也算余波），真警或概率冲过 0.50 的大山才重置；任何报警后 60 日内不再报。"
    "仓位闸门是上面的 SPY 日线 MA100。"
    "NDX tab 是同一套模型换 QQQ 当标签和价格特征（门槛同 -8%），真假也用 QQQ 验；它底噪比 SPX 版高，报警线同样是 0.15。"
    "回测 2009–2026.11：SPX 19 报 7 真，NDX 24 报 6 真。"
)
st.caption(
    "**它在看什么**：本质是问「现在像不像 2004 年以来历次急跌的前夕」，看四类信号（括号内为模型里的分量，月度重训会变）：\n"
    "1. **股市自己在发抖（约 37%）**：SPY 近 20 日波动率是最大单项，波动一放大概率就跳；VIX、偏离 60 日线、近 60 日回撤为辅。像大地震前的小震。\n"
    "2. **宏观剧本看不清（约 24%）**：软着陆 / 再通胀 / 滞胀 / 衰退四个剧本打得难分高下、近 30 天常处于「混沌」时概率上升；明确处在软着陆时概率被压低。市场怕的不是坏消息，是不知道往哪走。\n"
    "3. **避险资产异动（约 22%）**：这一类里分量最大的是长债跑输短债（利率上行，债券挡不住股票下跌，像 2022），但单靠它推不高概率，股市波动和信用不出事概率仍低；黄金 / SPY 不是单向关系，模型拿它和别的信号组合着看。\n"
    "4. **信用在收紧（约 18%）**：高收益债跑输国债 = 借钱给差公司的人要更高补偿，企业融资变难的早期迹象。\n\n"
    "边界：这是统计规律不是因果；第一类直接来自价格，所以它更容易在「已经开始抖」时响，风平浪静时很难提前预言。"
)


def _api_series(key: str) -> pd.Series:
    raw = (_chain_regime or {}).get(key, {}) or {}
    if not raw:
        return pd.Series(dtype=float)
    return pd.Series(list(raw.values()), index=pd.to_datetime(list(raw.keys()))).sort_index()


_QS_STYLE = {
    "真":   ("#E74C3C", "真警"),
    "假":   ("#888888", "假警"),
    "评估中": ("#F1C40F", "评估中"),
}


def _render_crash_block(px_ticker: str, prob_key: str, qs_key: str,
                        top_keys: list[tuple[str, str]], chart_key: str) -> None:
    _prob_s = _api_series(prob_key).astype(float)
    if _prob_s.empty:
        st.info(f"{px_ticker} 急跌数据暂不可用（后端 {prob_key} 未拉到）。")
        return
    _qs_raw = (_chain_regime or {}).get(qs_key, {}) or {}
    _qs = pd.DataFrame(_qs_raw.get("signals", []) or [])
    _quiet_now = int(_qs_raw.get("quiet_days_now", 0) or 0)
    _qs_th = float(_qs_raw.get("thresh", 0.15) or 0.15)
    _min_quiet = int(_qs_raw.get("min_quiet_days", 50) or 50)
    _min_gap = int(_qs_raw.get("min_gap_days", 250) or 250)
    _gap_now = _qs_raw.get("gap_days_now")
    _pk_th = float(_qs_raw.get("panic_thresh", 0.80) or 0.80)
    _pk = pd.DataFrame(_qs_raw.get("panic_peaks", []) or [])
    if not _pk.empty:
        _pk["date"] = pd.to_datetime(_pk["date"])
    if not _qs.empty:
        _qs["date"] = pd.to_datetime(_qs["date"])
        _qs = _qs.sort_values("date")

    _px_d = None
    if df_prices is not None and not df_prices.empty and px_ticker in df_prices.columns:
        _px_d = df_prices[px_ticker].dropna()
        _spy_idx = pd.DatetimeIndex(_px_d.index)
        _px_d.index = _spy_idx.tz_localize(None) if _spy_idx.tz is not None else _spy_idx
        _dd = (_px_d / _px_d.cummax() - 1)[_px_d.index >= _prob_s.index[0]]
        _px_d = _px_d[_px_d.index >= _prob_s.index[0]]

    _fig_g = make_subplots(
        rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.04,
        row_heights=[0.5, 0.25, 0.25],
    )
    if _px_d is not None and not _px_d.empty:
        _fig_g.add_trace(go.Scatter(
            x=_dd.index, y=_dd.values * 100, mode="lines", name="距前高回撤",
            line=dict(color="#E74C3C", width=1), fill="tozeroy", fillcolor="rgba(231,76,60,0.15)",
            hovertemplate="%{x|%Y-%m-%d}<br>距前高 %{y:.1f}%<extra></extra>", showlegend=False,
        ), row=3, col=1)
        for _lv in (-10, -20):
            _fig_g.add_hline(y=_lv, line=dict(color="#666", width=1, dash="dot"), row=3, col=1)
    if _px_d is not None and not _px_d.empty:
        _fig_g.add_trace(go.Scatter(
            x=_px_d.index, y=_px_d.values, mode="lines", name=px_ticker,
            line=dict(color="#ddd", width=1.2),
        ), row=1, col=1)

    if _px_d is not None and not _px_d.empty and _danger_half is not None:
        _bg_pos = {d: i for i, d in enumerate(_danger_half.index)}
        _bg_rows, _prev_end = [], None
        for _s0, _s1 in _bool_segs(_danger_half):
            _quiet = _bg_pos[_s0] - (_bg_pos[_prev_end] if _prev_end is not None else 0)
            _prev_end = _s1
            if _quiet < _BG_QUIET or _s0 < _px_d.index[0]:
                continue
            _i = _px_d.index.get_indexer([_s0], method="nearest")[0]
            _fwd = _px_d.iloc[_i + 1:_i + 61]
            _mdd = "—" if _fwd.empty else f"{(_fwd.min() / _px_d.iloc[_i] - 1) * 100:+.1f}%"
            _bg_rows.append((_px_d.index[_i], float(_px_d.iloc[_i]), _quiet, _mdd))
        if _bg_rows:
            _fig_g.add_trace(go.Scatter(
                x=[r[0] for r in _bg_rows], y=[r[1] for r in _bg_rows],
                mode="markers", name="MA100",
                marker=dict(color="#E67E22", size=8, symbol="triangle-down"),
                customdata=[(r[2], r[3]) for r in _bg_rows],
                hovertemplate=("%{x|%Y-%m-%d}<br>闸门此前安静 %{customdata[0]} 日"
                               "<br>后 60 日最低 %{customdata[1]}<extra>MA100</extra>"),
            ), row=1, col=1)

    _fig_g.add_trace(go.Scatter(
        x=_prob_s.index, y=_prob_s.values, mode="lines", name="急跌概率(20日)",
        line=dict(color="#3498DB", width=1.3),
        hovertemplate="%{x|%Y-%m-%d}<br>概率 %{y:.3f}<extra></extra>",
    ), row=2, col=1)
    _fig_g.add_hline(y=_qs_th, line=dict(color="#888", width=1, dash="dash"), row=2, col=1)

    if not _qs.empty:
        for _verdict, (_clr, _nm) in _QS_STYLE.items():
            _sub = _qs[_qs["verdict"] == _verdict]
            if _sub.empty:
                continue
            _cd = list(zip(_sub["prob"], _sub["quiet_days"],
                           [("—" if pd.isna(m) else f"{m*100:+.1f}%") for m in _sub["mdd"]]))
            _hover = ("%{x|%Y-%m-%d}<br>概率 %{customdata[0]:.2f} · 寂静 %{customdata[1]} 日"
                      "<br>后 60 日最低 %{customdata[2]}<extra>" + _nm + "</extra>")
            if _px_d is not None and not _px_d.empty:
                _fig_g.add_trace(go.Scatter(
                    x=_sub["date"], y=_px_d.reindex(_sub["date"], method="nearest").values,
                    mode="markers", name=_nm,
                    marker=dict(color=_clr, size=8, symbol="triangle-down"),
                    customdata=_cd, hovertemplate=_hover,
                ), row=1, col=1)
            _fig_g.add_trace(go.Scatter(
                x=_sub["date"], y=_sub["prob"], mode="markers", name=_nm, showlegend=False,
                marker=dict(color=_clr, size=9, line=dict(color="#1a1a1a", width=1)),
                customdata=_cd, hovertemplate=_hover,
            ), row=2, col=1)

    if not _pk.empty:
        _pk_cd = [("—" if r is None or pd.isna(r) else f"{r*100:+.1f}%") for r in _pk["fwd_ret"]]
        _pk_hover = "%{x|%Y-%m-%d}<br>概率 %{customdata:.2f} → 后 60 日 %{text}<extra>极致恐慌</extra>"
        if _px_d is not None and not _px_d.empty:
            _pk_pos = _px_d.index.get_indexer(_pk["date"], method="nearest")
            _buy = _px_d.iloc[sorted({p for s in _pk_pos for p in range(s, min(s + 10, len(_px_d)))})]
            _fig_g.add_trace(go.Scatter(
                x=_buy.index, y=_buy.values, mode="markers", name="恐慌后买入(10 交易日)",
                marker=dict(color="#2ECC71", size=5),
                hovertemplate=f"%{{x|%Y-%m-%d}}<br>{px_ticker} %{{y:.2f}}<extra>买入日</extra>",
            ), row=1, col=1)
            _fig_g.add_trace(go.Scatter(
                x=_pk["date"], y=_px_d.reindex(_pk["date"], method="nearest").values,
                mode="markers", name=f"极致恐慌(≥{_pk_th:.2f})",
                marker=dict(color="#2ECC71", size=8, symbol="triangle-up"),
                customdata=_pk["prob"], text=_pk_cd, hovertemplate=_pk_hover,
            ), row=1, col=1)
        _fig_g.add_trace(go.Scatter(
            x=_pk["date"], y=_pk["prob"], mode="markers", name=f"极致恐慌(≥{_pk_th:.2f})", showlegend=False,
            marker=dict(color="#2ECC71", size=9, symbol="triangle-up", line=dict(color="#1a1a1a", width=1)),
            customdata=_pk["prob"], text=_pk_cd, hovertemplate=_pk_hover,
        ), row=2, col=1)
        _fig_g.add_hline(y=_pk_th, line=dict(color="#2ECC71", width=1, dash="dot"), row=2, col=1)

    # plotly 的 across 竖线只跨「用同一根 x 轴」的子图，所以三行都挂到 x 上
    _fig_g.update_traces(xaxis="x")
    _fig_g.update_shapes(xref="x domain")

    _grid = dict(showgrid=True, gridcolor="rgba(255,255,255,0.06)", tickfont=dict(size=10, color="#999"))
    _fig_g.update_layout(
        height=680,
        margin=dict(l=50, r=20, t=30, b=28),
        plot_bgcolor="#1a1a1a", paper_bgcolor="#1a1a1a",
        font=dict(color="#ddd"),
        legend=dict(orientation="h", y=1.06, x=0, font=dict(size=10)),
        hovermode="closest",
        spikedistance=-1,
        xaxis2_visible=False, xaxis3_visible=False,
    )
    _fig_g.update_xaxes(**_grid, tickformat="%Y", dtick="M12", hoverformat="%Y-%m-%d")
    _fig_g.update_xaxes(
        anchor="y3", matches=None, showticklabels=True,
        showspikes=True, spikemode="across", spikesnap="cursor",
        spikethickness=1, spikedash="dot", spikecolor="#888",
        row=1, col=1,
    )
    _fig_g.update_yaxes(**_grid, title_text=px_ticker, row=1, col=1)
    _fig_g.update_yaxes(**_grid, title_text="概率", range=[0, 1], row=2, col=1)
    _fig_g.update_yaxes(**_grid, title_text="回撤%", ticksuffix="%", row=3, col=1)
    st.plotly_chart(_fig_g, use_container_width=True, key=chart_key)

    _cur_prob_txt = f"{float(_prob_s.iloc[-1]):.2f}"
    _gap_ok = _gap_now is None or int(_gap_now) >= _min_gap
    _gap_txt = "" if _gap_now is None else f"，距上次真警 {int(_gap_now)} 日（需 ≥ {_min_gap}）"
    if _quiet_now >= _min_quiet and _gap_ok:
        _armed_txt = f"<span style='color:#E67E22; font-weight:bold;'>寂静已满 {_quiet_now} 日{_gap_txt}，下次冲过 {_qs_th:.2f} 即报警</span>"
    else:
        _armed_txt = f"寂静累计 {_quiet_now} 日（需 ≥ {_min_quiet}）{_gap_txt}，暂不会报警"
    if _qs.empty:
        st.caption(f"历史上无寂静后首峰信号。当前概率 {_cur_prob_txt}，{_armed_txt}。", unsafe_allow_html=True)
    else:
        _n_true = int((_qs["verdict"] == "真").sum())
        _n_false = int((_qs["verdict"] == "假").sum())
        _last = _qs.iloc[-1]
        _last_clr, _last_nm = _QS_STYLE.get(_last["verdict"], ("#888", _last["verdict"]))
        st.caption(
            f"历史 {len(_qs)} 次报警：真 {_n_true} · 假 {_n_false}。"
            f"最近一次 {_last['date'].date()}（概率 {_last['prob']:.2f}，寂静 {int(_last['quiet_days'])} 日）→ "
            f"<span style='color:{_last_clr}; font-weight:bold;'>{_last_nm}</span>。"
            f"当前概率 {_cur_prob_txt}，{_armed_txt}。"
            "红 = 后 60 日跌 ≥ 8%，灰 = 没跌，橙 = 60 日窗口未走完。蓝线 = 原始概率。",
            unsafe_allow_html=True,
        )
    if not _pk.empty:
        _pk_done = _pk["fwd_ret"].dropna()
        st.caption(
            f"绿色 ▲ = 红色真警之后概率第一次冲过 {_pk_th:.2f}，每次真警只配一次，历史 {len(_pk)} 次，"
            f"{px_ticker} 线上的绿色小点 = 从信号日起连续 10 个交易日（两周）每天买入，"
            f"后 60 日为正 {int((_pk_done > 0).sum())}/{len(_pk_done)}，均值 {_pk_done.mean()*100:+.1f}%。"
            "读作 2–6 个月视角的加仓区，不是当日抄底：SPX 2020-03-10 / 2022-06-02 / 2025-05-09，NDX 2020-03-12 / 2022-08-10 / 2025-05-12；"
            "SPX 2020-03 / 2022-06 过线后又跌 18% / 12% 才见底，QQQ 2022-08 又跌 20%。"
        )

    if _px_d is not None and not _px_d.empty:
        _ev = [(d, _QS_STYLE.get(v, ("", v))[1]) for d, v in zip(_qs.get("date", []), _qs.get("verdict", []))]
        _ev += [(d, "极致恐慌") for d in _pk.get("date", [])]
        _rows = []
        for _d, _kind in sorted(_ev):
            _i = _px_d.index.get_indexer([_d], method="nearest")[0]
            _win = _px_d.iloc[_i:_i + 61]
            _t = _win.idxmin()
            _rows.append({
                "信号日": _px_d.index[_i].date(),
                "类型": _kind,
                "当日距前高": f"{_dd.iloc[_i] * 100:+.1f}%",
                "之后 60 日再跌": f"{(_win.min() / _win.iloc[0] - 1) * 100:+.1f}%",
                "低点日期": _t.date(),
                "低点距前高": f"{_dd.loc[_t] * 100:+.1f}%",
                "信号到低点(交易日)": _px_d.index.get_loc(_t) - _i,
            })
        st.caption(
            f"当前 {px_ticker} 距前高 {_dd.iloc[-1] * 100:+.1f}%，本图区间最深 {_dd.min() * 100:.1f}%"
            f"（{_dd.idxmin().date()}）。下表：每个信号出现后 60 个交易日内的最低点，最后几行窗口可能未走完。"
        )
        if _rows:
            st.dataframe(pd.DataFrame(_rows), hide_index=True, use_container_width=True)

    for _top_key, _top_title in top_keys:
        _latest_top = (_chain_regime or {}).get(_top_key, []) or []
        if _latest_top:
            _top_lines = [
                f"- **{item.get('feature','?')}**：贡献 {float(item.get('shap', 0.0)):+.3f}"
                for item in _latest_top[:3]
            ]
            st.markdown(f"**{_top_title}**：\n" + "\n".join(_top_lines))


_tab_spx, _tab_ndx = st.tabs(["SPX（SPY）", "NDX（QQQ）"])
with _tab_spx:
    _render_crash_block(
        "SPY", "horsemen_daily_chaos_prob", "horsemen_daily_quiet_spike",
        [("horsemen_daily_chaos_top_features", "急跌模型最新一日归因（SHAP top3）"),
         ("horsemen_daily_slow_top_features", "慢跌模型最新一日归因（SHAP top3）")],
        "risk_gbdt_chart",
    )
with _tab_ndx:
    _render_crash_block(
        "QQQ", "horsemen_daily_ndx_prob", "horsemen_daily_ndx_quiet_spike",
        [("horsemen_daily_ndx_top_features", "NDX 急跌模型最新一日归因（SHAP top3）")],
        "risk_gbdt_chart_ndx",
    )

# ── 第 3 条起：风险偏好内部（BTC / HYG÷LQD / ARKK÷SPY / SMH÷SPY）
st.markdown("#### 🌡️ 风险偏好内部（BTC 月 MA10 / 其余月 MA24 交叉）")
_rest = [(name, reds[name], desc) for name, _, _, _, desc in INDICATORS
         if name != _spy_name and _avail[name]]
if _rest:
    _build_ribbon(_rest, _x_lo, _x_hi, key="risk_ribbons")

st.caption(
    "读法：红段 = 该指标当月破位（跌破自己的 MA），绿段 = 安全。"
    "各指标独立看，破位了没、结合自己的判断操作。"
)

# ── 第 4 条：防守腿池宽度（page 8 FCF%单仓 联动，round17）
# 单票破线是噪声（54 段 whipsaw 实证），全池同破 = 系统性下跌。
# 只在 2008 式慢熊有反应时间（2008-07 触发，离底还有 8 个月）；
# 2020 式快崩月频信号来不及，触发时底已过，不建议照着行动。
_BR_OFF, _BR_ON, _BR_MIN_VALID = 0.40, 0.50, 10
_breadth, _br_state = None, None
try:
    from api_client import fetch_logr2_stable_pool, get_global_data as _ggd

    _doc = fetch_logr2_stable_pool()
    _pools = ({int(y): list(m) for y, m in (_doc.get("pools") or {}).items()}
              if _doc.get("success") else {})
    _meta = _doc.get("meta") or {}
    _pool_rest = sorted({t for mem in _pools.values() for t in mem
                         if not (_meta.get(t) or {}).get("is_tech")})
    if _pool_rest:
        _BR_ALIAS = {"BRK.B": "BRK-B"}
        with st.spinner("📊 加载防守池宽度（page 8 联动）..."):
            _pxd = _ggd([_BR_ALIAS.get(t, t) for t in _pool_rest], years=12)
        if _pxd is not None and not _pxd.empty:
            _cm = pd.DataFrame({t: _pxd[_BR_ALIAS.get(t, t)]
                                for t in _pool_rest if _BR_ALIAS.get(t, t) in _pxd.columns})
            _cm = _cm.resample("ME").last()
            _floor = _cm.rolling(6).mean() * (1 - 0.25 * _cm.pct_change().rolling(12).std())
            _memb_b = pd.DataFrame(False, index=_cm.index, columns=_cm.columns)
            for _y, _mem in _pools.items():
                _memb_b.loc[_memb_b.index.year == _y,
                            [t for t in _mem if t in _memb_b.columns]] = True
            _valid = _memb_b & _floor.notna() & _cm.notna()
            _nv = _valid.sum(axis=1)
            _breadth = (((_cm > _floor) & _valid).sum(axis=1) / _nv.where(_nv >= 1)).dropna()
            _on, _st_rec = True, {}
            for _dt in _breadth.index:
                _b = float(_breadth[_dt])
                if int(_nv.get(_dt, 0)) >= _BR_MIN_VALID:
                    if _on and _b < _BR_OFF:
                        _on = False
                    elif not _on and _b >= _BR_ON:
                        _on = True
                _st_rec[_dt] = _on
            _br_state = pd.Series(_st_rec)
except Exception:
    _breadth, _br_state = None, None

if _breadth is not None and _br_state is not None and not _breadth.empty:
    st.markdown(
        "#### 🛡️ 防守腿池宽度 "
        "<span style='font-size:13px; color:#888; font-weight:normal;'>"
        "(page 8 带鱼池非科技 · 通道上方成员占比 · &lt;40% 报警，回到 ≥50% 解除)</span>",
        unsafe_allow_html=True,
    )
    _br_red = (~_br_state).astype(float)
    _build_ribbon([("防守池宽度", _br_red, "")], _x_lo, _x_hi, key="risk_breadth_ribbon")

    _fig_b = go.Figure()
    for _s0, _s1 in _segs(_br_red):
        _fig_b.add_vrect(x0=_s0, x1=_s1, fillcolor="rgba(231,76,60,0.18)",
                         line_width=0, layer="below")
    _fig_b.add_trace(go.Scatter(
        x=_breadth.index, y=_breadth.values, mode="lines", name="宽度",
        line=dict(color="#ddd", width=1.3),
    ))
    _fig_b.add_hline(y=_BR_OFF, line=dict(color="#E74C3C", width=1, dash="dot"))
    _fig_b.add_hline(y=_BR_ON, line=dict(color="#2ECC71", width=1, dash="dot"))
    _fig_b.update_layout(
        height=220,
        margin=dict(l=50, r=20, t=30, b=28),
        plot_bgcolor="#1a1a1a", paper_bgcolor="#1a1a1a",
        font=dict(color="#ddd"), showlegend=False,
        title=dict(text="防守池宽度 · 月频（红线 40% 报警 / 绿线 50% 解除）",
                   font=dict(size=13, color="#ddd")),
        xaxis=dict(showgrid=True, gridcolor="rgba(255,255,255,0.06)",
                   range=[_x_lo, _x_hi], tickformat="%Y", dtick="M12",
                   ticks="outside", tickfont=dict(size=10, color="#999")),
        yaxis=dict(showgrid=True, gridcolor="rgba(255,255,255,0.06)",
                   tickformat=".0%", range=[0, 1.02],
                   tickfont=dict(size=10, color="#999")),
    )
    st.plotly_chart(_fig_b, use_container_width=True, key="risk_breadth_chart")

    _b_last = float(_breadth.iloc[-1])
    if bool(_br_state.iloc[-1]):
        _b_txt = "<span style='color:#2ECC71; font-weight:bold;'>安全</span>"
    else:
        _b_txt = "<span style='color:#E74C3C; font-weight:bold;'>报警（系统性下跌）</span>"
    st.caption(
        f"当前：{_b_txt} · 宽度 {_b_last * 100:.0f}%"
        f"（{_breadth.index[-1].strftime('%Y-%m')}，当月未走完）。"
        "读法：这是 page 8 防守腿的慢熊警报——单票破线是噪声，全池同破才是系统性下跌。"
        "回测（round17）：2008 式慢熊触发时离底还有 8 个月，有反应时间；"
        "2020 式快崩触发时底已过，别照着砍。是否降防守腿仓位自己判断，引擎不自动动。",
        unsafe_allow_html=True,
    )
else:
    st.info("防守池宽度暂不可用（池子或价格未拉到，其余条带不受影响）。")

# ── 第 5 条：标普500 全体成分股宽度（日频，PIT 成分）
from api_client import fetch_sp500_breadth

st.markdown("#### 📊 标普500 成分股站上均线占比")
_br = fetch_sp500_breadth()
if _br.get("success"):
    _bl = _br["latest"]
    _c1, _c2 = st.columns(2)
    _c1.metric(f"站上 50 日线 · 2016 年以来第 {_bl['rank50']:.0f} 分位", f"{_bl['pct50'] * 100:.0f}%")
    _c2.metric(f"站上 200 日线 · 2016 年以来第 {_bl['rank200']:.0f} 分位", f"{_bl['pct200'] * 100:.0f}%")
    _bd = pd.to_datetime(_br["dates"])
    _fig_br = go.Figure()
    _fig_br.add_trace(go.Scatter(x=_bd, y=_br["pct50"], name="站上 50 日线", line=dict(color="#F39C12", width=1.2)))
    _fig_br.add_trace(go.Scatter(x=_bd, y=_br["pct200"], name="站上 200 日线", line=dict(color="#3498DB", width=1.8)))
    _fig_br.update_layout(
        height=320, margin=dict(l=50, r=20, t=20, b=28),
        plot_bgcolor="#1a1a1a", paper_bgcolor="#1a1a1a", font=dict(color="#ddd"),
        yaxis=dict(tickformat=".0%", range=[0, 1.02], gridcolor="rgba(255,255,255,0.06)"),
        xaxis=dict(gridcolor="rgba(255,255,255,0.06)"),
        legend=dict(orientation="h", y=1.08),
        hovermode="x unified",
    )
    st.plotly_chart(_fig_br, use_container_width=True, key="risk_sp500_breadth_chart")
    st.caption(
        f"数据截至 {_bl['date']}。每天只数当月真实成分股（含后来被剔除的），没有幸存者偏差。"
        "和上面的防守池宽度不同：那条只看带鱼池非科技股、月频；这条是全体标普 500、日频。"
        "参考：2020-03 Covid 底约 1% / 3%，2025-04 关税底约 6% / 19%。"
    )
else:
    st.warning(f"标普500 成分股宽度加载失败：{_br.get('error')}")

# ── 第 6 条：全美股涨跌线 vs SPY（日频，后端 ad_line）
from api_client import fetch_ad_line, fetch_hy_spread

_dark_layout = dict(
    margin=dict(l=50, r=50, t=20, b=28),
    plot_bgcolor="#1a1a1a", paper_bgcolor="#1a1a1a", font=dict(color="#ddd"),
    xaxis=dict(gridcolor="rgba(255,255,255,0.06)"),
    legend=dict(orientation="h", y=1.08),
    hovermode="x unified",
)

st.markdown("#### 📉 全美股涨跌线 vs SPY（日频）")
_ad = fetch_ad_line()
if _ad.get("success"):
    _al = _ad["latest"]
    _c1, _c2, _c3 = st.columns(3)
    _c1.metric("涨跌线 252 日高点", _al["ad_high_date"])
    _c2.metric("距今", f"{_al['ad_high_days_ago']} 个交易日")
    _c3.metric("SPY 此后是否创新高",
               f"是（{_al['spy_high_date']}）· 背离" if _al["spy_new_high_after"] else "否")

    _spy_by_date = dict(zip(_ad["dates"], _ad["spy"]))
    _fig_ad = make_subplots(specs=[[{"secondary_y": True}]])
    _fig_ad.add_trace(go.Scatter(x=_ad["dates"], y=_ad["spy"], name="SPY（对数）",
                                 line=dict(color="#ddd", width=1.2)), secondary_y=False)
    _fig_ad.add_trace(go.Scatter(x=_ad["dates"], y=_ad["ad"], name="涨跌线（上涨−下跌家数累加）",
                                 line=dict(color="#3498DB", width=1.4)), secondary_y=True)
    _fig_ad.add_trace(go.Scatter(
        x=[p["spy_top"] for p in _ad["peaks"]],
        y=[_spy_by_date.get(p["spy_top"]) for p in _ad["peaks"]],
        mode="markers", name="SPY 大顶（之后跌超 15%）",
        marker=dict(symbol="triangle-down", color="#E74C3C", size=9),
        hovertext=[f"SPY 顶 {p['spy_top']}<br>涨跌线先见顶 {p['ad_high']}（提前 {p['lead_days']} 天）"
                   for p in _ad["peaks"]],
        hoverinfo="text",
    ), secondary_y=False)
    _ad_by_date = dict(zip(_ad["dates"], _ad["ad"]))
    _fig_ad.add_trace(go.Scatter(
        x=[p["ad_high"] for p in _ad["peaks"]],
        y=[_ad_by_date.get(p["ad_high"]) for p in _ad["peaks"]],
        mode="markers", name="涨跌线先见顶",
        marker=dict(symbol="triangle-down", color="#5DADE2", size=9, line=dict(color="#fff", width=1)),
        hovertext=[f"涨跌线顶 {p['ad_high']}<br>领先 SPY 顶 {p['spy_top']} {p['lead_days']} 天"
                   for p in _ad["peaks"]],
        hoverinfo="text",
    ), secondary_y=True)
    _fig_ad.add_vline(x=_al["ad_high_date"], line=dict(color="#F39C12", dash="dash"))
    _fig_ad.add_annotation(
        x=_al["ad_high_date"], y=0.02, yref="paper", xanchor="right", yanchor="bottom", showarrow=False,
        text=f"涨跌线 252 日高点 {_al['ad_high_date']} · 距今 {_al['ad_high_days_ago']} 个交易日",
        font=dict(size=11, color="#F39C12"),
    )
    _fig_ad.update_layout(height=380, **_dark_layout)
    _fig_ad.update_yaxes(type="log", tickvals=[50, 100, 200, 300, 500, 700, 1000],
                         gridcolor="rgba(255,255,255,0.06)", secondary_y=False)
    _fig_ad.update_yaxes(showgrid=False, secondary_y=True)
    st.plotly_chart(_fig_ad, use_container_width=True, key="risk_ad_line_chart")

    _dv = _ad["divergence"]
    _b = {x["lo"]: x for x in _dv["buckets"]}
    _leads = [p["lead_days"] for p in _ad["peaks"]]
    st.caption(
        f"数据截至 {_al['date']}。全美普通股（NYSE / NASDAQ / NYSEMKT，当日收盘 ≥ 3 美元），"
        "每天「上涨家数 − 下跌家数」从 1998-01-02 起累加，用复权价比涨跌。"
        f"红三角 = SPY 之后跌超 15% 的 {len(_leads)} 个顶，这几次涨跌线都先见顶（提前 {min(_leads)}–{max(_leads)} 天）。"
        f"**但这是排除法，不是卖出信号**：{_dv['since'][:4]} 年以来「SPY 创 252 日新高、涨跌线高点已超 40 个交易日」"
        f"共 {_dv['seg_count']} 段，只有 {_dv['seg_crash_count']} 段（{'、'.join(_dv['seg_crash_years'])}）之后 6 个月跌超 15%。"
        f"SPY 创新高的日子里，涨跌线高点在 20 个交易日内（不背离）的，之后跌超 15% 的比例 {_b[0]['crash_pct']:.0f}%；"
        f"背离超 60 个交易日的只有 {_b[60]['crash_pct']:.0f}%，反而更低——2018、2020 那种快崩，涨跌线只提前三到五周见顶。"
        "读法：涨跌线还在创新高 → 近期大跌的可能性低；背离本身说明不了什么。"
    )
else:
    st.warning(f"涨跌线加载失败：{_ad.get('error')}")

# ── 第 7 条：高收益债利差 + 联邦基金利率（日频，FRED）
st.markdown("#### 💳 高收益债信用利差 + 联邦基金利率（日频）")
_hy = fetch_hy_spread()
if _hy.get("success"):
    _hl = _hy["latest"]
    _c1, _c2, _c3 = st.columns(3)
    _c1.metric("高收益债利差", f"{_hl['hy']:.2f}%", f"较今年最低 +{_hl['hy_vs_ytd_min_bp']}bp", delta_color="inverse")
    _c2.metric("今年最低", f"{_hl['hy_ytd_min']:.2f}%", _hl["hy_ytd_min_date"], delta_color="off", delta_arrow="off")
    _c3.metric("联邦基金利率 DFF", f"{_hl['dff']:.2f}%")

    _tiers = _hy.get("tiers", [])
    _tier_colors = {"ig": "#5DADE2", "bbb": "#F4D03F", "bb": "#58D68D", "b": "#F39C12", "ccc": "#AF7AC5"}
    if _tiers:
        for _col, _t in zip(st.columns(len(_tiers)), _tiers):
            _col.metric(_t["name"], f"{_t['latest']:.2f}%", f"近 3 年分位 {_t['pct']}%",
                        delta_color="off", delta_arrow="off",
                        help=f"FRED {_t['series']}。比近 3 年 {_t['pct']}% 的日子高；"
                             f"近 3 年最高 {_t['max']:.2f}%（{_t['max_date']}），现在差 {-_t['vs_max_bp']}bp")

    _fig_hy = make_subplots(specs=[[{"secondary_y": True}]])
    for _t in _tiers:
        _fig_hy.add_trace(go.Scatter(x=_hy["dates"], y=_t["values"], name=_t["name"],
                                     line=dict(color=_tier_colors.get(_t["id"], "#888"), width=1)),
                          secondary_y=False)
    _fig_hy.add_trace(go.Scatter(x=_hy["dates"], y=_hy["hy"], name="高收益债整体",
                                 line=dict(color="#E74C3C", width=2)), secondary_y=False)
    _fig_hy.add_trace(go.Scatter(x=_hy["dates"], y=_hy["dff"], name="联邦基金利率 DFF",
                                 line=dict(color="#95A5A6", width=1.2), line_shape="hv"), secondary_y=True)
    _fig_hy.update_layout(height=420, **_dark_layout)
    _hy_ticks = [0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8, 12, 16]
    _fig_hy.update_yaxes(type="log", tickvals=_hy_ticks, ticktext=[f"{v:g}%" for v in _hy_ticks],
                         gridcolor="rgba(255,255,255,0.06)", secondary_y=False)
    _fig_hy.update_yaxes(ticksuffix="%", showgrid=False, secondary_y=True)
    st.plotly_chart(_fig_hy, use_container_width=True, key="risk_hy_spread_chart")
    st.caption(
        f"数据截至 {_hl['date']}。FRED 的 ICE BofA 利差序列只公开最近 3 年（本图从 {_hl['hy_start']} 起），更早历史拿不到。"
        "利差 = 公司债比国债多要的利息。**利差走阔 = 放贷人开始怕违约，是变坏信号。**"
        "按评级从好到差分五档：投资级整体、投资级里最差的 BBB、垃圾债的 BB / B / CCC；红粗线是垃圾债整体平均。"
        "左轴是对数刻度，同样的上下距离 = 同样的涨跌比例，CCC 和投资级差十几倍也能放一张图比。"
        "上面一排「近 3 年分位」= 现在比近 3 年多少比例的日子高。**但近 3 年本身是历史上利差很窄的一段，"
        "分位高不等于危机水平，长历史看下面穆迪那张图。**"
        "加息 = 环境变紧，但作用滞后 1–2 年，本身不代表已经变坏（2022 加息当年就熊市，1994 加息没衰退）。"
        "和上面月频的 HYG÷LQD 条带分工：那条看趋势破位，这张看利差原值、日频。"
    )

    _long = _hy.get("long_ig", [])
    if _long:
        st.markdown(f"#### 📜 投资级利差长历史（穆迪，{_hy['long_start'][:4]} 年起）")
        for _col, _t in zip(st.columns(len(_long)), _long):
            _col.metric(_t["name"], f"{_t['latest']:.2f}%", f"{_hy['long_start'][:4]} 年以来分位 {_t['pct']}%",
                        delta_color="off", delta_arrow="off",
                        help=f"FRED {_t['series']}，{_hy['long_start'][:4]} 年以来中位数 {_t['median']:.2f}%")
        _long_colors = {"aaa": "#5DADE2", "baa": "#F4D03F"}
        _fig_long = go.Figure()
        for _t in _long:
            _fig_long.add_trace(go.Scatter(x=_t["dates"], y=_t["values"], name=_t["name"],
                                           line=dict(color=_long_colors.get(_t["id"], "#888"), width=1.2)))
        _baa = next((_t for _t in _long if _t["id"] == "baa"), None)
        if _baa:
            _fig_long.add_trace(go.Scatter(
                x=[p["date"] for p in _baa["stress_peaks"]], y=[p["value"] for p in _baa["stress_peaks"]],
                mode="markers+text", name="历次冲击 Baa 最高点",
                text=[f"{p['name']} {p['value']:.2f}%" for p in _baa["stress_peaks"]],
                textposition="top center", textfont=dict(size=10, color="#E74C3C"),
                marker=dict(color="#E74C3C", size=7)))
            _fig_long.add_hline(y=_baa["latest"], line=dict(color="#F4D03F", dash="dot", width=1),
                                annotation_text=f"Baa 现在 {_baa['latest']:.2f}%", annotation_position="bottom right")
        _fig_long.update_layout(height=360, **_dark_layout)
        _fig_long.update_yaxes(ticksuffix="%", gridcolor="rgba(255,255,255,0.06)")
        st.plotly_chart(_fig_long, use_container_width=True, key="risk_long_ig_chart")
        st.caption(
            "穆迪老牌公司债收益率 − 10 年期美债，FRED 不限 3 年。Aaa 是最好的公司，Baa 大致对应 BBB。"
            "口径和上图 ICE 利差不同（ICE 按同期限国债算、扣掉提前赎回权），只用来看现在处在长历史的什么位置，别和上图数字直接比。"
            "垃圾债各档拉不到 3 年以前的免费数据，这张图只覆盖投资级。"
        )
else:
    st.warning(f"高收益债利差加载失败：{_hy.get('error')}")

# ── 第 8 条：美股融资余额（FINRA，月频）
from api_client import fetch_close_series, fetch_margin_debt

st.markdown("#### 🏦 美股融资余额（FINRA，月频）")
_md = fetch_margin_debt()
if _md.get("success"):
    _ml = _md["latest"]
    _c1, _c2, _c3 = st.columns(3)
    _c1.metric("美股融资余额", f"{_ml['debit_bn']:,.0f}B", help=f"FINRA，截至 {_ml['month']}，次月中下旬公布")
    _c2.metric("同比", f"{_ml['yoy']:+.1f}%")
    _c3.metric("距历史高点", f"{_ml['from_peak']:+.1f}%", help=f"高点 {_ml['peak_month']}")

    _fig_md = make_subplots(specs=[[{"secondary_y": True}]])
    _fig_md.add_trace(go.Scatter(x=_md["dates"], y=_md["yoy"], name="融资余额同比 %",
                                 line=dict(color="#c0392b", width=2)), secondary_y=False)
    _spy_m = fetch_close_series("SPY", 30).resample("ME").last()
    _spy_m.index = _spy_m.index.to_period("M").to_timestamp()
    _spy_m = _spy_m[_spy_m.index >= _md["dates"][0]]
    _fig_md.add_trace(go.Scatter(x=_spy_m.index, y=_spy_m.values, name="SPY（对数）",
                                 line=dict(color="#3498db", width=1.2)), secondary_y=True)
    _fig_md.add_hline(y=0, line=dict(color="#666", dash="dot"))
    _fig_md.update_layout(height=360, **_dark_layout)
    _fig_md.update_yaxes(ticksuffix="%", gridcolor="rgba(255,255,255,0.06)", secondary_y=False)
    _fig_md.update_yaxes(type="log", showgrid=False, secondary_y=True)
    st.plotly_chart(_fig_md, use_container_width=True, key="risk_margin_debt_chart")
    st.caption(
        "券商客户借钱买股票的总额，月频，次月中下旬公布。它和股价基本同步——股价跌，被追保证金的人被迫还钱，"
        "融资余额跟着降，所以它确认下跌，不提前预告。1997 年以来同比转负 10 次，之后一年 SPY 大跌的是 2001 和 2008 两次，"
        "6 次反而涨了 4% 到 34%。按「同比 < 0 就空仓」算，年化少赚约 0.8 个百分点，但最大回撤从 −51% 降到 −19%："
        "它的用处是躲开持续一两年的大熊市，不是躲每一次回调。这张图不跟上面的「时间跨度」，固定从 1997 年画起。"
    )
else:
    fetch_margin_debt.clear()
    st.warning(f"融资余额加载失败：{_md.get('error')}")

# ── 三个比值指标详情图（月线 + MA24），方便肉眼判断走势/破位是否靠谱
st.markdown("#### 📈 三个比值指标详情（月线 + MA24）")
for _name, _s, _d, _w, _desc in INDICATORS:
    if _name in ("HYG÷LQD", "ARKK÷SPY", "SMH÷SPY") and _avail[_name]:
        _build_ma_chart(_name, _s, _w, _x_lo, _x_hi, key=f"risk_ma_chart_{_name}")
