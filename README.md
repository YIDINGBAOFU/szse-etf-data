# 深交所 ETF 份额数据中转站

> **⚠️ 2026-12-01 口径变更：ETF 数据已统一收口到手机 App**
>
> 仓库内 ETF 数据现在只有一个来源：手机 App「ETF看板」更新后直接上传。
>
> | 路径 | 说明 |
> |---|---|
> | `data/etf_dash/latest.json` | 主文件，每次上传整份覆盖 |
> | `data/etf_dash/YYYY-MM-DD.json.gz` | 当日快照，只增不改 |
>
> 口径只保留 **4 只**：`510300` 沪深300ETF、`159915` 创业板ETF、`510050` 上证50ETF、`588000` 科创50ETF。
>
> 原先两条云端自动采集链路均已停用（历史文件保留、不再更新）：
> - `scripts/collect_etf.py` —— 19 只宽基 ETF 份额（产出 `hk_data/etf/`）
> - `scripts/fetch_szse_etf_shares.py` —— 深市全市场 ETF 份额（产出 `data/etf_shares.csv`）
>
> **后果：不在 App 里点「更新数据」，这里就没有新 ETF 数据。**

> **⚠️ 2026-12-01 口径变更二：港股四类数据统一收窄为「港股通可买」标的**
>
> 港股**日线、港股通持股、沽空**三类数据统一以**沪港通 + 深港通下港股通现存标的**为准（清单约 666 只），不再保留全市场数据。
>
> | 数据 | 收窄前（全市场） | 收窄后（港股通口径） |
> | --- | --- | --- |
> | `daily/` 日线 | 约 3161 行/日 | **661~663 行/日**（666 只里停牌无价约 3 只） |
> | `ggt/` 港股通持股 | 668 只 | **666 只**（剔除已调出仍留持仓的 2 只） |
> | `short/` 沽空 | 839 只/日 | **约 578 只/日**（港股通标的并非每日都有沽空成交，缺行属正常） |
>
> - 清单来源：东财港股通板块 `fs=b:DLMK0146`，由交易所名单动态驱动，每半年调整自动跟随，无硬编码代码表。
> - 该板块**天然为纯股票**：不含 ETF、杠杆/衍生品，也不含人民币柜台重复标的（`-R/-WR/-UR/-SWR/-U`，代码 `8` 开头，板块内 0 条）。原全市场每日 3161 行里，仅人民币柜台重复标的就有 95 行。
> - 一个清单三处复用：日线先拉一次名单（7 次请求）写入 `HK_CODES_CACHE`，持股、沽空直接复用同一份，同一次运行内三类数据标的必然一致。
> - 双重兜底：日线在板块快照之外再按名单过滤一次——板块快照偶发包含当期已调出的标的（如 `2026-12-01` 快照里的 `02384`、`02963`），不兜底就会与持股、沽空口径对不上。
> - 交叉验证：与港股通持股表比对，板块内 666 只全部有持股记录，差集为 0。
> - 注意：二次上市股票（如京东 `09618`）不属于港股通范围，本就不在清单内，这是正确口径而非漏采。
> - 历史文件（daily `2026-11-27`/`2026-12-01`、ggt `2026-11-27`/`2026-11-30`、short `2026-11-27`）已按同一清单回溯过滤，口径与后续新数据一致。

把深交所全市场 ETF 日频份额数据，用 GitHub Actions 免费抓取并托管成 CSV。
本机只读 `raw.githubusercontent.com` 就行，完全不碰深交所，从根上绕开"本机出口 IP 被深交所封禁"的问题。

## 为什么能绕开

深交所封的是**你本机的公网出口 IP**，跟域名、端口、协议都无关。
GitHub Actions 的机器用的是微软云自己的出口 IP，和你的宽带 IP 没有任何关系，所以深交所在它眼里是个全新的正常访客。

## 目录结构

```
.
├── .github/workflows/fetch.yml        # 定时任务
├── scripts/fetch_szse_etf_shares.py   # 抓取脚本
├── data/etf_shares.csv           # 数据（自动生成，每日提交）
└── README.md
```

## 数据说明

| 项 | 内容 |
|---|---|
| 数据源 | `https://www.szse.cn/api/report/ShowReport`，CATALOGID=scsj_fund_jjgm，jjlb=ETF |
| 覆盖范围 | 深市全部 ETF（不只是 6 只宽基，全市场都在） |
| 字段 | 日期、基金代码、基金简称、基金份额（单位：份） |
| 频率 | 每个交易日 18:30（北京时间）自动更新 |
| 历史 | 首次跑 `full` 模式可从 2015-01-01 补到现在 |

