from __future__ import annotations

import functools
import requests
import streamlit as st
import pandas as pd
import yfinance as yf
from datetime import datetime, timedelta
from pathlib import Path
import json
import io
from _yf_session import new_yf_session  # curl_cffi 浏览器指纹，绕 Yahoo 401 Invalid Crumb

# ==========================================
# 1. 核心机密数据获取 (通过 API 向后厨请求)
# ==========================================
import os
import platform

# URL 优先级：环境变量 RADAR_API_URL > USE_LOCAL_API 强制本地 > 默认生产地址
# 本地调试时，请设置 USE_LOCAL_API=true 或 RADAR_API_URL=http://localhost:8000
LOCAL_API_URL = "http://localhost:8000"
DEFAULT_REMOTE_API_URL = "https://valuation-radar-server.onrender.com"
_env_url = os.environ.get("RADAR_API_URL", "").strip()
if _env_url:
    API_BASE_URL = _env_url
elif os.environ.get("USE_LOCAL_API") == "true":
    API_BASE_URL = LOCAL_API_URL
else:
    API_BASE_URL = DEFAULT_REMOTE_API_URL

# 当前连接目标的显式判定，用于页面展示与危险写保护。
IS_LOCAL_API = "localhost" in API_BASE_URL or "127.0.0.1" in API_BASE_URL
IS_PROD_REMOTE = not IS_LOCAL_API


class _EmptyResult(Exception):
    def __init__(self, value):
        self.value = value


def _is_empty(v) -> bool:
    if v is None:
        return True
    if isinstance(v, (pd.DataFrame, pd.Series)):
        return v.empty
    if isinstance(v, (dict, list, tuple, set, str)):
        return len(v) == 0
    return False


def cache_ok(**kwargs):
    """参数同 st.cache_data，但空结果不进缓存。

    本文件的取数函数失败时普遍 except 后返回空表；直接用 st.cache_data 会把这个空表
    缓存一整个 TTL，后端重启或断一次网，页面就空几个小时。
    """
    def deco(fn):
        @functools.wraps(fn)
        def _raise_if_empty(*a, **k):
            v = fn(*a, **k)
            if _is_empty(v):
                raise _EmptyResult(v)
            return v

        cached = st.cache_data(**kwargs)(_raise_if_empty)

        @functools.wraps(fn)
        def wrapper(*a, **k):
            try:
                return cached(*a, **k)
            except _EmptyResult as e:
                return e.value

        wrapper.clear = cached.clear
        return wrapper
    return deco


@cache_ok(ttl=3600)
def fetch_core_data():
    """通过 REST API 获取核心资产字典与研报"""
    try:
        response = requests.get(f"{API_BASE_URL}/api/v1/stock_pool_data", timeout=10)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        # 添加重试机制给 UI 更友好的体验
        st.warning("⚠️ 正在尝试重新连接核心计算引擎...")
        import time
        time.sleep(2)
        try:
            response = requests.get(f"{API_BASE_URL}/api/v1/stock_pool_data", timeout=15)
            response.raise_for_status()
            return response.json()
        except Exception as retry_e:
            st.error(f"🚨 核心引擎彻底失联 (连接 {API_BASE_URL} 失败): {retry_e}")
            st.info("💡 请确保您已经在另一个终端中执行了： `cd valuation-radar && source ../system/venv/bin/activate && python api_server.py`")
            st.stop()
    except Exception as e:
        st.error(f"🚨 发生未知错误: {e}")
        st.stop()

@cache_ok(ttl=3600*4)
def fetch_active_universe() -> dict:
    """ABCD 评分用 active universe(SP500 + NDX100 + ETF 锚池)。
    返回 {ticker: {"name": str, "source": str}};失败返回空 dict 让上层兜底走 MY_POOL。
    """
    try:
        response = requests.get(f"{API_BASE_URL}/api/v1/universe/active", timeout=15)
        response.raise_for_status()
        data = response.json()
        if data.get("success"):
            return data.get("universe", {}) or {}
        st.warning(f"⚠️ active universe API 返回失败: {data.get('error','')}", icon="⚠️")
    except Exception as exc:
        st.warning(f"⚠️ active universe 拉取失败,fallback MY_POOL: {exc}", icon="⚠️")
    return {}


# ==========================================
# 2. 公共市场数据获取 (前端负责拉取公开行情)
# ==========================================
# 架构规范：yfinance 等公开行情数据不属于商业机密，
# 为了减轻 API 服务器压力，公开数据的拉取可以直接在前端执行。
@cache_ok(ttl=3600*4)
def get_global_data(tickers, years=4):
    if not tickers: return pd.DataFrame()
    end_date = datetime.now()
    start_date = end_date - timedelta(days=365*years)
    try:
        data = yf.download(tickers, start=start_date, end=end_date, progress=False, session=new_yf_session())['Close']
        if isinstance(data, pd.DataFrame):
            missing_tickers = [t for t in tickers if t not in data.columns or data[t].isnull().all()]
            if missing_tickers:
                import time as mod_time
                mod_time.sleep(1)
                retry_data = yf.download(missing_tickers, start=start_date, end=end_date, progress=False, session=new_yf_session())
                if 'Close' in retry_data:
                    retry_close = retry_data['Close']
                    if isinstance(retry_close, pd.Series) and len(missing_tickers) == 1:
                        data[missing_tickers[0]] = retry_close
                    elif isinstance(retry_close, pd.DataFrame):
                        for t in missing_tickers:
                            if t in retry_close.columns and not retry_close[t].isnull().all():
                                data[t] = retry_close[t]

        data = data[data.index.dayofweek < 5]
        data = data.reindex(columns=tickers)
        return data.ffill().dropna(how='all')
    except Exception as e:
        return pd.DataFrame()

PRICE_CACHE_DIR = Path(__file__).parent / "data" / "price_cache"


def _yf_close(ticker: str, start, end) -> pd.Series:
    raw = yf.download(ticker, start=start, end=end, progress=False,
                      auto_adjust=True, session=new_yf_session())
    if raw is None or raw.empty or "Close" not in raw:
        raise ValueError(f"yfinance 没返回 {ticker}")
    s = raw["Close"]
    if isinstance(s, pd.DataFrame):
        s = s.iloc[:, 0]
    idx = pd.to_datetime(s.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    s = pd.Series(s.values.astype(float), index=idx).dropna()
    if s.empty:
        raise ValueError(f"yfinance 没返回 {ticker}")
    return s


def _load_local_close(ticker: str) -> tuple[pd.Series | None, pd.Timestamp | None]:
    """本地存的收盘价 + 它覆盖到多早（只有 covered_from 之后的请求才能只补尾）。"""
    path = PRICE_CACHE_DIR / f"{ticker}.parquet"
    if not path.exists():
        return None, None
    try:
        df = pd.read_parquet(path)
        return df["close"], pd.Timestamp(df.attrs["covered_from"])
    except Exception:
        return None, None


def _save_local_close(ticker: str, s: pd.Series, covered_from) -> None:
    PRICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df = s.rename("close").to_frame()
    df.attrs["covered_from"] = pd.Timestamp(covered_from).strftime("%Y-%m-%d")
    tmp = PRICE_CACHE_DIR / f".{ticker}.parquet.tmp"
    df.to_parquet(tmp)
    tmp.replace(PRICE_CACHE_DIR / f"{ticker}.parquet")


@cache_ok(ttl=3600 * 4, show_spinner=False)
def _fetch_close_series_cached(ticker: str, years: int) -> pd.Series:
    # 联网失败要抛异常，不能返回本地旧数据：返回值会被缓存 4 小时，网恢复了也补不上
    end = datetime.now()
    start = pd.Timestamp(end - timedelta(days=int(365.25 * years))).normalize()
    local, covered_from = _load_local_close(ticker)
    if local is None or local.empty or covered_from > start + timedelta(days=7):
        s = _yf_close(ticker, start, end)
        covered_from = start
    else:
        tail = _yf_close(ticker, local.index.max() - timedelta(days=10), end)
        overlap = local.index.intersection(tail.index)
        if overlap.empty:
            raise ValueError(f"{ticker} 本地和新数据没有重叠日期")
        # 复权价会因新分红整体平移，按重叠日的比例把旧历史对齐到新口径
        ratio = float((tail[overlap] / local[overlap]).median())
        s = pd.concat([local[local.index < tail.index.min()] * ratio, tail])
    _save_local_close(ticker, s, covered_from)
    return s[s.index >= start]


def fetch_close_series(ticker: str, years: int = 10) -> pd.Series:
    """单票复权收盘价。不按工作日过滤——BTC/ETH 周末照常交易，滤掉会漏掉跳空。

    与 get_global_data 的区别就在这里，那个函数服务于股票面板，会 dayofweek < 5。
    历史存 data/price_cache/，每次只补最近一段；补不上就返回本地旧数据，
    调用方看末日判断是否过期。
    """
    try:
        return _fetch_close_series_cached(ticker, years)
    except Exception:
        local, _ = _load_local_close(ticker)
        if local is None:
            return pd.Series(dtype=float)
        start = datetime.now() - timedelta(days=int(365.25 * years))
        return local[local.index >= start]


fetch_close_series.clear = _fetch_close_series_cached.clear


def _calc_ttm_div_yield(ticker_obj, price: float) -> float:
    """计算 TTM（过去12个月）真实股息率，适配月度/季度/年度等任意付息频率。"""
    try:
        if price <= 0:
            return 0.0
        divs = ticker_obj.dividends
        if divs is None or divs.empty:
            return 0.0
        cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=400)
        recent = divs[divs.index >= cutoff]
        if recent.empty:
            return 0.0
        ttm_div = float(recent.sum())
        return round(ttm_div / price * 100, 2)
    except Exception:
        return 0.0


@cache_ok(ttl=3600*24)
def get_stock_metadata(tickers):
    """获取市值和 TTM 真实股息率等公开元数据 (10线程并发版)

    div_yield 使用过去12个月真实分红历史计算 TTM 年化股息率，
    正确处理月度/季度/年度等任意付息频率（JEPI/O/STAG 等月度付息资产不再被低估）。
    """
    from concurrent.futures import ThreadPoolExecutor

    def _fetch_one(t):
        try:
            stock = yf.Ticker(t, session=new_yf_session())
            fi = stock.fast_info
            mcap = fi.get('marketCap', 0) or 0
            price = fi.get('regularMarketPrice', 0) or fi.get('previousClose', 1) or 1
            div_yield = _calc_ttm_div_yield(stock, price)
            return t, {"mcap": mcap, "div_yield": div_yield}
        except Exception:
            return t, {"mcap": 0, "div_yield": 0.0}

    metadata = {}
    with ThreadPoolExecutor(max_workers=10) as executor:
        for t, data in executor.map(_fetch_one, tickers):
            metadata[t] = data
    return metadata



@cache_ok(ttl=3600*4)
def get_arena_a_factors(tickers: tuple) -> dict:
    """获取 A 组 ScorecardA 所需避风港因子 (252 日回溯)：
    - fcf_yield:  自由现金流收益率 FCF/MCap (%)，ETF 无 FCF 时回退到股息率
    - div_yield:  TTM 股息率 (%)，供 Z 组复用
    - max_dd_252: 近252日最大回撤 (负数)
    - spy_corr:   与 SPY 日收益率的皮尔逊相关系数
    - ann_vol:    252日年化波动率，供 Z 组复用
    """
    from concurrent.futures import ThreadPoolExecutor
    import numpy as np

    try:
        spy_hist = yf.Ticker("SPY", session=new_yf_session()).history(period="1y")
        if not spy_hist.empty and len(spy_hist) >= 60:
            spy_prices = spy_hist["Close"].dropna().astype(float)
            spy_daily_ret = spy_prices.pct_change().dropna()
        else:
            spy_daily_ret = pd.Series(dtype=float)
    except Exception:
        spy_daily_ret = pd.Series(dtype=float)

    def _fetch_one(t):
        try:
            stock = yf.Ticker(t, session=new_yf_session())
            fi = stock.fast_info
            mcap = fi.get('marketCap', 0) or 0
            price = fi.get('regularMarketPrice', 0) or fi.get('previousClose', 1) or 1
            div_yield = _calc_ttm_div_yield(stock, price)

            # FCF yield: freeCashflow / marketCap as %; fallback to div_yield for ETFs
            fcf_yield = div_yield
            try:
                info = stock.info or {}
                fcf = info.get('freeCashflow')
                mcap_val = info.get('marketCap') or mcap
                if fcf is not None and mcap_val and float(mcap_val) > 0:
                    fcf_yield = max(0.0, float(fcf) / float(mcap_val) * 100.0)
            except Exception:
                pass

            # 2y period to ensure ma60 series has 180+ valid values for ribbon computation
            hist = stock.history(period="2y")
            if hist.empty or len(hist) < 60:
                import time as _sleep_mod
                _sleep_mod.sleep(1.0)
                hist = stock.history(period="1y")
            if hist.empty or len(hist) < 60:
                return t, {"fcf_yield": fcf_yield, "div_yield": div_yield,
                           "max_dd_252": 0.0, "spy_corr": 0.5, "ann_vol": 0.30,
                           "ribbon_score": 0.0, "_fallback": True}

            prices = hist["Close"].dropna().astype(float)

            # Use last 252 days for core metrics to preserve backward compatibility
            prices_1y = prices.iloc[-252:] if len(prices) >= 252 else prices
            daily_ret = prices_1y.pct_change().dropna()

            roll_max = prices_1y.cummax()
            max_dd = float((prices_1y / roll_max - 1.0).min())

            vol = float(daily_ret.std())
            ann_vol = vol * np.sqrt(252) if vol > 1e-9 else 0.30
            if np.isnan(ann_vol) or np.isinf(ann_vol):
                ann_vol = 0.30

            if len(spy_daily_ret) > 30:
                aligned = pd.concat([daily_ret, spy_daily_ret], axis=1).dropna()
                if len(aligned) > 30:
                    spy_corr = float(aligned.iloc[:, 0].corr(aligned.iloc[:, 1]))
                    if np.isnan(spy_corr) or np.isinf(spy_corr):
                        spy_corr = 0.5
                else:
                    spy_corr = 0.5
            else:
                spy_corr = 0.5

            # ── Ribbon Quality Score (0~1) ──────────────────────────────
            ribbon_score = 0.0
            try:
                ma20_series = prices.rolling(20).mean().dropna()
                ma60_series = prices.rolling(60).mean().dropna()
                min_len = min(len(ma20_series), len(ma60_series))
                if min_len >= 80:
                    ma20_s = ma20_series.iloc[-min_len:]
                    ma60_s = ma60_series.iloc[-min_len:]

                    # S1: MA spread stability (30%) — parallel railroad tracks
                    spread = (ma20_s - ma60_s) / ma60_s.replace(0, np.nan)
                    spread_120 = spread.dropna().iloc[-120:]
                    if len(spread_120) >= 30:
                        spread_std = float(spread_120.std())
                        s1 = float(np.clip(1.0 - spread_std / 0.05, 0.0, 1.0))
                    else:
                        s1 = 0.0

                    # S2: Consecutive trend days ma20 > ma60 (35%)
                    cross = (ma20_s > ma60_s).values[::-1]
                    streak = int(np.argmin(cross)) if not np.all(cross) else len(cross)
                    s2 = float(np.clip(streak / 252.0, 0.0, 1.0))

                    # S3: Slope stability of ma60 (25%) — constant-velocity ribbon
                    ma60_tail = ma60_s.iloc[-61:] if len(ma60_s) >= 61 else ma60_s
                    pct_changes = (ma60_tail.diff() / ma60_tail.shift(1)).dropna()
                    if len(pct_changes) >= 20:
                        mean_ch = float(pct_changes.abs().mean())
                        std_ch  = float(pct_changes.std())
                        cv = std_ch / mean_ch if mean_ch > 1e-9 else 10.0
                        s3 = float(np.clip(1.0 / (1.0 + cv), 0.0, 1.0))
                    else:
                        s3 = 0.0

                    # S4: Price adhesion to ma20 (10%) — price hugs the moving average
                    prices_tail = prices.iloc[-60:] if len(prices) >= 60 else prices
                    ma20_tail   = prices_tail.rolling(20).mean().dropna()
                    aligned_p   = prices_tail.iloc[-len(ma20_tail):]
                    dev = ((aligned_p.values - ma20_tail.values) /
                           ma20_tail.replace(0, np.nan).values)
                    dev_std = float(np.nanstd(dev)) if len(dev) > 5 else 0.05
                    s4 = float(np.clip(1.0 - dev_std / 0.05, 0.0, 1.0))

                    ribbon_score = float(np.clip(
                        0.30 * s1 + 0.35 * s2 + 0.25 * s3 + 0.10 * s4, 0.0, 1.0))
            except Exception:
                ribbon_score = 0.0
            # ───────────────────────────────────────────────────────────

            return t, {
                "fcf_yield": fcf_yield,
                "div_yield": div_yield,
                "max_dd_252": max_dd,
                "spy_corr": spy_corr,
                "ann_vol": ann_vol,
                "ribbon_score": ribbon_score,
            }
        except Exception:
            return t, {"fcf_yield": 0.0, "div_yield": 0.0, "max_dd_252": 0.0,
                       "spy_corr": 0.5, "ann_vol": 0.30, "ribbon_score": 0.0,
                       "_fallback": True}

    result = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        for t, data in executor.map(_fetch_one, tickers):
            result[t] = data
    return result


