# -*- coding: utf-8 -*-
"""港股沽空数据增量采集 —— 港交所官方日报告

源：https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{YY}{MM}{DD}e.htm
解析段落 SHORT SELLING TURNOVER - DAILY REPORT
单文件约 28MB，港交所域名，与东财限流无关，每日一次即可。

口径（2026-12-01 收窄）：只保留「港股通可买」标的，与日线、港股通持股保持一致。
港交所原表覆盖港股全市场（实测 839 只 / 日），按港股通清单（666 只）过滤后
约 578 行——港股通标的并非每只每日都有沽空成交，缺行属正常，不算漏采。
"""
import re
import sys
from datetime import datetime, timedelta

from common import (Blocked, already_done, dataset_path, fetch_latest_trade_date,
                    hk_connect_codes, http_get, log, main_wrap, write_csv_gz)

HEADER = ["date", "code", "name", "ss_shares", "ss_amount",
          "total_shares", "total_amount", "ss_ratio_pct"]

URL = "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{yymmdd}e.htm"

# 过滤后最低行数：港股通清单 666 只中，实测每日有沽空成交约 578 只（约 87%）。
# 低于 350 说明清单或解析出了问题，宁可回退到前一交易日也不写残缺数据。
MIN_ROWS = 350


def parse_short(content, date_str):
    txt = content.decode("latin-1", errors="ignore")
    tail_start = max(0, len(txt) - 3_000_000)
    pos = txt.find("SHORT SELLING TURNOVER - DAILY REPORT", tail_start)
    if pos < 0:
        pos = txt.find("SHORT SELLING TURNOVER - DAILY REPORT")
    if pos < 0:
        return []
    seg = txt[pos:pos + 3_000_000]
    for stop in ("PREVIOUS DAY", "DETAILS OF OPTION", "BOND/NOTES HIGHLIGHTS"):
        e = seg.find(stop)
        if e > 0:
            seg = seg[:e]
            break
    plain = (re.sub(r"<[^>]+>", " ", seg)
             .replace("&amp;", "&").replace("&nbsp;", " "))
    plain = re.sub(r"[ \t\r\n]+", " ", plain)
    pat = re.compile(r" (\d{1,5}) ([A-Z0-9][A-Z0-9 &.\-()',/]{0,60}?) "
                     r"([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+)")
    out, seen = [], set()
    for m in pat.finditer(plain):
        code, name, s1, s2, s3, s4 = m.groups()
        code = code.zfill(5)
        if code in seen:
            continue
        seen.add(code)
        try:
            ss_sh, ss_amt = int(s1.replace(",", "")), int(s2.replace(",", ""))
            tot_sh, tot_amt = int(s3.replace(",", "")), int(s4.replace(",", ""))
        except ValueError:
            continue
        ratio = round(ss_amt / tot_amt * 100, 4) if tot_amt else None
        out.append([date_str, code, name.strip().replace(",", " "),
                    ss_sh, ss_amt, tot_sh, tot_amt, ratio])
    return out


def _hk_recent_weekday():
    """兜底推算港股最近工作日：沽空源是港交所，不该因为东财抽风就整条链失败。"""
    now_hk = datetime.utcnow() + timedelta(hours=8)
    d = now_hk.date()
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def collect():
    try:
        trade_date = fetch_latest_trade_date()
        log(f"权威交易日 = {trade_date}")
    except Exception as e:
        trade_date = _hk_recent_weekday()
        log(f"权威交易日获取失败（{type(e).__name__}），沽空改用本地推算 {trade_date}")

    # 港股通清单惰性加载：拿到才往下走，拿不到直接失败，绝不放行全市场数据
    allow = None

    d = datetime.strptime(trade_date, "%Y-%m-%d").date()
    tried = 0
    while tried < 5:
        ds = d.strftime("%Y-%m-%d")
        if d.weekday() < 5:
            if already_done("short", ds):
                log(f"short {ds} 已存在，跳过")
                return
            if allow is None:
                allow = hk_connect_codes()
                log(f"本次只保留港股通标的 {len(allow)} 只")
            url = URL.format(yymmdd=d.strftime("%y%m%d"))
            try:
                r = http_get(url, timeout=300, tag=f"short {ds}",
                             headers={"Referer": "https://www.hkex.com.hk/"})
                content = r.content
            except Blocked:
                raise
            except Exception as e:
                log(f"  {ds} 下载失败 {type(e).__name__}: {e}")
                content = b""
            if len(content) > 50_000:
                raw_rows = parse_short(content, ds)
                rows = [r for r in raw_rows if r[1] in allow]
                log(f"  {ds} 港交所原表 {len(raw_rows)} 只，港股通口径保留 {len(rows)} 只")
                if len(raw_rows) >= 300 and len(rows) >= MIN_ROWS:
                    size = write_csv_gz(dataset_path("short", ds), HEADER, rows)
                    log(f"写出 short {ds}：{len(rows)} 只，{len(content)/1048576:.0f}MB 源，"
                        f"{size/1024:.1f} KB 压缩")
                    return
                log(f"  {ds} 过滤后仅 {len(rows)} 行（原表 {len(raw_rows)}），"
                    f"低于 {MIN_ROWS}，回退")
            else:
                log(f"  {ds} 文件不存在或过小（{len(content)} 字节），回退")
            tried += 1
        d -= timedelta(days=1)

    raise RuntimeError("最近 5 个交易日均无沽空数据，未写入")


if __name__ == "__main__":
    main_wrap(collect)
    sys.exit(0)
