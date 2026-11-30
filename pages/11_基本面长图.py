import streamlit as st
import pandas as pd
import numpy as np
import plotly.graph_objects as go
from api_client import (fetch_fundamentals_manifest, fetch_fundamentals,
                        fetch_estimates, fetch_estimate_quarters, fetch_close_series,
                        fetch_retail_kpi)
from fundamental_stress import build_phases

st.set_page_config(page_title="基本面长图", layout="wide", page_icon="📈")
st.title("📈 基本面长图（ROIC / Rule40 / 利润率 / 股东总回报率 / EPS / PE / FCF / 营收 vs 股价）")
st.caption("数据源：Sharadar SF1（ART/TTM，FCF 单季走 ARQ；均按 PIT datekey 对齐）+ SEP 周线价格（SEP 始于 1998，更早的价格由 yfinance 补，财报最早约 1994）。"
           "仅含已 push 的关注股。")

with st.sidebar:
    if st.button("🔄 清除缓存"):
        fetch_fundamentals_manifest.clear(); fetch_fundamentals.clear(); st.rerun()

mani = fetch_fundamentals_manifest()
tickers = mani.get("tickers", [])
if not tickers:
    st.warning("尚无基本面数据。请本地跑 push_fundamentals_to_render.py 推送关注股。")
    st.stop()

opts = [f"{t['ticker']}  |  {t.get('name','')}" for t in tickers]
# 上一轮敲进来的裸代码，这一轮 manifest 里已经有带公司名的正式条目了，换成它，
# 免得同一只票在列表里占两行
_cur = st.session_state.get("fund_chart_sel") or ""
if _cur and "  |  " not in _cur:
    if match := next((o for o in opts if o.split("  |  ")[0] == _cur.strip().upper()), None):
        st.session_state["fund_chart_sel"] = match
elif not _cur:
    st.session_state["fund_chart_sel"] = opts[0]
sel = st.selectbox(
    "选择标的", opts, index=None, key="fund_chart_sel", accept_new_options=True,
    placeholder="输入代码或名称筛选，列表里没有的票直接敲代码回车…",
    help="关注股以外的票直接敲代码回车就行（「机构持仓」页里的代码可以直接贴进来）——"
         "后端现从 Sharadar 算一份，首次要等 1~4 秒，算完这只票就留在列表里，之后秒开。"
         "港股 / 日股 / 欧股带 Yahoo 后缀：0700.HK、9983.T、MC.PA（只有年报粗版）。",
)
if not sel:
    st.info("选一只标的，或直接敲代码回车")
    st.stop()
tk = sel.split("  |  ")[0].strip().upper()

resp = fetch_fundamentals(tk)
if not resp.get("success"):
    st.error(f"读取 {tk} 失败：{resp.get('error')}"); st.stop()
# 后端现算完已经把这只票并进 manifest，但前端 manifest 缓存 1 小时。清掉并重跑一次，
# 这只票才在本次就出现在列表里（重跑后 tk 已在 tickers 里，不会再触发，不会打转）
if tk not in {t["ticker"] for t in tickers}:
    fetch_fundamentals_manifest.clear()
    st.rerun()
d = resp["data"]; f = d["fundamentals"]; px = d["price"]
fi = pd.to_datetime(f["datekey"]); pdt = pd.to_datetime(px["date"])
tail_from = d.get("yf_tail_from")
if d.get("source") == "yfinance":
    st.warning("这只不在美国上市，Sharadar 没有，基本面来自 yfinance 年报：只有最近 4~5 个财年、"
               "每年一个点，披露日按财年末 + 90 天估算，没有单季 FCF。金额和股价按当日汇率换成美元。")
elif d.get("source") == "yfinance+年报":
    st.warning("这只不在美国上市，Sharadar 没有：最近 4~5 个财年来自 yfinance，更早的财年是从公司年报手抄的"
               "（营收、经营利润、净利润、现金流、分红、股东权益），没有 ROIC、毛利率、Rule40。"
               "每年一个点，披露日按财年末 + 90 天估算，金额和股价按当日汇率换成美元。")

# 净利润/毛利润没有单独字段，用营收 * 对应利润率反推（Sharadar 的 netmargin / grossmargin
# 本就是 netinc/revenue、gp/revenue）
if f.get("revenue_usd") is not None and f.get("net_margin") is not None:
    f["net_income_usd"] = [
        (r * m / 100) if (r is not None and m is not None) else None
        for r, m in zip(f["revenue_usd"], f["net_margin"])
    ]
if f.get("revenue_usd") is not None and f.get("gross_margin") is not None:
    f["gross_profit_usd"] = [
        (r * m / 100) if (r is not None and m is not None) else None
        for r, m in zip(f["revenue_usd"], f["gross_margin"])
    ]

# Rule of 40 的 FCF 口径：营收同比(rev_yoy) + FCF利润率，两个分量后端已推送，前端直接算
# （EBITDA 口径的 rule40 是后端算好推的；FCF 口径不用改后端，fcf_usd/revenue_usd 已有）
_rev_usd = pd.Series(f.get("revenue_usd"), dtype=float)
_rev_yoy = pd.Series(f.get("rev_yoy"), dtype=float)
_fcf_margin = np.where(_rev_usd > 0, pd.Series(f.get("fcf_usd"), dtype=float) / _rev_usd * 100, np.nan)
f["rule40_fcf"] = (_rev_yoy + _fcf_margin).tolist()

# 美元类序列的 Linear/Log 由右上角全局开关统一控制（2026-09-06 前是每条各自判断，
# 净利润因早年亏损被判线性后会拖累共享轴上的营收/FCF/OCF 一起变线性，体验很怪）。
# 资本开支恒为负（现金流出），log 轴画不出任何一个点，不参与开关，固定线性。
if "fund_chart_scale" not in st.session_state:
    st.session_state["fund_chart_scale"] = "Log"
use_log = st.session_state["fund_chart_scale"] == "Log"

_ocf_neg = sum(1 for v in (f.get("ocf_usd") or []) if v is not None and v <= 0)
_fcf_neg = sum(1 for v in (f.get("fcf_usd") or []) if v is not None and v <= 0)
_fcfq_neg = sum(1 for v in (f.get("fcf_q_usd") or []) if v is not None and v <= 0)
_ni_neg = sum(1 for v in (f.get("net_income_usd") or []) if v is not None and v <= 0)
_gp_neg = sum(1 for v in (f.get("gross_profit_usd") or []) if v is not None and v <= 0)