@cache_ok(ttl=3600*4)
def get_arena_b_factors(tickers: tuple) -> dict:
    """获取 B/Z 组所需慢变量因子：
    - div_yield:          年化股息率 (%)
    - max_dd_252:         近252日最大回撤 (负数)
    - sharpe_252:         近252日年化夏普比率
    - rs_120d:            120日相对 SPY 超额收益 (%)
    - log_mcap:           log10(市值)
    - eps_stability:      EPS稳定性代理 (年化波动率倒数)
    - revenue_growth:     Revenue 增速 (%)
    - price_return_252:   近252日纯价格回报（不含股息，用于 Z 组净值趋势因子）
    """
    from concurrent.futures import ThreadPoolExecutor
    import numpy as np

    spy_hist = yf.Ticker("SPY", session=new_yf_session()).history(period="1y")
    spy_prices = spy_hist["Close"].dropna().astype(float) if not spy_hist.empty else pd.Series(dtype=float)

    def _fetch_one(t):
        try:
            stock = yf.Ticker(t, session=new_yf_session())
            fi = stock.fast_info
            mcap = fi.get('marketCap', 0) or 0
            if mcap < 1e6:
                mcap = 1e9
            price = fi.get('regularMarketPrice', 0) or fi.get('previousClose', 1) or 1
            div_yield = _calc_ttm_div_yield(stock, price)

            hist = stock.history(period="1y")
            if hist.empty or len(hist) < 60:
                return t, {"div_yield": div_yield, "max_dd_252": 0.0, "sharpe_252": 0.0,
                           "rs_120d": 0.0, "log_mcap": float(np.log10(max(mcap, 1e6))),
                           "eps_stability": 0.0, "revenue_growth": 0.0, "price_return_252": 0.0}

            prices = hist["Close"].dropna().astype(float)
            daily_ret = prices.pct_change().dropna()

            roll_max = prices.cummax()
            max_dd = float((prices / roll_max - 1.0).min())

            vol = float(daily_ret.std())
            sharpe = (float(daily_ret.mean()) / vol * np.sqrt(252)) if vol > 1e-9 else 0.0
            if np.isnan(sharpe) or np.isinf(sharpe):
                sharpe = 0.0

            ann_vol = vol * np.sqrt(252)
            eps_stab = 1.0 / max(ann_vol, 0.01)

            rs_120d = 0.0
            if len(prices) >= 121 and len(spy_prices) >= 121:
                ret120 = float((prices.iloc[-1] / prices.iloc[-121] - 1) * 100)
                spy_ret120 = float((spy_prices.iloc[-1] / spy_prices.iloc[-121] - 1) * 100)
                rs_120d = ret120 - spy_ret120
                if np.isnan(rs_120d) or np.isinf(rs_120d):
                    rs_120d = 0.0

            try:
                fin = stock.financials
                if fin is not None and "Total Revenue" in fin.index and fin.shape[1] >= 2:
                    rev_curr = fin.loc["Total Revenue"].iloc[0]
                    rev_prev = fin.loc["Total Revenue"].iloc[1]
                    rev_growth = float((rev_curr - rev_prev) / abs(rev_prev) * 100) if rev_prev != 0 else 0.0
                else:
                    rev_growth = 0.0
            except Exception:
                rev_growth = 0.0
            if np.isnan(rev_growth) or np.isinf(rev_growth):
                rev_growth = 0.0

            price_ret_252 = float(prices.iloc[-1] / prices.iloc[0] - 1) if len(prices) >= 2 else 0.0
            if np.isnan(price_ret_252) or np.isinf(price_ret_252):
                price_ret_252 = 0.0

            return t, {
                "div_yield": div_yield,
                "max_dd_252": max_dd,
                "sharpe_252": sharpe,
                "rs_120d": rs_120d,
                "log_mcap": float(np.log10(max(mcap, 1e6))),
                "eps_stability": eps_stab,
                "revenue_growth": rev_growth,
                "price_return_252": price_ret_252,
            }
        except Exception:
            return t, {"div_yield": 0.0, "max_dd_252": 0.0, "sharpe_252": 0.0,
                       "rs_120d": 0.0, "log_mcap": 9.0, "eps_stability": 0.0,
                       "revenue_growth": 0.0, "price_return_252": 0.0}

    result = {}
    with ThreadPoolExecutor(max_workers=10) as executor:
        for t, data in executor.map(_fetch_one, tickers):
            result[t] = data
    return result


@cache_ok(ttl=3600*4)
def get_arena_c_factors(tickers: tuple) -> dict:
    """获取 C 组 ScorecardC 所需特殊因子：
    - earnings_growth: Forward EPS 增速
    - rs_120d: 120日中长线相对强度 RS vs SPY
    - rs_250d: 250日年度超额收益 RS vs SPY
    tickers 用 tuple 传入以保证 st.cache_data 可序列化。
    """
    from concurrent.futures import ThreadPoolExecutor
    import numpy as np

    # SPY 基准：120日 + 250日收益
    try:
        spy_hist = yf.Ticker("SPY", session=new_yf_session()).history(period="2y")
        spy_prices = spy_hist["Close"].dropna().astype(float) if not spy_hist.empty else pd.Series(dtype=float)
        spy_ret120 = float((spy_prices.iloc[-1] / spy_prices.iloc[-121] - 1) * 100) if len(spy_prices) >= 121 else 0.0
        spy_ret250 = float((spy_prices.iloc[-1] / spy_prices.iloc[-251] - 1) * 100) if len(spy_prices) >= 251 else 0.0
    except Exception:
        spy_ret120 = 0.0
        spy_ret250 = 0.0

    def _fetch_one(t):
        try:
            stock = yf.Ticker(t, session=new_yf_session())
            info = {}
            try:
                info = stock.info or {}
            except Exception:
                pass
            earnings_growth = info.get("earningsGrowth") or info.get("revenueGrowth") or 0.0

            hist = stock.history(period="2y")
            if not hist.empty:
                prices = hist["Close"].dropna().astype(float)
            else:
                prices = pd.Series(dtype=float)

            if len(prices) >= 121:
                ret120 = float((prices.iloc[-1] / prices.iloc[-121] - 1) * 100)
                rs_120d = ret120 - spy_ret120
            else:
                rs_120d = 0.0

            if len(prices) >= 251:
                ret250 = float((prices.iloc[-1] / prices.iloc[-251] - 1) * 100)
                rs_250d = ret250 - spy_ret250
            else:
                rs_250d = 0.0

            return t, {"earnings_growth": float(earnings_growth), "rs_120d": rs_120d, "rs_250d": rs_250d}
        except Exception:
            return t, {"earnings_growth": 0.0, "rs_120d": 0.0, "rs_250d": 0.0}

    result = {}
    with ThreadPoolExecutor(max_workers=10) as executor:
        for t, data in executor.map(_fetch_one, tickers):
            result[t] = data
    return result


@cache_ok(ttl=3600*4)
def get_arena_d_factors(tickers: tuple) -> dict:
    """获取 D 组 ScorecardD 所需三维因子：
    - vol_z:     5日均量 Z-Score（相对60日基准，量价共振烈度）
    - rs_20d:    近20日相对 SPY 超额收益率（%，相对强度 Alpha）
    - ma60_dist: 当前价格距 MA60 偏离百分比（%，均线起飞姿态）
    """
    from concurrent.futures import ThreadPoolExecutor
    import numpy as np

    # 先取 SPY 基准 20 日收益
    try:
        spy_hist = yf.Ticker("SPY", session=new_yf_session()).history(period="65d")
        if not spy_hist.empty and len(spy_hist) >= 21:
            spy_prices = spy_hist["Close"].dropna().astype(float)
            spy_ret20 = float((spy_prices.iloc[-1] / spy_prices.iloc[-21] - 1) * 100)
        else:
            spy_ret20 = 0.0
    except Exception:
        spy_ret20 = 0.0

    def _fetch_one(t):
        try:
            hist = yf.Ticker(t, session=new_yf_session()).history(period="65d")
            if hist.empty or len(hist) < 10:
                return t, {"vol_z": 0.0, "rs_20d": 0.0, "ma60_dist": 0.0}

            prices = hist["Close"].dropna().astype(float)
            vol    = hist["Volume"].dropna().astype(float)

            # Vol Z-Score (5日均量 vs 60日基线)
            mu, sigma = vol.mean(), vol.std()
            recent5   = vol.tail(5).mean()
            vol_z = float((recent5 - mu) / sigma) if sigma > 0 else 0.0

            # RS 20日超额收益
            if len(prices) >= 21:
                ret20 = float((prices.iloc[-1] / prices.iloc[-21] - 1) * 100)
                rs_20d = ret20 - spy_ret20
            else:
                rs_20d = 0.0

            # MA60 偏离百分比
            if len(prices) >= 60:
                ma60 = prices.tail(60).mean()
            else:
                ma60 = prices.mean()
            ma60_dist = float((prices.iloc[-1] / ma60 - 1) * 100) if ma60 > 0 else 0.0

            return t, {"vol_z": vol_z, "rs_20d": rs_20d, "ma60_dist": ma60_dist}
        except Exception:
            return t, {"vol_z": 0.0, "rs_20d": 0.0, "ma60_dist": 0.0}

    result = {}
    with ThreadPoolExecutor(max_workers=10) as executor:
        for t, data in executor.map(_fetch_one, tickers):
            result[t] = data
    return result


@cache_ok(ttl=3600)
def fetch_macro_scores(df, clock_g=None, clock_i=None):
    """将公开 DataFrame 发送到云端，换取机密打分结果"""
    try:
        # 将 DataFrame 压缩为 JSON 字符串
        payload = {"df_json": df.to_json(orient="split")}
        if clock_g is not None and clock_i is not None:
            payload["clock_g"] = float(clock_g)
            payload["clock_i"] = float(clock_i)
        response = requests.post(f"{API_BASE_URL}/api/v1/calculate_macro", json=payload, timeout=15)
        response.raise_for_status()
        data = response.json()
        return data["raw_probs"], data["clock_regime"]
    except Exception as e:
        st.error(f"🚨 云端算力引擎请求失败: {e}")
        return {"Soft": 0, "Hot": 0, "Stag": 0, "Rec": 0}, "未知"



@cache_ok(ttl=3600*4)
def fetch_rolling_backtest(df, group_assignments: dict, regime_history: dict = None,
                           trim_enabled: bool = True, drift_threshold: float = 0.30,
                           arena_history: dict = None) -> dict:
    """发送价格数据和 Core-Satellite 分组映射给后端，换取 VectorBT 动态滚动回测结果。
    group_assignments : {ticker: group}  group in ['A','B','C','D']
    regime_history    : {"YYYY-MM": {"Soft":f,"Hot":f,"Stag":f,"Rec":f}} — Page 1 月度历史裁决表
    arena_history     : {"YYYY-MM": {"C":[{ticker,score}...],"D":[...]}} — Page 4 Arena 月度 SSOT
                        传入后回测引擎用 Arena 历史选股替代 PIT 动量逻辑，确保 C/D 卫星与 Page 4 完全一致。
    返回: {nav, spy_nav, total_ret, spy_total_ret, sharpe, calmar, max_dd,
           n_rebal, sim_start, sim_end, weight_history}
    或 {"error": "..."} on failure.
    """
    try:
        payload = {
            "df_json": df.to_json(orient="split"),
            "group_assignments": group_assignments,
            "trim_enabled": trim_enabled,
            "drift_threshold": drift_threshold,
        }
        if regime_history:
            payload["regime_history"] = regime_history
        if arena_history:
            payload["arena_history"] = arena_history
        response = requests.post(f"{API_BASE_URL}/api/v1/rolling_backtest", json=payload, timeout=120)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        return {"error": f"滚动回测引擎连接失败: {e}"}


@cache_ok(ttl=3600)
def fetch_funnel_scores(df, tickers, meta_data, theme_heat_dict, macro_scores=None):
    """将沉重的公开数据和参数打包发给云端，换取打分结果"""
    try:
        payload = {
            "df_json": df.to_json(orient="split"),
            "tickers": tickers,
            "meta_data": meta_data,
            "theme_heat_dict": theme_heat_dict
        }
        if macro_scores is not None:
            payload["macro_scores"] = macro_scores
        response = requests.post(f"{API_BASE_URL}/api/v1/calculate_funnel", json=payload, timeout=45)
        response.raise_for_status()
        data = response.json()
        
        # 将云端传回来的精英名单重组为 DataFrame
        metrics_df = pd.read_json(io.StringIO(data["metrics_json"]), orient="split")
        return metrics_df, data["spy_mom20"]
    except Exception as e:
        st.error(f"🚨 云端漏斗计算引擎连接失败: {e}")
        return pd.DataFrame(), 0.0


@cache_ok(ttl=3600)
def fetch_funnel_v2_scores(df, tickers, meta_data, theme_heat_dict, macro_scores=None):
    """v2 跨组竞争漏斗：同一 ticker 可进入多个 Scorecard，返回额外的 cross_group_map。
    
    Returns
    -------
    (metrics_df, spy_mom20, cross_group_map)
    cross_group_map: {ticker: [grade1, grade2, ...]}（仅包含出现在 2+ 个组的 ticker）
    """
    try:
        payload = {
            "df_json": df.to_json(orient="split"),
            "tickers": tickers,
            "meta_data": meta_data,
            "theme_heat_dict": theme_heat_dict,
        }
        if macro_scores is not None:
            payload["macro_scores"] = macro_scores
        response = requests.post(f"{API_BASE_URL}/api/v1/calculate_funnel_v2", json=payload, timeout=60)
        response.raise_for_status()
        data = response.json()
        metrics_df = pd.read_json(io.StringIO(data["metrics_json"]), orient="split")
        return metrics_df, data.get("spy_mom20", 0.0), data.get("cross_group_map", {})
    except Exception as e:
        st.error(f"🚨 云端漏斗 v2 引擎连接失败: {e}")
        return pd.DataFrame(), 0.0, {}


@cache_ok(ttl=3600)
def fetch_vcp_analysis(ohlcv_df, lookback_days=180):
    """发送 OHLCV 数据到后端 VCP 分析引擎，获取 VCP 形态诊断与 TWAP 建议"""
    try:
        payload = {
            "ohlcv_json": ohlcv_df.to_json(orient="split"),
            "lookback_days": lookback_days,
        }
        response = requests.post(f"{API_BASE_URL}/api/v1/vcp_analysis", json=payload, timeout=30)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        return {"error": f"VCP 分析引擎连接失败: {e}"}


# ==========================================
# 分级缓存清除工具
# ==========================================
def clear_api_caches():
    """轻量刷新：只清除 API 请求和实时因子缓存（秒级可恢复），
    保留重型历史数据下载缓存（_fetch_backfill_prices / get_global_data / fetch_rolling_backtest）。
    """
    fetch_core_data.clear()
    get_stock_metadata.clear()
    get_arena_a_factors.clear()
    get_arena_b_factors.clear()
    get_arena_c_factors.clear()
    get_arena_d_factors.clear()
    fetch_macro_scores.clear()
    fetch_funnel_scores.clear()
    fetch_vcp_analysis.clear()


# ==========================================
# 3. 信念状态 API 客户端 (Conviction State)
# ==========================================

