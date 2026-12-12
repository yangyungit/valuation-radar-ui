import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from api_client import (
    clear_valuation_caches,
    fetch_benchmark_tickers,
    fetch_valuation_aggregate,
    fetch_valuation_buffett,
    fetch_valuation_cape,
    fetch_valuation_concentration,
    fetch_valuation_history,
    fetch_valuation_lookup,
    fetch_valuation_members,
    fetch_valuation_sector_history,
    fetch_valuation_snapshot,
    fetch_valuation_universe,
)

st.set_page_config(page_title="行业 PE", layout="wide", page_icon="📐")
st.title("📐 行业估值分位")
st.caption("同一个 PE 在不同行业含义完全不同。先看同行分布，再判断贵贱。分位数只统计正值样本，亏损公司单列。")

# 跨行业对照默认组：消费/科技/金融/能源/医药各拿一个典型，撑开估值区间
DEFAULT_PEERS = [
    "Semiconductors", "Software - Infrastructure", "Software - Application",
    "Consumer Electronics", "Internet Content & Information", "Discount Stores",
    "Beverages - Non-Alcoholic", "Banks - Diversified", "Oil & Gas Integrated",
    "Utilities - Regulated Electric", "Drug Manufacturers - General",
    "Aerospace & Defense", "Auto Manufacturers",
]
CRISES = [
    ("2000-03", "2002-10", "互联网泡沫"),
    ("2007-10", "2009-03", "金融危机"),
    ("2020-02", "2020-04", "疫情"),
    ("2022-01", "2022-10", "加息"),
]
SECTOR_COLORS = {
    "Technology": "#1f77b4", "Consumer Cyclical": "#ff7f0e",
    "Consumer Defensive": "#2ca02c", "Financial Services": "#9467bd",
    "Energy": "#8c564b", "Utilities": "#7f7f7f", "Healthcare": "#e377c2",
    "Industrials": "#17becf", "Real Estate": "#bcbd22",
    "Basic Materials": "#d62728", "Communication Services": "#aec7e8",
}
SECTOR_ZH = {
    "Technology": "科技", "Consumer Cyclical": "可选消费",
    "Consumer Defensive": "必选消费", "Financial Services": "金融",
    "Energy": "能源", "Utilities": "公用事业", "Healthcare": "医疗",
    "Industrials": "工业", "Real Estate": "房地产",
    "Basic Materials": "原材料", "Communication Services": "通讯服务",
}
# Morningstar 细分行业英文名 → 中文简称，仅用于展示，接口参数仍传英文原名
INDUSTRY_ZH = {
    "Advertising Agencies": "广告代理", "Aerospace & Defense": "航空航天与国防",
    "Agricultural Inputs": "农业投入品", "Airlines": "航空公司",
    "Airports & Air Services": "机场与航空服务", "Apparel Manufacturing": "服装制造",
    "Apparel Retail": "服装零售", "Asset Management": "资产管理",
    "Auto & Truck Dealerships": "汽车经销商", "Auto Manufacturers": "汽车制造",
    "Auto Parts": "汽车零部件", "Banks - Diversified": "银行-综合",
    "Banks - Regional": "银行-区域", "Beverages - Brewers": "饮料-啤酒",
    "Beverages - Non-Alcoholic": "饮料-无酒精", "Biotechnology": "生物科技",
    "Building Materials": "建材", "Building Products & Equipment": "建筑产品与设备",
    "Capital Markets": "资本市场", "Communication Equipment": "通信设备",
    "Computer Hardware": "计算机硬件", "Conglomerates": "综合企业",
    "Consulting Services": "咨询服务", "Consumer Electronics": "消费电子",
    "Credit Services": "信贷服务", "Diagnostics & Research": "诊断与研究",
    "Discount Stores": "折扣零售", "Drug Manufacturers - General": "制药-综合",
    "Drug Manufacturers - Specialty & Generic": "制药-专科与仿制",
    "Education & Training Services": "教育培训",
    "Electrical Equipment & Parts": "电气设备与零件", "Electronic Components": "电子元件",
    "Electronic Gaming & Multimedia": "电子游戏与多媒体", "Engineering & Construction": "工程建筑",
    "Entertainment": "娱乐", "Farm & Heavy Construction Machinery": "农用与重型机械",
    "Financial Data & Stock Exchanges": "金融数据与交易所", "Food Distribution": "食品经销",
    "Footwear & Accessories": "鞋类与配饰", "Furnishings Fixtures & Appliances": "家具家电",
    "Gambling": "博彩", "Gold": "黄金", "Health Information Services": "医疗信息服务",
    "Healthcare Plans": "医保计划", "Household & Personal Products": "家庭与个人用品",
    "Industrial Distribution": "工业分销", "Information Technology Services": "IT 服务",
    "Insurance - Diversified": "保险-综合", "Insurance - Life": "保险-寿险",
    "Insurance - Property & Casualty": "保险-财产与意外", "Insurance - Reinsurance": "保险-再保险",
    "Insurance - Specialty": "保险-专业", "Insurance Brokers": "保险经纪",
    "Integrated Freight & Logistics": "综合货运物流",
    "Internet Content & Information": "互联网内容与信息", "Internet Retail": "互联网零售",
    "Leisure": "休闲", "Lodging": "酒店住宿", "Marine Shipping": "海运",
    "Medical Care Facilities": "医疗机构", "Medical Devices": "医疗器械",
    "Medical Instruments & Supplies": "医疗仪器与耗材", "Metal Fabrication": "金属加工",
    "Oil & Gas Drilling": "油气钻探", "Oil & Gas E&P": "油气勘探开发",
    "Oil & Gas Equipment & Services": "油气设备与服务", "Oil & Gas Integrated": "油气综合",
    "Oil & Gas Midstream": "油气中游", "Oil & Gas Refining & Marketing": "油气炼化销售",
    "Other Industrial Metals & Mining": "其他工业金属与采矿", "Packaged Foods": "包装食品",
    "Packaging & Containers": "包装容器", "Personal Services": "个人服务",
    "Pollution & Treatment Controls": "污染治理", "REIT - Diversified": "REIT-综合",
    "REIT - Healthcare Facilities": "REIT-医疗设施", "REIT - Hotel & Motel": "REIT-酒店",
    "REIT - Industrial": "REIT-工业", "REIT - Mortgage": "REIT-抵押",
    "REIT - Office": "REIT-写字楼", "REIT - Residential": "REIT-住宅",
    "REIT - Retail": "REIT-零售", "REIT - Specialty": "REIT-专业",
    "Railroads": "铁路", "Real Estate Services": "房地产服务",
    "Recreational Vehicles": "休闲车", "Rental & Leasing Services": "租赁服务",
    "Residential Construction": "住宅建筑", "Resorts & Casinos": "度假村与赌场",
    "Restaurants": "餐饮", "Scientific & Technical Instruments": "科学与技术仪器",
    "Security & Protection Services": "安防服务",
    "Semiconductor Equipment & Materials": "半导体设备与材料", "Semiconductors": "半导体",
    "Software - Application": "软件-应用", "Software - Infrastructure": "软件-基础设施",
    "Solar": "太阳能", "Specialty Business Services": "专业商业服务",
    "Specialty Chemicals": "特种化学品", "Specialty Industrial Machinery": "专用工业机械",
    "Specialty Retail": "专业零售", "Staffing & Employment Services": "人力资源服务",
    "Steel": "钢铁", "Telecom Services": "电信服务", "Tools & Accessories": "工具配件",
    "Travel Services": "旅游服务", "Trucking": "卡车运输",
    "Utilities - Diversified": "公用事业-综合",
    "Utilities - Independent Power Producers": "公用事业-独立电力",
    "Utilities - Regulated Electric": "公用事业-电力监管",
    "Utilities - Regulated Gas": "公用事业-燃气监管",
    "Utilities - Regulated Water": "公用事业-水务监管",
    "Utilities - Renewable": "公用事业-可再生能源", "Waste Management": "废物管理",
}