# 可叠加到主图的序列。pct 类挂左轴(指标值 %)，dollar/ratio 类各挂独立右轴(量纲差异大)。
# 第 5 项："toggle" 表示这条线跟随右上角 Linear/Log 开关，False 表示恒为线性（资本开支）。
OVERLAYS = [
    ("ROIC %",        "roic_pct",         "#1f6fb4", "pct",    False),
    ("Rule of 40（EBITDA口径）%", "rule40",     "#d62728", "pct", False),
    ("Rule of 40（FCF口径）%",    "rule40_fcf", "#e6a817", "pct", False),
    ("净利率 %",      "net_margin",       "#2ca02c", "pct",    False),
    ("毛利率 %",      "gross_margin",     "#9467bd", "pct",    False),
    ("经营利润率 %",  "op_margin",        "#4fc3f7", "pct",    False),
    ("营收同比 %",    "rev_yoy",          "#7f7f00", "pct",    False),
    ("净利润同比 %",  "net_income_yoy",   "#aa40fc", "pct",    False),
    ("股东总回报率 %","shareholder_yield","#bcbd22", "pct",    False),
    ("净回购率 %",    "net_buyback_pct",  "#e15759", "pct",    False),
    ("FCF 收益率 %", "fcf_yield",        "#ffd166", "pct",    False),
    ("每股收益(EPS) (TTM,$)",  "eps_ttm",          "#ff7f0e", "dollar", "toggle"),
    ("市盈率(PE) (TTM)",     "pe",               "#8c564b", "ratio",  False),
    ("市净率(PB) (最新季)",  "pb",               "#f28e2b", "ratio",  False),
    ("市销率(PS) (TTM)",     "ps",               "#b07aa1", "ratio",  False),
    ("市值/经营利润 (TTM)",  "p_opinc",          "#d4a373", "ratio",  False),
    ("自由现金流(FCF) (TTM,$)",  "fcf_usd",          "#17becf", "dollar", "toggle"),
    ("自由现金流(FCF) (单季,$)", "fcf_q_usd",        "#00e5c0", "dollar", "toggle"),
    ("经营现金流(OCF) (TTM,$)","ocf_usd",      "#98df8a", "dollar", "toggle"),
    ("资本开支(CapEx) (TTM,$)","capex_usd",      "#c49c94", "dollar", False),
    ("净利润(NI) (TTM,$)","net_income_usd",   "#ff9896", "dollar", "toggle"),
    ("毛利润(GP) (TTM,$)","gross_profit_usd", "#c5b0d5", "dollar", "toggle"),
    ("营收(Rev) (TTM,$)", "revenue_usd",      "#e377c2", "dollar", "toggle"),
]
OVERLAYS = [(l, k, c, kd, (use_log if lg == "toggle" else lg)) for l, k, c, kd, lg in OVERLAYS]
sel_overlays = st.multiselect(
    "叠加到主图（自选）", [o[0] for o in OVERLAYS],
    default=["营收(Rev) (TTM,$)", "经营现金流(OCF) (TTM,$)", "自由现金流(FCF) (TTM,$)", "净利润(NI) (TTM,$)"],
    help="ROIC/Rule40/净利率/毛利率/经营利润率/营收同比/净利润同比/股东总回报率/净回购率/FCF 收益率挂左侧 % 轴；"
         "FCF/FCF(单季)/OCF/毛利润(GP)/净利润(NI)/营收(Rev)共用同一根右轴（量级可比，谁高谁低是真实大小，不是各轴缩放巧合）；"
         "EPS/资本开支(CapEx)/PE/PB/PS/市值÷经营利润 各自独立右侧轴（每股 $、恒负现金流出、倍数，量纲不同没法合并）。"
         "PS 和 市值÷经营利润 不含投资收益等营业外项目——GOOGL 2026Q2 经营利润 408 亿、"
         "税前利润 1388 亿，PE 被压到 15.9 倍，这两条不受影响。PS 连利润率变化也抹掉了，"
         "利润率在扩张的公司 PS 上升有一部分是合理的，市值÷经营利润 能把这部分保留下来。"
         "FCF = OCF + CapEx（CapEx 本身是负数）。"
         "FCF (单季) 是当季原始数，不做 4 季滚动——TTM 会把拐点推迟约 4 个月。"
         "FCF 收益率 = TTM FCF / 当期市值，越高越便宜，可当 PE 的抗干扰替代——"
         "一次性减值会把 PE 打成负数或几十倍，FCF 收益率不受影响。"
         "净回购率 = 过去四季股数减少的百分比，正数在缩股、负数在增发。它只认股数真的少了没有，"
         "不认回购花了多少钱——公司一边大额回购一边发期权时，钱花了但股数没降，这条线就贴着 0。"
         "和 EPS 并排看，能分清每股收益上涨是赚出来的还是缩股缩出来的",
)
BARS = [
    ("自由现金流(FCF) (单季)", "fcf_q_usd",        None),       # None = 正负分色
    ("经营现金流(OCF) (单季)", "ocf_q_usd",        "#98df8a"),
    ("资本开支(CapEx) (单季)", "capex_q_usd",      "#c49c94"),
    ("净利润(NI) (单季)",      "net_income_q_usd", "#ff9896"),
]
sel_bars = st.multiselect(
    "下方单季柱状图（固定线性轴）", [b[0] for b in BARS], default=[b[0] for b in BARS[:3]],
    help="单季原始数、不做 4 季滚动，固定线性轴不跟 Log/Linear 开关走——会转负的指标在 log 轴上画不出来。"
         "OCF 宽柱打底、FCF 窄柱叠在里面，OCF 高出 FCF 的那截就是 CapEx（FCF = OCF − CapEx）；"
         "FCF 柱子负数标红，净利润画成圆点。净利润含投资浮盈等营业外项目，GOOGL 2026Q2 单季 1122 亿里约 980 亿是营业外。")

# 默认只看股价：closeadj 把股息按当天价格再投入，会系统性把高股息股画得比股价实际走势好看
# （MO 1998 年至今 closeadj 34.8 倍、只看股价 6.6 倍），拿它判断「EPS 增长有没有带动股价上涨」
# 会误判。不含股息那条仍做拆股 + 分拆复权——MO 2008 分出 PM 那天原始价跳空 -70%，没复权会
# 反向误判成暴跌。
PRICE_MODES = {"只看股价（不含股息）": "close_no_div", "含股息总回报": "closeadj"}
px_key = PRICE_MODES[st.radio(
    "股价口径", list(PRICE_MODES), horizontal=True, key="fund_chart_px_mode",
    help="「只看股价」做拆股 + 分拆复权但不含现金股息，对应你靠股价上涨赚到的钱；"
         "「含股息总回报」是 Sharadar closeadj，把股息按当天价格再投入，"
         "适合核算总回报，但税前口径、也不反映你的个人税负。"
         "HD/JNJ/PG/SO 两个口径每年差 2.8~4.8 个百分点，MO 差 6 个以上。",
)]
if not (px.get(px_key) and any(v is not None for v in px[px_key])):
    st.caption("⚠️ 拿到的 JSON 里没有不含股息的价格（缓存里还是旧数据），已回退到含股息总回报。"
               "点左侧「🔄 清除缓存」再刷新。")
    px_key = "closeadj"