## 使用步骤

**1. 新建仓库**
登录 GitHub → New repository → 名字随意，比如 `szse-etf-data` → 选 **Public**（私有仓库的 raw 链接需要 token，公开仓库才能免密直读）→ 创建。

**2. 上传文件**
把本目录所有文件（含 `.github` 隐藏文件夹）上传进仓库根目录。

**3. 开启写权限**
仓库 → Settings → Actions → General → 最下面 **Workflow permissions** → 选 **Read and write permissions** → Save。

**4. 手动跑一次全量**
仓库 → Actions → 左侧「深交所ETF份额抓取」→ 右侧 **Run workflow** → mode 选 **full** → Run。

全量要抓约 30 个区间（2015 年至今，每区间半年），每区间间隔 3~6 秒，整体约 3~5 分钟。跑完 `data/etf_shares.csv` 就有约 20 万行。

**5. 之后不用管**
工作日每天 18:30 自动增量抓最近 15 天，自动 commit 回仓库。

## 本机怎么读

```
https://raw.githubusercontent.com/<你的用户名>/szse-etf-data/main/data/etf_shares.csv
```

Python 直接读：

```python
import pandas as pd
URL = "https://raw.githubusercontent.com/<你的用户名>/szse-etf-data/main/data/etf_shares.csv"
df = pd.read_csv(URL, dtype={"基金代码": str})
# 取某只 ETF 的份额时间序列
sub = df[df["基金代码"] == "159915"].sort_values("日期")
```

国内访问 raw.githubusercontent.com 偶尔会慢或超时，脚本里建议加一层重试，或改用 `https://cdn.jsdelivr.net/gh/<用户名>/<仓库>@main/data/etf_shares.csv`（jsDelivr 在国内更稳，但缓存约 12 小时）。

## 反封禁设计

上次被封是因为按"交易日 × 代码"逐条请求了两百多次。这版彻底改了策略：

- **按区间批量查**：一次请求拿全市场半年数据，30 个请求顶过去两万多条
- **串行 + 随机间隔 3~6 秒**：不并发
- **连续失败 3 次即停**：不硬刚，留给下次定时任务补
- **幂等追加**：按「日期+基金代码」去重，重复跑不会产生脏数据

## 排障

| 现象 | 原因 | 处理 |
|---|---|---|
| 预检步骤报「深交所返回异常」 | GitHub 机器出口 IP 也被限了（概率低） | 重新 Run 一次；仍不行就在 workflow 里加 `sleep` 错峰 |
| 数据一直是旧的 | Actions 定时任务没跑 | 仓库 60 天无提交会被 GitHub 自动停用定时任务，手动 Run 一次即可恢复 |
| push 步骤报 403 | 没开 Workflow permissions | 按上面第 3 步开写权限 |

---

# 港股四类数据每日增量（hk_data/）

每天北京时间 18:30 由 GitHub Actions 自动补齐港股日线、港股通持股、沽空、ETF 份额四类数据，
推回本仓库，供安卓 APP 免密直读。**不在本机跑**，本机 IP 不接触任何数据源。

## 目录

```
hk_data/
├── manifest.json              # 索引：各类最新日期 + 全部可用日期 + 字段说明
├── daily/YYYY-MM-DD.csv.gz    # 港股日线（港股通可买，约 661~663 行）
├── ggt/YYYY-MM-DD.csv.gz      # 港股通持股（港股通可买，666 只）
├── short/YYYY-MM-DD.csv.gz    # 港交所沽空（港股通可买，约 578 只）
└── etf/YYYY-MM-DD.csv.gz      # 19 只宽基 ETF 份额
```

单日打包合计约 **100 KB**。

## APP 接入

启动时读 `manifest.json`，与本地库最新日期比对，只下缺的那几天，解压后写本地 SQLite
（主键 `code + date`，`INSERT OR REPLACE`）。

镜像地址，按顺序失败切换：

```
https://cdn.jsdelivr.net/gh/YIDINGBAOFU/szse-etf-data@main/hk_data/
https://gcore.jsdelivr.net/gh/YIDINGBAOFU/szse-etf-data@main/hk_data/
https://testingcf.jsdelivr.net/gh/YIDINGBAOFU/szse-etf-data@main/hk_data/
https://raw.githubusercontent.com/YIDINGBAOFU/szse-etf-data/main/hk_data/
```