def fetch_conviction_state(cls: str) -> tuple[dict, list]:
    """从后端 universe.db 读取信念状态。失败时返回 ({}, [])。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/conviction_state/{cls}", timeout=10)
        r.raise_for_status()
        data = r.json()
        return data.get("state", {}), data.get("holders", [])
    except Exception:
        return {}, []


def push_conviction_state(cls: str, state: dict, holders: list) -> bool:
    """将信念状态推送到后端 universe.db 持久化。返回是否成功。"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/conviction_state/{cls}",
            json={"state": state, "holders": holders},
            timeout=10,
        )
        r.raise_for_status()
        return r.json().get("success", False)
    except Exception:
        return False


# ==========================================
# 3c. Arena 月度档案 API 客户端
# ==========================================

def _normalize_arena_record(record) -> dict:
    """兼容旧 list / 新 dict schema，统一升级为新格式。

    旧格式（纯 list）：gate_open=True, gate_reason=""。
    新格式（dict with tickers/gate_status/gate_reason）：直接规范化。
    None / 其他：返回空安全默认值。
    """
    if record is None:
        return {"tickers": [], "gate_status": "open", "gate_reason": ""}
    if isinstance(record, list):
        return {"tickers": list(record), "gate_status": "open", "gate_reason": ""}
    if isinstance(record, dict):
        tickers = record.get("tickers", [])
        if not isinstance(tickers, list):
            tickers = []
        return {
            "tickers": tickers,
            "gate_status": record.get("gate_status", "open"),
            "gate_reason": str(record.get("gate_reason", "") or ""),
        }
    return {"tickers": [], "gate_status": "open", "gate_reason": ""}


@cache_ok(ttl=60, show_spinner=False)
def fetch_arena_history() -> dict:
    """从后端读取全量 arena 月度档案。失败时返回 {}。

    挂 @st.cache_data 有两个作用：
      1. 兑现 DCP 约束 5 "push_* 成功后必须调对应 fetch_*.clear()" 的契约（Page 3 回填成功后
         会调 `_api_fetch_history.clear()`，没缓存则 AttributeError 崩页）；
      2. Page 3/4/5 rerun 频繁，60s TTL 内秒回，减少 Render 打扰。写后失效由调用方 clear 保证。

    返回格式（已规范化）：
      {"YYYY-MM": {"A": {"tickers": [...], "gate_status": "open"/"closed", "gate_reason": "..."}, ...}}
    老 list 格式在此处自动升级，调用方无需兼容旧格式。
    """
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/arena/history", timeout=15)
        r.raise_for_status()
        raw = r.json().get("history", {})
        normalized: dict = {}
        for _month, _cls_map in raw.items():
            if not isinstance(_cls_map, dict):
                continue
            _norm_cls: dict = {}
            for _cls, _rec in _cls_map.items():
                _norm_cls[_cls] = _normalize_arena_record(_rec)
            normalized[_month] = _norm_cls
        return normalized
    except Exception:
        return {}


def push_arena_history_batch(history: dict) -> bool:
    """批量 upsert arena 月度档案到后端。返回是否成功。"""
    if not history:
        return True
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/arena/history/batch",
            json={"history": history},
            timeout=30,
        )
        r.raise_for_status()
        return r.json().get("success", False)
    except Exception:
        return False


def clear_arena_history_backend() -> bool:
    """清空后端全部 arena 月度档案。返回是否成功。"""
    if IS_PROD_REMOTE:
        return False
    try:
        r = requests.delete(f"{API_BASE_URL}/api/v1/arena/history", timeout=10)
        r.raise_for_status()
        return r.json().get("success", False)
    except Exception:
        return False


# ==========================================
# 3b. 宏观 Regime 缓存 API 客户端
# ==========================================

class _MacroComputeFailed(Exception):
    pass


def compute_macro_regime_api(z_window: int = 750) -> dict:
    try:
        return _compute_macro_regime_cached(z_window)
    except _MacroComputeFailed:
        return {}


@cache_ok(ttl=3600 * 4)
def _compute_macro_regime_cached(z_window: int = 750) -> dict:
    """调用后端 POST /api/v1/macro/compute，后端自拉 yfinance + FRED，返回完整 regime 数据包。
    响应格式：{
        "success": True,
        "data": { regime_dict },
        "horsemen_monthly_table": [ records ],
        "horsemen_daily_verdict": { date_str: verdict_cn },
        "horsemen_daily_confidence": { date_str: "high"|"medium"|"chaos" }
    }
    失败时返回 {}（前端将回退本地计算）。
    Render 免费套餐冷启动约需 15-30s，502/504 时自动重试一次。
    """
    import time
    last_exc = None
    for attempt in range(2):
        try:
            if attempt > 0:
                time.sleep(15)   # 等待 Render 冷启动完成后重试
            r = requests.post(
                f"{API_BASE_URL}/api/v1/macro/compute",
                json={"z_window": z_window},
                timeout=300,
            )
            r.raise_for_status()
            resp = r.json()
            if resp.get("success"):
                fetch_current_regime.clear()
            return resp
        except Exception as e:
            last_exc = e
            err_str = str(e)
            # 502/504 是 Render 冷启动或代理超时的典型症状，值得重试
            if attempt == 0 and any(code in err_str for code in ("502", "504", "Connection")):
                continue
            break
    # 区分"服务器繁忙/冷启动"与"真实错误"，给出更明确的提示
    err_msg = str(last_exc)
    if any(code in err_msg for code in ("502", "504")):
        st.info(
            "ℹ️ 云端计算引擎正在冷启动（Render 免费套餐闲置后自动休眠），"
            "已切换本地计算模式，结果完全一致。刷新页面可重试联网版本。"
        )
    else:
        st.warning(f"⚠️ 后端 regime 计算失败，已回退本地计算: {last_exc}")
    # 抛异常而不是 return {}：st.cache_data 不缓存异常，否则后端没起来那几秒的失败会被缓存 4 小时
    raise _MacroComputeFailed(err_msg)


compute_macro_regime_api.clear = _compute_macro_regime_cached.clear


@cache_ok(ttl=3600 * 4)
def fetch_macro_radar() -> dict:
    """从后端获取宏观雷达指标（Z-Score/RS/趋势结构）。
    后端自行下载 yfinance 数据并计算，前端零感知。
    返回 {"success": True, "metrics": [...], "spy_mom20": float, "insights": {...}}。
    """
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/radar", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception:
        return {"success": False, "metrics": [], "spy_mom20": 0.0, "insights": {}}


@cache_ok(ttl=3600 * 4)
def fetch_macro_radar_timeseries(window: str = "1Y", profile: str = "waveform") -> dict:
    """从后端获取雷达指标历史时序（每日 RS / Z / 复合分），供 Page 0 §1.5/§1.6 使用。
    `window` ∈ {1M, 3M, 6M, 1Y, 5Y, 10Y}——每个窗口用不同 RS/Z 计算尺度
    （1M=RS_20d/Z_250d, 10Y=RS_252d/Z_750d）。
    `profile="dynasty"` 时所有跨度固定使用 RS_252d；后端按 (profile, window) 分桶缓存。
    排名由前端按选中组别动态计算。
    返回 {"success": True, "profile": ..., "window": ..., "rs_window": N, "z_window": N,
         "asof": "YYYY-MM-DD", "dates": [...], "tickers": {ticker: {...}}}。
    """
    # 后端冷启动时 502/超时时有发生（worker OOM 或重启），重试一次即可自愈
    _last_err = None
    for _attempt in range(2):
        try:
            r = requests.get(
                f"{API_BASE_URL}/api/v1/macro/radar/timeseries",
                params={"window": window, "profile": profile},
                timeout=120,
            )
            r.raise_for_status()
            return r.json()
        except Exception as e:
            _last_err = e
            if _attempt == 0:
                import time
                time.sleep(3)
    return {"success": False, "error": str(_last_err), "dates": [], "tickers": {}}


@cache_ok(ttl=3600 * 4)
def fetch_buyback_relay_timeseries(window: str = "5Y") -> dict:
    """回购股池接力图时序（king_score = 动量 RS_210d + 容量 ADV_63d，池内横截面排名）。
    供「回购股接力」页调用。失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/buyback_relay/timeseries",
            params={"window": window},
            timeout=120,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


@cache_ok(ttl=3600 * 4)
def fetch_buyback_fcf_relay_timeseries(window: str = "5Y") -> dict:
    """回购 FCF margin 规则池接力图时序（king_score = 纯 Z(RS_210d)，年度 PIT 池内横截面排名）。
    池子 = 三判据 + FCF margin 前 40，年末重构次年生效。供「回购进攻」页调用。
    失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/buyback_fcf_relay/timeseries",
            params={"window": window},
            timeout=300,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


@cache_ok(ttl=3600 * 4)
def fetch_quality_deep_drawdown() -> dict:
    """优质股深跌：回购 FCF 池回撤 ≥40% 信号 + 当年池回撤排行 + 回测统计。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/quality_deep_drawdown", timeout=300)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_long_slope_roic() -> dict:
    """长坡 ROIC 持有池：当前候选 + 留档回测 + 11 题总评。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/long_slope_roic", timeout=60)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def _fetch_buyback_stable_relay_timeseries_cached(window: str = "5Y") -> dict:
    """page 8 ROIC 稳定规则池（判据1+不稀释门+ROIC≥10%+ROIC 前 40，排名轴 roic）接力图时序。
    失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/buyback_stable_relay/timeseries",
            params={"window": window},
            timeout=120,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


def fetch_buyback_stable_relay_timeseries(window: str = "5Y") -> dict:
    """读取 page 8 ROIC 稳定池时序；只缓存成功响应。

    Streamlit 会缓存普通返回值，包括后端缺运行时 JSON 时的 ``success=False``。
    失败响应若缓存 4 小时，即使文件随后上传，页面仍会持续显示旧错误；因此失败后立即
    清掉本函数缓存，让下次 rerun/强制刷新重新请求后端。
    """
    result = _fetch_buyback_stable_relay_timeseries_cached(window)
    if not result.get("success"):
        _fetch_buyback_stable_relay_timeseries_cached.clear()
    return result


# 保留页面现有 ``fetch_buyback_stable_relay_timeseries.clear()`` 调用契约。
fetch_buyback_stable_relay_timeseries.clear = _fetch_buyback_stable_relay_timeseries_cached.clear


@cache_ok(ttl=3600 * 4)
def fetch_logr2_stable_pool() -> dict:
    """logR² 稳定页：年度 PIT 带鱼池 + 月末滚动 5Y logR2 面板。失败返回 {"success": False}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/logr2_stable_pool", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_etf_tsmom() -> dict:
    """ETF 时序动量轮动（round32 V4）：当前持仓、预览、信号表、回测净值。失败返回 {"success": False}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/etf_tsmom", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_factor_attribution(navs_json: str, region: str = "USA") -> dict:
    """SPY + QMJ + UMD 超额收益拆解。navs_json = {曲线名: {"YYYY-MM-DD": nav}} 的 JSON 串（字符串便于缓存）。"""
    try:
        r = requests.post(f"{API_BASE_URL}/api/v1/factor/attribution",
                          json={"navs": json.loads(navs_json), "region": region}, timeout=60)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_sector_leaders() -> dict:
    """行业龙头分散页：逐年名单 + 各行业候选前 3 明细 + 回测与稳健性。失败返回 {"success": False}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/sector_leaders", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_theme_clusters(start: str = "2016-01") -> dict:
    """主题簇演化页：逐月合格簇 + 藤的延续/分叉/死亡。失败返回 {"success": False}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/theme_clusters",
                         params={"start": start}, timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_tech_leader_relay_timeseries(window: str = "5Y") -> dict:
    """科技龙头池接力图时序（king_score = 纯动量 Z(RS_210d)，池内横截面排名）。
    母体 = 美股 + 美股 ADR 的科技龙头，与回购池独立。供「科技龙头」页调用。
    失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/tech_leader_relay/timeseries",
            params={"window": window},
            timeout=120,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


@cache_ok(ttl=3600 * 4)
def fetch_sp500_pit_relay_timeseries(window: str = "5Y") -> dict:
    """标普500 PIT 动态池接力图时序：母体 = S&P500 每月真实历史成分（含退市，2016-01 起），
    每月只在当月成分内横截面排名。返回同时含 sp500_membership 字段供前端按月 mask king_m。
    供「标普500 接力」页（原科技龙头页）调用。失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/sp500_pit_relay/timeseries",
            params={"window": window},
            timeout=180,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


@cache_ok(ttl=3600 * 4)
def fetch_sp500_breadth() -> dict:
    """标普500 成分股站上 50/200 日均线占比（日频，PIT 成分）。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/sp500_breadth", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600)
def fetch_ad_line() -> dict:
    """全美股涨跌线 + SPY（日频）。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/ad_line", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_hy_spread() -> dict:
    """高收益债利差 + 联邦基金利率 DFF（日频，FRED）。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/hy_spread", timeout=60)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_inflation_rates() -> dict:
    """整体 / 核心 CPI、核心 PCE 同比和核心 CPI 近三月年化（月）+ WTI、联邦基金利率上限、2 年期美债、实际利率（日）。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/inflation_rates", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4, show_spinner=False)
def fetch_gold_macro() -> dict:
    """1968 起月度金价 vs DXY / CPI / 利率 / 实际利率 + 阶段涨跌。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/gold", timeout=180)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4, show_spinner=False)
def fetch_cb_gold() -> dict:
    """IMF 各国官方黄金储备 1950 起：年度 / 月度央行净买卖 + 2022-03 以来各国增减。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/cb_gold", timeout=180)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600)
def fetch_fomc_odds() -> dict:
    """逐次议息的市场概率：联邦基金期货换算的累计变动 + Kalshi 五档分布。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/fomc_odds", timeout=60)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_margin_debt() -> dict:
    """FINRA 美股融资余额（月，十亿美元）+ 同比。失败返回 {"success": False, ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/margin_debt", timeout=60)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_ndx100_pit_relay_timeseries(window: str = "5Y") -> dict:
    """纳指100 PIT 动态池接力图时序：母体 = NASDAQ-100 每月真实历史成分（含退市，2016-01 起，
    Wikipedia 逆推），每月只在当月成分内横截面排名。返回含 ndx100_membership 供前端按月 mask king_m。
    供「纳指100 接力」页调用。失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/ndx100_pit_relay/timeseries",
            params={"window": window},
            timeout=180,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


@cache_ok(ttl=3600 * 4)
def fetch_alt_assets_pit_relay_timeseries(window: str = "5Y") -> dict:
    """另类资产 PIT 接力图时序（科技龙头页第三池）：加密/贵金属/大宗/矿股 + 合成 BTCX，
    membership 每月全含（alt_membership），前端与 sp500∪ndx100 合并池 union。
    供「标普500+纳指100 接力」页调用。失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/alt_assets_pit_relay/timeseries",
            params={"window": window},
            timeout=180,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


@cache_ok(ttl=3600 * 4)
def fetch_factor_relay_timeseries(window: str = "5Y") -> dict:
    """因子 ETF 轮动接力图时序（横截面母体 = 因子 ETF 池，返回原始 rs / adv_63d，
    前端按滑块自调容量权重重算 king_score）。供「因子轮动」页调用。
    失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/factor_relay/timeseries",
            params={"window": window},
            timeout=120,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "dates": [], "tickers": {}}


@cache_ok(ttl=3600)
def fetch_changepoint() -> dict:
    """从后端获取变点检测数据包（多变量 CUSUM）。
    Render 冷启动 502/504 时自动重试一次。失败返回 {"success": False, "error": ...}。
    """
    import time as _time
    last_exc = None
    for attempt in range(2):
        try:
            if attempt > 0:
                _time.sleep(15)
            r = requests.get(f"{API_BASE_URL}/api/v1/macro/changepoint", timeout=60)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_exc = e
            err = str(e)
            if attempt == 0 and any(c in err for c in ("502", "504", "Connection")):
                continue
            break
    return {"success": False, "error": str(last_exc)}


@cache_ok(ttl=3600)
def fetch_sector_rotation() -> dict:
    """从后端获取板块轮动剧本数据包（11 板块 RS 匹配 4 剧本模板）。
    Render 冷启动 502/504 时自动重试一次。失败返回 {"success": False, "error": ...}。
    """
    import time as _time
    last_exc = None
    for attempt in range(2):
        try:
            if attempt > 0:
                _time.sleep(15)
            r = requests.get(f"{API_BASE_URL}/api/v1/macro/sector_rotation", timeout=60)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_exc = e
            err = str(e)
            if attempt == 0 and any(c in err for c in ("502", "504", "Connection")):
                continue
            break
    return {"success": False, "error": str(last_exc)}