def zh(name):
    """行业/大类英文名 → 中文简称，查不到就原样返回。"""
    return INDUSTRY_ZH.get(name) or SECTOR_ZH.get(name) or name


def loss_fill(ratio):
    """亏损占比 → 箱体填色，蓝到橙。分位数只算正值样本，光看箱体位置看不出半个行业在亏。"""
    t = min(max(ratio or 0, 0) / 0.5, 1.0)
    r, g, b = (round(a + (z - a) * t) for a, z in ((158, 240), (202, 148), (225, 88)))
    return f"rgba({r},{g},{b},0.6)"

with st.sidebar:
    if st.button("🔄 清除缓存"):
        clear_valuation_caches()
        st.rerun()

uni = fetch_valuation_universe()
if not uni.get("success"):
    st.error(f"拿不到行业名单：{uni.get('error', '')}")
    st.info("后端缺预计算表的话，跑一次 `valuation-radar/scripts/build_industry_valuation.py`。")
    st.stop()

metrics = uni["metrics"]
c1, c2, c3 = st.columns([1.1, 1.2, 2.4])
with c1:
    metric_keys = list(metrics.keys())
    metric = st.selectbox("指标", metric_keys, format_func=lambda k: metrics[k])
with c2:
    ticker = st.text_input("对标个股", value="TSLA", placeholder="美股代码").strip().upper()
with c3:
    live_as_of = uni.get("live_as_of")
    if live_as_of:
        fresh = f"当期 {live_as_of} 实时｜历史截至 {uni['as_of']}"
    else:
        fresh = f"数据截止 {uni['as_of']}（Sharadar 买断到此为止）"
    st.markdown(
        f"<div style='font-size:13px;color:#888;padding-top:32px'>{fresh}</div>",
        unsafe_allow_html=True,
    )

info = fetch_valuation_lookup(ticker) if ticker else {"success": False}
if ticker and not info.get("success"):
    st.warning(f"{ticker} 不在母体里，只看行业分布。（母体 = 美国交易所普通股 + ADR）")
home = info.get("industry") if info.get("success") else None

if home:
    st.markdown(
        f"<div style='font-size:15px;padding:6px 0'>"
        f"<b>{info['ticker']}</b> {info['name']} — 归类 <b>{zh(info['sector'])} / {zh(home)}</b></div>",
        unsafe_allow_html=True,
    )

