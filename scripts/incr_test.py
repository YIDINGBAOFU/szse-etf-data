# -*- coding: utf-8 -*-
"""云端增量补数压测：验证境外 runner 批量抓东财是否会触发限流
段1 港股清单 clist     2 请求
段2 港股日线 kline   200 请求
段3 港股通持股        约 28 请求
段4 ETF份额 f84       19 请求 + 19 次日线反查
段5 沽空 港交所       1 请求 + 解析
限速 45 次/分钟，与本地口径一致
"""
import time
import random
import re
import datetime
import sys

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36")

ETF19 = ["510050", "510180", "510230", "510300", "510310", "510330", "510500",
         "512100", "512500", "515800", "560010", "588050", "588080",
         "159629", "159845", "159901", "159915", "159919", "159952"]


class RL:
    def __init__(self, per_min=45):
        self.interval = 60.0 / per_min
        self.last = 0.0
        self.n = 0

    def wait(self):
        now = time.time()
        need = self.last + self.interval - now
        if need > 0:
            time.sleep(need + random.uniform(0, 0.15))
        self.last = time.time()
        self.n += 1


RL_ = RL(45)
S = {"ok": 0, "http_err": 0, "conn_err": 0, "ratelimit": 0, "empty": 0}
FAILS = []


def get(url, tag, headers=None, binary=False):
    RL_.wait()
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    try:
        r = requests.get(url, headers=h, timeout=45)
    except Exception as e:
        S["conn_err"] += 1
        FAILS.append((tag, f"conn:{type(e).__name__}"))
        return None
    if r.status_code in (403, 429):
        S["ratelimit"] += 1
        FAILS.append((tag, f"http{r.status_code}"))
        print(f"    !! {tag} 限流 http{r.status_code}")
        return None
    if r.status_code != 200:
        S["http_err"] += 1
        FAILS.append((tag, f"http{r.status_code}"))
        return None
    S["ok"] += 1
    return r.content if binary else r.text


def eastmoney_json(url, tag, headers=None):
    t = get(url, tag, headers)
    if t is None:
        return None
    try:
        j = t if isinstance(t, dict) else __import__("json").loads(t)
    except Exception:
        S["empty"] += 1
        FAILS.append((tag, "badjson"))
        return None
    return j


def banner(t):
    print("\n" + "=" * 55)
    print(t)
    print("=" * 55)


