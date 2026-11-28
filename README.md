# 深交所 ETF 份额数据中转站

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
├── data/szse_etf_shares.csv           # 数据（自动生成，每日提交）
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

全量要抓约 30 个区间（2015 年至今，每区间半年），每区间间隔 3~6 秒，整体约 3~5 分钟。跑完 `data/szse_etf_shares.csv` 就有约 20 万行。

**5. 之后不用管**
工作日每天 18:30 自动增量抓最近 15 天，自动 commit 回仓库。

## 本机怎么读

```
https://raw.githubusercontent.com/<你的用户名>/szse-etf-data/main/data/szse_etf_shares.csv
```

Python 直接读：

```python
import pandas as pd
URL = "https://raw.githubusercontent.com/<你的用户名>/szse-etf-data/main/data/szse_etf_shares.csv"
df = pd.read_csv(URL, dtype={"基金代码": str})
# 取某只 ETF 的份额时间序列
sub = df[df["基金代码"] == "159915"].sort_values("日期")
```

国内访问 raw.githubusercontent.com 偶尔会慢或超时，脚本里建议加一层重试，或改用 `https://cdn.jsdelivr.net/gh/<用户名>/<仓库>@main/data/szse_etf_shares.csv`（jsDelivr 在国内更稳，但缓存约 12 小时）。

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
