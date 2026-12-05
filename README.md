# szse-etf-data

本仓库由自建 Android App(`com.marvis.cls`)自动推送,放两类数据:

| 目录 | 内容 | 更新方式 |
|---|---|---|
| `data/cls/` | 财联社 + 新浪 **双源**财经快讯归档 | App 实时推送 |
| `data/etf_dash/` | 4 只 ETF 的资金流看板数据(510300 / 159915 / 510050 / 588000) | App 每日推送 |

---

## 一、`data/cls/` 快讯归档

### 1.1 目录结构

```
data/cls/
├── index.json.gz              # 索引:有哪些天、每天有哪些文件
└── YYYY-MM-DD/
    ├── all.jsonl.gz           # 当天定稿全量(收盘后生成)
    ├── HH.jsonl.gz            # 整点切片,HH 为两位小时(00-23),北京时间
    └── _live.jsonl.gz         # 当前小时实时切片,约每 10 分钟覆盖一次
```

- 当天还没走完时,**没有** `all.jsonl.gz`,只有各小时 `HH.jsonl.gz` 和 `_live.jsonl.gz`。
- 所有文件都是 **gzip 压缩的 JSONL**:解压后一行一条快讯,一条一个 JSON。

### 1.2 索引 `index.json.gz` 字段

| 字段 | 含义 |
|---|---|
| `app` | 推送方包名,固定 `com.marvis.cls` |
| `updated` | 索引最后刷新时间(UTC) |
| `latest_day` | 数据最新的一天 |
| `days` | 数组,每项 `{"day": "YYYY-MM-DD", "files": [...]}`,列出该天可用文件 |
| `src_map` | **src 数值对照表**,见 1.4 |
| `src_note` | 对该对照表的文字说明 |

### 1.3 快讯字段

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | int | 快讯 ID,同一源内唯一 |
| `ctime` | int | 发布时间,**Unix 秒级时间戳**(北京时间) |
| `src` | int | 来源编码,见 1.4 |
| `src_name` | string | 来源明文名(`cailianpress` / `sina`),**新版本才有**,老文件无此字段 |
| `title` | string | 标题 |
| `brief` | string | 正文摘要 |

> `title` 偶尔为空字符串(财联社个别条目只有正文),读取时请用 `brief` 兜底,不要当成坏数据。

### 1.4 `src` 来源编码(重要)

| `src` | 来源 | `src_name` |
|---|---|---|
| `0` | 财联社 | `cailianpress` |
| `1` | 新浪财经 | `sina` |

> **注意:目录名叫 `cls`,不代表里面只有财联社。**
> 每个数据文件都是**财联社 + 新浪两条源混合**的。历史文件因为写入时还没加明文名,只有 `src` 数字,需要按上表对照;新版本开始每条会多带一个 `src_name` 明文字段,不用再查表。


> **同一文件内新旧字段会混排**:`_live.jsonl.gz` 是按小时滚动追加的文件,升级前后的记录拼在一起,部分行没有 `src_name`。解析时请以 `src_name` 优先、缺失则用 `src` 查 `src_map` 兜底,不要因缺字段丢掉整行。

### 1.5 取数示例

```bash
# 取某天全部快讯(不要把源写死,否则会漏掉一半)
curl -sL https://raw.githubusercontent.com/YIDINGBAOFU/szse-etf-data/main/data/cls/2026-11-12/all.jsonl.gz \
  | gzip -dc | jq -c .

# 只看某一条源(按需筛源,而不是默认筛掉)
curl -sL https://raw.githubusercontent.com/YIDINGBAOFU/szse-etf-data/main/data/cls/2026-11-12/all.jsonl.gz \
  | gzip -dc | jq -c 'select(.src == 0)'    # 0=财联社, 1=新浪

# 先读索引,再决定下载哪些文件
curl -sL https://raw.githubusercontent.com/YIDINGBAOFU/szse-etf-data/main/data/cls/index.json.gz | gzip -dc | jq .
```

### 1.6 已知缺口

- `2026-11-11` 只有新浪 73 条、财联社 0 条(App 该日刚上线,财联社源尚未接通),属正常缺数,不是抓取失败。
- 历史文件内容不做回溯改写;新增字段只对新写入的数据生效。

---

## 二、`data/etf_dash/` ETF 资金流看板

- 按天存 `YYYY-MM-DD.json.gz`,另有一份 `latest.json`(未压缩,始终为最新)。
- 顶层字段:`dates`(交易日序列)、`codes`(ETF 代码)、`meta`(代码→名称/公司/交易所)、`idxMeta`(代码→跟踪指数)、`daily` / `weekly` / `monthly` / `quarterly`(各周期指标)。
- `daily` 每条含:`d` 日期、`c` 代码、`sc` 份额(万份)、`sh` 规模(亿元)、`nav` 净值、`cl` 收盘价、`am` 成交额等。

---

## 三、数据来源说明

数据全部由 App 端本地归档后原样上传,GitHub 与 App 本地为同一份,不存在额外备份。仓库只做归档,不加工、不改写历史。