@cache_ok(ttl=1800)
def fetch_spx_breakdown(period: str = "ytd", start: str | None = None, grouping: str = "sector") -> dict:
    """大盘分解：S&P 500 按行业拆涨跌和贡献。start 给了就忽略 period；grouping = sector / theme / industry。"""
    try:
        params = {"period": period, "grouping": grouping, **({"start": start} if start else {})}
        r = requests.get(f"{API_BASE_URL}/api/v1/spx_breakdown", params=params, timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_ff_history() -> dict:
    """百年风格：Ken French 12 行业权重 / 贡献、6 因子十年溢价、动量多头。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/ff_history", timeout=120)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_trend_slope(scope: str = "union", extra: str = "", price: str = "net",
                      edge_a: float = 15.0, edge_b: float = 25.0, cap_months: int = 12) -> dict:
    """斜率分档：带鱼池每只票平稳段的年化斜率和 A/B/C 档，附近 cap_months 个月相对 SPY 的捕获率。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/trend_slope",
                         params={"scope": scope, "extra": extra, "price": price,
                                 "edge_a": edge_a, "edge_b": edge_b, "cap_months": cap_months}, timeout=180)
        if r.status_code == 400:
            return {"success": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_biz_watch(min_score: int = 14, min_slope: float = 8.0, top_n: int = 16, holdings: str = "") -> dict:
    """生意盯盘：现役表斜率 / Ulcer / PE 分位候选表 + 持仓跌破提示。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/biz_watch",
                         params={"min_score": min_score, "min_slope": min_slope, "top_n": top_n,
                                 "holdings": holdings}, timeout=180)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_trend_slope_detail(ticker: str, price: str = "net", start: str | None = None) -> dict:
    """单票周线 + 拟合线（自动段 / 手填起点段）。"""
    try:
        params = {"ticker": ticker, "price": price, **({"start": start} if start else {})}
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/trend_slope/detail", params=params, timeout=120)
        if r.status_code == 400:
            return {"success": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600)
def fetch_dynasty_leaders(sector_etf: str, start: str, end: str, top_n: int = 3) -> dict:
    """给定一段板块连续金块期 (sector_etf, start, end),返回该 GICS sector 成分股
    按超额收益 (个股累计涨幅 − 板块 ETF 累计涨幅) 排序的 Top N 龙头。
    供 Page 0 §1.6 王朝接力图「🏆 王朝龙头股」TAB 调用。失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/dynasty_leaders",
            params={"sector_etf": sector_etf, "start": start, "end": end, "top_n": top_n},
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_sector_leader_history(
    sector_etf: str, window: str = "3Y",
    lookback_months: int = 6, top_n: int = 3,
) -> dict:
    """从后端获取某板块 ETF 的**无前视**月度龙头序列，供 Page 0 §1.6 持仓回测图用。

    逐月末只用 ≤ 当月价格回看 lookback_months 选龙头，无上帝视角，可直接拼累计收益曲线。
    Render 冷启动 502/504 时自动重试一次。失败返回 {"success": False, "error": ...}。
    返回 {"success": True, "sector_etf", "window", "lookback_months",
         "months": ["2021-01", ...],
         "leaders_by_month": {"2021-01": [{"ticker","name","excess_pct","listed_full"}, ...]}}。
    """
    import time as _time
    last_exc = None
    for attempt in range(2):
        try:
            if attempt > 0:
                _time.sleep(15)
            r = requests.get(
                f"{API_BASE_URL}/api/v1/macro/sector_leader_history",
                params={
                    "sector_etf": sector_etf, "window": window,
                    "lookback_months": lookback_months, "top_n": top_n,
                },
                timeout=120,
            )
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_exc = e
            err = str(e)
            if attempt == 0 and any(c in err for c in ("502", "504", "Connection")):
                continue
            break
    return {"success": False, "error": str(last_exc)}


@cache_ok(ttl=3600 * 4)
def fetch_dynasty_double_dragon(
    window: str = "5Y",
    signal: str = "12m",
    k: int = 0,
    delta_k: float = -1.0,
    risk_protect: bool = True,
    rebalance: bool = False,
    cost_bps: float = 10.0,
    n_holdings: int = 3,
    pool_mode: str = "sp500_pit",
    min_hold: int = 0,
) -> dict:
    """从后端获取标普500或D组ETF历史成分池的双龙回测。
    min_hold>0 时返回多 delta_locked（22 页最短持有期对照）。

    标普池返回戴金龙头、K守擂和δ守擂三条可比曲线；D组池完全跳过
    C组戴金逻辑，只返回基于D组历史N-PORT成分的K守擂和δ守擂。
    signal 选择主策略；n_holdings 驱动两条动量策略，k<=0 时后端自动选择旧排名守擂 K。
    delta_k<0 时后端跨窗口稳健选择防抖强度：标普用 3Y/5Y/10Y，
    D组用 3Y/5Y/ALL。
    返回净值曲线 / 当前持仓解释 / 持仓时间线 / 统计卡 / selection_timeline / frontier。
    诚实定位：信号无前视、次日成交、扣成本；两类成员池均为PIT并含退市历史。
    仍是规则研究原型，不代表真实业绩。
    首次加载较慢（~500 股 + 预热 + BIL/RSP），Render 冷启动 502/504 自动重试一次。
    失败返回 {"success": False, "error": ...}。
    """
    import time as _time
    last_exc = None
    for attempt in range(2):
        try:
            if attempt > 0:
                _time.sleep(15)
            r = requests.get(
                f"{API_BASE_URL}/api/v1/macro/dynasty/double_dragon",
                params={
                    "window": window, "signal": signal, "k": k,
                    "delta_k": delta_k,
                    "risk_protect": risk_protect, "rebalance": rebalance,
                    "cost_bps": cost_bps, "n_holdings": n_holdings,
                    "pool_mode": pool_mode, "min_hold": min_hold,
                },
                timeout=180,
            )
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_exc = e
            err = str(e)
            if attempt == 0 and any(c in err for c in ("502", "504", "Connection")):
                continue
            break
    return {"success": False, "error": str(last_exc)}


@cache_ok(ttl=3600 * 4)
def fetch_dynasty_gold_leader(
    window: str = "5Y",
    rebalance: bool = False,
    cost_bps: float = 10.0,
    silver_rs_gap: float | None = None,
    silver_rs_gap_exit: float | None = None,
    silver_buffer_n: int | None = None,
    gold_revert: bool | None = None,
    min_hold: int | None = None,
) -> dict:
    """从后端获取戴金龙头 Top2 独立回测（研究原型），供「🏅 戴金龙头」页用。

    戴金龙头 = C 组戴金板块 → 板块内王朝龙头 Top2 → 下月执行，与 12M 动量守擂不是一套
    方法，已从 C组双龙 拆出。后端只跑戴金 1 次模拟（不扫动量守擂/防抖网格），比 double_dragon
    快数百倍，不再 502。返回净值曲线 / 当前持仓 / 持仓时间线 / Slot 分段 / 统计卡。

    返回里的 `two_sector` 是对照口径：金牌板块 RS 领先银牌不到 silver_rs_gap 个点时，
    第二个槽改从银牌板块选龙头。阈值调大 → 更常分两个板块。现行口径不受影响。

    对照口径的两个防抖开关：silver_rs_gap_exit 是滞回退出阈（已分开后 RS 差要回到它以上
    才合回），silver_buffer_n 是银牌板块名次死区深度。三个 silver_* 参数都不传时用后端
    定值（三段 maximin 寻优得出），这里不写死数字免得后端换了跟不上。
    gold_revert 是金牌回退防护开关（刚换走的老金牌冲回第 1 要连续确认才换），不传 = 后端默认（开）。
    `ribbon_copy` 是 252 日照搬口径（两槽直接用王朝接力选仓层两只 ETF），21 页第二个 tab 用。
    `min_hold` 不传 = 21 页主线；32 页精选龙头传 9，返回多 `two_sector_locked` / `two_sector_locked_timeline`。

    诚实定位：信号无前视、次日成交、扣成本；但池含生存者偏差，非真实业绩。
    Render 冷启动 502/504 自动重试一次。失败返回 {"success": False, "error": ...}。
    """
    import time as _time
    last_exc = None
    for attempt in range(2):
        try:
            if attempt > 0:
                _time.sleep(15)
            r = requests.get(
                f"{API_BASE_URL}/api/v1/macro/dynasty/gold_leader",
                params={
                    "window": window, "rebalance": rebalance, "cost_bps": cost_bps,
                    **{k: v for k, v in (
                        ("silver_rs_gap", silver_rs_gap),
                        ("silver_rs_gap_exit", silver_rs_gap_exit),
                        ("silver_buffer_n", silver_buffer_n),
                        ("gold_revert", gold_revert),
                        ("min_hold", min_hold),
                    ) if v is not None},
                },
                timeout=180,
            )
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_exc = e
            err = str(e)
            if attempt == 0 and any(c in err for c in ("502", "504", "Connection")):
                continue
            break
    return {"success": False, "error": str(last_exc)}


@cache_ok(ttl=3600 * 4)
def fetch_dynasty_relay_selection(
    window: str = "5Y",
    groups: str = "C,D",
    tickers: str | None = None,
    n_holdings: int = 2,
    mom_windows: str = "252",
    blend: str = "borda",
    basis: str = "king_score",
    cap_weight: float = 0.8,
    gate: str = "seniority",
    guard: str = "buffer",
    buffer_n: int = 0,
    k_delta: float = 1.0,
) -> dict:
    """王朝接力选板块口径（Borda 打分 + 资历进场 + 守擂），19/21/24 三页共用。

    `groups`：逗号分隔组别简写（'C,D'）或完整组名；`tickers` 非空时压过 groups
    （19 页 D 组勾选 + D-ext 开关走这条）。`buffer_n=0` 且 `guard='buffer'` 时后端
    跑 3Y/5Y/10Y maximin 自己定，返回体 `buffer_n` 是实际生效值，
    `buffer_n_optimized` 说明是不是真寻到的。

    返回 {"success", "buffer_n", "buffer_n_optimized", "buffer_n_note",
         "score_months": [...], "scores": {ticker: [...]},
         "monthly_holdings": {执行月: [tickers]}, "name_map", "meta"}。
    失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/dynasty/relay_selection",
            params={
                "window": window, "groups": groups, "n_holdings": n_holdings,
                "mom_windows": mom_windows, "blend": blend, "basis": basis,
                "cap_weight": cap_weight, "gate": gate, "guard": guard,
                "buffer_n": buffer_n, "k_delta": k_delta,
                **({"tickers": tickers} if tickers else {}),
            },
            timeout=60,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_dynasty_relay_selection_batch(
    window: str = "5Y",
    groups: str = "C,D",
    tickers: str | None = None,
    mom_windows: str = "252",
    blend: str = "borda",
    basis: str = "king_score",
    cap_weight: float = 0.8,
    gate: str = "seniority",
    combos: tuple = (),
) -> dict:
    """一次请求跑多组选仓参数，打分面板只算一遍（19 页「收益总览」用，避免逐组打请求）。

    `combos`：({"n_holdings", "guard", "buffer_n", "k_delta"}, ...)，缺项用默认值；
    `buffer_n` 必须显式给——批量模式不做 maximin 寻优。传 tuple 供 st.cache_data 哈希。
    返回 {"success", "score_months", "scores", "results": [{n_holdings, guard,
    buffer_n, k_delta, monthly_holdings}, ...], "name_map", "meta"}。
    """
    try:
        payload = {
            "window": window, "groups": groups, "mom_windows": mom_windows,
            "blend": blend, "basis": basis, "cap_weight": cap_weight, "gate": gate,
            "combos": [dict(c) for c in combos],
        }
        if tickers:
            payload["tickers"] = tickers
        r = requests.post(
            f"{API_BASE_URL}/api/v1/macro/dynasty/relay_selection/batch",
            json=payload, timeout=60,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=6 * 3600)
def fetch_theme_holdings_status() -> dict:
    """从后端获取 14 个主题 ETF 的 holdings 数据源状态（source/provider/as_of_date/is_fallback/is_stale）。
    缓存 6h。失败返回 {"success": False, "error": ...}。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/theme_holdings_status",
            timeout=15,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=24 * 3600)
def fetch_etf_meta() -> dict:
    """从后端获取所有 sector ETF 的 AUM + ADV, 供 Page 0 §1.6 王朝接力图 Y 轴标注 + hover 用。
    返回 {"success": bool, "asof": "YYYY-MM-DD",
          "tickers": {tk: {"aum": float|None, "adv_usd": float|None, "name": str}}}.
    缓存 24h(数据变化慢)。
    """
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/macro/etf_meta",
            timeout=120,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "tickers": {}}


@cache_ok(ttl=300)
def fetch_current_regime() -> dict:
    """从后端 universe.db 读取最新 macro regime 数据包。失败时返回 {}。
    TTL=300s（5 分钟），Page 1 写入后可主动调 fetch_current_regime.clear() 使缓存失效。
    """
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/macro/current-regime", timeout=10)
        r.raise_for_status()
        return r.json().get("data", {})
    except Exception:
        return {}


def push_macro_regime(payload: dict) -> bool:
    """将 Page 1 计算出的 regime 数据包推送到后端持久化。返回是否成功。"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/macro/regime",
            json=payload,
            timeout=10,
        )
        r.raise_for_status()
        fetch_current_regime.clear()
        return r.json().get("success", False)
    except Exception:
        return False


# ==========================================
# 3c. ABCD 筛选结果缓存 API 客户端
# ==========================================

@cache_ok(ttl=300)
def fetch_screen_results() -> dict:
    """从后端 universe.db 读取最新 ABCD 分类 + Arena 竞选结果。失败时返回 {}。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/screen/results", timeout=10)
        r.raise_for_status()
        return r.json().get("data", {})
    except Exception:
        return {}