if ticker:
    bm = fetch_benchmark_tickers((ticker,))
    row = (bm.get("rows") or [{}])[0] if bm.get("success") else {}
    if row.get("found"):
        us, gl = row["industry_us"], row["industry_global"]
        def _x(v): return "—" if v is None else f"{v:.1f}x"
        def _p(v): return "—" if v is None else f"{v * 100:.1f}%"
        src = "按代码" if row["source"] in ("ticker", "suffix", "override") else f"按行业近似（纯度 {row['purity']:.0%}）"
        st.markdown(f"**达莫达兰 {bm['edition']} 版行业基准** — {row['industry']}（{src}）")
        st.dataframe(pd.DataFrame([
            {"范围": f"美国（{us['n_firms']} 家）", "当前 PE": _x(us["pe_current"]), "预期 PE": _x(us["pe_forward"]),
             "EV/EBITDA": _x(us["ev_ebitda"]), "PB": _x(us["pbv"]),
             "股权成本": _p(us["cost_of_equity"]), "WACC": _p(us["wacc"])},
            {"范围": f"全球（{gl['n_firms']} 家）", "当前 PE": _x(gl["pe_current"]), "预期 PE": _x(gl["pe_forward"]),
             "EV/EBITDA": _x(gl["ev_ebitda"]), "PB": _x(gl["pbv"]),
             "股权成本": _p(gl["cost_of_equity"]), "WACC": _p(gl["wacc"])},
        ]), hide_index=True, use_container_width=True)
        st.caption("达莫达兰倍数是行业加总口径（总市值 ÷ 总利润），巨头权重大，和上面按中位数算的分位带不是一回事。"
                   f"数据截至 {bm['company_target']} 的近 12 个月，每年 1 月更新。")

# ============ 图 A：当期横截面 ============
st.subheader("当期各行业分布")

picks = list(DEFAULT_PEERS)
if home and home not in picks:
    picks.insert(0, home)
picks = [p for p in picks if p in uni["industries"]]
picks = st.multiselect("对照行业", uni["industries"], default=picks, format_func=zh)

# 消费电子这类细分行业当期同行不足 5 家，后端不输出分位数，home 压根不在候选名单里。
# 不说明的话页面会静默把历史区间落到排序第一的无关行业（AAPL 曾被拿去和油气综合对比）。
home_sector = info.get("sector") if info.get("success") else None
thin = bool(home) and home not in uni["industries"]
if thin:
    st.warning(
        f"{zh(home)}当期同行不到 5 家（市值 ≥ $2B 且盈利），算不出行业分位。"
        f"下面横截面图里没有这个箱体、{ticker} 也不画点；"
        f"历史区间已退回 {zh(home_sector)} 大类。"
    )

if not picks:
    st.info("选至少一个行业。")
    st.stop()

snap = fetch_valuation_snapshot(metric, "industry")
mem = fetch_valuation_members(tuple(sorted(picks)), metric, "industry")
band_df = pd.DataFrame(snap.get("rows", []))
mem_df = pd.DataFrame(mem.get("rows", []))

if band_df.empty:
    st.error("当期没有任何行业满足样本门槛。")
    st.stop()

band_df = band_df[band_df["group_name"].isin(picks)].copy()
for col in ("p10", "p25", "p50", "p75", "p90"):
    band_df[col] = band_df[col].astype(float)
band_df = band_df.dropna(subset=["p25", "p50", "p75"]).sort_values("p50")
order = band_df["group_name"].tolist()
order_zh = [zh(o) for o in order]

fig_a = go.Figure()
for _, r in band_df.iterrows():
    loss = int(round(r["loss_ratio"] * r["n_total"]))
    name_zh = zh(r["group_name"])
    fig_a.add_trace(go.Box(
        x=[name_zh], q1=[r["p25"]], median=[r["p50"]], q3=[r["p75"]],
        lowerfence=[r["p10"]], upperfence=[r["p90"]],
        name=name_zh, showlegend=False,
        marker_color="#4a7ba7", fillcolor=loss_fill(r["loss_ratio"]), line_width=1.4,
        hovertext=(f"{name_zh}<br>中位 {r['p50']:.1f}｜"
                   f"25-75 {r['p25']:.1f}-{r['p75']:.1f}<br>"
                   f"样本 {int(r['n_pos'])} 家｜亏损 {loss}/{int(r['n_total'])}"),
        hoverinfo="text",
    ))
    # 中位线用粗横杠标记叠在箱体上，plotly box 本身不支持单独加粗 median
    fig_a.add_trace(go.Scatter(
        x=[name_zh], y=[r["p50"]], mode="markers", showlegend=False, hoverinfo="skip",
        marker=dict(symbol="line-ew", size=34, line=dict(color="#c0392b", width=3)),
    ))