px_label = "股价" if px_key == "close_no_div" else "含股息总回报"

seg_on_col, seg_slider_col = st.columns([1, 3])
with seg_on_col:
    seg_on = st.toggle("标出停滞 / 趋势段", value=True, key="fund_chart_seg_on",
                       help="黄=停滞段（股价长期没收复前高），绿=趋势段。下方表格列每段的股价年化、"
                            "营收/净利涨了几倍、PE 起止。")
with seg_slider_col:
    stall_months = st.slider("停滞判定：多少个月没收复前高算停滞", 24, 84, 36, 6,
                             key="fund_chart_stall_months", disabled=not seg_on,
                             help="36 个月是拍的，不是最优解。调小分段更碎，调大只剩最长那几段。")

if use_log:
    if "经营现金流(OCF) (TTM,$)" in sel_overlays and _ocf_neg:
        st.caption(f"⚠️ OCF 走 log 轴，{tk} 有 {_ocf_neg} 个季度经营现金流为负（烧钱期），"
                   f"这些点在 log 轴上画不出来，那几段线是断的。")
    if "自由现金流(FCF) (TTM,$)" in sel_overlays and _fcf_neg:
        st.caption(f"⚠️ FCF 走 log 轴，{tk} 有 {_fcf_neg} 个季度 FCF 为负，"
                   f"这些点在 log 轴上画不出来，那几段线是断的。")
    if "自由现金流(FCF) (单季,$)" in sel_overlays and _fcfq_neg:
        st.caption(f"⚠️ FCF(单季) 走 log 轴，{tk} 有 {_fcfq_neg} 个季度为负，"
                   f"这些点在 log 轴上画不出来，那几段线是断的。")
    if "净利润(NI) (TTM,$)" in sel_overlays and _ni_neg:
        st.caption(f"⚠️ 净利润走 log 轴，{tk} 有 {_ni_neg} 个季度净利润为负（亏损期），"
                   f"这些点在 log 轴上画不出来，那几段线是断的。")
    if "毛利润(GP) (TTM,$)" in sel_overlays and _gp_neg:
        st.caption(f"⚠️ 毛利润走 log 轴，{tk} 有 {_gp_neg} 个季度毛利润为负（卖一件亏一件），"
                   f"这些点在 log 轴上画不出来，那几段线是断的。")
if "资本开支(CapEx) (TTM,$)" in sel_overlays:
    st.caption("ℹ️ 资本开支恒为负（现金流出），不参与 Linear/Log 开关，固定线性轴。")

def _series(key):
    """后端新增字段时，前端 fetch_fundamentals 的 1 小时缓存里可能还是旧 JSON（没这个 key）。
    此时绝不能把 None 交给 plotly——它不报错，而是拿数组下标当 y 值画出一条假直线。"""
    v = f.get(key)
    return v if v and any(x is not None for x in v) else None


def _monthly(dates, values):
    """周线取每月最后一个点。位置差不能直接当月数（历史有缺口时会少算），另返回年月序号。"""
    s = pd.Series(values, index=pd.to_datetime(dates), dtype=float).dropna()
    s = s[~s.index.to_period("M").duplicated(keep="last")]
    return s, np.asarray(s.index.year * 12 + s.index.month)


def _segments(s, mo, min_stall_months):
    """从一个历史新高算起，超过 min_stall_months 没收复的区间判为停滞段，其余为趋势段。
    不足 2 年的段丢掉；丢掉后首尾相接的同类段合并，免得图上留下一条没上色的缝。"""
    if len(s) < 24:
        return []
    high = np.where((s >= s.cummax() * 0.999).values)[0]
    stalls = [(a, b) for a, b in zip(high, high[1:]) if mo[b] - mo[a] >= min_stall_months]
    if len(high) and mo[-1] - mo[high[-1]] >= min_stall_months:
        stalls.append((high[-1], len(s) - 1))

    raw, cur = [], 0
    for a, b in stalls:
        if a > cur:
            raw.append(("trend", cur, a))
        raw.append(("stall", a, b))
        cur = b
    if cur < len(s) - 1:
        raw.append(("trend", cur, len(s) - 1))

    kept = []
    for kind, a, b in raw:
        if mo[b] - mo[a] < 24:
            continue
        if kept and kept[-1][0] == kind:
            kept[-1] = (kind, kept[-1][1], b)
        else:
            kept.append((kind, a, b))
    return [dict(kind=k, t0=s.index[a], t1=s.index[b], years=(mo[b] - mo[a]) / 12,
                 px0=float(s.iloc[a]), px1=float(s.iloc[b])) for k, a, b in kept]


def _asof(idx, values, when):
    """取 when 当天或之前最后一个有值的披露点。晚于 when 的不能用，那是未来数据。"""
    if not values:
        return None
    v = pd.Series(values, index=idx, dtype=float).dropna()
    v = v[v.index <= when]
    return float(v.iloc[-1]) if len(v) else None


missing = [o[0] for o in OVERLAYS if o[0] in sel_overlays and _series(o[1]) is None]
if missing:
    st.warning(f"以下指标在当前 {tk} 数据里没有值，已跳过不画：{'、'.join(missing)}。"
               "如果后端刚加过字段，按右上角菜单 Clear cache 再刷新。")

dollar_sel = [o for o in OVERLAYS
              if o[3] != "pct" and o[0] in sel_overlays and _series(o[1]) is not None]

# 量级可比的几条 $ 序列共用同一根右轴，视觉高度才是真实大小可比——之前每条各自一根轴，
# FCF 画得比 OCF 高只是各自轴缩放的巧合，不代表 FCF 真的更大（2026-09-06 对话发现）。
# EPS（每股 $）、资本开支（恒负，不能上 log 轴）、PE（倍数）量纲不同，各自留独立轴。
SHARE_KEYS = {"revenue_usd", "ocf_usd", "fcf_usd", "fcf_q_usd", "net_income_usd",
              "gross_profit_usd"}
shared_sel = [o for o in dollar_sel if o[1] in SHARE_KEYS]
solo_sel = [o for o in dollar_sel if o[1] not in SHARE_KEYS]
n_axes = (1 if shared_sel else 0) + len(solo_sel)

# 右侧轴：第 0 条永远是复权价，其余依次向右排开
step = 0.055
plot_right = max(0.55, 1.0 - step * n_axes)

fig = go.Figure()
for label, key, color, kind, log in OVERLAYS:
    if kind == "pct" and label in sel_overlays and (ys := _series(key)) is not None:
        fig.add_trace(go.Scatter(x=fi, y=ys, name=label,
                                 line=dict(color=color, width=1.6), yaxis="y"))
fig.add_trace(go.Scatter(x=pdt, y=px[px_key], name=f"{tk} {px_label}(log)",
                         line=dict(color="#7f7f7f", width=1.1), yaxis="y2"))