def main():
    t_all = time.time()
    banner("环境")
    print("UTC:", datetime.datetime.utcnow().strftime("%F %T"))
    try:
        print("出口IP:", requests.get("https://api.ipify.org", timeout=15,
                                     headers={"User-Agent": UA}).text.strip())
    except Exception as e:
        print("出口IP 获取失败", type(e).__name__)

    # ---------- 段1 港股清单 ----------
    banner("段1 港股清单 clist")
    codes = []
    for pn in (1, 2):
        url = ("https://push2.eastmoney.com/api/qt/clist/get"
               f"?pn={pn}&pz=100&po=1&np=1&fltt=2&invt=2&fid=f3&fs=m:116+t:3"
               "&fields=f12,f14")
        j = eastmoney_json(url, f"clist{pn}", {"Referer": "https://quote.eastmoney.com/"})
        if j and j.get("data") and j["data"].get("diff"):
            for it in j["data"]["diff"]:
                codes.append(str(it.get("f12")))
        print(f"  第{pn}页 累计 {len(codes)} 只")
    print(f"  段1 结果: 取到 {len(codes)} 只")

    # ---------- 段2 港股日线 ----------
    banner("段2 港股日线 kline 200 只")
    target = codes[:200]
    t0 = time.time()
    got = empty = 0
    last_row = ""
    for i, c in enumerate(target, 1):
        url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
               f"?secid=116.{c}&fields1=f1,f2,f3,f4,f5,f6"
               "&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&fqt=0"
               "&beg=20261101&end=20500101")
        j = eastmoney_json(url, f"kline{c}", {"Referer": "https://quote.eastmoney.com/"})
        if j and (j.get("data") or {}).get("klines"):
            kl = j["data"]["klines"]
            got += 1
            if i == 1:
                last_row = kl[-1]
        else:
            empty += 1
        if i % 50 == 0:
            el = time.time() - t0
            print(f"  {i}/{len(target)} 有数据={got} 空={empty} "
                  f"{i/el*60:.1f}只/分 已用{el/60:.1f}分")
    print(f"  段2 结果: 有数据 {got}/{len(target)} 空 {empty}")
    print(f"  样例最新K线: {last_row}")

    # ---------- 段3 港股通持股 ----------
    banner("段3 港股通持股 RPT_MUTUAL_STOCK_HOLDRANKS")
    tot_rows = 0
    for mt in ("002", "004"):
        pn, pages = 1, 1
        while pn <= pages and pn <= 20:
            url = ("https://datacenter-web.eastmoney.com/api/data/v1/get"
                   "?sortColumns=SECURITY_CODE&sortTypes=1&pageSize=500"
                   f"&pageNumber={pn}&reportName=RPT_MUTUAL_STOCK_HOLDRANKS"
                   "&columns=ALL"
                   f"&filter=(HOLD_DATE='2026-11-27')(MUTUAL_TYPE=%22{mt}%22)")
            j = eastmoney_json(url, f"ggt{mt}p{pn}", {"Referer": "https://data.eastmoney.com/"})
            if not j or not (j.get("result") or {}).get("data"):
                print(f"  {mt} 第{pn}页 无数据/失败")
                break
            pages = j["result"].get("pages", 1)
            n = len(j["result"]["data"])
            tot_rows += n
            if pn == 1:
                print(f"  {mt} 总页数={pages} 首页{n}条 首条={str(j['result']['data'][0])[:150]}")
            pn += 1
    print(f"  段3 结果: 合计 {tot_rows} 条")

    # ---------- 段4 ETF 份额 ----------
    banner("段4 ETF 份额 f84 (19只)")
    etf_ok = 0
    sample = ""
    for c in ETF19:
        secid = ("1." if c.startswith(("5", "6")) else "0.") + c
        url = (f"https://push2.eastmoney.com/api/qt/stock/get?secid={secid}"
               "&fields=f43,f57,f58,f60,f84,f85,f86")
        j = eastmoney_json(url, f"etf{c}", {"Referer": "https://quote.eastmoney.com/"})
        if j and j.get("data") and j["data"].get("f84") not in (None, "-", 0):
            etf_ok += 1
            if not sample:
                sample = str(j["data"])[:160]
    print(f"  段4 结果: {etf_ok}/{len(ETF19)} 有效")
    print(f"  样例: {sample}")

    # ---------- 段5 沽空 ----------
    banner("段5 沽空 港交所日报告")
    d = datetime.date(2026, 11, 27)
    url = f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{d.strftime('%y%m%d')}e.htm"
    raw = get(url, "hkex", binary=True)
    if raw:
        try:
            txt = raw.decode("utf-8", errors="replace")
        except Exception:
            txt = raw.decode("big5", errors="replace")
        print(f"  字节={len(raw)} 含SHORT={txt.count('SHORT')} 含turnover={txt.lower().count('turnover')}")
        nums = re.findall(r"<td[^>]*>\s*([\d,]{4,})\s*</td>", txt)
        print(f"  表格数字单元格数={len(nums)} 前5={nums[:5]}")
    else:
        print("  抓取失败")

    # ---------- 汇总 ----------
    banner("汇总")
    el = time.time() - t_all
    print(f"总请求数={RL_.n} 成功={S['ok']} 连接错误={S['conn_err']} "
          f"HTTP错误={S['http_err']} 限流={S['ratelimit']} 空/坏数据={S['empty']}")
    print(f"总耗时={el/60:.1f}分 实际速率={RL_.n/el*60:.1f}次/分")
    if FAILS:
        print(f"失败明细前20条: {FAILS[:20]}")
    else:
        print("无失败请求")
    if S["ratelimit"] > 0:
        print("::warning::出现限流")
    return 0


if __name__ == "__main__":
    sys.exit(main())