star_note = ""
if not mem_df.empty:
    mem_df = mem_df[mem_df["industry"].isin(order)].copy()
    mem_df["industry_zh"] = mem_df["industry"].map(zh)
    mem_df["value"] = mem_df["value"].astype(float)
    pts = mem_df[mem_df["value"] > 0].dropna(subset=["value"])
    dots = pts[pts["ticker"] != ticker]
    fig_a.add_trace(go.Scatter(
        x=dots["industry_zh"], y=dots["value"], mode="markers", name="成分股",
        marker=dict(size=6, color="rgba(120,120,120,0.55)"),
        customdata=dots[["ticker", "name"]].values,
        hovertemplate="%{customdata[0]} %{customdata[1]}<br>%{y:.1f}x<extra></extra>",
    ))
    star = pts[pts["ticker"] == ticker]
    if not star.empty:
        fig_a.add_trace(go.Scatter(
            x=star["industry_zh"], y=star["value"], mode="markers+text", name=ticker,
            marker=dict(size=17, color="#d62728", symbol="star",
                        line=dict(width=1, color="#000")),
            text=[f"  {ticker} {star.iloc[0]['value']:.0f}x"], textposition="middle right",
            textfont=dict(size=13, color="#d62728"),
            hovertemplate=f"{ticker}<br>%{{y:.1f}}x<extra></extra>",
        ))
    elif ticker:
        # 亏损股在图上没有点，不提示的话会以为图坏了
        raw = mem_df[mem_df["ticker"] == ticker]
        if not raw.empty and raw.iloc[0].get("is_loss"):
            v = raw.iloc[0]["value"]
            shown = f"为 {v:.1f}" if pd.notna(v) else "算不出来"
            star_note = f"{ticker} 当期亏损（{metrics[metric]} {shown}），图上不画点。"
        elif home in order:
            star_note = f"{ticker} 当期缺{metrics[metric]}数据，或市值低于 $2B 门槛。"

fig_a.update_layout(
    height=520, yaxis_type="log", yaxis_title=f"{metrics[metric]}（对数轴）",
    xaxis=dict(categoryorder="array", categoryarray=order_zh, tickangle=-28),
    margin=dict(l=10, r=10, t=30, b=10), hovermode="closest",
)
st.plotly_chart(fig_a, use_container_width=True)

if star_note:
    st.info(star_note)

lo, hi = band_df.iloc[0], band_df.iloc[-1]
sick = band_df.loc[band_df["loss_ratio"].idxmax()]
st.markdown(
    f"<div style='font-size:13px;color:#666'>最便宜 {zh(lo['group_name'])} 中位 {lo['p50']:.1f}x，"
    f"最贵 {zh(hi['group_name'])} 中位 {hi['p50']:.1f}x，差 {hi['p50'] / lo['p50']:.1f} 倍。"
    f"箱体 = 25-75 分位，须 = 10-90 分位；<b>颜色越橙 = 亏损公司越多</b>"
    f"（亏得最多的 {zh(sick['group_name'])}，{int(round(sick['loss_ratio'] * sick['n_total']))}/"
    f"{int(sick['n_total'])} 家在亏，这些公司不进分位数计算）。</div>",
    unsafe_allow_html=True,
)

# ============ 图 B：历史分位带 ============
st.divider()
st.subheader("历史走势：同业区间 + 个股")

fallback = home_sector if thin and home_sector in uni["sectors"] else None
opts = ([("sector", fallback)] if fallback else []) + [("industry", o) for o in order]

h1, h2 = st.columns([2.6, 1])
with h1:
    focus_level, focus = st.selectbox(
        "行业", opts,
        index=0 if fallback else (order.index(home) if home in order else 0),
        format_func=lambda o: zh(o[1]) + ("（大类）" if o[0] == "sector" else ""),
    )
with h2:
    start = st.selectbox("起点", ["2015-01", "2010-01", "2005-01", "2000-01"], index=0)

peer = "同业" if focus_level == "industry" else "大类同行"
hist = fetch_valuation_history(focus, metric, focus_level, ticker or None, start)
if not hist.get("success"):
    st.warning(hist.get("error", "拿不到历史"))
else:
    b = pd.DataFrame(hist["band"])
    b["ym"] = pd.to_datetime(b["ym"])
    for col in ("p25", "p50", "p75"):
        b[col] = b[col].astype(float)
    b = b.dropna(subset=["p25", "p50", "p75"])

    fig_b = go.Figure()
    fig_b.add_trace(go.Scatter(x=b["ym"], y=b["p75"], mode="lines", name="75 分位",
                               line=dict(width=0), showlegend=False, hoverinfo="skip"))
    fig_b.add_trace(go.Scatter(x=b["ym"], y=b["p25"], mode="lines", name=f"{peer} 25-75 分位",
                               line=dict(width=0), fill="tonexty",
                               fillcolor="rgba(158,202,225,0.45)", hoverinfo="skip"))
    fig_b.add_trace(go.Scatter(x=b["ym"], y=b["p50"], mode="lines", name=f"{peer}中位数",
                               line=dict(color="#1a4d7a", width=2.2),
                               hovertemplate="%{x|%Y-%m} 中位 %{y:.1f}x<extra></extra>"))

    line = pd.DataFrame(hist.get("ticker_line", []))
    if not line.empty:
        line["ym"] = pd.to_datetime(line["ym"])
        line["value"] = line["value"].astype(float)
        fig_b.add_trace(go.Scatter(x=line["ym"], y=line["value"], mode="lines", name=ticker,
                                   line=dict(color="#d62728", width=2),
                                   connectgaps=False,
                                   hovertemplate="%{x|%Y-%m} " + ticker + " %{y:.1f}x<extra></extra>"))

    # 中位数被幸存者偏差抹平（能源 2016 年 61% 在亏，中位数却和景气顶部一样），
    # 亏损占比挂右轴单独画一条，才看得出行业是不是在恶化
    if "loss_ratio" in b.columns and b["loss_ratio"].notna().any():
        fig_b.add_trace(go.Scatter(
            x=b["ym"], y=b["loss_ratio"].astype(float) * 100, mode="lines",
            name="亏损公司占比（右轴）", yaxis="y2",
            line=dict(color="#c97b3c", width=1.5, dash="dot"),
            hovertemplate="%{y:.0f}% 的公司在亏<extra></extra>"))

    fig_b.update_layout(height=420, yaxis_type="log",
                        yaxis_title=f"{metrics[metric]}（对数轴）",
                        yaxis2=dict(title="亏损占比 %", overlaying="y", side="right",
                                    range=[0, 100], showgrid=False, ticksuffix="%"),
                        margin=dict(l=10, r=10, t=30, b=10), hovermode="x unified",
                        legend=dict(orientation="h", y=1.08, x=0))
    st.plotly_chart(fig_b, use_container_width=True)

    note = f"红线断开 = 当月{metrics[metric]}为负（亏损）。"
    tail = b.dropna(subset=["loss_ratio"]) if "loss_ratio" in b.columns else b.iloc[0:0]
    if not tail.empty:
        last = tail.iloc[-1]
        note += (f" {zh(focus)}当期 {int(round(last['loss_ratio'] * last['n_total']))}/"
                 f"{int(last['n_total'])} 家在亏，只有 {int(last['n_pos'])} 家进了分位数计算。")
    if not line.empty and line["value"].notna().any():
        cur = line["value"].dropna().iloc[-1]
        rank = (line["value"].dropna() <= cur).mean() * 100
        note += f" {ticker} 当前 {cur:.0f}x，处于自己 {start} 以来的 {rank:.0f}% 分位。"
    if hist.get("live_from"):
        note += (f" 最后一段连到 {hist['live_from']} 的实时值，"
                 f"中间月份 Sharadar 停更后补不上，是直线连过去的。")
    st.markdown(f"<div style='font-size:13px;color:#666'>{note}</div>", unsafe_allow_html=True)