axis_layout = {}
axis_used = 0
if shared_sel:
    ax = "y3"
    # 组内只要有一条历史上出现过非正值，整根轴退回线性——负值在 log 轴上画不出来，
    # 宁可损失早年增长曲线的形状，也不能让某条线整段消失。
    shared_log = all(log for *_, log in shared_sel)
    for label, key, color, kind, log in shared_sel:
        ys = _series(key)
        if shared_log:
            ys = [v if (v is not None and v > 0) else None for v in ys]
        fig.add_trace(go.Scatter(x=fi, y=ys, name=label,
                                 line=dict(color=color, width=1.6), yaxis=ax))
    axis_layout["yaxis3"] = dict(
        title=dict(text="现金流/利润 ($)", font=dict(color="#ddd")),
        tickfont=dict(color="#ddd"), overlaying="y", side="right",
        anchor="free", position=min(0.999, plot_right + step),
        showgrid=False, zeroline=False,
        **({"type": "log"} if shared_log else {}),
    )
    axis_used = 1

for i, (label, key, color, kind, log) in enumerate(solo_sel):
    ax = f"y{i + 3 + axis_used}"
    # log 轴上非正值画不出来，但 plotly 会把它前后两个正值点直接连成一条陡直线，
    # 看着像毛刺。显式置 None 让线真的断在烧钱那几年。
    ys = _series(key)
    if log:
        ys = [v if (v is not None and v > 0) else None for v in ys]
    # 调整后 EPS 必须和会计口径 EPS 同轴，两线的缺口才是真实的一次性项目大小；
    # 市场定价看调整后口径，所以它画实线，会计口径退成点线
    adj = d.get("adj_eps") if key == "eps_ttm" else None
    fig.add_trace(go.Scatter(x=fi, y=ys, name=label + ("，会计口径" if adj else ""),
                             line=dict(color=color, width=1.6, dash="dot" if adj else None),
                             yaxis=ax))
    if adj:
        ay = adj["eps_ttm"]
        if log:
            ay = [v if (v is not None and v > 0) else None for v in ay]
        fig.add_trace(go.Scatter(x=pd.to_datetime(adj["date"]), y=ay,
                                 name="调整后 EPS (TTM,$，分析师口径)",
                                 line=dict(color=color, width=2), yaxis=ax))
    cfg = dict(
        title=dict(text=label, font=dict(color=color)),
        tickfont=dict(color=color), overlaying="y", side="right",
        anchor="free", position=min(0.999, plot_right + step * (i + 1 + axis_used)),
        showgrid=False, zeroline=False,
    )
    if log:
        cfg["type"] = "log"
    # PE 这类倍数：早年盈利近 0 会爆出离群值撑爆轴，超过 90 分位 1.8 倍的才夹掉。
    # 不能再夹 99.5 分位——季度点才二三十个，99.5 分位就是最大值往下插一点，最高点必被切
    # （LIN 2020-11 PE 58.5，上限 58.2，那段线冲出图外看着像断了）
    if kind == "ratio":
        vv = np.array([v for v in (f.get(key) or []) if v is not None], dtype=float)
        if len(vv):
            hi = min(np.nanpercentile(vv, 90) * 1.8, vv.max()) * 1.08
            cfg["range"] = [0, hi]
    axis_layout[f"yaxis{i + 3 + axis_used}"] = cfg

# 这两条阈值线只对 Rule40/ROIC 有意义，没勾这两个指标时不画（否则会在无关的左轴范围里
# 显得莫名其妙——比如只看净利润同比时，左轴变成 % 同比范围，40/20 阈值线毫无意义）
if "Rule of 40（EBITDA口径）%" in sel_overlays or "Rule of 40（FCF口径）%" in sel_overlays:
    fig.add_hline(y=40, line_dash="dash", line_color="#d62728", opacity=0.4)
if "ROIC %" in sel_overlays:
    fig.add_hline(y=20, line_dash="dash", line_color="#1f6fb4", opacity=0.4)

pct_sel = [label for label, key, _, kind, _ in OVERLAYS
           if kind == "pct" and label in sel_overlays and _series(key) is not None]
# 一条 % 指标都没勾时左轴 y 上没有 trace，plotly 会把 y 轴整个丢掉，overlaying="y" 的
# 复权价和 $ 序列跟着失效（实测只剩最后一条画得出来）。塞一个透明点把左轴钉住。
if not pct_sel:
    fig.add_trace(go.Scatter(x=fi[:1], y=[0], yaxis="y", mode="markers",
                             marker=dict(opacity=0), showlegend=False, hoverinfo="skip"))
pct_vals = []
for label, key, _, kind, _ in OVERLAYS:
    if kind == "pct" and label in sel_overlays and (ys := _series(key)) is not None:
        pct_vals += [v for v in ys if v is not None]
vals = np.array(pct_vals, dtype=float)
yrange = None
if len(vals):
    lo = min(np.nanpercentile(vals, 2), -20); hi = max(np.nanpercentile(vals, 97), 60)
    yrange = [lo - 10, hi + 15]
# 左轴同时挂好几条 % 指标，靠图例颜色区分，轴标题就报当前挂了哪几条（太多就只报数量）
if not pct_sel:
    left_title = ""
    yrange = [0, 100]
elif len(pct_sel) <= 4:
    left_title = "指标值 %（" + " / ".join(pct_sel) + "）"
else:
    left_title = f"指标值 %（{len(pct_sel)} 条，见图例颜色）"

# Sharadar 停在退订日，尾部几季是 yfinance 季报补的，披露日按历史滞后中位数估算，
# 且 ROIC/PB/毛利率这些补不了的指标在竖线右边直接断掉——标出来免得当成真断崖。
if tail_from:
    fig.add_shape(type="line", xref="x", yref="paper", x0=tail_from, x1=tail_from,
                  y0=0, y1=1, line=dict(color="#888", width=1, dash="dot"), opacity=0.7)

fig.update_layout(
    height=640, plot_bgcolor="#111", paper_bgcolor="#111",
    font=dict(color="#ddd"), legend=dict(orientation="h", y=1.04),
    margin=dict(l=50, r=50, t=30, b=40),
    hovermode="x unified",
    xaxis=dict(domain=[0.0, plot_right], showspikes=True, spikemode="across",
               spikesnap="cursor", spikedash="dash", spikecolor="#999",
               spikethickness=1, gridcolor="#2a2a2a"),
    # 没勾 % 指标时左轴刻度是空的，横线不对应任何数值，别画
    yaxis=dict(title=left_title, range=yrange, showticklabels=bool(pct_sel),
               showgrid=bool(pct_sel), gridcolor="#2a2a2a", zeroline=False),
    yaxis2=dict(title=f"{px_label} (log)", type="log", overlaying="y",
                side="right", anchor="x", showgrid=False),
    **axis_layout,
)

