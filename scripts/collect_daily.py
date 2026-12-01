# -*- coding: utf-8 -*-
"""港股通标的日线增量采集

口径（2026-12-01 收窄）：只采「港股通可买」标的，即沪港通/深港通下港股通现存标的，
不再采港股全市场。
- 清单来源：东财港股通板块 fs=b:DLMK0146，实测 666 只，全部为股票，
  天然不含 ETF / 杠杆产品 / 人民币柜台重复标的（-R/-WR/-UR/-SWR/-U 均为 8 开头，板块内 0 条）。
- 交叉验证：与港股通持股数据 RPT_MUTUAL_STOCK_HOLDRANKS（668 条）比对，
  板块内 666 只全部有持股记录，差集为 0；仅 02384、02963 有持仓但已不在板块（调出残留）。
- 该板块由交易所名单动态驱动，每半年调整自动跟随，无需硬编码代码表。

原理：东财 clist 快照的 f17开 / f2收 / f15高 / f16低 / f5量 / f6额
在收盘后等价于当日 K 线，实测与逐只 kline 完全一致。
口径收窄后每日只需约 7 次分页请求（原全市场 35 次）。

容错（2026-12-02 新增，针对 11-30 那次 pn=4 连续 502 拖垮全链路）：
- 启动先探测入口，避免一开始就撞在坏入口上
- 单页失败不中断分页，先记为缺页继续往下跑
- 全部跑完再对缺页做一轮补采（此时入口已切换过，成功率明显更高）
- 补完仍缺且覆盖率低于阈值才判定失败，避免"一页坏、整条断"
"""
import os
import sys

from common import (Blocked, LIMITER, PUSH2_HOSTS, already_done, choose_entry, dataset_path,
                    fetch_latest_trade_date, hk_connect_codes, log, main_wrap, now_cst,
                    num, http_json, write_csv_gz)

FS = "b:DLMK0146"   # 港股通可买标的（沪港通+深港通），实测 666 只，纯股票
# 板块总量合理性区间：超出说明板块参数被改动或接口换了口径，宁可报错也不写错数据
EXPECT_MIN, EXPECT_MAX = 400, 900
PAGE = 100
FIELDS = "f12,f14,f17,f2,f15,f16,f5,f6,f18"
HEADER = ["code", "date", "open", "high", "low", "close", "volume", "amount"]

# 覆盖率红线：低于此值视为数据不可信，宁可不写，也不要用残缺行情覆盖历史
MIN_COVERAGE = float(os.environ.get("HK_MIN_COVERAGE", "0.97"))

# 快照与日线的收盘价允许偏差；超过即判定"快照不是 trade_date 那一天"，拒绝写入
MAX_PRICE_DRIFT = float(os.environ.get("HK_MAX_PRICE_DRIFT", "0.005"))

ENTRY = PUSH2_HOSTS[0]


def build_url(pn, host=None):
    h = host or ENTRY
    return ("https://%s/api/qt/clist/get"
            f"?pn={pn}&pz={PAGE}&po=1&np=1&fltt=2&invt=2&fid=f12"
            f"&fs={FS}&fields={FIELDS}") % h


def probe_path():
    return (f"/api/qt/clist/get?pn=1&pz={PAGE}&po=1&np=1&fltt=2&invt=2&fid=f12"
            f"&fs={FS}&fields={FIELDS}")


def fetch_page(pn):
    """取一页，返回 (total, items)；失败抛异常由调用方决定是否容错"""
    j = http_json(build_url(pn), tag=f"daily p{pn}")
    d = j.get("data") or {}
    if not d:
        return None, []
    return d.get("total"), (d.get("diff") or [])