def push_screen_results(payload: dict) -> bool:
    """将 Page 3 的 ABCD 分类 + Arena 竞选结果推送到后端持久化。返回是否成功。"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/screen/results",
            json=payload,
            timeout=10,
        )
        r.raise_for_status()
        fetch_screen_results.clear()
        return r.json().get("success", False)
    except Exception:
        return False


def _sanitize_floats(obj):
    """递归将 dict/list 中的 NaN/Inf float 替换为 0.0，确保 JSON 可序列化。"""
    import math
    if isinstance(obj, dict):
        return {k: _sanitize_floats(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_floats(v) for v in obj]
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return 0.0
    return obj


def run_classification_api(
    screen_tickers: list,
    meta_data: dict,
    prev_grades_map: dict = None,
    z_seed_tickers: list = None,
    thresholds: dict = None,
    conv_state_a: dict = None,
    conv_holders_a: list = None,
    conv_state_b: dict = None,
    conv_holders_b: list = None,
    conv_config_a: dict = None,
    conv_config_b: dict = None,
    price_df=None,
) -> dict:
    """调用后端 /api/v1/screen/run-classification。
    price_df=None 时后端自拉 yfinance（推荐）；传入 price_df 时仍走旧序列化路径（向后兼容）。
    返回 {"success": True, "abcd_classified_assets": ..., "selected_a": ..., "selected_b": ...}。
    失败时返回 {"success": False, "error": ...}。
    """
    try:
        if price_df is not None:
            price_records = price_df.to_dict(orient="index")
            price_records = {str(k): v for k, v in price_records.items()}
        else:
            price_records = {}
        payload = {
            "price_records":   _sanitize_floats(price_records),
            "screen_tickers":  screen_tickers,
            "meta_data":       _sanitize_floats(meta_data or {}),
            "prev_grades_map": _sanitize_floats(prev_grades_map or {}),
            "z_seed_tickers":  list(z_seed_tickers or []),
            "thresholds":      _sanitize_floats(thresholds or {}),
            "conv_state_a":    _sanitize_floats(conv_state_a or {}),
            "conv_holders_a":  conv_holders_a or [],
            "conv_state_b":    _sanitize_floats(conv_state_b or {}),
            "conv_holders_b":  conv_holders_b or [],
            "conv_config_a":   _sanitize_floats(conv_config_a or {}),
            "conv_config_b":   _sanitize_floats(conv_config_b or {}),
        }
        r = requests.post(
            f"{API_BASE_URL}/api/v1/screen/run-classification",
            json=payload,
            timeout=120,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"success": False, "error": str(exc)}


@cache_ok(ttl=1800, show_spinner=False)
def get_arena_a_scores(tickers: tuple, meta_data_json: str = "") -> dict:
    """调用后端 /api/v1/arena/score_a，返回 {"scores": {ticker: float}, "breakdowns": {ticker: {...}}}。

    Args:
        tickers:         参赛 ticker 元组
        meta_data_json:  JSON 字符串 '{ticker: {"fcf_yield": float}}'。
                         必须 hashable 才能作 @st.cache_data 的 cache key，
                         因此序列化为 str 传入；函数内 json.loads 还原为 dict 再 POST。
                         为空时 fcf_yield 全部按 0 处理（ScorecardA F2 得分为 0）。

    失败/空结果一律抛异常：Streamlit @cache_data 对抛异常的调用不缓存，
    避免 Render 冷启动/临时网络抖动把空 dict 毒化进 30 分钟缓存。
    调用方需 try/except 兜底（见 pages/3_资产细筛.py A 组评分段落）。
    """
    try:
        meta_data = json.loads(meta_data_json) if meta_data_json else {}
    except Exception:
        meta_data = {}
    r = requests.post(
        f"{API_BASE_URL}/api/v1/arena/score_a",
        json={"tickers": list(tickers), "meta_data": meta_data},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    if not data.get("success"):
        raise RuntimeError(f"score_a success=false: {data.get('error', '未知')}")
    scores = data.get("scores", {})
    if not scores:
        raise RuntimeError(f"score_a 返回空 scores（tickers={len(tickers)}）")
    return {
        "scores": scores,
        "breakdowns": data.get("breakdowns", {}),
        "gate_status": data.get("gate_status", "open"),
        "gate_reason": str(data.get("gate_reason", "") or ""),
    }


def arena_backfill_score(
    price_df,
    vol_df=None,
    meta_data: dict = None,
    month_specs: list = None,
    z_seed_tickers: list = None,
    thresholds: dict = None,
    conv_config_a: dict = None,
    conv_config_b: dict = None,
    arena_save_n: int = 10,
) -> dict:
    """调用后端 /api/v1/arena/backfill_score（批量回填 Arena 评分）。

    Args:
        price_df:       含所有标的 + SPY 的历史价格 DataFrame（index=DatetimeIndex）
        vol_df:         历史成交量 DataFrame（D 组 Vol_Z 需要）
        meta_data:      {ticker: {mcap, div_yield, fcf_yield, fcf_source}}
        month_specs:    [{month_key, date_idx, macro_regime, macro_scores, is_warmup}, ...]
        z_seed_tickers: Z 组候选标的列表
        thresholds:     screener 门槛（可空）
        conv_config_a:  A 组信念引擎参数（空则用后端默认）
        conv_config_b:  B 组信念引擎参数（空则用后端默认）
        arena_save_n:   每月每赛道保存条数（默认 10）

    Returns:
        后端响应 dict，成功时包含 arena_records / conv_state_a / conv_holders_a 等字段。
        失败时 {"success": False, "error": ...}。
    """
    # 切片策略：每批 12 个月（Render 已升 Standard 2 GB，从 6 放回 12，回填 72 月由 12 批降到 6 批）
    # 每批成功即落盘 → 中途失败前面成功的月份不作废，下次点回填只需补剩余月份
    _CHUNK = 12
    specs = month_specs or []

    try:
        price_records = price_df.to_dict(orient="index")
        price_records = {str(k): v for k, v in price_records.items()}

        vol_records = {}
        if vol_df is not None and not vol_df.empty:
            vol_records = vol_df.to_dict(orient="index")
            vol_records = {str(k): v for k, v in vol_records.items()}

        price_payload  = _sanitize_floats(price_records)
        vol_payload    = _sanitize_floats(vol_records)
        meta_payload   = _sanitize_floats(meta_data or {})
        thresh_payload = _sanitize_floats(thresholds or {})
        cfg_a_payload  = _sanitize_floats(conv_config_a or {})
        cfg_b_payload  = _sanitize_floats(conv_config_b or {})

        all_arena_records: dict = {}
        carry: dict = {}

        chunks = [specs[i:i + _CHUNK] for i in range(0, len(specs), _CHUNK)]
        total_chunks = len(chunks)
        for chunk_idx, chunk in enumerate(chunks, 1):
            payload = {
                "price_records":       price_payload,
                "vol_records":         vol_payload,
                "meta_data":           meta_payload,
                "month_specs":         chunk,
                "z_seed_tickers":      list(z_seed_tickers or []),
                "thresholds":          thresh_payload,
                "conv_config_a":       cfg_a_payload,
                "conv_config_b":       cfg_b_payload,
                "arena_save_n":        arena_save_n,
                "init_conv_state_a":    carry.get("conv_state_a", {}),
                "init_conv_holders_a":  carry.get("conv_holders_a", []),
                "init_conv_state_b":    carry.get("conv_state_b", {}),
                "init_conv_holders_b":  carry.get("conv_holders_b", []),
                "init_prev_grades_map": carry.get("prev_grades_map", {}),
            }
            try:
                r = requests.post(
                    f"{API_BASE_URL}/api/v1/arena/backfill_score",
                    json=payload,
                    timeout=300,
                )
                r.raise_for_status()
                data = r.json()
            except Exception as chunk_err:
                # 本批失败：前面成功批次已落盘，返回部分成功状态
                return {
                    "success":        False,
                    "error":          f"第 {chunk_idx}/{total_chunks} 批失败（{chunk_err}），前 {chunk_idx - 1} 批已落盘",
                    "arena_records":  all_arena_records,
                    "partial":        True,
                    "completed_chunks": chunk_idx - 1,
                    "total_chunks":   total_chunks,
                    "conv_state_a":   carry.get("conv_state_a", {}),
                    "conv_holders_a": carry.get("conv_holders_a", []),
                    "conv_state_b":   carry.get("conv_state_b", {}),
                    "conv_holders_b": carry.get("conv_holders_b", []),
                }
            if not data.get("success"):
                return {**data, "arena_records": all_arena_records, "partial": True,
                        "completed_chunks": chunk_idx - 1, "total_chunks": total_chunks}

            chunk_records = data.get("arena_records", {})
            all_arena_records.update(chunk_records)
            carry = {
                "conv_state_a":   data.get("conv_state_a", {}),
                "conv_holders_a": data.get("conv_holders_a", []),
                "conv_state_b":   data.get("conv_state_b", {}),
                "conv_holders_b": data.get("conv_holders_b", []),
                "prev_grades_map": data.get("prev_grades_map", {}),
            }

            # 关键：本批成功即刻落盘，杜绝"中途挂全白跑"
            if chunk_records:
                push_ok = push_arena_history_batch(chunk_records)
                if not push_ok:
                    # 后端落盘都失败了，继续下一批也没意义，提前返回让前端兜底
                    return {
                        "success":        False,
                        "error":          f"第 {chunk_idx}/{total_chunks} 批回填算完但写入 arena_history 失败",
                        "arena_records":  all_arena_records,
                        "partial":        True,
                        "completed_chunks": chunk_idx - 1,
                        "total_chunks":   total_chunks,
                    }

        return {
            "success":        True,
            "arena_records":  all_arena_records,
            "completed_chunks": total_chunks,
            "total_chunks":   total_chunks,
            "conv_state_a":   carry.get("conv_state_a", {}),
            "conv_holders_a": carry.get("conv_holders_a", []),
            "conv_state_b":   carry.get("conv_state_b", {}),
            "conv_holders_b": carry.get("conv_holders_b", []),
        }
    except Exception as exc:
        return {"success": False, "error": str(exc)}


# ==========================================
# 4. 叙事引擎 API 客户端 (Narrative Engine)
# ==========================================

def _narrative_get(path, params=None):
    """GET 叙事引擎端点，失败时返回 {"degraded": True, "error": ...}。"""
    try:
        r = requests.get(f"{API_BASE_URL}{path}", params=params, timeout=45)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"degraded": True, "error": str(e)}


def _narrative_post(path, json=None, params=None, timeout=60):
    """POST 叙事引擎端点，失败时返回 {"success": False, "error": ...}。"""
    if IS_PROD_REMOTE and not st.session_state.get("prod_write_confirmed", False):
        return {"success": False, "blocked": True, "error": "⚠️ 直连生产环境写保护：请在页面顶部勾选确认后再操作"}
    try:
        r = requests.post(f"{API_BASE_URL}{path}", json=json, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def _internal_headers() -> dict:
    token = (
        os.environ.get("RESONANCE_INTERNAL_TOKEN", "").strip()
        or st.secrets.get("RESONANCE_INTERNAL_TOKEN", "")
        if hasattr(st, "secrets")
        else ""
    )
    return {"X-Internal-Token": token} if token else {}


def post_narrative_resonance_d(candidates, calc_date=None, feature_mode="v2_on", cooc_window_days=14):
    """计算 D 组叙事增强共振榜。前端只传 ScorecardD 结果，后端负责三桥与叙事因子。"""
    payload = {
        "d_candidates": candidates,
        "feature_mode": feature_mode,
        "cooc_window_days": cooc_window_days,
    }
    if calc_date:
        payload["calc_date"] = str(calc_date)
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/screener/narrative_resonance_d",
            json=payload,
            headers=_internal_headers(),
            timeout=90,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def debug_narrative_resonance_d(ticker, calc_date=None, scorecard_d=80.0, feature_mode="v2_on"):
    """单 ticker 全链路白盒调试，用于 Page3 expander 或本地核验。"""
    params = {
        "ticker": ticker,
        "scorecard_d": scorecard_d,
        "feature_mode": feature_mode,
    }
    if calc_date:
        params["calc_date"] = str(calc_date)
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/screener/narrative_resonance_d/debug",
            params=params,
            headers=_internal_headers(),
            timeout=45,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def post_arena_score_d(tickers, meta_data=None):
    """后端 ScorecardD：拉 yfinance + 算三因子，返回 scores/breakdowns/failed_tickers。"""
    payload = {"tickers": tickers, "meta_data": meta_data or {}}
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/arena/score_d",
            json=payload,
            timeout=90,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def trigger_narrative_pipeline(target_date=None):
    payload = {}
    if target_date:
        payload["target_date"] = str(target_date)
    return _narrative_post("/api/v1/narrative/run_pipeline", json=payload)


def fetch_narrative_status():
    return _narrative_get("/api/v1/narrative/status")


def trigger_batch_backfill(days: int = 180, start_date: str = None, end_date: str = None, force_missing: bool = False):
    """触发 Render 服务端批量历史回填（非阻塞，服务端自主循环跑完所有日期）。"""
    payload = {"days": days, "force_missing": force_missing}
    if start_date:
        payload["start_date"] = start_date
    if end_date:
        payload["end_date"] = end_date
    return _narrative_post("/api/v1/narrative/batch_backfill", json=payload)


def fetch_batch_backfill_status():
    """轮询 Render 服务端批量回填进度。"""
    return _narrative_get("/api/v1/narrative/batch_backfill_status")


def fetch_data_coverage(days: int = 180) -> dict:
    """查询指定天数内数据覆盖率（工作日维度）。"""
    return _narrative_get("/api/v1/narrative/data_coverage", params={"days": days})


def fetch_crawler_status():
    return _narrative_get("/api/v1/narrative/crawler_status")


def fetch_narrative_inbox():
    return _narrative_get("/api/v1/narrative/inbox")


def fetch_pending_inbox(reason="", status="pending", limit=200):
    params = {"status": status, "limit": limit}
    if reason:
        params["reason"] = reason
    return _narrative_get("/api/v1/narrative/pending_inbox", params=params)


def review_narrative_term(id, action, l2_sector=None):
    payload = {"id": id, "action": action}
    if l2_sector:
        payload["l2_sector"] = l2_sector
    return _narrative_post("/api/v1/narrative/review", json=payload)


def review_narrative_batch(ids, action):
    return _narrative_post("/api/v1/narrative/review_batch", json={"ids": ids, "action": action})


def fetch_match_log(days=7, l2_sector="", source="", search="", page=1, page_size=50):
    params = {"days": days, "page": page, "page_size": page_size}
    if l2_sector:
        params["l2_sector"] = l2_sector
    if source:
        params["source"] = source
    if search:
        params["search"] = search
    return _narrative_get("/api/v1/narrative/match_log", params=params)


def fetch_orphan_stats():
    return _narrative_get("/api/v1/narrative/orphan_stats")


def trigger_orphan_review(force=False):
    return _narrative_post("/api/v1/narrative/orphan_review", params={"force": str(force).lower()})


def fetch_orphan_review_status():
    return _narrative_get("/api/v1/narrative/orphan_review_status")


def purge_junk_orphans():
    """Archive existing orphan terms that contain non-finance/entertainment trigger words."""
    return _narrative_post("/api/v1/narrative/orphan_purge_junk")


def fetch_theme_proposals(status="pending"):
    return _narrative_get("/api/v1/narrative/theme_proposals", params={"status": status})


def approve_theme_proposal(proposal_id, l2_override=None, zh_override=None):
    payload = {}
    if l2_override:
        payload["l2_override"] = l2_override
    if zh_override:
        payload["zh_override"] = zh_override
    return _narrative_post(f"/api/v1/narrative/theme_proposals/{proposal_id}/approve", json=payload)


def reject_theme_proposal(proposal_id):
    return _narrative_post(f"/api/v1/narrative/theme_proposals/{proposal_id}/reject")


def backfill_proposals_terms_zh():
    # 每个提案调用 Gemini/Google Translate，重试等待上限 10+20s；20 个提案最长约 7 分钟
    return _narrative_post("/api/v1/narrative/theme_proposals/backfill_terms_zh", timeout=420)


def trigger_generate_seed_proposals():
    return _narrative_post("/api/v1/narrative/generate_seed_proposals")


def trigger_retroactive_screen():
    return _narrative_post("/api/v1/narrative/retroactive_screen", timeout=900)


def fetch_dictionary_stats():
    return _narrative_get("/api/v1/narrative/dictionary_stats")


def fetch_taxonomy():
    return _narrative_get("/api/v1/narrative/taxonomy")


def fetch_taxonomy_full():
    return _narrative_get("/api/v1/narrative/taxonomy/full")


def post_dictionary_add(l2_sector, l3_keyword):
    return _narrative_post("/api/v1/narrative/dictionary/add",
                           json={"l2_sector": l2_sector, "l3_keyword": l3_keyword})


def post_dictionary_remove(l2_sector, l3_keyword):
    return _narrative_post("/api/v1/narrative/dictionary/remove",
                           json={"l2_sector": l2_sector, "l3_keyword": l3_keyword})


def post_dictionary_batch_archive(items):
    """items: list of {"l2_sector": str, "l3_keyword": str}"""
    return _narrative_post("/api/v1/narrative/dictionary/batch_archive", json={"items": items})


def post_dictionary_batch_restore(items):
    """items: list of {"l2_sector": str, "l3_keyword": str}"""
    return _narrative_post("/api/v1/narrative/dictionary/batch_restore", json={"items": items})


def post_dictionary_batch_move(source_l2, target_l2, keywords):
    """keywords: list of str"""
    return _narrative_post("/api/v1/narrative/dictionary/batch_move",
                           json={"source_l2": source_l2, "target_l2": target_l2, "keywords": keywords})


def post_dictionary_batch_delete(items):
    """items: list of {"l2_sector": str, "l3_keyword": str}"""
    return _narrative_post("/api/v1/narrative/dictionary/batch_delete", json={"items": items})


def post_dictionary_batch_mark_noise(items):
    """items: list of {"l2_sector": str, "l3_keyword": str}"""
    return _narrative_post("/api/v1/narrative/dictionary/batch_mark_noise", json={"items": items})


def post_dictionary_batch_update_tier(items):
    """items: list of {"l2_sector": str, "l3_keyword": str, "signal_tier": str}"""
    return _narrative_post("/api/v1/narrative/dictionary/batch_update_tier", json={"items": items})


def post_dictionary_rename_l2(old_name, new_name):
    return _narrative_post("/api/v1/narrative/dictionary/rename_l2",
                           json={"old_name": old_name, "new_name": new_name})


def post_dictionary_delete_l2(l2_sector, mode="archive"):
    return _narrative_post("/api/v1/narrative/dictionary/delete_l2",
                           json={"l2_sector": l2_sector, "mode": mode})


def post_dictionary_export_to_json():
    """Snapshot current active dictionary (seed+approved) back to seed_taxonomy.json."""
    return _narrative_post("/api/v1/narrative/dictionary/export_to_json", json={})


def fetch_uncategorized():
    return _narrative_get("/api/v1/narrative/uncategorized")


def migrate_uncategorized(min_confidence=0.4):
    return _narrative_post("/api/v1/narrative/uncategorized/migrate",
                           json={"min_confidence": min_confidence})


def propose_uncategorized():
    return _narrative_post("/api/v1/narrative/uncategorized/propose")


def post_borderline_force_pass(term):
    return _narrative_post("/api/v1/narrative/borderline/force_pass", params={"term": term})


def post_borderline_mark_noise(term, ttl_days=90):
    return _narrative_post("/api/v1/narrative/borderline/mark_noise",
                           params={"term": term, "ttl_days": ttl_days})


def fetch_term_trace(term):
    return _narrative_get("/api/v1/narrative/term_trace", params={"term": term})


def fetch_recently_promoted(days=7):
    return _narrative_get("/api/v1/narrative/recently_promoted", params={"days": days})


def fetch_new_terms(days=1, top_k=50):
    return _narrative_get("/api/v1/narrative/new_terms", params={"days": days, "top_k": top_k})


def fetch_borderline_terms(days=30, min_age_days=0):
    return _narrative_get("/api/v1/narrative/borderline_terms",
                          params={"days": days, "min_age_days": min_age_days})


def fetch_l2_l3_detail(days=7):
    return _narrative_get("/api/v1/narrative/l2_l3_detail", params={"days": days})


@cache_ok(ttl=60)
def fetch_l2_radar_snapshot(snapshot_date: str):
    return _narrative_get("/api/v1/narrative/l2_radar_snapshot", params={"snapshot_date": snapshot_date})


def fetch_quadrant_history(days=30):
    return _narrative_get("/api/v1/narrative/quadrant_history", params={"days": days})


def fetch_rotation_waveform(days=90, as_of_date: str | None = None):
    params = {"days": days}
    if as_of_date:
        params["as_of_date"] = as_of_date
    return _narrative_get("/api/v1/narrative/rotation_waveform", params=params)


def fetch_l2_daily_profile(l2_sector: str, days: int = 180):
    return _narrative_get("/api/v1/narrative/l2_daily_profile",
                          params={"l2_sector": l2_sector, "days": days})


@cache_ok(ttl=60)
def fetch_tfidf_terms(days=7, top_k=50, show_all=False):
    return _narrative_get("/api/v1/narrative/tfidf_terms",
                          params={"days": days, "top_k": top_k, "show_all": show_all})


def fetch_corpus_stats():
    return _narrative_get("/api/v1/narrative/corpus_stats")


def fetch_noise_words():
    return _narrative_get("/api/v1/narrative/noise_words")


def post_noise_word_add(term, ttl_days=90, reason="manual_cio"):
    return _narrative_post("/api/v1/narrative/noise_words/add",
                           params={"term": term, "ttl_days": ttl_days, "reason": reason})


def post_noise_word_remove(term):
    return _narrative_post("/api/v1/narrative/noise_words/remove", params={"term": term})


def fetch_quality_log(days=3, per_day=50):
    return _narrative_get("/api/v1/narrative/quality_log", params={"days": days, "per_day": per_day})


def trigger_slow_clock():
    return _narrative_post("/api/v1/narrative/run_slow_clock")


def fetch_slow_clock_status():
    return _narrative_get("/api/v1/narrative/slow_clock_status")


@cache_ok(ttl=60)
def fetch_narrative_sector_heat(days=7):
    return _narrative_get("/api/v1/narrative/sector_heat", params={"days": days})


# ==========================================
# 4. CIO 观察池 (Watchlist)
# ==========================================

@cache_ok(ttl=30)
def fetch_cio_watchlist():
    return _narrative_get("/api/v1/arena/watchlist")


def add_to_cio_watchlist(ticker, notes=""):
    fetch_cio_watchlist.clear()
    return _narrative_post("/api/v1/arena/watchlist/add",
                           json={"ticker": ticker, "notes": notes})


def remove_from_cio_watchlist(ticker):
    fetch_cio_watchlist.clear()
    return _narrative_post("/api/v1/arena/watchlist/remove", json={"ticker": ticker})


def update_cio_watchlist_notes(ticker, notes):
    fetch_cio_watchlist.clear()
    return _narrative_post("/api/v1/arena/watchlist/update_notes",
                           json={"ticker": ticker, "notes": notes})


# ==========================================
# 5. Alpaca 数据增强
# ==========================================

@cache_ok(ttl=300)
def get_alpaca_ticker_news(ticker, limit=5):
    return _narrative_get("/api/v1/alpaca/ticker_news",
                          params={"ticker": ticker, "limit": limit})


@cache_ok(ttl=60)
def get_ticker_cooccurrence(ticker, days=7):
    return _narrative_get("/api/v1/narrative/ticker_cooccurrence",
                          params={"ticker": ticker, "days": days})


def get_batch_ticker_cooccurrence(tickers: list, days: int = 7) -> dict:
    """Batch wrapper: {ticker: cooccurrence_resp} for resonance matching."""
    result = {}
    for t in tickers:
        try:
            result[t] = get_ticker_cooccurrence(t, days=days)
        except Exception:
            result[t] = {"data": []}
    return result


@cache_ok(ttl=60)
def get_alpaca_snapshots(tickers_tuple):
    """tickers_tuple: tuple of ticker strings (hashable for cache)。"""
    symbols = ",".join(tickers_tuple)
    return _narrative_get("/api/v1/alpaca/snapshots", params={"symbols": symbols})


# ==========================================
# 6. ETF 相对强度 (前端 yfinance 计算)
# ==========================================

@cache_ok(ttl=3600)
def get_etf_rs20d(tickers: tuple) -> dict:
    """计算各 ETF 近 20 日相对 SPY 超额收益，用于 L2 板块偏离检测。"""
    import numpy as np
    try:
        spy_hist = yf.Ticker("SPY", session=new_yf_session()).history(period="30d")
        spy_prices = spy_hist["Close"].dropna().astype(float) if not spy_hist.empty else pd.Series(dtype=float)
        spy_ret20 = float((spy_prices.iloc[-1] / spy_prices.iloc[-21] - 1) * 100) if len(spy_prices) >= 21 else 0.0
    except Exception:
        spy_ret20 = 0.0

    result = {}
    for t in tickers:
        try:
            hist = yf.Ticker(t, session=new_yf_session()).history(period="30d")
            if hist.empty or len(hist) < 5:
                result[t] = 0.0
                continue
            prices = hist["Close"].dropna().astype(float)
            if len(prices) >= 21:
                ret20 = float((prices.iloc[-1] / prices.iloc[-21] - 1) * 100)
                rs = ret20 - spy_ret20
            else:
                rs = 0.0
            result[t] = round(rs, 2) if not (np.isnan(rs) or np.isinf(rs)) else 0.0
        except Exception:
            result[t] = 0.0
    return result


# ---------------------------------------------------------------------------
# Ticker Keyword Affinity (TKA) wrappers
# ---------------------------------------------------------------------------

def get_ticker_affinity_list(ticker="", l2_sector="", status="active"):
    params = {}
    if ticker:
        params["ticker"] = ticker
    if l2_sector:
        params["l2_sector"] = l2_sector
    if status:
        params["status"] = status
    return _narrative_get("/api/v1/narrative/ticker_affinity/list", params=params)


def get_ticker_affinity_stats():
    return _narrative_get("/api/v1/narrative/ticker_affinity/stats")


def post_ticker_affinity_add(ticker, l2_sector, l3_keyword, affinity_weight=1.0):
    return _narrative_post("/api/v1/narrative/ticker_affinity/add", json={
        "ticker": ticker, "l2_sector": l2_sector,
        "l3_keyword": l3_keyword, "affinity_weight": affinity_weight,
    })


def post_ticker_affinity_batch_add(items):
    """items: list of {"ticker", "l2_sector", "l3_keyword", "affinity_weight"?}"""
    return _narrative_post("/api/v1/narrative/ticker_affinity/batch_add", json={"items": items})


def post_ticker_affinity_update_weight(ticker, l3_keyword, affinity_weight):
    return _narrative_post("/api/v1/narrative/ticker_affinity/update_weight", json={
        "ticker": ticker, "l3_keyword": l3_keyword, "affinity_weight": affinity_weight,
    })


def post_ticker_affinity_batch_archive(items):
    """items: list of {"ticker", "l3_keyword"}"""
    return _narrative_post("/api/v1/narrative/ticker_affinity/batch_archive", json={"items": items})


def post_ticker_affinity_batch_restore(items):
    """items: list of {"ticker", "l3_keyword"}"""
    return _narrative_post("/api/v1/narrative/ticker_affinity/batch_restore", json={"items": items})


def get_ticker_affinity_suggestions(ticker):
    return _narrative_get("/api/v1/narrative/ticker_affinity/suggestions", params={"ticker": ticker})


def post_ticker_affinity_batch_approve(items):
    """items: list of {"ticker", "l2_sector", "l3_keyword", "affinity_weight"?}"""
    return _narrative_post("/api/v1/narrative/ticker_affinity/batch_approve", json={"items": items})


# ==========================================
# D 组日级快照 — 历史存储与只读查询
# ==========================================

@cache_ok(ttl=60, show_spinner=False)
def fetch_d_today_snap_date() -> str | None:
    """GET /api/v1/d_history/today → 当前交易日 snap_date。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_history/today", timeout=10)
        r.raise_for_status()
        return r.json().get("snap_date")
    except Exception:
        return None