# ============ 图 B2：个股溢价 ============
agg = fetch_valuation_aggregate(ticker or None)
prem = agg.get("premium") if agg.get("success") else None
if prem:
    st.markdown(f"**{prem['ticker']} 比自己所在大类（{zh(prem['sector'])}）贵几倍**")
    px_ = pd.Series(prem["ratio"], index=pd.to_datetime(prem["index"])).astype(float).dropna()
    fig_p = go.Figure(go.Scatter(x=px_.index, y=px_, mode="lines", line=dict(color="#d62728", width=2),
                                 hovertemplate="%{x|%Y-%m} %{y:.2f} 倍<extra></extra>"))
    fig_p.add_hline(y=1, line=dict(color="gray", dash="dot"),
                    annotation_text=f"1 倍 = 和{zh(prem['sector'])}整体一样贵", annotation_position="bottom right")
    fig_p.update_layout(height=320, yaxis_title="个股市盈率 ÷ 大类整体市盈率",
                        margin=dict(l=10, r=10, t=20, b=10), hovermode="x unified")
    st.plotly_chart(fig_p, use_container_width=True)
    st.markdown(f"<div style='font-size:13px;color:#666'>现在 {prem['now']:.1f} 倍，处于它自己历史的 "
                f"{prem['pct']:.0f}% 分位。两边市盈率都用 3 年平均利润算，截至 {agg['as_of']}。</div>",
                unsafe_allow_html=True)

# ============ 图 C：大环境 ============
st.divider()
st.subheader("整个市场贵不贵")
st.caption("按市值加权：所有市值 ≥ 20 亿美元公司的总市值 ÷ 总利润，亏损公司也算进分母。"
           "粗红线分母用过去 3 年平均利润，利润塌方的年份不会冒假尖峰。不随顶部指标切换。")
if not agg.get("success"):
    st.warning(agg.get("error", "拿不到整体市盈率"))