bar_sel = [b for b in BARS if b[0] in sel_bars and _series(b[1]) is not None]
if bar_sel:
    # overlay 而非 group：OCF 宽柱打底、FCF 窄柱叠在里面，OCF 露出的那截 = CapEx；
    # group 模式下 4 根柱分一个季度的宽度，20 年尺度上细得看不清
    day_ms = 86400000
    draw_order = ["ocf_q_usd", "capex_q_usd", "fcf_q_usd", "net_income_q_usd"]
    for label, key, color in sorted(bar_sel, key=lambda b: draw_order.index(b[1])):
        ys = _series(key)
        if key == "net_income_q_usd":
            fig.add_trace(go.Scatter(x=fi, y=ys, name=label, mode="markers", yaxis="y20", legend="legend2",
                                     marker=dict(color=color, size=5, line=dict(color="#111", width=0.5))))
            continue
        mc = ["#e15759" if (v is not None and v < 0) else "#17becf" for v in ys] if color is None else color
        wide = key != "fcf_q_usd"
        fig.add_trace(go.Bar(x=fi, y=ys, name=label, marker_color=mc, yaxis="y20", legend="legend2",
                             width=(75 if wide else 40) * day_ms, opacity=0.55 if wide else 1.0,
                             marker_line_width=0))
    # x 轴默认贴在主图底边，日期刻度会夹在主图和柱状窗口之间
    fig.update_layout(
        height=880, barmode="overlay",
        legend2=dict(orientation="h", x=0, y=0.245, yanchor="bottom", font=dict(color="#ddd")),
        xaxis=dict(anchor="y20"),
        yaxis=dict(domain=[0.30, 1.0]),
        yaxis20=dict(domain=[0.0, 0.24], anchor="x", side="left", title="单季 $",
                     showgrid=True, gridcolor="#2a2a2a", zeroline=True, zerolinecolor="#888"),
    )

segs = _segments(*_monthly(px["date"], px[px_key]), stall_months) if seg_on else []
for sg in segs:
    fig.add_vrect(x0=sg["t0"], x1=sg["t1"], layer="below", line_width=0, opacity=0.13,
                  fillcolor="#e8c33a" if sg["kind"] == "stall" else "#2ca02c")

_, scale_col = st.columns([6, 1])
with scale_col:
    st.radio("美元序列坐标轴", ["Linear", "Log"], key="fund_chart_scale",
             horizontal=True, label_visibility="collapsed",
             help="控制 FCF/经营现金流/毛利润/净利润/营收/EPS 这几条 $ 序列走线性还是对数轴；"
                  "股价固定 log，资本开支固定线性，不受此开关影响。"
                  "下方单季柱状图固定线性，也不受此开关影响。")
st.plotly_chart(fig, use_container_width=True)
if sel_bars and not bar_sel:
    st.caption("当前数据没有单季现金流，柱状窗口不画。yfinance 年报来源的票没有单季数据；"
               "后端刚加字段时按右上角 Clear cache 再刷新。")
if "每股收益(EPS) (TTM,$)" in sel_overlays and d.get("adj_eps"):
    st.caption("EPS 实线是分析师口径的调整后 EPS（yfinance 财报日数据，4 季相加，按财报发布日对齐），"
               "剔除了卖资产亏损、投资浮亏、诉讼和解等一次性项目，市场定价和「超预期/不及预期」看的是它；"
               "点线是会计口径（Sharadar）。两线缺口大 = 那段账面难看主要是一次性项目；"
               "长期都有缺口要警惕——「一次性」是公司自己定性的，年年都有就是经常性成本。")
if tail_from:
    st.caption(f"竖虚线（{tail_from}）右边的基本面点来自 yfinance 季报——Sharadar 已在 2026-06-12 "
               "停更。披露日按该票历史「披露日 − 季度末」中位数估算，可能差几天；"
               "EPS 取季报基本 EPS 四季相加，PE = 估算披露日那周股价 / TTM EPS（Sharadar 是市值 / 净利，"
               "LIN 实测两种算法多数季度差 1% 左右，个别差到 5%，是周线价格和股数口径造成的）；"
               "ROIC / Rule40 / 毛利率 / 毛利润 / 股东总回报率 / 净回购率 / FCF 收益率 / PB 补不了，"
               "那几条线到此为止。"
               "价格线也是从 Sharadar 末日起接的 yfinance。")

# 现金去向：零线上方是钱从哪来，下方是花到哪去。barmode="relative" 正值往上叠、负值往下叠，
# 每根柱子上下两半的差 = 当期现金净变动
FLOWS = [
    ("经营现金流 OCF",     "ocf_usd",         "#2ca02c"),
    ("资本开支",           "capex_usd",       "#c49c94"),
    ("收购（−）/卖业务（+）", "acq_usd",       "#e15759"),
    ("买卖证券",           "invest_usd",      "#4fc3f7"),
    ("借债（+）/还债（−）", "debt_flow_usd",   "#f28e2b"),
    ("发股（+）/回购（−）", "equity_flow_usd", "#9467bd"),
    ("分红",               "div_paid_usd",    "#bcbd22"),
    ("其他",               "cf_other_usd",    "#7f7f7f"),
]
if all(_series(k) is not None for k in ("acq_usd", "debt_flow_usd", "debt_usd")):
    from plotly.subplots import make_subplots
    # 按财报期末摆放：披露日不均匀（PDD 11 月到次年 3 月隔 4 个月、3 月到 5 月只隔 2 个月），
    # 柱子会一边挤一边空
    xc = pd.Series(pd.to_datetime(f.get("reportperiod") or [None] * len(fi))).fillna(pd.Series(fi))
    st.markdown("**💸 钱从哪来、花到哪去（TTM，每根柱子是截至该季度末的过去 4 季合计，按财报期摆放）**")
    figc = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.68, 0.32],
                         vertical_spacing=0.04, specs=[[{}], [{"secondary_y": True}]])
    for label, key, color in FLOWS:
        if (ys := _series(key)) is not None:
            figc.add_trace(go.Bar(x=xc, y=ys, name=label, marker_color=color, marker_line_width=0,
                                  width=75 * 86400000), row=1, col=1)
    figc.add_trace(go.Scatter(x=xc, y=f.get("fcf_usd"), name="自由现金流 FCF", mode="lines",
                              line=dict(color="#17becf", width=2)), row=1, col=1)
    debt = pd.Series(f["debt_usd"], dtype=float)
    net_debt = debt - pd.Series(f.get("cash_usd"), dtype=float)
    fcf_s = pd.Series(f.get("fcf_usd"), dtype=float)
    # FCF ≤ 0 时「几年还清」没有意义；净现金（净债务为负）记 0
    payback = (net_debt.clip(lower=0) / fcf_s.where(fcf_s > 0)).where(net_debt.notna())
    figc.add_trace(go.Scatter(x=xc, y=debt, name="总债务", fill="tozeroy", mode="lines",
                              line=dict(color="#f28e2b", width=0.5), fillcolor="rgba(242,142,43,0.25)"),
                   row=2, col=1)
    figc.add_trace(go.Scatter(x=xc, y=net_debt, name="净债务（债务 − 现金）", mode="lines",
                              line=dict(color="#f28e2b", width=2)), row=2, col=1)
    figc.add_trace(go.Scatter(x=xc, y=payback, name="净债务 ÷ FCF（几年还清，右轴）", mode="lines",
                              line=dict(color="#ddd", width=1.2, dash="dash")),
                   row=2, col=1, secondary_y=True)
    pb_vals = payback.dropna()
    figc.update_yaxes(title_text="年", secondary_y=True, row=2, col=1, showgrid=False,
                      range=[0, min(float(pb_vals.quantile(0.95)) * 1.2, 15)] if len(pb_vals) else None)
    figc.update_yaxes(title_text="TTM $", row=1, col=1, gridcolor="#2a2a2a",
                      zeroline=True, zerolinecolor="#888")
    figc.update_yaxes(title_text="$", row=2, col=1, secondary_y=False, gridcolor="#2a2a2a")
    figc.update_xaxes(gridcolor="#2a2a2a")
    figc.update_layout(barmode="relative", height=620, hovermode="x unified",
                       plot_bgcolor="#111", paper_bgcolor="#111", font=dict(color="#ddd"),
                       legend=dict(orientation="h", y=1.06), margin=dict(l=50, r=50, t=40, b=40))
    st.plotly_chart(figc, use_container_width=True)
    st.caption("上图零线上方是现金来源，下方是去向，同一根柱子上下之差就是当期现金余额的变化。"
               "红色收购大于绿色经营现金流、同时橙色借债冲上去，就是借钱买公司；"
               "之后几年橙色转到零线下方（还债）、下图净债务回落，说明买完靠现金流还掉了。"
               "「其他」含少数股东交易、汇率影响等。下图虚线 = 净债务 ÷ TTM FCF，"
               "FCF 为负时不画，净现金记 0。yfinance 补的尾部季度没有这些字段，柱子到 Sharadar 末日为止。")

