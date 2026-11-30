#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股票数据质量校验（三道关）  A股 / 港股 / ETF
================================================
用法:
  本地(含A股缓存+港股库+ETF): python validate_quality.py --scope local [--online] [--qfq-sample N]
  云端(CI 内校验仓库数据):      python validate_quality.py --scope cloud [--online] --repo-root . \
                                  --report quality.md --json quality.json

退出码: 0=全通过 1=仅中/低风险 2=存在高风险（CI 据此决定是否发邮件）

三道关:
  G1 单条合理性  high>=low、开收在高低之间、非法价格、涨跌幅异常、空值/零值、量价矛盾、重复行
  G2 对账与连续性  每日应有条数、日期断档、库内与云端/东财三方比价
  G3 覆盖度      各表最新日期、各标的最后有效日期、长期停牌豁免、标的数量稳定性

退出码: 0=全部通过  1=仅中低风险  2=存在高风险问题
环境变量(可选, 仅 --mail 时使用): MAIL_USERNAME / MAIL_PASSWORD / MAIL_TO
"""
import argparse
import csv
import datetime as dt
import glob
import gzip
import io
import json
import os
import random
import time
import sqlite3
import sys
import urllib.error
import urllib.request
from collections import defaultdict

# ---------------------------------------------------------------- 问题登记
ISSUES = []          # 全量问题
SEEN = set()         # 去重键
HIST_AGG = {}        # 历史遗留聚合: (gate,kind,market) -> {"n":N,"first":..,"last":..,"sample":..}
# 历史遗留截止: 早于该日期的记录只做聚合统计, 不进入当期结论(存量老数据质量差, 非本期采集引入)
HIST_CUTOFF = dt.date(2024, 6, 1)


def add(gate, level, kind, market, code="", date="", detail="", sample=None):
    lv = level
    if date:
        try:
            if parse_date(date) < HIST_CUTOFF:
                lv = "hist"
        except Exception:
            pass
    if lv == "hist":
        k = (gate, kind, market)
        agg = HIST_AGG.setdefault(k, {"n": 0, "first": date, "last": date, "sample": ""})
        agg["n"] += 1
        if date and date < agg["first"]:
            agg["first"] = date
        if date and date > agg["last"]:
            agg["last"] = date
        if not agg["sample"]:
            agg["sample"] = f"{code}@{date} {detail}"[:120]
        return
    key = (gate, kind, market, code, date, detail)
    if key in SEEN:
        return
    SEEN.add(key)
    ISSUES.append({
        "gate": gate, "level": lv, "kind": kind, "market": market,
        "code": code, "date": date, "detail": detail,
        "sample": sample,
    })


def cnt(level=None, gate=None):
    return sum(1 for i in ISSUES
               if (level is None or i["level"] == level) and (gate is None or i["gate"] == gate))


def is_index_code(code):
    c = (code or "").lower()
    return c.startswith(("sh000", "sz399", "idx", "csi", "hk.hsi", "hsi"))


def count_weekdays(d1, d2):
    if d2 <= d1:
        return 0
    n, cur = 0, d1
    while cur < d2:
        cur += dt.timedelta(days=1)
        if cur.weekday() < 5:
            n += 1
    return n


# ---------------------------------------------------------------- 工具
def fnum(x):
    try:
        if x is None or x == "" or x == "-":
            return None
        return float(x)
    except Exception:
        return None


PRICE_EPS = 1e-6
# 各市场单日涨跌幅上限(超过即视为异常数据, 非停复牌极端情况)
MOVE_LIMIT = {"A": 0.32, "HK": 0.95, "ETF": 0.15}
# 日期断档阈值(自然日), 覆盖春节/国庆长假
GAP_LIMIT = {"A": 12, "HK": 10, "ETF": 12}

# 港股长期停牌豁免(已知, 见历史核查结论)
HK_SUSPEND_WHITELIST = {"00754", "02627", "02629", "00853", "02172", "02252", "02555"}
# A股长期无数据/疑退市标的：本地缓存最新日已定格，不再计入「滞后」告警（低风险"长期停牌已豁免"记录）
ASHARE_SUSPEND_WHITELIST = {"000004", "sz000004", "000016", "sz000016"}


def parse_date(s):
    return dt.date.fromisoformat(s[:10])


CAL_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")


def load_trade_calendar(market, refresh_days=7):
    """返回该市场真实交易日集合(dt.date)；取不到返回 None 走回退逻辑。
    A股: akshare 新浪交易日历; 港股: 东财 00700 全历史(每日都交易的代表标的)"""
    os.makedirs(CAL_CACHE_DIR, exist_ok=True)
    cache = os.path.join(CAL_CACHE_DIR, f"cal_{market}.json")
    if os.path.exists(cache):
        age = (dt.datetime.now() - dt.datetime.fromtimestamp(os.path.getmtime(cache))).days
        if age <= refresh_days:
            try:
                with open(cache, encoding="utf-8") as f:
                    return set(parse_date(x) for x in json.load(f))
            except Exception:
                pass
    days = None
    try:
        if market == "A":
            import akshare as ak
            # akshare 1.20.45 起把 tool_trade_date_hist_sina 更名为 calendar_trade_date_hist_sina，
            # 兼容新旧两个接口名，避免库升级后 AttributeError 再次退回工作日法
            fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(ak, "tool_trade_date_hist_sina", None)
            if fn is None:
                raise AttributeError("akshare 未提供 A股交易日历接口 calendar_trade_date_hist_sina / tool_trade_date_hist_sina")
            df = fn()
            col = df.columns[0]
            days = sorted({str(x)[:10] for x in df[col].tolist()})
        else:
            bars, err = fetch_eastmoney_bars("116.00700", beg="19900101")  # 腾讯控股
            if bars:
                days = sorted(bars.keys())
    except Exception as e:
        print(f"[WARN] {market} 交易日历获取失败: {type(e).__name__}: {str(e)[:80]}", file=sys.stderr)
    if days:
        try:
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(days, f)
        except Exception:
            pass
        return set(parse_date(x) for x in days)
    return None


# ---------------------------------------------------------------- G1 单条合理性
CHECK_VWAP = False   # 前复权价格与原始成交量/额不同口径, 默认不做均价校验


class SeriesChecker:
    """逐标的流水校验: 传入按日期升序的 bar 序列"""

    def __init__(self, market, code, prev_limit):
        self.market = market
        self.code = code
        self.prev_close = None
        self.prev_date = None
        self.prev_flat = False   # 前一交易日是否为「四价相等」占位行
        self.prev_v = None       # 前一交易日成交量(用于识别无成交占位行)
        self.limit = prev_limit
        self.bars = 0

    def feed(self, date, o, h, l, c, v, a, tradestatus=None, skip_reason=""):
        self.bars += 1
        bad = False
        # 空值 / 非正价格
        for name, val in (("open", o), ("high", h), ("low", l), ("close", c)):
            if val is None:
                add("G1", "high", "空值/缺失", self.market, self.code, date, f"{name} 为空")
                bad = True
            elif val <= 0:
                add("G1", "high", "非法价格(<=0)", self.market, self.code, date, f"{name}={val}")
                bad = True
        if v is not None and v < 0:
            add("G1", "high", "成交量为负", self.market, self.code, date, f"volume={v}")
        if bad:
            self.prev_close = c if c and c > 0 else self.prev_close
            self.prev_date = date
            return
        # 高低关系(相对幅度分级: <0.5% 视为复权因子取整噪声)
        ref = max(abs(h), abs(l), 1e-9)

        def out_of_range(val, lo, hi):
            if lo - PRICE_EPS <= val <= hi + PRICE_EPS:
                return None
            dist = (lo - val) if val < lo else (val - hi)
            return abs(dist) / ref

        if h + PRICE_EPS < l:
            gap = (l - h) / ref
            add("G1", "high" if gap > 0.05 else ("mid" if gap > 0.005 else "low"), "最高<最低", self.market, self.code, date,
                f"high={h} low={l} 倒挂 {gap*100:.2f}%")
        for fname, val in (("open", o), ("close", c)):
            d = out_of_range(val, l, h)
            if d is None:
                continue
            lvl = "high" if d > 0.05 else ("mid" if d > 0.005 else "low")
            add("G1", lvl, f"{'开盘' if fname=='open' else '收盘'}越界", self.market, self.code, date,
                f"{fname}={val} 不在[{l},{h}] 越界 {d*100:.2f}%"
                + ("（疑似前复权因子不同步）" if lvl == "mid" else ""))
        # 价格量级突变: 相邻交易日收盘比值极端 => 串写/单位错误, 优先于普通涨跌幅
        scale_hit = False
        if self.prev_close and self.prev_close > 0 and c and c > 0:
            ratio = c / self.prev_close
            if ratio > 5 or ratio < 0.2:
                scale_hit = True
                if self.prev_flat and not self.prev_v:
                    add("G1", "low", "停牌占位行导致基准失真", self.market, self.code, date,
                        f"前一交易日为无成交量占位行(四价相等)，前收 {self.prev_close} → 收盘 {c}，"
                        f"放大 {ratio:.1f} 倍（基准取自占位价，非数据错误）")
                else:
                    add("G1", "high", "价格量级突变", self.market, self.code, date,
                        f"前收 {self.prev_close} → 收盘 {c}，放大 {ratio:.1f} 倍（疑似串写/单位错误）")
        # 涨跌幅异常(该标的前两个交易日视为新股首日/复牌首日, 豁免)
        if self.prev_close and self.prev_close > 0 and not scale_hit:
            r = c / self.prev_close - 1
            if abs(r) > self.limit and self.bars > 2:
                add("G1", "mid", "涨跌幅异常", self.market, self.code, date,
                    f"{r*100:+.1f}% (前收 {self.prev_close} → {c})")
        # 量价矛盾
        if v is not None and a is not None:
            if v > 0 and a <= 0:
                add("G1", "mid", "成交额为零但成交量>0", self.market, self.code, date, f"vol={v} amount={a}")
            if v == 0 and a > 0:
                add("G1", "mid", "成交量为零但成交额>0", self.market, self.code, date, f"vol={v} amount={a}")
            if CHECK_VWAP and v > 0 and a > 0 and self.market == "A" and not is_index_code(self.code):
                vwap = a / v
                if vwap > h * 1.05 or vwap < l * 0.95:
                    add("G1", "low", "均价偏离(疑似单位错)", self.market, self.code, date,
                        f"vwap={vwap:.3f} 区间[{l},{h}]")
        if tradestatus is not None and tradestatus == 0:
            add("G1", "low", "停牌记录在库", self.market, self.code, date, "tradestatus=0")
        self.prev_close = c
        self.prev_date = date
        self.prev_flat = (o is not None and o == h == l == c)
        self.prev_v = v


# ---------------------------------------------------------------- 数据源: A股缓存
def load_ashare_cache(cache_dir, max_files=None):
    """baostock 兼容缓存 compat_*.csv: date,code,open,high,low,close,volume,amount,tradestatus,peTTM
    另兼容 <code>_d_qfq.csv: date,open,close,high,low,volume..."""
    files = sorted(glob.glob(os.path.join(cache_dir, "compat_*.csv")))
    qfq = sorted(glob.glob(os.path.join(cache_dir, "*_d_qfq.csv")))
    files = files + qfq
    if max_files:
        files = files[:max_files]
    counts = defaultdict(int)
    last_by_code = {}
    last_close_by_code = {}
    dup_hit = 0
    total_rows = 0
    for path in files:
        base = os.path.basename(path)
        code_hint = base.replace("compat_", "").replace("_d_qfq.csv", "").replace(".csv", "")
        try:
            with open(path, "r", encoding="utf-8-sig", errors="ignore", newline="") as f:
                rd = csv.DictReader(f)
                rows = list(rd)
        except Exception as e:
            add("G1", "high", "文件不可读", "A", code_hint, "", f"{base}: {type(e).__name__}")
            continue
        if not rows:
            add("G1", "high", "空文件", "A", code_hint, "", base)
            continue
        # 统一 code 列
        sample = rows[0]
        has_bs = "tradestatus" in sample
        rows.sort(key=lambda r: (r.get("date") or "")[:10])
        chk = SeriesChecker("A", code_hint, MOVE_LIMIT["A"])
        seen_dates = {}
        prev = None
        for r in rows:
            d = (r.get("date") or "")[:10]
            if not d:
                add("G1", "high", "日期缺失", "A", code_hint, "", base)
                continue
            if d in seen_dates:
                dup_hit += 1
                if dup_hit <= 50:
                    add("G1", "high", "重复行(同标的同日)", "A", code_hint, d, base)
                continue
            seen_dates[d] = 1
            if "high" in r:
                o, h, l, c = fnum(r.get("open")), fnum(r.get("high")), fnum(r.get("low")), fnum(r.get("close"))
            else:  # 腾讯格式 date,open,close,high,low,volume
                o, c = fnum(r.get("open")), fnum(r.get("close"))
                h, l = fnum(r.get("high")), fnum(r.get("low"))
            v, a = fnum(r.get("volume")), fnum(r.get("amount"))
            ts = int(fnum(r.get("tradestatus"))) if has_bs and fnum(r.get("tradestatus")) is not None else None
            chk.feed(d, o, h, l, c, v, a, tradestatus=ts)
            last_close = c
            counts[d] += 1
            total_rows += 1
            prev = d
        if prev:
            last_by_code[code_hint] = prev
            last_close_by_code[code_hint] = (prev, last_close)
    return {"market": "A", "counts": dict(counts), "last_by_code": last_by_code,
            "last_close_by_code": last_close_by_code,
            "rows": total_rows, "files": len(files)}


# ---------------------------------------------------------------- 数据源: 港股库
def load_hk_db(db_path):
    if not os.path.exists(db_path):
        add("G3", "high", "数据源缺失", "HK", "", "", f"未找到 {db_path}")
        return None
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {"market": "HK", "tables": {}}
    for table in ("kline_daily", "kline_weekly", "kline_monthly"):
        try:
            cur = con.execute(f"SELECT code,date,open,high,low,close,volume,amount FROM {table} ORDER BY code,date")
        except Exception as e:
            add("G3", "high", "表缺失", "HK", "", table, str(e))
            continue
        counts = defaultdict(int)
        last_by_code = {}
        dups = defaultdict(int)
        n = 0
        chk = None
        cur_code = None
        for row in cur:
            code = row["code"]
            d = (row["date"] or "")[:10]
            if code != cur_code:
                if chk and cur_code:
                    last_by_code[cur_code] = chk.prev_date or last_by_code.get(cur_code, "")
                chk = SeriesChecker("HK", code, MOVE_LIMIT["HK"])
                cur_code = code
            dups[(code, d)] += 1
            chk.feed(d, row["open"], row["high"], row["low"], row["close"], row["volume"], row["amount"])
            counts[d] += 1
            n += 1
        if chk and cur_code:
            last_by_code[cur_code] = chk.prev_date or ""
        dup_n = sum(1 for k, c in dups.items() if c > 1)
        if dup_n:
            add("G1", "high", "存在重复(标的,日期)", "HK", "", table, f"{dup_n} 组重复", sample=",".join(list(
                f"{k[0]}@{k[1]}" for k, c in dups.items() if c > 1)[:10]))
        out["tables"][table] = {"counts": dict(counts), "last_by_code": last_by_code, "rows": n}
    try:
        out["stock_info"] = con.execute("SELECT COUNT(*) FROM stock_info").fetchone()[0]
    except Exception:
        out["stock_info"] = None
    con.close()
    return out


# ---------------------------------------------------------------- 数据源: ETF CSV
def load_etf_csv(data_dir):
    want = ["etf_close.csv", "etf_nav.csv", "etf_shares.csv", "index_daily.csv"]
    out = {"market": "ETF", "series": {}}
    for name in want:
        path = os.path.join(data_dir, name)
        if not os.path.exists(path):
            add("G3", "high", "文件缺失", "ETF", "", name, data_dir)
            continue
        with open(path, "r", encoding="utf-8-sig", errors="ignore", newline="") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            add("G1", "high", "空文件", "ETF", "", name, "")
            continue
        dcol = "日期" if "日期" in rows[0] else "date"
        vcol = next((k for k in ("close", "nav", "shares") if k in rows[0]), None)
        if vcol is None:
            add("G1", "high", "缺少数值列", "ETF", "", name, str(list(rows[0].keys())))
            continue
        counts = defaultdict(int)
        last_by_code = {}
        seen = set()
        for r in rows:
            d = (r.get(dcol) or "").strip()[:10]
            code = (r.get("code") or "").strip()
            val = fnum(r.get(vcol))
            if not d or not code:
                add("G1", "high", "日期或代码缺失", "ETF", code or "", d, name)
                continue
            if (code, d) in seen:
                add("G1", "high", "重复(代码,日期)", "ETF", code, d, name)
                continue
            seen.add((code, d))
            if val is None:
                add("G1", "high", "数值为空", "ETF", code, d, f"{name}.{vcol}")
            elif val <= 0:
                add("G1", "high", "数值非正", "ETF", code, d, f"{name}.{vcol}={val}")
            counts[d] += 1
            if not last_by_code.get(code) or d > last_by_code[code]:
                last_by_code[code] = d
        out["series"][name] = {"counts": dict(counts), "last_by_code": last_by_code, "rows": len(rows), "col": vcol}
    # 交叉校验: 同一 code 日期集合一致性(close vs nav)
    if "etf_close.csv" in out["series"] and "etf_nav.csv" in out["series"]:
        a = set(out["series"]["etf_close.csv"]["counts"].keys())
        b = set(out["series"]["etf_nav.csv"]["counts"].keys())
        only_a = sorted(a - b)
        if only_a:
            add("G2", "mid", "两表日期集不一致", "ETF", "", ",".join(only_a[:5]),
                f"etf_close 有 {len(only_a)} 个日期 etf_nav 没有", sample=",".join(only_a[:10]))
    return out


# ---------------------------------------------------------------- 数据源: 云端港股日文件
def load_cloud_hk_daily(hk_daily_dir, limit_files=40):
    files = sorted(glob.glob(os.path.join(hk_daily_dir, "*.csv.gz")))
    files = files[-limit_files:]
    out = {"market": "HK", "tables": {}, "files": [os.path.basename(f) for f in files]}
    counts = defaultdict(int)
    last_by_code = {}
    n = 0
    for path in files:
        d = os.path.basename(path).replace(".csv.gz", "")
        try:
            with gzip.open(path, "rt", encoding="utf-8-sig", errors="ignore", newline="") as f:
                rows = list(csv.DictReader(f))
        except Exception as e:
            add("G1", "high", "日文件不可读", "HK", "", d, f"{os.path.basename(path)}: {type(e).__name__}")
            continue
        if not rows:
            add("G1", "high", "日文件为空", "HK", "", d, os.path.basename(path))
            continue
        counts[d] = len(rows)
        for r in rows:
            code = (r.get("code") or r.get("代码") or "").strip()
            o = fnum(r.get("open")); h = fnum(r.get("high")); l = fnum(r.get("low")); c = fnum(r.get("close"))
            v = fnum(r.get("volume")); a = fnum(r.get("amount"))
            chk = SeriesChecker("HK", code, MOVE_LIMIT["HK"])
            chk.feed(d, o, h, l, c, v, a)
            last_by_code[code] = d
            n += 1
    out["tables"]["daily"] = {"counts": dict(counts), "last_by_code": last_by_code, "rows": n}
    return out


# ---------------------------------------------------------------- G2 连续性与对账
def check_continuity(market, counts, label="", period="D", calendar=None):
    """period: D 日线、W 周线、M 月线；calendar 为真实交易日集合，提供时做精确漏日比对"""
    if not counts:
        add("G2", "high", "无任何数据", market, "", label, "")
        return
    dates = sorted(counts.keys())
    gaps = []
    # 精确漏日: 日历中应交易但库内缺失的交易日
    if calendar and period == "D":
        have = set(parse_date(d) for d in dates)
        lo, hi = parse_date(dates[0]), parse_date(dates[-1])
        missing = sorted(d for d in calendar if lo <= d <= hi and d not in have)
        # 连续缺失 >=1 个交易日即记录, 单日缺失为预警、连续>=2 为高风险
        run = []
        for d in missing + [None]:
            if run and (d is None or (d - run[-1]).days > 4):
                span = f"{run[0]}~{run[-1]}" if len(run) > 1 else str(run[0])
                lvl = "high" if len(run) >= 2 else "mid"
                add("G2", lvl, "交易日缺失", market, "", span,
                    f"日历应有 {len(run)} 个交易日数据, 库内缺失({label})")
                gaps.append((str(run[0]), str(run[-1]), len(run)))
                run = []
            run.append(d)
    for i in range(1, len(dates)):
        if calendar and period == "D":
            break
        d1, d2 = parse_date(dates[i - 1]), parse_date(dates[i])
        delta = (d2 - d1).days
        hit = False
        if period == "D":
            wd = count_weekdays(d1, d2)
            if wd > 5:            # 超过 5 个工作日无数据 = 断档(长假最长约 5 个工作日)
                hit = True
                desc = f"间隔 {wd} 个工作日/{delta} 自然日"
            else:
                desc = ""
        elif period == "W":
            if delta > 16:
                hit = True
            desc = f"间隔 {delta} 自然日(周线)"
        else:
            if delta > 45:
                hit = True
            desc = f"间隔 {delta} 自然日(月线)"
        if hit:
            gaps.append((dates[i - 1], dates[i], delta))
            add("G2", "high", "日期断档", market, "", f"{dates[i-1]}→{dates[i]}", f"{desc}({label})")
    if period != "D":
        return {"dates": dates, "counts": dict(counts), "gaps": gaps}
    # 每日条数骤降
    recent = dates[-60:]
    vols = [(d, counts[d]) for d in recent]
    if vols:
        med = sorted(v for _, v in vols)[len(vols) // 2]
        if med > 0:
            for d, v in vols[-15:]:
                if v < med * 0.7:
                    add("G2", "mid", "当日条数骤降", market, "", d,
                        f"{v} 条 vs 近期中位数 {med} ({label})")
    return {"dates": dates, "counts": dict(counts), "gaps": gaps}


def fetch_eastmoney_bars(secid, beg="19900101", end=None, fqt=1, klt=101):
    end = end or dt.date.today().strftime("%Y%m%d")
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?"
           f"secid={secid}&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
           f"&klt={klt}&fqt={fqt}&beg={beg}&end={end}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:80]}"
    if not d.get("data") or not d["data"].get("klines"):
        return None, "空返回"
    out = {}
    for line in d["data"]["klines"]:
        p = line.split(",")
        out[p[0]] = {"open": fnum(p[1]), "close": fnum(p[2]), "high": fnum(p[3]),
                     "low": fnum(p[4]), "volume": fnum(p[5]), "amount": fnum(p[6])}
    return out, ""


# ---------------------------------------------------------------- G2 前复权基准漂移
HK_QFQ_WATCH = [
    "02331", "00659", "06181", "01513", "00083", "01052", "06655", "00016",
    "01686", "00177", "00998", "01330", "01336", "06178", "06806", "06881",
    "00811", "01880", "02583", "02688", "03908", "03931", "06687", "00005",
    "00300", "01364", "02388",
]


def _hk_raw_and_factor(code):
    """返回 (raw{date:close}, factors[{date,factor}])；失败返回 (None, err)"""
    import akshare as ak
    try:
        df = ak.stock_hk_hist(symbol=code, period="daily", start_date="19900101",
                              end_date=dt.date.today().strftime("%Y%m%d"), adjust="")
        if df is None or len(df) == 0:
            return None, "不复权空返回"
        df = df.rename(columns={"\u65e5\u671f": "date", "\u6536\u76d8": "close"})
        raw = {}
        for r in df.itertuples(index=False):
            c = fnum(getattr(r, "close"))
            if c:
                raw[str(getattr(r, "date"))[:10]] = c
        fd = ak.stock_hk_daily(symbol=code, adjust="qfq-factor")
        if fd is None or len(fd) == 0:
            return None, "复权因子空返回"
        fac = []
        for r in fd.itertuples(index=False):
            v = fnum(getattr(r, "qfq_factor"))
            if v and v > 0:
                fac.append({"date": str(getattr(r, "date"))[:10], "factor": v})
        fac.sort(key=lambda x: x["date"])
        if not fac:
            return None, "复权因子无效"
        return (raw, fac), ""
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:70]}"


def _factor_at(factors, day):
    best = factors[0]["factor"]
    for it in factors:
        if it["date"] <= day:
            best = it["factor"]
        else:
            break
    return best


def check_qfq_drift(db_path, sample_n=12, gap=1.2):
    """港股前复权基准漂移：库内前复权价 应等于 不复权价 × 官方最新前复权因子。
    偏差>0.5% 视为基准漂移(历史未随最新除权重算)；>5% 且长期存在记高风险。
    """
    if sample_n <= 0:
        return {}
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        codes = [r[0] for r in con.execute("SELECT DISTINCT code FROM kline_daily ORDER BY code")]
    except Exception as e:
        add("G2", "low", "前复权漂移检查不可用", "HK", "", "", f"{type(e).__name__}: {str(e)[:60]}")
        return {}
    if not codes:
        con.close()
        return {}
    chosen = [c for c in HK_QFQ_WATCH if c in codes]
    rest = [c for c in codes if c not in chosen]
    random.shuffle(rest)
    while len(chosen) < sample_n and rest:
        chosen.append(rest.pop())

    checked, drifted, failed = 0, [], 0
    for i, code in enumerate(chosen):
        if i:
            time.sleep(gap + random.random() * 0.3)
        got, err = _hk_raw_and_factor(code)
        if not got:
            failed += 1
            add("G2", "low", "前复权漂移取数失败", "HK", code, "", err)
            continue
        raw, fac = got
        local = dict(con.execute("SELECT date, close FROM kline_daily WHERE code=?", (code,)))
        devs, worst = [], (0.0, "", 0.0, 0.0)
        for d, lc in local.items():
            rc = raw.get(d)
            if not lc or not rc:
                continue
            target = rc * _factor_at(fac, d)
            if not target or target <= 0:
                continue
            dev = abs(lc - target) / target
            devs.append(dev)
            if dev > worst[0]:
                worst = (dev, d, lc, target)
        if not devs:
            continue
        checked += 1
        mx = worst[0]
        if mx > 0.005:
            lvl = "high" if mx > 0.05 else "mid"
            drifted.append({"code": code, "max_dev": round(mx * 100, 2),
                            "avg_dev": round(sum(devs) / len(devs) * 100, 2),
                            "date": worst[1]})
            add("G2", lvl, "港股前复权基准漂移", "HK", code, worst[1],
                f"{worst[1]} 库内 {worst[2]} vs 应有 {round(worst[3], 4)}，"
                f"最大偏差 {mx*100:.2f}%（历史未按最新除权重算）")
    con.close()
    return {"checked": checked, "drifted": drifted, "failed": failed,
            "watch_hit": [d["code"] for d in drifted if d["code"] in HK_QFQ_WATCH]}


def three_way_check(market, local_last, local_latest_series, sample_codes):
    """local_latest_series: code -> (date, close)"""
    ok, fail, skipped, devi = 0, 0, 0, []
    a_map = globals().get("SAMPLES_A_CODE", {})
    for code in sample_codes:
        if market == "A":
            code = a_map.get(code, code)
        if market == "HK":
            secid = f"116.{code}"
        elif market == "ETF":
            secid = f"1.{code}" if code.startswith(("5", "6")) else f"0.{code}"
        elif code.startswith(("6", "5")):
            secid = f"1.{code}"
        elif code.startswith(("0", "3", "1")):
            secid = f"0.{code}"
        else:
            secid = f"116.{code}"
        bars, err = fetch_eastmoney_bars(secid, beg="20260101")
        if not bars:
            fail += 1
            add("G2", "low", "三方比价取数失败", market, code, "", err)
            continue
        em_last = max(bars.keys())
        em_close = bars[em_last]["close"]
        loc = local_latest_series.get(code)
        if not loc:
            fail += 1
            add("G2", "mid", "三方比价缺本地记录", market, code, em_last, "")
            continue
        ldate, lclose = loc
        if str(ldate)[:10] != str(em_last)[:10]:
            # 日期不同步(本地滞后/东财未更新): 价格不可比, 交由 G3 覆盖度判定
            skipped += 1
            continue
        dev = abs(lclose - em_close) / em_close if em_close else 9
        if dev > 0.01:
            devi.append((code, lclose, em_close, dev, ldate, em_last))
            add("G2", "mid", "本地与东财收盘不一致", market, code, f"{ldate} vs {em_last}",
                f"本地 {lclose} 东财 {em_close} 偏差 {dev*100:.2f}%")
        else:
            ok += 1
    return {"ok": ok, "fail": fail, "skipped": skipped, "deviation": devi}


# ---------------------------------------------------------------- G3 覆盖度
def check_coverage(market, last_by_code, counts, label="", whitelist=None, stale_days=30, calendar=None):
    whitelist = whitelist or set()
    if not counts:
        return {}
    max_date = max(counts.keys())
    md = parse_date(max_date)
    stale, suspended, fresh = [], [], 0
    for code, d in last_by_code.items():
        if not d:
            add("G3", "mid", "无有效日期", market, code, "", label)
            continue
        lag = (md - parse_date(d)).days
        if lag > 400 and market == "A":
            suspended.append((code, d, lag))
            add("G3", "low", "疑似退市/长期无数据", market, code, d, f"落后 {lag} 天")
            continue
        if lag > stale_days:
            if code in whitelist:
                suspended.append((code, d, lag))
            else:
                stale.append((code, d, lag))
                add("G3", "mid", "标的数据滞后", market, code, d, f"落后最新日 {lag} 天 ({label})")
        else:
            fresh += 1
    for code, d, lag in suspended:
        add("G3", "low", "长期停牌(已豁免)", market, code, d, f"落后 {lag} 天, 在已知停牌清单内")
    # 标的数量稳定性
    dates = sorted(counts.keys())
    if len(dates) >= 2:
        first_n, last_n = counts[dates[-2]], counts[dates[-1]]
        if first_n and abs(last_n - first_n) / first_n > 0.2:
            add("G3", "mid", "标的数量突变", market, "", dates[-1], f"{first_n} → {last_n} ({label})")
    # 与真实交易日历比对: 最新日期是否跟上最近交易日
    if calendar:
        cal_days = sorted(d for d in calendar if d <= dt.date.today())
        if cal_days:
            latest_td = cal_days[-1]
            behind = sum(1 for d in cal_days if parse_date(max_date) < d)
            res_lag = behind
            if behind >= 4:
                add("G3", "high", "最新日期严重滞后", market, "", max_date,
                    f"落后最近交易日 {latest_td} 共 {behind} 个交易日 ({label})")
            elif behind >= 1:
                add("G3", "mid", "最新日期滞后", market, "", max_date,
                    f"落后最近交易日 {latest_td} 共 {behind} 个交易日 ({label})")
    return {"max_date": max_date, "universes": len(last_by_code), "fresh": fresh,
            "stale": stale, "suspended": suspended}


# ---------------------------------------------------------------- 报告
def build_report(scope, sources, g2info, g3info, online_info, elapsed):
    lines = []
    lines.append(f"# 数据质量体检报告（{scope}）")
    lines.append("")
    lines.append(f"- 生成时间：{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"- 耗时：{elapsed:.1f} 秒")
    lines.append(f"- 当期问题：**{len(ISSUES)}**（高风险 {cnt('high')} / 中风险 {cnt('mid')} / 低风险 {cnt('low')}）")
    lines.append(f"- 历史遗留：{sum(v['n'] for v in HIST_AGG.values())} 条（存量老数据，单列统计）")
    lines.append("")
    lines.append("## 一、数据源概况")
    lines.append("")
    lines.append("| 数据源 | 记录数 | 标的数 | 日期范围 |")
    lines.append("|---|---|---|---|")
    for name, cov in g3info.items():
        lines.append(f"| {name} | {cov.get('rows', '-')} | {cov.get('universes', '-')} | "
                     f"{cov.get('min_date', '?')} ~ {cov.get('max_date', '?')} |")
    lines.append("")
    lines.append("## 二、问题分布")
    lines.append("")
    lines.append("| 关卡 | 检查项 | 高风险 | 中风险 | 低风险 |")
    lines.append("|---|---|---|---|---|")
    kinds = {}
    for i in ISSUES:
        k = (i["gate"], i["kind"])
        kinds.setdefault(k, {"high": 0, "mid": 0, "low": 0})
        kinds[k][i["level"]] += 1
    for (g, kind), c in sorted(kinds.items()):
        lines.append(f"| {g} | {kind} | {c['high']} | {c['mid']} | {c['low']} |")
    lines.append("")
    lines.append("## 三、高风险明细")
    lines.append("")
    highs = [i for i in ISSUES if i["level"] == "high"]
    if not highs:
        lines.append("无。")
    else:
        lines.append("| 市场 | 标的 | 日期 | 检查项 | 说明 |")
        lines.append("|---|---|---|---|---|")
        for i in highs[:80]:
            lines.append(f"| {i['market']} | {i['code'] or '-'} | {i['date'] or '-'} | {i['kind']} | "
                         f"{i['detail'][:90]} |")
        if len(highs) > 80:
            lines.append(f"\n> 另有 {len(highs)-80} 条高风险未展示，见 JSON 全量结果。")
    lines.append("")
    lines.append("## 四、中风险明细（前 60 条）")
    lines.append("")
    mids = [i for i in ISSUES if i["level"] == "mid"]
    if not mids:
        lines.append("无。")
    else:
        lines.append("| 市场 | 标的 | 日期 | 检查项 | 说明 |")
        lines.append("|---|---|---|---|---|")
        for i in mids[:60]:
            lines.append(f"| {i['market']} | {i['code'] or '-'} | {i['date'] or '-'} | {i['kind']} | {i['detail'][:90]} |")
        if len(mids) > 60:
            lines.append(f"\n> 另有 {len(mids)-60} 条中风险未展示，见 JSON 全量结果。")
    lines.append("")
    lines.append("## 四之二、低风险汇总（按类型聚合）")
    lines.append("")
    lows = {}
    for i in ISSUES:
        if i["level"] == "low":
            k = (i["gate"], i["kind"], i["market"])
            lows.setdefault(k, {"n": 0, "sample": f"{i['code']}@{i['date']} {i['detail']}"})
            lows[k]["n"] += 1
    if not lows:
        lines.append("无。")
    else:
        lines.append("| 关卡 | 检查项 | 市场 | 条数 | 样例 |")
        lines.append("|---|---|---|---|---|")
        for (g, kind, mk), v in sorted(lows.items(), key=lambda x: -x[1]["n"]):
            lines.append(f"| {g} | {kind} | {mk} | {v['n']} | {v['sample'][:70]} |")
    lines.append("")
    lines.append("## 五、历史遗留问题统计（不计入结论）")
    lines.append("")
    if not HIST_AGG:
        lines.append("无。")
    else:
        lines.append("| 关卡 | 检查项 | 市场 | 条数 | 时间范围 | 样例 |")
        lines.append("|---|---|---|---|---|---|")
        for (g, kind, mk), a in sorted(HIST_AGG.items(), key=lambda x: -x[1]["n"]):
            lines.append(f"| {g} | {kind} | {mk} | {a['n']} | {a['first']} ~ {a['last']} | {a['sample'][:60]} |")
        lines.append("")
        lines.append(f"> 以上为早于 {HIST_CUTOFF} 的存量数据问题，合计 {sum(v['n'] for v in HIST_AGG.values())} 条，"
                     "属数据源历史质量，非本期采集引入，不参与当期结论。")
    lines.append("")
    lines.append("## 六、连续性与三方比价")
    lines.append("")
    for name, info in g2info.items():
        if not info:
            continue
        gaps = info.get("gaps") or []
        lines.append(f"- **{name}**：日期点 {len(info.get('dates', []))} 个，断档 {len(gaps)} 处"
                     + (f"，最长 "
                        f"{max((g[2] for g in gaps), default=0)} 天" if gaps else ""))
    if online_info:
        for name, r in online_info.items():
            if "drifted" in r:
                lines.append(f"- **{name}**：抽查 {r.get('checked', 0)} 只，"
                             f"检出漂移 {len(r['drifted'])} 只，取数失败 {r.get('failed', 0)} 只")
                for d in r["drifted"][:15]:
                    lines.append(f"    - {d['code']}: 最大偏差 {d['max_dev']}% / 平均 {d['avg_dev']}%"
                                 f"（{d['date']}）")
                continue
            lines.append(f"- **{name}** 三方比价：一致 {r['ok']} 只，取数失败 {r['fail']} 只，日期不同步跳过 {r.get('skipped', 0)} 只，"
                         f"偏差超 1% {len(r['deviation'])} 只")
            for code, lc, ec, dev, ld, ed in r["deviation"][:10]:
                lines.append(f"    - {code}: 本地 {lc}（{ld}） vs 东财 {ec}（{ed}），偏差 {dev*100:.2f}%")
    lines.append("")
    lines.append("## 七、覆盖度")
    lines.append("")
    for name, cov in g3info.items():
        if not cov:
            continue
        lines.append(f"- **{name}**：最新日期 {cov.get('max_date')}，标的 {cov.get('universes')} 个，"
                     f"新鲜 {cov.get('fresh')} 个，滞后 {len(cov.get('stale', []))} 个，"
                     f"停牌豁免 {len(cov.get('suspended', []))} 个")
        if cov.get("stale"):
            s = ", ".join(f"{c}({d}, +{l}天)" for c, d, l in cov["stale"][:15])
            lines.append(f"    - 滞后标的：{s}")
    lines.append("")
    lines.append("## 八、结论")
    lines.append("")
    if cnt("high"):
        lines.append(f"**不通过**：存在 {cnt('high')} 条高风险问题，需修复后重跑。")
    elif cnt("mid"):
        lines.append(f"**有条件通过**：无高风险，{cnt('mid')} 条中风险需人工复核（多为复权基准或停牌导致）。")
    else:
        lines.append("**通过**：三道关未检出异常。")
    return "\n".join(lines)


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", choices=["local", "cloud"], default="local")
    ap.add_argument("--online", action="store_true", help="启用东财三方比价(需联网)")
    ap.add_argument("--ashare-dir", default=r"C:\Users\40363\Desktop\VAR7扫描\data_cache")
    ap.add_argument("--hk-db", default=r"C:\Users\40363\Desktop\VAR7扫描\output\hk_stock.db")
    ap.add_argument("--etf-dir", default=None)
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--max-ashare-files", type=int, default=0)
    ap.add_argument("--check-vwap", action="store_true", help="启用均价校验(仅未复权数据有意义)")
    ap.add_argument("--qfq-sample", type=int, default=0, help="港股前复权漂移抽查只数(0=关闭，需联网+akshare)")
    ap.add_argument("--report", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--block-gates", default="G1,G2",
                    help="阻断门(逗号分隔)，仅这些门内的问题决定退出码；空串=全部门")
    ap.add_argument("--block-level", choices=["high", "mid"], default="high",
                    help="阻断等级：high=仅高风险阻断入库；mid=中风险亦阻断")
    args = ap.parse_args()
    global CHECK_VWAP
    CHECK_VWAP = args.check_vwap

    t0 = dt.datetime.now()
    g3info, g2info, online_info = {}, {}, {}
    samples_for_online = {}
    cal_a = load_trade_calendar("A")
    cal_hk = load_trade_calendar("HK")
    print(f"[INFO] 交易日历 A股={'%d 天' % len(cal_a) if cal_a else '不可用(回退工作日法)'} "
          f"港股={'%d 天' % len(cal_hk) if cal_hk else '不可用(回退自然日法)'}", file=sys.stderr)

    if args.scope == "local":
        etf_dir = args.etf_dir or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "szse_etf_github", "data")
    else:
        etf_dir = args.etf_dir or os.path.join(args.repo_root, "data")

    # --- A股
    if args.scope == "local" and os.path.isdir(args.ashare_dir):
        a = load_ashare_cache(args.ashare_dir, args.max_ashare_files or None)
        info = check_continuity("A", a["counts"], "A股缓存", calendar=cal_a)
        info["rows"] = a["rows"]; info["files"] = a["files"]
        g2info["A股缓存"] = info
        cov = check_coverage("A", a["last_by_code"], a["counts"], "A股缓存",
                             whitelist=ASHARE_SUSPEND_WHITELIST, calendar=cal_a)
        cov["rows"] = a["rows"]; cov["min_date"] = min(a["counts"]) if a["counts"] else "?"
        cov["max_date"] = cov.get("max_date", "?")
        g3info["A股缓存(compat_*.csv)"] = cov
        # 三方比价样本: 剔除指数(000001/000300等 IDX), 取 10 只
        lc = a.get("last_close_by_code", {})
        valid = {}
        for k, v in lc.items():
            kk = k.strip().lower().replace("sh.", "").replace("sz.", "")
            kk = kk[2:] if kk.startswith(("sh", "sz")) and kk[2:].isdigit() else kk
            if kk.startswith("idx") or not kk.isdigit():
                continue
            valid[k] = (v, kk)
        # 优先纳入 qfq 独立缓存文件(历史污染高发区)与主流蓝筹
        qfq_keys = [k for k in valid if k.isdigit()][:6]
        main_keys = [k for k in valid if k.startswith(("sh", "sz"))
                     and valid[k][1] in ("600519", "000001", "000002", "600000", "000651", "000858")][:4]
        pick = qfq_keys + main_keys
        if pick:
            samples_for_online["A"] = {k: valid[k][0] for k in pick}
            SAMPLES_A_CODE = {k: valid[k][1] for k in pick}
            globals()["SAMPLES_A_CODE"] = SAMPLES_A_CODE
    elif args.scope == "local":
        add("G3", "high", "数据源缺失", "A", "", "", f"{args.ashare_dir} 不存在")

    # --- 港股
    if args.scope == "local":
        hk = load_hk_db(args.hk_db)
        if hk:
            for table, t in hk["tables"].items():
                per = "D" if table.endswith("daily") else ("W" if table.endswith("weekly") else "M")
                info = check_continuity("HK", t["counts"], f"港股 {table}", period=per,
                                        calendar=cal_hk if per == "D" else None)
                g2info[f"港股 {table}"] = info
                cov = check_coverage("HK", t["last_by_code"], t["counts"], f"港股 {table}",
                                     whitelist=HK_SUSPEND_WHITELIST, calendar=cal_hk)
                cov["rows"] = t["rows"]
                cov["min_date"] = min(t["counts"]) if t["counts"] else "?"
                g3info[f"港股 {table}"] = cov
            # 准备三方比价样本
            if "kline_daily" in hk["tables"]:
                con = sqlite3.connect(f"file:{args.hk_db}?mode=ro", uri=True)
                rows = con.execute("""
                    SELECT code, date, close FROM kline_daily k
                    WHERE date = (SELECT MAX(date) FROM kline_daily WHERE code=k.code)
                    ORDER BY code LIMIT 12""").fetchall()
                con.close()
                samples_for_online["HK"] = {r[0]: (r[1], r[2]) for r in rows}
    else:
        hk_dir = os.path.join(args.repo_root, "hk_data", "daily")
        if os.path.isdir(hk_dir):
            hk = load_cloud_hk_daily(hk_dir)
            t = hk["tables"]["daily"]
            info = check_continuity("HK", t["counts"], "云端港股日文件", calendar=cal_hk)
            g2info["云端港股日文件"] = info
            cov = check_coverage("HK", t["last_by_code"], t["counts"], "云端港股日文件",
                                 whitelist=HK_SUSPEND_WHITELIST, calendar=cal_hk)
            cov["rows"] = t["rows"]; cov["min_date"] = min(t["counts"]) if t["counts"] else "?"
            g3info["云端港股日文件"] = cov
        else:
            add("G3", "high", "数据源缺失", "HK", "", "", f"{hk_dir} 不存在")

    # --- ETF
    if os.path.isdir(etf_dir):
        etf = load_etf_csv(etf_dir)
        for name, s in etf["series"].items():
            info = check_continuity("ETF", s["counts"], f"ETF {name}", calendar=cal_a)
            g2info[f"ETF {name}"] = info
            cov = check_coverage("ETF", s["last_by_code"], s["counts"], f"ETF {name}",
                                 stale_days=7, calendar=cal_a)
            cov["rows"] = s["rows"]; cov["min_date"] = min(s["counts"]) if s["counts"] else "?"
            g3info[f"ETF {name}"] = cov
    else:
        add("G3", "high", "数据源缺失", "ETF", "", "", f"{etf_dir} 不存在")

    # --- ETF 比价样本(取 etf_close.csv 每只最后一日的收盘/净值)
    if os.path.isdir(etf_dir):
        etf_close = os.path.join(etf_dir, "etf_close.csv")
        if os.path.exists(etf_close):
            etf_last = {}
            try:
                with open(etf_close, "r", encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        code = (r.get("code") or r.get("基金代码") or r.get("基金代码 ") or "").strip()
                        d = (r.get("date") or r.get("日期") or "")[:10]
                        c = fnum(r.get("close") or r.get("收盘价") or r.get("收盘价单位净值"))
                        if code and d and c:
                            if code not in etf_last or d > etf_last[code][0]:
                                etf_last[code] = (d, c)
            except Exception as e:
                add("G2", "low", "ETF比价样本读取失败", "ETF", "", "", f"{type(e).__name__}")
            if etf_last:
                samples_for_online["ETF"] = dict(list(etf_last.items())[:8])

    # --- 三方比价
    if args.online:
        for market, series in samples_for_online.items():
            if series:
                online_info[f"{market} 港股" if market == "HK" else market] = \
                    three_way_check(market, None, series, list(series.keys()))

    # --- 港股前复权基准漂移抽查
    qfq_info = {}
    if args.qfq_sample > 0 and args.scope == "local" and "kline_daily" in hk.get("tables", {}):
        qfq_info = check_qfq_drift(args.hk_db, sample_n=args.qfq_sample)
        if qfq_info:
            online_info["港股前复权漂移"] = qfq_info

    elapsed = (dt.datetime.now() - t0).total_seconds()
    report = build_report(args.scope, {}, g2info, g3info, online_info, elapsed)

    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(report)
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"scope": args.scope,
                       "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                       "elapsed_sec": round(elapsed, 1),
                       "summary": {"total": len(ISSUES), "high": cnt("high"),
                                   "mid": cnt("mid"), "low": cnt("low"),
                                   "hist_archived": sum(v["n"] for v in HIST_AGG.values())},
                       "issues": ISSUES[:5000],
                       "hist_agg": [{"gate": k[0], "kind": k[1], "market": k[2], **v}
                                    for k, v in HIST_AGG.items()],
                       "coverage": {k: {kk: (vv if kk not in ("stale", "suspended") else vv)
                                        for kk, vv in v.items()} for k, v in g3info.items()}},
                      f, ensure_ascii=False, indent=1)
    print(report)
    hist_n = sum(v["n"] for v in HIST_AGG.values())
    print(f"\n[SUMMARY] scope={args.scope} current_total={len(ISSUES)} high={cnt('high')} "
          f"mid={cnt('mid')} low={cnt('low')} hist_archived={hist_n} elapsed={elapsed:.1f}s")
    gates = [g.strip().upper() for g in (args.block_gates or "").split(",") if g.strip()]
    blk = [i for i in ISSUES if (not gates or i["gate"] in gates)]
    b_high = sum(1 for i in blk if i["level"] == "high")
    b_mid = sum(1 for i in blk if i["level"] == "mid")
    blocked = b_high > 0 or (args.block_level == "mid" and b_mid > 0)
    print(f"[BLOCK] gates={gates or ['ALL']} level={args.block_level} "
          f"in_gate_high={b_high} in_gate_mid={b_mid} "
          f"=> {'BLOCK' if blocked else 'PASS'}")
    if not blocked:
        return 0
    return 2 if b_high else 1


if __name__ == "__main__":
    sys.exit(main())