else:
    aidx = pd.to_datetime(pd.Series(agg["index"]))
    mk = {k: pd.Series(v, index=aidx).astype(float) for k, v in agg["market"].items()}
    fig_t = go.Figure()
    for key, name, style, smooth in (
        ("pe_1y", "整体市盈率（当年利润）", dict(color="#c0392b", width=1), True),
        ("pe_3y", "整体市盈率（3 年平均利润）", dict(color="#c0392b", width=2.4), False),
        ("pe_median", "典型公司（中位数）", dict(color="#1a4d7a", width=1.6), True),
    ):
        s = mk[key].rolling(3, min_periods=1).mean() if smooth else mk[key]
        s = s.dropna()
        fig_t.add_trace(go.Scatter(x=s.index, y=s, mode="lines", name=name, line=style,
                                   opacity=0.45 if key == "pe_1y" else 1.0,
                                   hovertemplate="%{x|%Y-%m} " + name + " %{y:.1f}x<extra></extra>"))
    now = agg["market_now"]
    if now.get("peak_ym"):
        fig_t.add_annotation(x=pd.Timestamp(now["peak_ym"]), y=now["peak_pe_3y"],
                             text=f"{now['peak_ym']} {now['peak_pe_3y']:.0f} 倍", showarrow=True)
    if pd.notna(mk["pe_3y"].get(pd.Timestamp("2004-01"))):
        fig_t.add_annotation(x=pd.Timestamp("2004-01"), y=mk["pe_3y"][pd.Timestamp("2004-01")],
                             text="2004 年尖峰：2001-02 巨额减值<br>还压在 3 年平均利润里，不是更贵",
                             showarrow=True, ax=90, ay=-10, xanchor="left", font=dict(size=11))
    last3 = mk["pe_3y"].dropna()
    fig_t.add_annotation(x=last3.index[-1], y=last3.iloc[-1], showarrow=True,
                         text=f"现在 {now['pe_3y']:.0f} 倍<br>比 {now['pct']}% 的月份都贵")
    for x0, x1, lab in CRISES:
        fig_t.add_vrect(x0=x0, x1=x1, fillcolor="grey", opacity=0.15, line_width=0,
                        annotation_text=lab, annotation_position="top left",
                        annotation_font_size=13)
    fig_t.update_layout(height=430, yaxis_range=[5, 55], yaxis_title="市盈率",
                        margin=dict(l=10, r=10, t=40, b=10), hovermode="x unified",
                        legend=dict(orientation="h", y=1.08, x=0))
    st.plotly_chart(fig_t, use_container_width=True)
    st.markdown(f"<div style='font-size:13px;color:#666'>粗红线和蓝线之间的距离 = 巨头比典型公司贵出来的部分。"
                f"截至 {agg['as_of']}，不拼实时。</div>", unsafe_allow_html=True)

    st.markdown("**各大类每年年底有多贵**")
    hm = agg["heatmap"]
    rows = hm["rows"]
    fig_h = go.Figure(go.Heatmap(
        z=[r["pct"] for r in rows], x=hm["cols"], y=[zh(r["sector"]) for r in rows],
        text=[[("" if v is None else f"{v:.0f}") for v in r["pe_3y"]] for r in rows],
        texttemplate="%{text}", textfont=dict(size=10),
        colorscale="RdYlBu", reversescale=True, zmin=0, zmax=100,
        colorbar=dict(title="历史分位 %"),
        hovertemplate="%{y} %{x}<br>市盈率 %{text}x｜历史 %{z:.0f}% 分位<extra></extra>",
    ))
    fig_h.update_layout(height=460, yaxis_autorange="reversed",
                        margin=dict(l=10, r=10, t=20, b=10), xaxis_tickangle=-60)
    st.plotly_chart(fig_h, use_container_width=True)
    st.markdown("<div style='font-size:13px;color:#666'>颜色 = 这个大类在自己 1999 年以来历史里的位置"
                "（红 = 最贵，蓝 = 最便宜），格子数字 = 当时整体市盈率（3 年平均利润）。"
                "最右一列是最新月份。</div>", unsafe_allow_html=True)

st.markdown("**Shiller 市盈率（CAPE）：拉长到 1881 年看**")
st.caption("标普指数 ÷ 过去 10 年平均盈利，价格和盈利都先扣通胀。10 年平均把衰退年的盈利塌方抹平，"
           "适合判断未来十年大概能赚多少，不适合判断什么时候跌：1997-99、2017 年后都是贵了好几年还在涨。")
cp = fetch_valuation_cape()
if not cp.get("success"):
    st.warning(cp.get("error", "拿不到 CAPE"))
else:
    cs = pd.Series(cp["cape"], index=pd.to_datetime(pd.Series(cp["index"]))).astype(float)
    cut = pd.Timestamp(cp["splice_from"]) if cp["splice_from"] else cs.index[-1] + pd.Timedelta(days=1)
    old, new = cs[cs.index < cut], cs[cs.index >= cut]
    fig_cp = go.Figure()
    fig_cp.add_trace(go.Scatter(x=old.index, y=old, mode="lines", name="Shiller 原始数据",
                                line=dict(color="#8e44ad", width=1.4),
                                hovertemplate="%{x|%Y-%m} CAPE %{y:.1f}<extra></extra>"))
    if len(new):
        new = pd.concat([old.tail(1), new])
        fig_cp.add_trace(go.Scatter(x=new.index, y=new, mode="lines", name="本地续接（Sharadar 成分股盈利）",
                                    line=dict(color="#8e44ad", width=1.8, dash="dot"),
                                    hovertemplate="%{x|%Y-%m} CAPE %{y:.1f}<extra></extra>"))
    fig_cp.add_hline(y=cp["median"], line_dash="dash", line_color="grey",
                     annotation_text=f"历史中位 {cp['median']:.1f}", annotation_position="bottom left")
    for p in cp["peaks"]:
        fig_cp.add_annotation(x=pd.Timestamp(p["ym"]), y=p["cape"], text=f"{p['ym'][:4]} {p['cape']:.0f}",
                              showarrow=True, ay=-25)
    fig_cp.add_annotation(x=cs.index[-1], y=cp["now"], showarrow=True, ax=-110, ay=70,
                          text=f"现在 {cp['now']:.1f}<br>比 {cp['pct']}% 的月份都贵")
    fig_cp.update_layout(height=400, yaxis_title="CAPE", hovermode="x unified",
                         margin=dict(l=10, r=10, t=40, b=10), legend=dict(orientation="h", y=1.08, x=0))
    st.plotly_chart(fig_cp, use_container_width=True)
    st.markdown(f"<div style='font-size:13px;color:#666'>Shiller 的文件 2024-09 停更，盈利只到 2024-06。{cp['splice_from']} 起的盈利"
                "用本地标普 500 成分股的近 12 个月净利润续上（2010-2024 重叠期比 Shiller 系统性高 2.6%，已扣掉），"
                f"最后一个季度之后盈利持平。截至 {cp['as_of']}，当月价格是月内均价。</div>",
                unsafe_allow_html=True)

