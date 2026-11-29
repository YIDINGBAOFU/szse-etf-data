# -*- coding: utf-8 -*-
"""GitHub Actions 云端连通性探测
目的：判断 hosted runner（境外机房）能否抓到本机四类数据源
1) 港股日线   push2his.eastmoney.com     东财 kline
2) 港股通持股 datacenter-web.eastmoney.com 东财 RPT_MUTUAL_STOCK_HOLDRANKS
3) ETF份额    push2.eastmoney.com         东财 stock/get f84
4) 沽空报告   www.hkex.com.hk             港交所日报告
5) 对照组     www.szse.cn                 深交所（本地已验证境外抓不到）
"""
import time
import sys
import datetime

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36")

RESULTS = []


def banner(t):
    print("\n" + "=" * 60)
    print(t)
    print("=" * 60)


def probe(name, url, headers=None, min_bytes=200, keyword=None):
    """真实请求一次，返回 (ok, body)"""
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    t0 = time.time()
    try:
        r = requests.get(url, headers=h, timeout=45)
        dt = time.time() - t0
        body = r.text or ""
        ok = r.status_code == 200 and len(body) >= min_bytes
        if ok and keyword and keyword not in body:
            ok = False
            print(f"    ::warning::返回内容缺少关键字段 {keyword}")
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
        print(f"    http={r.status_code} bytes={len(body)} sec={dt:.2f}")
        print(f"    样例: {body[:260]}".replace("\n", " "))
        RESULTS.append((name, ok, f"http={r.status_code} bytes={len(body)} {dt:.2f}s"))
        return ok, body
    except Exception as e:
        dt = time.time() - t0
        print(f"[FAIL] {name}")
        print(f"    异常 {type(e).__name__}: {str(e)[:220]} sec={dt:.2f}")
        RESULTS.append((name, False, f"{type(e).__name__} {dt:.2f}s"))
        return False, ""


def main():
    banner("环境")
    print("UTC :", datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"))
    print("BJ  :", (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S"))
    print("py  :", sys.version.split()[0])
    for u in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            r = requests.get(u, timeout=15, headers={"User-Agent": UA})
            print(f"出口IP({u}) = {r.text.strip()[:60]}")
            break
        except Exception as e:
            print(f"出口IP({u}) 获取失败 {type(e).__name__}")

    banner("1 港股日线 / 东财 push2his kline (secid=116.00700)")
    probe("东财kline-腾讯控股",
          "https://push2his.eastmoney.com/api/qt/stock/kline/get"
          "?secid=116.00700&fields1=f1,f2,f3,f4,f5,f6"
          "&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&fqt=0"
          "&beg=20261101&end=20500101",
          headers={"Referer": "https://quote.eastmoney.com/"}, keyword="klines")

    banner("2 港股通持股 / 东财 datacenter-web")
    probe("东财港股通持股",
          "https://datacenter-web.eastmoney.com/api/data/v1/get"
          "?sortColumns=SECURITY_CODE&sortTypes=1&pageSize=50&pageNumber=1"
          "&reportName=RPT_MUTUAL_STOCK_HOLDRANKS&columns=ALL"
          "&filter=(HOLD_DATE='2026-11-27')(MUTUAL_TYPE=%22002%22)",
          headers={"Referer": "https://data.eastmoney.com/"}, keyword="result")

    banner("3 ETF份额 / 东财 push2 stock/get f84 f60")
    probe("东财ETF份额-510300",
          "https://push2.eastmoney.com/api/qt/stock/get"
          "?secid=1.510300&fields=f43,f57,f58,f60,f84,f85,f86",
          headers={"Referer": "https://quote.eastmoney.com/"}, keyword="data")

    banner("4 沽空报告 / 港交所 hkex.com.hk")
    d = datetime.date(2026, 11, 27)
    probe("港交所沽空日报告 2026-11-27",
          f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{d.strftime('%y%m%d')}e.htm",
          min_bytes=2000, keyword="SHORT")

    banner("5 对照组 / 深交所 szse.cn")
    probe("深交所ETF份额接口",
          "https://www.szse.cn/api/report/ShowReport"
          "?SHOWTYPE=xlsx&CATALOGID=scsj_fund_jjgm&TABKEY=tab1"
          "&txtStart=2026-11-20&txtEnd=2026-11-21&jjlb=ETF",
          headers={"Referer": "https://www.szse.cn/market/fund/volume/etf/index.html"},
          min_bytes=1000)
    probe("深交所首页", "https://www.szse.cn/", min_bytes=1000)

    banner("6 境外参考站 / 验证 runner 本身有外网")
    probe("港交所首页", "https://www.hkex.com.hk/", min_bytes=2000)

    banner("汇总")
    okn = 0
    for n, ok, d2 in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'} | {n} | {d2}")
        okn += 1 if ok else 0
    print(f"\n合计 PASS {okn} / {len(RESULTS)}")
    if okn == 0:
        print("::error::全部探测失败")
    return 0


if __name__ == "__main__":
    sys.exit(main())