@cache_ok(ttl=30, show_spinner=False)
def fetch_d_history_dates(limit: int = 90) -> dict:
    """GET /api/v1/d_history/dates"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_history/dates",
                         params={"limit": limit}, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300, show_spinner=False)
def fetch_d_history_momentum(date: str, status: str = "actual") -> dict:
    """GET /api/v1/d_history/momentum"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_history/momentum",
                         params={"date": date, "status": status}, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300, show_spinner=False)
def fetch_d_history_resonance(date: str, status: str = "actual") -> dict:
    """GET /api/v1/d_history/resonance"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_history/resonance",
                         params={"date": date, "status": status}, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def save_d_snapshot_today(
    momentum_resp: dict,
    resonance_resp: dict,
    snap_date: str,
    price_asof_map: dict | None = None,
) -> dict:
    """POST /api/v1/d_history/save_today（带 X-Internal-Token）"""
    payload = {
        "momentum_resp": momentum_resp,
        "resonance_resp": resonance_resp,
        "snap_date": snap_date,
        "snapshot_source": "page3_local",
        "price_asof_map": price_asof_map or {},
    }
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/d_history/save_today",
            json=payload,
            headers=_internal_headers(),
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def trigger_d_history_backfill(days: int = 7, force: bool = False) -> dict:
    """POST /api/v1/d_history/backfill"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/d_history/backfill",
            json={"days": days, "force": force},
            headers=_internal_headers(),
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def fetch_d_history_backfill_status() -> dict:
    """GET /api/v1/d_history/backfill_status (no cache)"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_history/backfill_status", timeout=10)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=30, show_spinner=False)
def fetch_d_long_history_preflight(windows: list[int] | tuple[int, ...] = (60, 90, 120)) -> dict:
    """GET /api/v1/d_history/long_backfill/preflight。"""
    try:
        raw = ",".join(str(int(w)) for w in windows)
        r = requests.get(
            f"{API_BASE_URL}/api/v1/d_history/long_backfill/preflight",
            params={"windows": raw},
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def trigger_d_long_history_run(
    mode: str,
    windows: list[int] | tuple[int, ...] = (60, 90, 120),
    run_compare: bool = True,
) -> dict:
    """POST /api/v1/d_history/long_backfill/run。"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/d_history/long_backfill/run",
            json={
                "mode": mode,
                "windows": [int(w) for w in windows],
                "run_compare": bool(run_compare),
            },
            headers=_internal_headers(),
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()
        if data.get("success"):
            fetch_d_long_history_preflight.clear()
            fetch_d_history_dates.clear()
            fetch_d_history_momentum.clear()
            fetch_d_history_resonance.clear()
        return data
    except Exception as e:
        return {"success": False, "error": str(e)}


def fetch_d_long_history_status() -> dict:
    """GET /api/v1/d_history/long_backfill/status (no cache)。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_history/long_backfill/status", timeout=10)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# D 组共振守擂
# ---------------------------------------------------------------------------

@cache_ok(ttl=300)
def fetch_d_conviction_today() -> dict:
    """GET /api/v1/d_endurance/today"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_endurance/today", timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300)
def fetch_d_conviction_history(date: str) -> dict:
    """GET /api/v1/d_endurance/history?date=YYYY-MM-DD"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/d_endurance/history",
                         params={"date": date}, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300)
def fetch_l2_state(as_of_date: str | None = None) -> dict:
    """GET /api/v1/rotation/state"""
    params = {}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/rotation/state",
                         params=params, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def post_d_conviction_replay(
    days: int = 30,
    disable_rotation: bool = True,
    include_backfill: bool = False,
) -> dict:
    """POST /api/v1/d_endurance/replay

    `include_backfill=True` 时把 `backfill_recomputed` 历史快照也纳入回看
    （优先 actual，缺则降级），用于冷启动期间 actual 数据不足时跑实证。
    """
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/d_endurance/replay",
            json={
                "days": days,
                "disable_rotation": disable_rotation,
                "include_backfill": include_backfill,
            },
            headers=_internal_headers(),
            timeout=300,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def ensure_d_snapshot_latest(snap_date: str | None = None, force: bool = False) -> dict:
    """POST /api/v1/d_history/ensure_latest（后端独立补齐最近收盘日 D 快照）"""
    payload = {"force": bool(force)}
    if snap_date:
        payload["snap_date"] = snap_date
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/d_history/ensure_latest",
            json=payload,
            headers=_internal_headers(),
            timeout=180,
        )
        r.raise_for_status()
        data = r.json()
        if data.get("success"):
            fetch_d_history_dates.clear()
            fetch_d_history_momentum.clear()
            fetch_d_history_resonance.clear()
        return data
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300)
def fetch_ticker_factor_snapshot(
    as_of_date: str | None = None,
    ticker: str | None = None,
) -> dict:
    """GET /api/v1/ticker_factor/snapshot。本 plan 不直接渲染，备用。"""
    params: dict = {}
    if as_of_date:
        params["as_of_date"] = as_of_date
    if ticker:
        params["ticker"] = ticker
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/ticker_factor/snapshot",
            params=params,
            timeout=20,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=180)
def fetch_narrative_momentum(as_of_date: str | None = None, days: int = 30) -> dict:
    """GET /api/v1/narrative_momentum。供 page2 Tab5 升维共振模式使用。"""
    params: dict = {"days": days}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/narrative_momentum",
                         params=params, timeout=30)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "data": []}


@cache_ok(ttl=180)
def fetch_narrative_v3_coverage() -> dict:
    """GET /api/v1/narrative_v3/coverage。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/narrative_v3/coverage", timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "latest_common_date": None, "sources": {}}


@cache_ok(ttl=180)
def fetch_narrative_v3_rotation(
    as_of_date: str | None = None,
    days: int = 90,
    mode: str = "main",
) -> dict:
    """GET /api/v1/narrative_v3/rotation。"""
    params: dict = {"days": days, "mode": mode}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/narrative_v3/rotation",
                         params=params, timeout=30)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "data": [], "state_buckets": {}}


@cache_ok(ttl=180)
def fetch_narrative_v3_events(as_of_date: str | None = None, days: int = 30) -> dict:
    """GET /api/v1/narrative_v3/events。"""
    params: dict = {"days": days}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/narrative_v3/events",
                         params=params, timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "events": []}


@cache_ok(ttl=180)
def fetch_narrative_v3_l2_detail(
    l2_sector: str,
    as_of_date: str | None = None,
    days: int = 90,
) -> dict:
    """GET /api/v1/narrative_v3/l2_detail。"""
    params: dict = {"l2_sector": l2_sector, "days": days}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/narrative_v3/l2_detail",
                         params=params, timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "series": [], "latest": None}