st.markdown("**巴菲特指标：市值 ÷ GDP，和它为什么比 CAPE 夸张**")
st.caption("上图是美股市值 ÷ GDP，下图是企业税后利润 ÷ GDP，FRED 季度数据，1950 年起。"
           "GDP 只算美国境内，美股龙头的利润大量来自海外，加上利润占比本身翻了一倍，"
           "巴菲特指标会把这两样都算成「贵」。CAPE 用的是这些公司自己的利润，口径对得上。")
bf = fetch_valuation_buffett()
if not bf.get("success"):
    st.warning(bf.get("error", "拿不到巴菲特指标"))
else:
    bidx = pd.to_datetime(pd.Series(bf["index"]))
    fig_b = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.08, row_heights=[0.6, 0.4])
    for row, key, name, color, unit in (
        (1, "buffett", "市值 ÷ GDP", "#2c7fb8", "%"),
        (2, "profit", "企业税后利润 ÷ GDP", "#41ab5d", "%"),
    ):
        s = pd.Series(bf[key], index=bidx).astype(float).dropna()
        now = bf[f"{key}_now"]
        fig_b.add_trace(go.Scatter(x=s.index, y=s, mode="lines", name=name, line=dict(color=color, width=1.8),
                                   hovertemplate="%{x|%Y-%m} " + name + " %{y:.1f}" + unit + "<extra></extra>"),
                        row=row, col=1)
        fig_b.add_hline(y=now["median"], line_dash="dash", line_color="grey", row=row, col=1,
                        annotation_text=f"1950 年来中位 {now['median']:.1f}{unit}",
                        annotation_position="bottom left")
        for ym, v in now["peaks"].items():
            fig_b.add_annotation(x=pd.Timestamp(ym), y=v, text=f"{ym[:4]} {v:.0f}{unit}",
                                 showarrow=True, ay=-25, row=row, col=1)
        fig_b.add_annotation(x=s.index[-1], y=now["value"], showarrow=True, ax=-150, ay=0, row=row, col=1,
                             text=f"现在 {now['value']:.1f}{unit}<br>比 {now['pct']}% 的季度都高")
    for x0, x1, _ in CRISES[:2]:
        fig_b.add_vrect(x0=x0, x1=x1, fillcolor="grey", opacity=0.15, line_width=0)
    fig_b.update_layout(height=560, hovermode="x unified", showlegend=False,
                        margin=dict(l=10, r=10, t=20, b=10))
    fig_b.update_yaxes(title_text="市值 ÷ GDP（%）", row=1, col=1)
    fig_b.update_yaxes(title_text="利润 ÷ GDP（%）", row=2, col=1)
    st.plotly_chart(fig_b, use_container_width=True)
    st.markdown(f"<div style='font-size:13px;color:#666'>市值用美联储资金流量表的非金融企业股票市值，"
                f"和网上常见的 Wilshire 口径绝对值不同，走势一致。截至 {bf['buffett_now']['q']}。"
                "两张图一起看：只信 CAPE 等于默认现在的高利润率能维持，下图回落多少，巴菲特指标就提醒你股价要多让出多少。</div>",
                unsafe_allow_html=True)

st.subheader("大环境：各大类行业中位数")

sec = fetch_valuation_sector_history(metric, "2000-01")
if not sec.get("success"):
    st.warning(sec.get("error", "拿不到大类历史"))
else:
    idx = pd.to_datetime(pd.Series(sec["index"]))
    fig_c = go.Figure()
    for name in sorted(sec["series"].keys()):
        s = pd.Series(sec["series"][name], index=idx).astype(float)
        s = s.rolling(3, min_periods=1).mean().dropna()
        name_zh = zh(name)
        fig_c.add_trace(go.Scatter(
            x=s.index, y=s, mode="lines", name=name_zh,
            line=dict(width=1.7, color=SECTOR_COLORS.get(name)),
            hovertemplate="%{x|%Y-%m} " + name_zh + " %{y:.1f}x<extra></extra>",
        ))
    for x0, x1, lab in CRISES:
        fig_c.add_vrect(x0=x0, x1=x1, fillcolor="grey", opacity=0.15, line_width=0,
                        annotation_text=lab, annotation_position="top left",
                        annotation_font_size=13)
    fig_c.update_layout(height=430, yaxis_title=f"{metrics[metric]} 中位数",
                        margin=dict(l=10, r=10, t=40, b=10), hovermode="x unified",
                        legend=dict(orientation="h", y=-0.16, font=dict(size=11)))
    st.plotly_chart(fig_c, use_container_width=True)
    st.markdown(
        "<div style='font-size:13px;color:#666'>灰带 = 危机或加息期。"
        "全行业同步下台阶说明是环境问题，不是公司问题。3 个月平滑。</div>",
        unsafe_allow_html=True,
    )