if seg_on:
    st.markdown("**🟡 停滞段 / 🟢 趋势段**")
    if not segs:
        st.caption(f"{tk} 在「{stall_months} 个月没收复前高」这个阈值下没切出任何一段"
                   "（要么一路创新高，要么价格历史不够长）。把阈值调小再看。")
    else:
        def _mult(v0, v1):
            if v0 is None or v1 is None or v0 <= 0:
                return "—"
            return "转亏" if v1 <= 0 else f"{v1 / v0:.1f}x"

        def _pe(v):
            return "—" if v is None else ("亏损" if v <= 0 else f"{v:.1f}")

        rows = []
        for sg in segs:
            r0, r1 = (_asof(fi, f.get("revenue_usd"), t) for t in (sg["t0"], sg["t1"]))
            n0, n1 = (_asof(fi, f.get("net_income_usd"), t) for t in (sg["t0"], sg["t1"]))
            p0, p1 = (_asof(fi, f.get("pe"), t) for t in (sg["t0"], sg["t1"]))
            rows.append({
                "类型": "🟡 停滞" if sg["kind"] == "stall" else "🟢 趋势",
                "区间": f"{sg['t0']:%Y-%m} ~ {sg['t1']:%Y-%m}",
                "年数": round(sg["years"], 1),
                f"{px_label}年化": f"{(sg['px1'] / sg['px0']) ** (1 / sg['years']) * 100 - 100:+.1f}%",
                "股价": f"{sg['px1'] / sg['px0']:.1f}x",
                "营收": _mult(r0, r1),
                "净利": _mult(n0, n1),
                "PE 起→止": f"{_pe(p0)} → {_pe(p1)}",
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    st.caption(f"规则：从一个历史新高算起，超过 {stall_months} 个月没收复就判停滞段，其余为趋势段；"
               "不足 2 年的段丢掉，前后同类段合并。被丢掉的短段不上色也不进表，"
               "所以阈值调小后时间轴会出现空档。"
               "营收/净利是 TTM，取段起止当天或之前最后一个已披露点，段首的值可能比段首早几个月。"
               "起点亏损时算不出倍数（显示「—」），终点亏损显示「转亏」。"
               "口径会改分段结果：不含股息时高股息股（KO / JNJ 这类）停滞段明显更长，"
               "两个口径都切一遍再下结论。")

st.divider()
st.subheader("🩺 财务恶化阶段体检")
st.caption("找出 FCF / OCF / 净利掉头向下、营收增速掉档的时段（几项常常叠在一起），"
           "逐段判断像什么问题、股价到底受没受影响。"
           "受没受影响看两把尺子：这次回撤在**这只票自己**的历史回撤里排第几分位，"
           "以及同窗口 SPY 跌了多少——跌幅跟大盘差不多就不是基本面的锅。")

if st.toggle("跑一遍恶化阶段体检", value=True, key="stress_on"):
    c1, c2, c3 = st.columns(3)
    min_drop_pct = c1.slider("金额类跌幅门槛（占峰值 %）", 10, 60, 25, 5, key="stress_drop",
                             help="FCF / OCF / 净利从峰值掉这么多才算一段恶化。"
                                  "另有一道硬门槛：跌掉的绝对额要 ≥ 当期营收的 3%，"
                                  "否则「净利从 0.1 亿掉到 0.01 亿」这种也会被算成 -90% 的大事。")
    min_yoy_pp = c2.slider("营收增速降幅门槛（pp）", 5, 30, 10, 1, key="stress_pp",
                           help="营收同比从局部高点掉这么多个百分点算掉档。")
    pad_m = c3.slider("股价窗口前后各延伸（月）", 0, 9, 3, 1, key="stress_pad",
                      help="股价常常比财报早动。窗口 = 指标见顶前 N 个月 到 指标见底后 N 个月，"
                           "回撤只在这个窗口里量。调大更容易把大盘行情裹进来，调小可能漏掉抢跑的那一段。")

    _px_s = pd.Series(px[px_key], index=pdt, dtype=float)
    try:
        _spy = fetch_close_series("SPY", years=40)
    except Exception:
        _spy = None
    if _spy is None or _spy.empty:
        _spy = None
        st.caption("⚠️ SPY 拉不到，本次只有「自身历史分位」这一把尺子，没有大盘对比。")

    phases, eps, hist = build_phases(f, fi, _px_s, _spy, min_drop_pct=min_drop_pct,
                                     min_yoy_pp=min_yoy_pp, pad_months=pad_m)

    def _f(v, fmt, suffix=""):
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return "—"
        return format(v, fmt) + suffix

    if not phases:
        st.info(f"{tk} 在当前门槛下没切出任何恶化段。把跌幅门槛调小再看。")
    else:
        st.dataframe(pd.DataFrame([{
            "区间": f"{ph['t0']:%Y-%m} ~ {ph['t1']:%Y-%m}" + ("（进行中）" if ph["ongoing"] else ""),
            "坏了哪几项": " ".join(ph["metrics"]),
            "营收(TTM)": _f(ph["rev_chg"], "+.0f", "%"),
            "经营利润率": f"{_f(ph['om0'], '.1f')} → {_f(ph['om1'], '.1f')}%",
            "CapEx/营收": f"{_f(ph['capex0'], '.0f')} → {_f(ph['capex1'], '.0f')}%",
            "最像什么问题": ph["why"],
            f"窗口内{px_label}": _f(ph["ret"], "+.0%"),
            "最大回撤": _f(ph["depth"], ".0%"),
            "历史分位": _f(ph["quantile"], ".0f"),
            "SPY 同期（超额）": f"{_f(ph['spy_depth'], '.0%')}（{_f(ph['excess'], '+.0f')}pp）",
            "结论": ph["verdict"],
        } for ph in phases]), use_container_width=True, hide_index=True)

        def _usd(v):
            return f"{v / 1e9:,.2f}B" if abs(v) >= 1e9 else f"{v / 1e6:,.0f}M"

        with st.expander("逐个指标看：每项各自从哪跌到哪、收复没有"):
            st.dataframe(pd.DataFrame([{
                "指标": e["metric"],
                "见顶": f"{e['t0']:%Y-%m}",
                "见底": f"{e['t1']:%Y-%m}",
                "季数": e["quarters"],
                "峰值 → 谷底": (f"{e['v0']:,.1f}% → {e['v1']:,.1f}%" if e["unit"] == "pp"
                             else f"{_usd(e['v0'])} → {_usd(e['v1'])}"),
                "跌幅": (f"{e['drop']:.0f}pp" if e["unit"] == "pp"
                       else ("亏损扩大" if np.isnan(e["drop"])
                             else (">999%" if e["drop"] > 999 else f"{e['drop']:.0f}%"))),
                "占营收": _f(e["drop_rev"], ".1f", "%"),
                "收复前高": f"{e['recovered']:%Y-%m}" if e["recovered"] is not None else "至今未收复",
            } for e in eps]), use_container_width=True, hide_index=True)

        st.caption(
            f"参照系：{tk} 全历史（{px_label}口径）共 {len(hist)} 次 ≥10% 的回撤，"
            f"中位 {np.median(hist):.0%}，最深 {max(hist):.0%}；"
            f"「历史分位」就是这段的最大回撤在这 {len(hist)} 次里排第几分位。"
            if hist else "参照系：历史回撤样本不足，分位没法算。")
        st.caption("结论口径：分位 ≥75 且比 SPY 多跌 ≥15pp → 「有影响（自身问题）」；"
                   "分位 ≥75 但跟 SPY 差不多 → 「跌得深，但大盘同跌」；"
                   "分位 <40 → 「基本没影响」；中间 → 「影响有限」。"
                   "「最像什么问题」按优先级判：营收在缩 > 经营利润率掉 > 只有 OCF 掉（营运资本/收付时点）"
                   " > 只有净利掉（税/减值/投资损益这类线下项，一次性嫌疑大） > 只有 FCF 掉（多半是加投入）。"
                   "这一栏只用已有的几个字段推，说不清具体是哪笔账——真要定性还得翻那几季财报。"
                   "SPY 用 yfinance 含股息口径，和上面选的股价口径不完全一致，回撤深度的对比不受影响。")

MARGIN_DROP_PP = 0.5

st.divider()
st.subheader("🛒 同店销售 / 客流 / 客单价")
rk = fetch_retail_kpi(tk)
if not rk.get("success"):
    st.caption(f"{tk} 没有这组数据：{rk.get('error')}。目前只覆盖 15 家零售股。")
else:
    q = pd.DataFrame(rk["quarters"])
    q["filing_date"] = pd.to_datetime(q["filing_date"])
    mark = []
    for _, r_ in q.iterrows():
        ct = r_["comp_traffic"]
        if pd.isna(ct) or ct <= 0:
            continue
        now = _asof(fi, f.get("op_margin"), r_["filing_date"])
        ago = _asof(fi, f.get("op_margin"), r_["filing_date"] - pd.Timedelta(days=365))
        if now is not None and ago is not None and now - ago <= -MARGIN_DROP_PP:
            mark.append((r_["filing_date"], ct))

    figk = go.Figure()
    figk.add_trace(go.Bar(x=q["filing_date"], y=q["comp_traffic"], name="客流（交易笔数）",
                          marker_color="#2ca02c",
                          hovertemplate="%{x|%Y-%m-%d}<br>客流 %{y:+.1f}%<extra></extra>"))
    figk.add_trace(go.Bar(x=q["filing_date"], y=q["comp_ticket"], name="客单价",
                          marker_color="#888",
                          hovertemplate="%{x|%Y-%m-%d}<br>客单价 %{y:+.1f}%<extra></extra>"))
    figk.add_trace(go.Scatter(x=q["filing_date"], y=q["comp_sales"], name="同店销售",
                              mode="lines+markers", line=dict(color="#f5c518", width=2),
                              connectgaps=False,
                              hovertemplate="%{x|%Y-%m-%d}<br>同店销售 %{y:+.1f}%<extra></extra>"))
    if mark:
        figk.add_trace(go.Scatter(
            x=[m[0] for m in mark], y=[m[1] + 0.4 for m in mark], mode="markers",
            name="利润率降、客流涨", marker=dict(symbol="triangle-up", size=11, color="#ff7043"),
            hovertemplate="%{x|%Y-%m-%d}<br>利润率同比降 ≥0.5pp，客流仍为正<extra></extra>"))
    figk.add_hline(y=0, line_dash="dash", line_color="#666")
    figk.update_layout(
        height=320, plot_bgcolor="#111", paper_bgcolor="#111", font=dict(color="#ddd"),
        barmode="group", margin=dict(l=50, r=30, t=20, b=40),
        legend=dict(orientation="h", y=1.12),
        xaxis=dict(showgrid=False), yaxis=dict(title="同比 (%)"))
    st.plotly_chart(figk, use_container_width=True)
    st.caption("数据来自 SEC 8-K 财报新闻稿，由大模型提取，并逐条用原文校验过数字。"
               "交易笔数是结账次数，不等于客户人数。"
               "各家口径不同：WMT 取 Walmart U.S. 不含燃油，其余取公司整体。"
               "公司没有披露的季度留空，不插值。"
               f"▲ = 客流为正，且 TTM 经营利润率比一年前低 ≥ {MARGIN_DROP_PP}pp（共 {len(mark)} 个季度）。")

    with st.expander("逐季明细"):
        st.dataframe(pd.DataFrame({
            "财季": q["fiscal_label"], "截止日": q["fiscal_period_end"],
            "披露日": q["filing_date"].dt.strftime("%Y-%m-%d"), "分部": q["segment"],
            "同店销售 %": q["comp_sales"], "客流 %": q["comp_traffic"],
            "客单价 %": q["comp_ticket"], "原文": q["accession"],
        }).iloc[::-1], use_container_width=True, hide_index=True)

st.divider()
st.subheader("🔭 分析师预期修正")
st.caption("数据源：yfinance 一致预期，只覆盖本财年和下一财年——2028 及以后是付费数据。"
           "重点看方向不看绝对值：共识还在上修说明市场对这家公司的预期在变强。")

if st.toggle("加载分析师预期（首次约 5-8 秒，之后走缓存）", value=True, key="est_on"):
    est = fetch_estimates(tk)
    if not est.get("success"):
        st.info(f"{tk} 拿不到分析师预期：{est.get('error')}")
    else:
        fy = [p for p in est["periods"] if p["period"] in ("0y", "+1y")]
        cols = st.columns(len(fy) + 1)
        for c, p in zip(cols, fy):
            cur, d30, d90 = p.get("eps_avg"), p.get("eps_30d"), p.get("eps_90d")
            chg30 = (cur / d30 - 1) * 100 if cur and d30 else None
            chg90 = (cur / d90 - 1) * 100 if cur and d90 else None
            c.metric(f"{p['label']} EPS 共识", f"${cur:,.2f}" if cur else "—",
                     f"{chg30:+.1f}%　近 30 天" if chg30 is not None else None)
            bits = []
            if chg90 is not None:
                bits.append(f"近 90 天 {chg90:+.1f}%")
            up, dn = int(p.get("up_30d") or 0), int(p.get("down_30d") or 0)
            bits.append(f"30 天内 {up} 家上修 / {dn} 家下修")
            if p.get("analysts"):
                bits.append(f"{int(p['analysts'])} 家覆盖")
            c.caption("　·　".join(bits))

        pt, rt = est.get("price_target") or {}, est.get("ratings") or {}
        c = cols[-1]
        if pt.get("mean") and pt.get("current"):
            up_pct = (pt["mean"] / pt["current"] - 1) * 100
            c.metric("目标价均值", f"${pt['mean']:,.0f}", f"{up_pct:+.1f}% 空间")
            c.caption(f"区间 ${pt.get('low', 0):,.0f} – ${pt.get('high', 0):,.0f}　·　"
                      f"现价 ${pt['current']:,.2f}")
        if rt.get("mean"):
            c.caption(f"评级均值 {rt['mean']:.2f}（1=强买 5=强卖）　·　"
                      f"强买 {rt.get('strong_buy') or 0} / 买 {rt.get('buy') or 0} / "
                      f"持有 {rt.get('hold') or 0} / 卖 {(rt.get('sell') or 0) + (rt.get('strong_sell') or 0)}")

        # 两个财年 EPS 量级不同，统一归一到「相对 90 天前的 %」才能同图比斜率
        STEPS = [("eps_90d", -90), ("eps_60d", -60), ("eps_30d", -30),
                 ("eps_7d", -7), ("eps_avg", 0)]
        figr = go.Figure()
        for p, color in zip(fy, ("#1f6fb4", "#ff7f0e")):
            base = p.get("eps_90d")
            if not base:
                continue
            xs, ys = [], []
            for key, off in STEPS:
                v = p.get(key)
                if v:
                    xs.append(off); ys.append((v / base - 1) * 100)
            if len(xs) > 1:
                figr.add_trace(go.Scatter(x=xs, y=ys, name=f"{p['label']} EPS",
                                          mode="lines+markers",
                                          line=dict(color=color, width=2)))
        if figr.data:
            figr.add_hline(y=0, line_dash="dash", line_color="#666", opacity=0.6)
            figr.update_layout(
                height=300, plot_bgcolor="#111", paper_bgcolor="#111",
                font=dict(color="#ddd"), legend=dict(orientation="h", y=1.12),
                margin=dict(l=50, r=30, t=30, b=40), hovermode="x unified",
                xaxis=dict(title="距今天数", showgrid=False),
                yaxis=dict(title="相对 90 天前 (%)", zeroline=False),
            )
            st.plotly_chart(figr, use_container_width=True)

        with st.expander("季度共识明细"):
            q = [p for p in est["periods"] if p["period"] in ("0q", "+1q")]
            st.dataframe(pd.DataFrame([{
                "期间": p["label"],
                "EPS 共识": p.get("eps_avg"),
                "30 天前": p.get("eps_30d"),
                "90 天前": p.get("eps_90d"),
                "上修(30天)": p.get("up_30d"),
                "下修(30天)": p.get("down_30d"),
                "营收共识": p.get("rev_avg"),
                "同比": p.get("rev_growth"),
            } for p in q]), use_container_width=True, hide_index=True)

        qs = fetch_estimate_quarters(tk)
        rows = [e for e in (qs.get("quarters") or [])
                if e.get("revision_90d_pct") is not None]
        if rows:
            ys = [e["revision_90d_pct"] for e in rows]
            up = sum(1 for v in ys if v > 0)
            st.markdown("**历史每季的 90 天修正**")
            st.caption(f"数据源：Alpha Vantage，覆盖 {rows[0]['period_date']} 至今。"
                       f"每根柱子是那个季度临近财报时、分析师相对 90 天前把预期改了多少。"
                       f"　·　{len(ys)} 个季度里 {up} 个上修、{len(ys) - up} 个下修")
            figq = go.Figure(go.Bar(
                x=[e["period_date"] for e in rows], y=ys,
                marker_color=["#2ca02c" if v >= 0 else "#d62728" for v in ys],
                hovertemplate="%{x}<br>修正 %{y:+.1f}%<extra></extra>"))
            figq.update_layout(
                height=280, plot_bgcolor="#111", paper_bgcolor="#111",
                font=dict(color="#ddd"), showlegend=False,
                margin=dict(l=50, r=30, t=20, b=40),
                xaxis=dict(showgrid=False),
                yaxis=dict(title="相对 90 天前 (%)", zeroline=True, zerolinecolor="#666"),
            )
            st.plotly_chart(figq, use_container_width=True)
        elif qs.get("error"):
            st.caption(f"历史季度预期暂不可用：{qs['error']}")

        hist = est.get("history") or []
        if len(hist) > 1:
            with st.expander(f"自攒快照历史（{len(hist)} 份）"):
                st.caption("每次打开本页都会存一份当天的共识，跑久了就有了自己的时点预期历史。")
                st.dataframe(pd.DataFrame(hist), use_container_width=True, hide_index=True)
        st.caption(f"快照日期 {est.get('snapshot_date')}")