def trigger_narrative_v3_backfill(days: int = 90, force: bool = False) -> dict:
    """POST /api/v1/narrative_v3/backfill（带 X-Internal-Token）。"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/narrative_v3/backfill",
            json={"days": int(days), "force": bool(force)},
            headers=_internal_headers(),
            timeout=300,
        )
        r.raise_for_status()
        data = r.json()
        if data.get("success"):
            fetch_narrative_v3_coverage.clear()
            fetch_narrative_v3_rotation.clear()
            fetch_narrative_v3_events.clear()
            fetch_narrative_v3_l2_detail.clear()
        return data
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=600)
def fetch_narrative_episodes(
    as_of_date: str | None = None,
    days: int = 90,
    family_filter: list[str] | tuple[str, ...] | str | None = None,
    min_duration: int | None = None,
) -> dict:
    """GET /api/v1/narrative_v3/episodes。"""
    params: dict = {"days": days}
    if as_of_date:
        params["as_of_date"] = as_of_date
    if family_filter:
        if isinstance(family_filter, (list, tuple)):
            params["family_filter"] = ",".join(str(x) for x in family_filter)
        else:
            params["family_filter"] = str(family_filter)
    if min_duration is not None:
        params["min_duration"] = int(min_duration)
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/narrative_v3/episodes",
            params=params,
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "episodes": []}


@cache_ok(ttl=600)
def fetch_narrative_handoffs(
    as_of_date: str | None = None,
    days: int = 90,
    min_score: float = 0.5,
    outcome_filter: list[str] | tuple[str, ...] | str | None = None,
) -> dict:
    """GET /api/v1/narrative_v3/handoffs。"""
    params: dict = {"days": days, "min_score": min_score}
    if as_of_date:
        params["as_of_date"] = as_of_date
    if outcome_filter:
        if isinstance(outcome_filter, (list, tuple)):
            params["outcome_filter"] = ",".join(str(x) for x in outcome_filter)
        else:
            params["outcome_filter"] = str(outcome_filter)
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/narrative_v3/handoffs",
            params=params,
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "handoffs": []}


@cache_ok(ttl=600)
def fetch_market_regime(as_of_date: str | None = None) -> dict:
    """GET /api/v1/narrative_v3/market_regime。"""
    params: dict = {}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/narrative_v3/market_regime",
            params=params,
            timeout=20,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=600)
def fetch_sequence_strip(as_of_date: str | None = None, days: int = 90) -> dict:
    """GET /api/v1/narrative_v3/sequence_strip。"""
    params: dict = {"days": days}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/narrative_v3/sequence_strip",
            params=params,
            timeout=20,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "segments": []}


@cache_ok(ttl=600)
def fetch_l2_episode_detail(
    l2_sector: str,
    as_of_date: str | None = None,
    days: int = 90,
) -> dict:
    """GET /api/v1/narrative_v3/l2_episode_detail。"""
    params: dict = {"l2_sector": l2_sector, "days": days}
    if as_of_date:
        params["as_of_date"] = as_of_date
    try:
        r = requests.get(
            f"{API_BASE_URL}/api/v1/narrative_v3/l2_episode_detail",
            params=params,
            timeout=20,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "recent_episodes": []}


def trigger_episodes_backfill(days: int = 90, force: bool = False) -> dict:
    """POST /api/v1/narrative_v3/episodes_backfill（带 X-Internal-Token）。"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/narrative_v3/episodes_backfill",
            json={"days": int(days), "force": bool(force)},
            headers=_internal_headers(),
            timeout=300,
        )
        r.raise_for_status()
        data = r.json()
        if data.get("success"):
            fetch_narrative_episodes.clear()
            fetch_narrative_handoffs.clear()
            fetch_market_regime.clear()
            fetch_sequence_strip.clear()
            fetch_l2_episode_detail.clear()
        return data
    except Exception as e:
        return {"success": False, "error": str(e)}


# ==========================================
# 7. GBDT 选股 API 客户端
# ==========================================

def gbdt_score(
    price_df,
    vol_df=None,
    meta_data: dict = None,
    pit_meta_records: dict = None,
    month_specs: list = None,
    z_seed_tickers: list = None,
    conv_config_a: dict = None,
    conv_config_b: dict = None,
    arena_save_n: int = 10,
) -> dict:
    """调用后端 /api/v1/gbdt/score（GBDT 月度打分，镜像 arena_backfill_score 分片逻辑）。

    与 arena_backfill_score 的主要差异：
    - 打分换成 gbdt_scorer.predict + SHAP 组级贡献
    - 后端 score 接口已内部 upsert_gbdt_batch，客户端无需额外落盘

    Returns:
        成功：{success, gbdt_records:{月:{档:wrap_record}}, conv_state_a/b, conv_holders_a/b,
               bootstrapped, train_end}
        失败：{success:False, error:..., gbdt_records:{}, partial:bool}
    """
    _CHUNK = 12
    specs  = month_specs or []

    try:
        price_records = {str(k): v for k, v in price_df.to_dict(orient="index").items()}
        vol_records: dict = {}
        if vol_df is not None and not vol_df.empty:
            vol_records = {str(k): v for k, v in vol_df.to_dict(orient="index").items()}

        price_payload    = _sanitize_floats(price_records)
        vol_payload      = _sanitize_floats(vol_records)
        meta_payload     = _sanitize_floats(meta_data or {})
        pit_meta_payload = _sanitize_floats(pit_meta_records or {})
        cfg_a_payload    = _sanitize_floats(conv_config_a or {})
        cfg_b_payload    = _sanitize_floats(conv_config_b or {})

        all_gbdt_records: dict = {}
        carry: dict = {}

        chunks = [specs[i:i + _CHUNK] for i in range(0, len(specs), _CHUNK)]
        total_chunks = len(chunks)

        for chunk_idx, chunk in enumerate(chunks, 1):
            payload = {
                "price_records":     price_payload,
                "vol_records":       vol_payload,
                "meta_data":         meta_payload,
                "pit_meta_records":  pit_meta_payload,
                "month_specs":       chunk,
                "z_seed_tickers":    list(z_seed_tickers or []),
                "conv_config_a":     cfg_a_payload,
                "conv_config_b":     cfg_b_payload,
                "arena_save_n":      arena_save_n,
                "init_conv_state_a":   carry.get("conv_state_a", {}),
                "init_conv_holders_a": carry.get("conv_holders_a", []),
                "init_conv_state_b":   carry.get("conv_state_b", {}),
                "init_conv_holders_b": carry.get("conv_holders_b", []),
            }
            try:
                r = requests.post(
                    f"{API_BASE_URL}/api/v1/gbdt/score",
                    json=payload,
                    timeout=300,
                )
                r.raise_for_status()
                data = r.json()
            except Exception as chunk_err:
                return {
                    "success":       False,
                    "error":         f"第 {chunk_idx}/{total_chunks} 批失败（{chunk_err}）",
                    "gbdt_records":  all_gbdt_records,
                    "partial":       True,
                    "completed_chunks": chunk_idx - 1,
                    "total_chunks":  total_chunks,
                    "conv_state_a":  carry.get("conv_state_a", {}),
                    "conv_holders_a": carry.get("conv_holders_a", []),
                    "conv_state_b":  carry.get("conv_state_b", {}),
                    "conv_holders_b": carry.get("conv_holders_b", []),
                }
            if not data.get("success"):
                return {**data, "gbdt_records": all_gbdt_records, "partial": True,
                        "completed_chunks": chunk_idx - 1, "total_chunks": total_chunks}

            all_gbdt_records.update(data.get("gbdt_records", {}))
            carry = {
                "conv_state_a":   data.get("conv_state_a", {}),
                "conv_holders_a": data.get("conv_holders_a", []),
                "conv_state_b":   data.get("conv_state_b", {}),
                "conv_holders_b": data.get("conv_holders_b", []),
            }

        return {
            "success":        True,
            "gbdt_records":   all_gbdt_records,
            "completed_chunks": total_chunks,
            "total_chunks":   total_chunks,
            "conv_state_a":   carry.get("conv_state_a", {}),
            "conv_holders_a": carry.get("conv_holders_a", []),
            "conv_state_b":   carry.get("conv_state_b", {}),
            "conv_holders_b": carry.get("conv_holders_b", []),
        }
    except Exception as exc:
        return {"success": False, "error": str(exc), "gbdt_records": {}}


def gbdt_oos_replay(
    price_df,
    vol_df=None,
    meta_data: dict = None,
    pit_meta_records: dict = None,
    month_specs: list = None,
    z_seed_tickers: list = None,
    arena_save_n: int = 10,
) -> dict:
    """调后端 /api/v1/gbdt/oos_replay（真实样本外 walk-forward 回放，写 gbdt_history_oos）。

    与 gbdt_score 不同：walk-forward 须一次看全部月份建训练窗口，**不分片**，整包发。
    返回：{success, gbdt_records, n_months, oos_start, min_train_months} 或 {success:False, error}
    """
    try:
        price_records = {str(k): v for k, v in price_df.to_dict(orient="index").items()}
        vol_records: dict = {}
        if vol_df is not None and not vol_df.empty:
            vol_records = {str(k): v for k, v in vol_df.to_dict(orient="index").items()}
        payload = {
            "price_records":    _sanitize_floats(price_records),
            "vol_records":      _sanitize_floats(vol_records),
            "meta_data":        _sanitize_floats(meta_data or {}),
            "pit_meta_records": _sanitize_floats(pit_meta_records or {}),
            "month_specs":      list(month_specs or []),
            "z_seed_tickers":   list(z_seed_tickers or []),
            "arena_save_n":     arena_save_n,
        }
        r = requests.post(
            f"{API_BASE_URL}/api/v1/gbdt/oos_replay",
            json=payload, timeout=600,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def gbdt_retrain(
    grades: list = None,
    price_df=None,
    vol_df=None,
    pit_meta_records: dict = None,
    month_specs: list = None,
    z_seed_tickers: list = None,
) -> dict:
    """调用后端 /api/v1/gbdt/retrain（触发重训 + 晋级闸）。

    Returns:
        成功：{success, train_end, results:{档:{promoted, challenger_version}}}
        现役 IC 死：{success:False, champion_ic_dead:True, grade, champion_ic}
    """
    try:
        price_records: dict = {}
        vol_records: dict = {}
        if price_df is not None and not price_df.empty:
            price_records = {str(k): v for k, v in price_df.to_dict(orient="index").items()}
        if vol_df is not None and not vol_df.empty:
            vol_records = {str(k): v for k, v in vol_df.to_dict(orient="index").items()}

        payload = {
            "grades":            list(grades or []),
            "price_records":     _sanitize_floats(price_records),
            "vol_records":       _sanitize_floats(vol_records),
            "pit_meta_records":  _sanitize_floats(pit_meta_records or {}),
            "month_specs":       list(month_specs or []),
            "z_seed_tickers":    list(z_seed_tickers or []),
        }
        r = requests.post(
            f"{API_BASE_URL}/api/v1/gbdt/retrain",
            json=payload,
            timeout=600,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def gbdt_shap_detail(
    price_df,
    vol_df=None,
    meta_data: dict = None,
    pit_meta_records: dict = None,
    month_spec: dict = None,
    grade: str = "",
    z_seed_tickers: list = None,
) -> dict:
    """调后端 /api/v1/gbdt/shap_detail，取单月单档因子级 SHAP 矩阵。

    返回成功：{success, grade, month_key, features, feature_cn, groups,
              base_value, rows:[{ticker, name, pred, shap:{col:v}, feat:{col:v}}]}
    失败：{success:False, error:...}
    """
    try:
        price_records = {str(k): v for k, v in price_df.to_dict(orient="index").items()}
        vol_records: dict = {}
        if vol_df is not None and not vol_df.empty:
            vol_records = {str(k): v for k, v in vol_df.to_dict(orient="index").items()}
        payload = {
            "price_records":    _sanitize_floats(price_records),
            "vol_records":      _sanitize_floats(vol_records),
            "meta_data":        _sanitize_floats(meta_data or {}),
            "pit_meta_records": _sanitize_floats(pit_meta_records or {}),
            "month_spec":       month_spec or {},
            "grade":            grade,
            "z_seed_tickers":   list(z_seed_tickers or []),
        }
        r = requests.post(
            f"{API_BASE_URL}/api/v1/gbdt/shap_detail",
            json=payload, timeout=120,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def gbdt_shap_detail_oos(
    price_df,
    vol_df=None,
    meta_data: dict = None,
    pit_meta_records: dict = None,
    month_specs: list = None,
    target_month: str = "",
    grade: str = "",
    z_seed_tickers: list = None,
) -> dict:
    """调后端 /api/v1/gbdt/shap_detail_oos，用目标月 walk-forward 模型现算因子级 SHAP。

    返回成功：{success, grade, month_key, features, feature_cn, groups,
              base_value, rows:[{ticker, name, pred, shap:{col:v}, feat:{col:v}}]}
    失败：{success:False, error:...}
    """
    try:
        price_records = {str(k): v for k, v in price_df.to_dict(orient="index").items()}
        vol_records: dict = {}
        if vol_df is not None and not vol_df.empty:
            vol_records = {str(k): v for k, v in vol_df.to_dict(orient="index").items()}
        payload = {
            "price_records":    _sanitize_floats(price_records),
            "vol_records":      _sanitize_floats(vol_records),
            "meta_data":        _sanitize_floats(meta_data or {}),
            "pit_meta_records": _sanitize_floats(pit_meta_records or {}),
            "month_specs":      month_specs or [],
            "target_month":     target_month,
            "grade":            grade,
            "z_seed_tickers":   list(z_seed_tickers or []),
        }
        r = requests.post(
            f"{API_BASE_URL}/api/v1/gbdt/shap_detail_oos",
            json=payload, timeout=300,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"success": False, "error": str(exc)}


@cache_ok(ttl=60, show_spinner=False)
def fetch_gbdt_history() -> dict:
    """从后端读取全量 GBDT 月度档案（镜像 fetch_arena_history）。

    返回格式（已规范化）：
      {"YYYY-MM": {"A": {"tickers": [...records...], "gate_status": "open"/"closed",
                         "gate_reason": ""}, ...}, ...}
    每条 record：{ticker, name, score, shap:{因子组:贡献}}。
    """
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/gbdt/history", timeout=15)
        r.raise_for_status()
        raw = r.json().get("history", {})
        normalized: dict = {}
        for _month, _cls_map in raw.items():
            if not isinstance(_cls_map, dict):
                continue
            _norm_cls: dict = {}
            for _cls, _rec in _cls_map.items():
                _norm_cls[_cls] = _normalize_arena_record(_rec)
            normalized[_month] = _norm_cls
        return normalized
    except Exception:
        return {}


@cache_ok(ttl=60, show_spinner=False)
def fetch_gbdt_oos_history() -> dict:
    """从后端读取 OOS（walk-forward）回放档案，格式同 fetch_gbdt_history。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/gbdt/oos_history", timeout=15)
        r.raise_for_status()
        raw = r.json().get("history", {})
        normalized: dict = {}
        for _month, _cls_map in raw.items():
            if not isinstance(_cls_map, dict):
                continue
            _norm_cls: dict = {}
            for _cls, _rec in _cls_map.items():
                _norm_cls[_cls] = _normalize_arena_record(_rec)
            normalized[_month] = _norm_cls
        return normalized
    except Exception:
        return {}


@cache_ok(ttl=3600 * 4, show_spinner=False)
def fetch_gbdt_oos_prices(tickers: tuple) -> dict:
    """从后端读 OOS 回测持仓票的股息复权日线（Sharadar，含退市票）。

    返回 {ticker: [[date,o,h,l,c,v], ...]}。给 Page 6 净值重建用，替代前端 yfinance
    （后者只有 ~5 年、缺退市票）。tickers 用 tuple 以便 st.cache_data 缓存。
    """
    if not tickers:
        return {}
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/gbdt/oos_prices",
            json={"tickers": list(tickers)},
            timeout=180,
        )
        r.raise_for_status()
        return r.json().get("prices", {}) or {}
    except Exception:
        return {}


def get_gbdt_state(grade: str) -> tuple[dict, list]:
    """读 GBDT 守擂信念状态（镜像 fetch_conviction_state，读 gbdt_conviction_state 表）。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/gbdt/state/{grade}", timeout=10)
        r.raise_for_status()
        data = r.json()
        return data.get("state", {}), data.get("holders", [])
    except Exception:
        return {}, []


def save_gbdt_state(grade: str, state: dict, holders: list) -> bool:
    """将 GBDT 守擂信念状态推送到后端持久化（镜像 push_conviction_state）。"""
    try:
        r = requests.post(
            f"{API_BASE_URL}/api/v1/gbdt/state/{grade}",
            json={"state": state, "holders": holders},
            timeout=10,
        )
        r.raise_for_status()
        return r.json().get("success", False)
    except Exception:
        return False


@cache_ok(ttl=3600)
def fetch_fundamentals_manifest() -> dict:
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/fundamentals/manifest", timeout=15)
        r.raise_for_status(); return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "tickers": []}


@cache_ok(ttl=3600)
def fetch_fundamentals(ticker: str) -> dict:
    try:
        # 关注股以外的票后端要现算（Sharadar 查询 + yfinance 补最新季度），实测 1~4 秒，
        # 偶发 yfinance 卡顿会更久，超时给宽一点
        r = requests.get(f"{API_BASE_URL}/api/v1/fundamentals/{ticker}", timeout=45)
        if r.status_code == 404:
            return r.json()
        r.raise_for_status(); return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=86400)
def fetch_estimate_quarters(ticker: str) -> dict:
    """历史时点季度预期（Alpha Vantage，2017 至今）。免费层 25 次/天，后端已按周缓存。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/estimates/{ticker}/quarters", timeout=45)
        r.raise_for_status(); return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=86400)
def fetch_retail_kpi(ticker: str) -> dict:
    """零售股同店销售 / 客流 / 客单价（SEC 8-K 提取），不在零售名单返回 success=False。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/retail_kpi/{ticker}", timeout=20)
        r.raise_for_status(); return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600)