# ============ 图 D：亏损占比 ============
if sec.get("success") and sec.get("loss"):
    st.divider()
    st.subheader("多少公司根本不赚钱")
    st.caption("上面三张图的分位数只统计正值样本，亏损公司全被剔出去了，"
               "中位数因此有幸存者偏差。这张图是被剔掉的那部分。")

    fig_d = go.Figure()
    for name in sorted(sec["loss"].keys()):
        s = pd.Series(sec["loss"][name], index=idx).astype(float) * 100
        s = s.rolling(3, min_periods=1).mean().dropna()
        name_zh = zh(name)
        fig_d.add_trace(go.Scatter(
            x=s.index, y=s, mode="lines", name=name_zh,
            line=dict(width=1.7, color=SECTOR_COLORS.get(name)),
            hovertemplate="%{x|%Y-%m} " + name_zh + " %{y:.0f}% 在亏<extra></extra>",
        ))
    for x0, x1, lab in CRISES:
        fig_d.add_vrect(x0=x0, x1=x1, fillcolor="grey", opacity=0.15, line_width=0,
                        annotation_text=lab, annotation_position="top left",
                        annotation_font_size=13)
    fig_d.add_hline(y=50, line=dict(color="#c0392b", width=1, dash="dash"),
                    annotation_text="一半公司在亏", annotation_position="right",
                    annotation_font_size=11)
    fig_d.update_layout(height=430, yaxis_title="亏损公司占比", yaxis_ticksuffix="%",
                        margin=dict(l=10, r=10, t=40, b=10), hovermode="x unified",
                        legend=dict(orientation="h", y=-0.16, font=dict(size=11)))
    st.plotly_chart(fig_d, use_container_width=True)

    last = {n: v[-1] for n, v in sec["loss"].items() if v and v[-1] is not None}
    top = sorted(last.items(), key=lambda kv: -kv[1])[:3]
    st.markdown(
        "<div style='font-size:13px;color:#666'>当期亏得最多："
        + "、".join(f"{zh(n)} {v * 100:.0f}%" for n, v in top)
        + "。这条线独立于估值：2016-12 能源 61% 公司在亏，"
        "但上图能源中位 PE 是 24.3x，和 2014-06 景气顶部的 25.1x 几乎一样。3 个月平滑。</div>",
        unsafe_allow_html=True,
    )

# ============ 图 E：涨幅集中度 ============
st.divider()
st.subheader("板块涨幅有多集中在巨头身上")
st.caption("市值加权 12 个月收益（≈板块 ETF）减成员收益中位数，正值 = 涨幅集中在巨头。"
           "市值 ≥ $2B、当月至少 8 只成员。这张图不随上面的指标切换。")

conc = fetch_valuation_concentration()
if not conc.get("success"):
    st.warning(conc.get("error", "拿不到集中度数据"))
else:
    cidx = pd.to_datetime(pd.Series(conc["index"]))
    fig_e = go.Figure()
    for name in sorted(conc["gap"].keys()):
        g = pd.Series(conc["gap"][name], index=cidx).astype(float).rolling(3, min_periods=1).mean()
        b = pd.Series(conc["beat"][name], index=cidx).astype(float).rolling(3, min_periods=1).mean()
        df_e = pd.DataFrame({"g": g, "b": b}).dropna(subset=["g"])
        name_zh = zh(name)
        fig_e.add_trace(go.Scatter(
            x=df_e.index, y=df_e["g"], mode="lines", name=name_zh,
            line=dict(width=1.7, color=SECTOR_COLORS.get(name)),
            customdata=df_e[["b"]].values,
            hovertemplate="%{x|%Y-%m} " + name_zh
                          + " %{y:+.1f}pp｜%{customdata[0]:.0f}% 成员跑赢<extra></extra>",
        ))
    # 数据 2005-12 起，互联网泡沫灰带在起点之前，画了会把 x 轴拉回 2000
    for x0, x1, lab in CRISES:
        if x1 < "2006-01":
            continue
        fig_e.add_vrect(x0=x0, x1=x1, fillcolor="grey", opacity=0.15, line_width=0,
                        annotation_text=lab, annotation_position="top left",
                        annotation_font_size=13)
    fig_e.add_hline(y=0, line=dict(color="#c0392b", width=1, dash="dash"),
                    annotation_text="ETF ≈ 典型成员", annotation_position="right",
                    annotation_font_size=11)
    fig_e.update_layout(height=430, yaxis_title="市值加权收益 − 成员中位收益（pp）",
                        margin=dict(l=10, r=10, t=40, b=10), hovermode="x unified",
                        legend=dict(orientation="h", y=-0.16, font=dict(size=11)))
    st.plotly_chart(fig_e, use_container_width=True)

    lastg = {n: v[-1] for n, v in conc["gap"].items() if v and v[-1] is not None}
    lastb = {n: conc["beat"][n][-1] for n in lastg}
    top = sorted(lastg.items(), key=lambda kv: -kv[1])[:3]
    st.markdown(
        "<div style='font-size:13px;color:#666'>gap 高 = 买该板块 ETF ≈ 押巨头；"
        "gap 贴 0 = ETF 和典型成员差不多，买谁都行。当期最集中："
        + "、".join(f"{zh(n)} {v:+.1f}pp（{lastb[n]:.0f}% 成员跑赢）" for n, v in top)
        + "。权重用 12 个月前市值，避免「涨大了权重才大」的循环。"
        "板块王朝页按 ETF 市值加权、行业龙头页按个股动量选票，"
        "两页冠军对不上的根因就是这个差值。3 个月平滑。</div>",
        unsafe_allow_html=True,
    )