def collect():
    global ENTRY
    # 盘中禁止运行，防止把实时价当作收盘价（HK_ALLOW_INTRADAY=1 仅供离线测试）
    n = now_cst()
    if n.hour < 16 and os.environ.get("HK_ALLOW_INTRADAY") != "1":
        log(f"当前 {n:%H:%M} 未收盘（港股 16:10 收市），跳过")
        return

    trade_date, ref_close = fetch_latest_trade_date(with_close=True)
    log(f"权威交易日 = {trade_date}（参考收盘 {ref_close}）")

    if already_done("daily", trade_date):
        log(f"daily {trade_date} 已存在，跳过")
        return

    ENTRY = choose_entry(probe_path())
    log(f"本次采集入口 = {ENTRY}")

    # 板块名单兜底：板块快照偶发包含当期已调出的标的（如 12-01 的 02384、02963），
    # 这里再按港股通清单过滤一遍，保证日线与持股、沽空标的完全同口径。
    allow = hk_connect_codes()
    log(f"港股通名单 {len(allow)} 只，板块外标的将被剔除")

    rows, total, pages, skipped = [], None, 0, []
    seen = set()
    missing = []
    self_out = []

    def absorb(diff):
        got = 0
        for it in diff:
            code = str(it.get("f12") or "").zfill(5)
            if code in seen:
                continue
            if code not in allow:
                self_out.append(code)
                seen.add(code)
                got += 1
                continue
            c = num(it.get("f2"))
            # 停牌股 clist 返回 '-'，绝不能把空值写进去覆盖历史有效收盘价
            if c is None:
                seen.add(code)
                got += 1
                continue
            seen.add(code)
            rows.append([code, trade_date, num(it.get("f17")), num(it.get("f15")),
                         num(it.get("f16")), c, num(it.get("f5")), num(it.get("f6"))])
            got += 1
        return got

    for pn in range(1, 11):
        try:
            t, diff = fetch_page(pn)
        except Blocked:
            raise
        except Exception as e:
            missing.append(pn)
            log(f"  pn={pn:>2} 采集失败（{type(e).__name__}），记为缺页，继续后续页")
            continue

        if t is None:
            log(f"pn={pn} 无数据，结束分页")
            break
        if t is not None and not (EXPECT_MIN <= t <= EXPECT_MAX):
            raise RuntimeError(
                f"港股通板块 total={t} 超出合理区间 [{EXPECT_MIN},{EXPECT_MAX}]，"
                f"疑似板块参数失效或接口口径变化，未写入")
        total = t
        if not diff:
            break
        pages += 1
        absorb(diff)
        log(f"  pn={pn:>2} +{len(diff):>3} 累计 {len(seen)}/{total}")
        if total and pages * PAGE >= total:
            break

    # 二轮补采：只补缺页，此时入口已在失败时切换/冷却过，命中率明显更高
    if missing:
        log(f"缺页 {missing}，开始补采")
        still = []
        for pn in missing:
            try:
                t, diff = fetch_page(pn)
            except Blocked:
                raise
            except Exception as e:
                still.append(pn)
                log(f"  补采 pn={pn} 仍失败（{type(e).__name__}）")
                continue
            if t:
                total = total or t
            if diff:
                pages += 1
                absorb(diff)
                log(f"  补采 pn={pn} +{len(diff)} 页成功")
            else:
                still.append(pn)
        missing = still

    if not rows:
        raise RuntimeError("日线数据为空，未写入")

    if not (EXPECT_MIN <= len(rows) <= EXPECT_MAX):
        raise RuntimeError(f"仅采到 {len(rows)} 只，超出港股通合理区间，未写入")

    # 快照不带日期，只能用参考标的的收盘价做指纹，确认采到的确实是 trade_date 这一天的行情。
    # 线上若 kline 更新滞后（快照已是新一天、权威交易日还停在前一天），不拦下来就会把
    # 新一天的价格贴上旧日期写进历史，回测从此整体错位一天——比少采一天严重得多。
    ref_got = next((r[5] for r in rows if r[0] == "00700"), None)
    if ref_close and ref_got:
        drift = abs(ref_got - ref_close) / ref_close
        if drift > MAX_PRICE_DRIFT:
            raise RuntimeError(
                f"快照与交易日 {trade_date} 对不上：00700 快照收盘 {ref_got}、"
                f"该日日线收盘 {ref_close}、偏差 {drift:.2%} 超过 {MAX_PRICE_DRIFT:.1%}，"
                f"疑似跨日错位，未写入")
        log(f"日期指纹校验通过：00700 快照 {ref_got} vs 日线 {ref_close}（偏差 {drift:.3%}）")
    else:
        log("::warning::00700 无收盘价（可能停牌），跳过日期指纹校验")

    expect = total or 666
    coverage = len(seen) / expect
    if missing or coverage < MIN_COVERAGE:
        if coverage < MIN_COVERAGE:
            raise RuntimeError(
                f"覆盖 {len(seen)}/{expect} = {coverage:.1%}，低于红线 {MIN_COVERAGE:.0%}"
                f"（缺页 {missing}），疑似接口大面积异常，未写入")
        # 缺页但覆盖达标：写入，同时用 warning 留痕，便于在 Actions 摘要里看到
        log(f"::warning::仍有缺页 {missing}，覆盖率 {coverage:.1%}，按现有数据写入")

    if self_out:
        log(f"剔除港股通名单外标的 {len(self_out)} 只：{sorted(set(self_out))}")
    size = write_csv_gz(dataset_path("daily", trade_date), HEADER, rows)
    log(f"写出 daily {trade_date}：{len(rows)} 只有效行情"
        f"（覆盖 {coverage:.1%}，{pages} 页），{size/1024:.1f} KB")


if __name__ == "__main__":
    main_wrap(collect)
    sys.exit(0)