def fetch_estimates(ticker: str, refresh: int = 1) -> dict:
    """分析师一致预期 + 90 天修正曲线。后端实时拉 yfinance，单只 5-8 秒。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/estimates/{ticker}",
                         params={"refresh": refresh}, timeout=45)
        r.raise_for_status(); return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


# ==========================================
# 机构 13F 持仓 + 国会交易
# ==========================================
def _h13f_get(path: str, params: dict, timeout: int = 60) -> dict:
    try:
        r = requests.get(f"{API_BASE_URL}{path}", params=params, timeout=timeout)
        r.raise_for_status(); return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "rows": []}


@cache_ok(ttl=3600)
def fetch_h13f_meta() -> dict:
    """报告期清单 + 名单机构（中文名/类别）。"""
    return _h13f_get("/api/v1/holdings13f/meta", {}, timeout=30)


@cache_ok(ttl=3600)
def fetch_h13f_investors(quarter: str, category: str | None = None, curated: bool = True,
                         min_tickers: int = 1, max_tickers: int = 100000,
                         min_value: float = 0.0) -> dict:
    return _h13f_get("/api/v1/holdings13f/investors", {
        "quarter": quarter, "category": category, "curated": curated,
        "min_tickers": min_tickers, "max_tickers": max_tickers, "min_value": min_value,
    })


@cache_ok(ttl=3600)
def fetch_h13f_holdings(investor: str, quarter: str) -> dict:
    return _h13f_get("/api/v1/holdings13f/holdings",
                     {"investor": investor, "quarter": quarter})


@cache_ok(ttl=3600)
def fetch_h13f_consensus(quarter: str, min_holders: int = 10, category: str | None = None,
                         curated: bool = True, stocks_only: bool = True,
                         min_tickers: int = 5, max_tickers: int = 120,
                         min_value: float = 2e9) -> dict:
    return _h13f_get("/api/v1/holdings13f/consensus", {
        "quarter": quarter, "min_holders": min_holders, "category": category,
        "curated": curated, "stocks_only": stocks_only, "min_tickers": min_tickers,
        "max_tickers": max_tickers, "min_value": min_value,
    })


@cache_ok(ttl=3600)
def fetch_h13f_new_positions(quarter: str, min_new_holders: int = 2,
                             category: str | None = None, curated: bool = True,
                             stocks_only: bool = True, exclude_universe: bool = False,
                             min_tickers: int = 5, max_tickers: int = 120,
                             min_value: float = 2e9) -> dict:
    return _h13f_get("/api/v1/holdings13f/new_positions", {
        "quarter": quarter, "min_new_holders": min_new_holders, "category": category,
        "curated": curated, "stocks_only": stocks_only,
        "exclude_universe": exclude_universe, "min_tickers": min_tickers,
        "max_tickers": max_tickers, "min_value": min_value,
    })


@cache_ok(ttl=3600)
def fetch_h13f_ticker(ticker: str, quarter: str, curated: bool = True,
                      category: str | None = None) -> dict:
    return _h13f_get("/api/v1/holdings13f/ticker", {
        "ticker": ticker, "quarter": quarter, "curated": curated, "category": category,
    })


@cache_ok(ttl=3600)
def fetch_h13f_leaderboard(years: int = 10, min_quarters: int = 8,
                           category: str | None = None, curated: bool = True) -> dict:
    """机构历史业绩排行，附 SPY 同期对照。"""
    return _h13f_get("/api/v1/holdings13f/leaderboard", {
        "years": years, "min_quarters": min_quarters,
        "category": category, "curated": curated,
    }, timeout=120)


@cache_ok(ttl=3600)
def fetch_h13f_curve(investorname: str, years: int = 10) -> dict:
    """单家机构的逐季净值曲线。"""
    return _h13f_get("/api/v1/holdings13f/curve",
                     {"investorname": investorname, "years": years})


@cache_ok(ttl=1800)
def fetch_congress_trades(days: int = 180, ticker: str | None = None,
                          member: str | None = None, stocks_only: bool = True) -> dict:
    return _h13f_get("/api/v1/congress/trades", {
        "days": days, "ticker": ticker, "member": member, "stocks_only": stocks_only,
    }, timeout=30)


@cache_ok(ttl=1800)
def fetch_congress_hot(days: int = 90, min_members: int = 2) -> dict:
    return _h13f_get("/api/v1/congress/hot",
                     {"days": days, "min_members": min_members}, timeout=30)


@cache_ok(ttl=1800)
def fetch_insider_clusters(days: int = 180, mcap_only: bool = True) -> dict:
    return _h13f_get("/api/v1/insider/clusters",
                     {"days": days, "mcap_only": mcap_only}, timeout=60)


@cache_ok(ttl=1800)
def fetch_insider_trades(days: int = 90, ticker: str | None = None, code: str = "P") -> dict:
    return _h13f_get("/api/v1/insider/trades",
                     {"days": days, "ticker": ticker, "code": code}, timeout=60)


# ==========================================
# 行业估值分位（页面 10_行业PE）
# 后端读预计算 parquet，毫秒级，缓存放长一点
# ==========================================
@cache_ok(ttl=3600 * 12)
def fetch_valuation_universe() -> dict:
    """下拉用：sector / industry 名单 + 指标清单 + 数据截止月。"""
    return _h13f_get("/api/v1/valuation/universe", {}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_snapshot(metric: str = "pe", level: str = "industry",
                             min_n: int = 5) -> dict:
    """当期各行业估值分位排行。"""
    return _h13f_get("/api/v1/valuation/snapshot",
                     {"metric": metric, "level": level, "min_n": min_n}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_members(groups: tuple, metric: str = "pe",
                            level: str = "industry") -> dict:
    """指定行业当期每家公司的估值点。groups 传 tuple 才能被 st.cache_data 哈希。"""
    return _h13f_get("/api/v1/valuation/members",
                     {"groups": ",".join(groups), "metric": metric, "level": level},
                     timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_history(group: str, metric: str = "pe", level: str = "industry",
                            ticker: str | None = None, start: str = "2015-01") -> dict:
    """行业历史分位带 + 可选叠加个股线。"""
    return _h13f_get("/api/v1/valuation/history",
                     {"group": group, "metric": metric, "level": level,
                      "ticker": ticker, "start": start}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_sector_history(metric: str = "pe", start: str = "2000-01") -> dict:
    """11 个大类行业历史中位数。"""
    return _h13f_get("/api/v1/valuation/sector_history",
                     {"metric": metric, "start": start}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_concentration(start: str = "2005-12") -> dict:
    """板块涨幅集中度：市值加权(≈ETF) − 成员中位收益 + 跑赢占比。"""
    return _h13f_get("/api/v1/valuation/concentration", {"start": start}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_aggregate(ticker: str | None = None, start: str = "1999-01") -> dict:
    """整体市盈率（总市值÷总利润）：大盘体温 + 大类热力图 + 个股溢价。"""
    return _h13f_get("/api/v1/valuation/aggregate", {"ticker": ticker, "start": start}, timeout=30)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_cape() -> dict:
    """Shiller 市盈率（CAPE）1881 至今。"""
    return _h13f_get("/api/v1/valuation/cape", {}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_buffett() -> dict:
    """巴菲特指标（市值 ÷ GDP）+ 企业利润 ÷ GDP，1950 至今。"""
    return _h13f_get("/api/v1/valuation/buffett", {}, timeout=60)


@cache_ok(ttl=3600 * 12)
def fetch_valuation_lookup(ticker: str) -> dict:
    """票 → 所属 sector / industry。"""
    return _h13f_get("/api/v1/valuation/lookup", {"ticker": ticker}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_benchmark_tickers(tickers: tuple) -> dict:
    """票 → 达莫达兰行业基准。tickers 传 tuple 才能被 st.cache_data 哈希。"""
    return _h13f_get("/api/v1/benchmark/tickers", {"tickers": ",".join(tickers)}, timeout=20)


@cache_ok(ttl=3600 * 12)
def fetch_benchmark_erp() -> dict:
    """美国隐含 ERP 序列 + 国家 ERP 表。"""
    return _h13f_get("/api/v1/benchmark/erp", {}, timeout=20)


def clear_valuation_caches():
    fetch_valuation_universe.clear()
    fetch_valuation_snapshot.clear()
    fetch_valuation_members.clear()
    fetch_valuation_history.clear()
    fetch_valuation_sector_history.clear()
    fetch_valuation_concentration.clear()
    fetch_valuation_aggregate.clear()
    fetch_valuation_cape.clear()
    fetch_valuation_buffett.clear()
    fetch_valuation_lookup.clear()


# ==========================================
# 币圈再平衡监控（后端 crypto/rebalance_monitor.py）
# ==========================================
@cache_ok(ttl=600)
def fetch_crypto_rebalance(holdings: tuple[tuple[str, float], ...], band: float) -> dict:
    """持仓传 tuple 而不是 dict,让 cache_data 能算出稳定的 key。"""
    try:
        r = requests.post(f"{API_BASE_URL}/api/v1/crypto/rebalance_check",
                          json={"holdings": dict(holdings), "band": band}, timeout=30)
        if r.status_code == 400:
            return {"success": False, "error": r.json().get("detail", "参数不合法")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=1800)
def fetch_crypto_universe() -> dict:
    """价格数据里有哪些标的、各自从哪天起。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/crypto/universe", timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "assets": []}


@cache_ok(ttl=3600)
def fetch_crypto_research_summary() -> dict:
    """回测汇总表,给页面底部折叠区当依据。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/crypto/research_summary", timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e), "two_asset": [], "multi_asset": []}


def clear_crypto_rebalance_caches():
    fetch_crypto_rebalance.clear()
    fetch_crypto_universe.clear()
    fetch_crypto_research_summary.clear()


# ==========================================
# BTC 抄底区（后端 crypto/bottom_zone.py）
# ==========================================
@cache_ok(ttl=3600 * 4)
def fetch_crypto_bottom_zone(years: float | None = None) -> dict:
    """浮盈/已实现市值时序 + 4 年滚动通道 + 抄底区标记。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/crypto/bottom_zone",
                         params={} if years is None else {"years": years}, timeout=30)
        if r.status_code in (400, 503):
            return {"success": False, "error": r.json().get("detail", "后端拿不到链上数据")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_crypto_ssa_cycle() -> dict:
    """BTC 幂律趋势 + 残差 SSA 外推 1 年，附历次重测记录（后端 crypto/ssa_cycle.py）。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/crypto/ssa_cycle", timeout=120)
        if r.status_code in (400, 503):
            return {"success": False, "error": r.json().get("detail", "后端拿不到链上数据")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600 * 4)
def fetch_crypto_vmd_cycle() -> dict:
    """BTC 幂律趋势 + 残差 VMD 大势/小势两层，外推 1 年，附小势实时拐点（后端 crypto/vmd_cycle.py）。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/crypto/vmd_cycle", timeout=180)
        if r.status_code in (400, 503):
            return {"success": False, "error": r.json().get("detail", "后端拿不到链上数据")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=3600)
def fetch_crypto_vmd_cta() -> dict:
    """BTC VMD 第 4/3/2 层实时拐点 + 4h/日/周 K 线（后端 crypto/vmd_cta.py）。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/crypto/vmd_cta", timeout=180)
        if r.status_code in (400, 503):
            return {"success": False, "error": r.json().get("detail", "后端拿不到数据")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


# ==========================================
# 实盘账本（后端 portfolio_book.py）
# ==========================================
@cache_ok(ttl=300)
def fetch_portfolio_summary(book: str = "report") -> dict:
    """份额法净值 + 持仓 + 再平衡目标 + 周报文本。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/portfolio/summary", params={"book": book}, timeout=60)
        if r.status_code == 400:
            return {"success": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=60)
def fetch_portfolio_ledger(book: str = "report") -> dict:
    """交易流水 + 出入金流水。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/portfolio/ledger", params={"book": book}, timeout=30)
        if r.status_code == 400:
            return {"success": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300)
def fetch_portfolio_thesis() -> dict:
    """持仓论点卡 + 探针当前值。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/portfolio/thesis", timeout=60)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300)
def fetch_portfolio_watch(days: int = 14) -> dict:
    """持仓盯盘：每只最近运行、材料、深判记录。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/portfolio/watch", params={"days": days}, timeout=60)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@cache_ok(ttl=300)
def fetch_portfolio_tax(year: int) -> dict:
    """ABCD 账本按年的中国个税估算。"""
    try:
        r = requests.get(f"{API_BASE_URL}/api/v1/portfolio/tax", params={"year": year}, timeout=60)
        if r.status_code == 400:
            return {"success": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


@st.cache_data(ttl=3600)
def _fetch_high_vol_cached(book: str) -> dict:
    r = requests.get(f"{API_BASE_URL}/api/v1/risk/high_vol", params={"book": book}, timeout=120)
    r.raise_for_status()
    d = r.json()
    if not d.get("success"):
        raise RuntimeError(d.get("error") or "high_vol 返回失败")
    return d


def fetch_high_vol(book: str = "real", refresh: bool = False) -> dict:
    """高波动风控名单：月末一年波动排进大公司前 20% → 建议半仓。"""
    try:
        if refresh:
            _fetch_high_vol_cached.clear()
            requests.get(f"{API_BASE_URL}/api/v1/risk/high_vol", params={"book": book, "refresh": 1}, timeout=120)
        return _fetch_high_vol_cached(book)
    except Exception as e:
        return {"success": False, "error": str(e)}


def clear_portfolio_caches() -> None:
    fetch_portfolio_tax.clear()
    fetch_portfolio_summary.clear()
    fetch_portfolio_ledger.clear()
    fetch_portfolio_thesis.clear()
    fetch_portfolio_watch.clear()


def _portfolio_write(method: str, path: str, payload: dict | None = None) -> dict:
    try:
        r = requests.request(method, f"{API_BASE_URL}{path}", json=payload, timeout=120)
        if r.status_code == 400:
            return {"success": False, "error": r.json().get("detail")}
        r.raise_for_status()
        clear_portfolio_caches()
        return r.json()
    except Exception as e:
        return {"success": False, "error": str(e)}


def post_portfolio_trade(payload: dict, book: str) -> dict:
    return _portfolio_write("POST", f"/api/v1/portfolio/trade?book={book}", payload)


def delete_portfolio_trade(trade_id: int, book: str) -> dict:
    return _portfolio_write("DELETE", f"/api/v1/portfolio/trade/{int(trade_id)}?book={book}")


def post_portfolio_cash_flow(payload: dict, book: str) -> dict:
    return _portfolio_write("POST", f"/api/v1/portfolio/cash_flow?book={book}", payload)


def delete_portfolio_cash_flow(flow_id: int, book: str) -> dict:
    return _portfolio_write("DELETE", f"/api/v1/portfolio/cash_flow/{int(flow_id)}?book={book}")


def put_portfolio_thesis(ticker: str, payload: dict) -> dict:
    return _portfolio_write("PUT", f"/api/v1/portfolio/thesis/{ticker}", payload)


def delete_portfolio_thesis(ticker: str) -> dict:
    return _portfolio_write("DELETE", f"/api/v1/portfolio/thesis/{ticker}")