## 数据口径（三个必须知道的坑）

| 项 | 口径 | 原因 |
|---|---|---|
| 日线价格 | **不复权**（fqt=0） | 前复权在长期标的上会出负价 |
| ETF 份额日期 | 比日线**晚一个交易日** | 交易所份额 T+1 才公布，靠「昨日收盘价反查」确定真实日期，不是抓取当天 |
| 停牌股 | **不写入当日行**（全市场口径时约 270 只，港股通口径约 3 只） | 接口对停牌股返回 `-`，写空值会覆盖历史有效收盘价 |
| 日线范围 | **只含港股通可买标的**（沪港通+深港通），约 666 只 | 全市场 3153 行里，ETF/杠杆、人民币柜台重复、二次上市等标的用不到，且人民币柜台单类就占 95 行 |
| 港股通持股 | 沪股通(002)、深股通(004) 数据相同；标的按港股通清单过滤 | 两个通道返回同一批标的（原表 668 条），其中已调出港股通仍有持仓的 2 只会残留，过滤后 666 只 |

## 防封设计

单日总请求约 **50 次**、耗时约 **2 分钟**，远低于触发限流的阈值。

1. 港股通日线用 `clist` 分页批量快照（7 次），不用逐只 `kline`（666 次）——两者
   开/收/高/低/量/额实测完全一致，请求量降 98 倍。
2. 全局令牌桶 **40 次/分钟** + 每次 0~0.35s 随机抖动。
3. 一旦返回 403/429，脚本抛 `Blocked` **立即退出**，同类采集全部跳过，不在被限流时继续撞接口。
4. 日线失败则不跑其余东财类采集（防封保护），沽空走港交所域名不受影响。
5. 港股通清单一次拉取（7 次请求）、三类数据共用；清单拿不到时整条链直接失败，绝不静默放行全市场数据。
5. `already_done` 幂等：当天文件已存在则跳过，重复触发不会重复请求。

## 手动补数 / 重跑

仓库 → Actions → 「港股每日增量补数」→ Run workflow。

补历史某天：把 `hk_data/` 下对应文件删掉再触发即可（脚本见到文件不存在就会重采）。

## ETF 看板数据（现行唯一口径，4 只）

由手机 App「ETF看板」更新后直接上传，不经过 GitHub Actions。读取：

```python
import json, urllib.request
URL = "https://raw.githubusercontent.com/YIDINGBAOFU/szse-etf-data/main/data/etf_dash/latest.json"
d = json.loads(urllib.request.urlopen(URL).read().decode("utf-8"))
# d["codes"] = ["510300","159915","510050","588000"]
# d["dates"] = 交易日序列，末项为最新
# d["daily"] = [{d,c,sc,sh,nav,cl,am,nf,ne,dsc,ret,ix,ixr}, ...]
```

| 字段 | 含义 |
|---|---|
| `sc` | 规模（亿元）= 份额 x 单位净值 |
| `sh` | 份额（亿份） |
| `nav` | 单位净值 |
| `cl` | 收盘价 |
| `am` | 成交额（亿元） |
| `nf` | 净申赎（亿元）= 份额变动 x 当日净值 |
| `ne` | 净值效应（亿元）= 前一日份额 x 净值变动 |
| `dsc` | 规模变动（亿元） |
| `ret` | 净值涨跌（%） |
| `ix` / `ixr` | 对应指数点位 / 指数涨跌（%） |

## 已停用

**2026-12-01 起，两条 ETF 份额采集链路全部停用**，ETF 数据只认 App 上传的 4 只：

| 链路 | 产出 | 停用方式 |
|---|---|---|
| `scripts/collect_etf.py`（19 只宽基，东财 f84） | `hk_data/etf/` | 脚本内置开关，默认直接退出 |
| `scripts/fetch_szse_etf_shares.py`（深市全市场 782 只） | `data/etf_shares.csv` | 脚本内置开关，默认直接退出 |

临时恢复：分别设置环境变量 `ETF_COLLECT_ENABLE=1`、`ETF_SZSE_COLLECT_ENABLE=1` 后再运行。

注：`fetch.yml` 的定时触发（工作日 18:30）此前已因深交所接口在境外 runner 上 Connection reset 而每天失败。脚本开关加上后，该任务即便触发也不会再写任何数据；如需彻底消除每日失败告警，可在 GitHub 网页 Actions 页面对「深交所ETF份额抓取」执行 Disable workflow。
