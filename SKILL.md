---
name: pdf2fac
description: |
  PDF投资书籍→Alpha因子提炼→自动回测的全流程技能。当用户提供投资类PDF书籍并要求提炼Alpha因子、进行因子回测时触发。
  覆盖：(1) PDF读取与逐章AI总结 (2) 从总结中提炼可量化Alpha因子 (3) 历史截断重算、按因子类型自动回测
  (4) 回测结果存入SQLite因子数据库 (5) 精选导出与防过拟合精修 (6) 组合构建。
  触发词：读书提炼alpha、因子回测、pdf2fac。
---

# pdf2fac — 投资书籍 → Alpha 因子 → 回测 → 组合

## 全流程概览

PDF 书籍 → 文本化 → AI 提炼因子卡 → builder 代码 → 截断重算 → 回测出图 → 精选 → 精修 → 组合

以下路径相对项目根目录。`<FID>` 表示完整因子编号，例如 `NEW-F01`。`<时间>` 是每次运行时新建的批次目录名。

| 步骤 | 目录 | 主要文件 |
|---|---|---|
| 存放原文 | `factor_gen/<书名>/pdf/` | `<书名>.pdf`，由使用者放入 |
| 提取文字或 OCR | `factor_gen/<书名>/ocr/` | 逐页文本 `pages/page_001.txt` 等、全文 `full.txt` 和统计 `ocr_stats.json` |
| 逐章总结 | `factor_gen/<书名>/summary/` | `AI总结.md` |
| 提炼因子卡 | `factor_gen/<书名>/alpha/` | `因子列表.md`，保留原文依据 |
| 编写与自测因子 | `scripts/builders/` | `<书码>.py`，按因子编号注册 |
| 缓存回测数据 | `data_cache/` | 首次取数时按需生成的 `.pkl` 文件 |
| **截断重算** | `results/verified/<时间>/` | `deep.csv` 逐因子、逐日期记录结果，`run.json` 记录本批范围和状态 |
| **逐因子回测图** | `results/charts/` | 每个回测成功的因子一张 `<FID>.png` |
| 保存截面因子值 | `results/factor_values/` | `<FID>.pkl`，仅限最终按截面类型回测的因子 |
| 汇总绩效与入库 | `results/`、`db/` | 绩效 `chart_perf.json`，默认 SQLite 库 `factor.db` |
| 本批精选 | `results/verified/<时间>/` | `run_book.py` 生成 `精选因子.md` 和入选图 `charts/<类型>/<FID>.png` |
| 全库精选 | `results/filtered/` | 单独运行 `filter_factors.py` 生成 `精选因子.md` 和入选图 `charts/<类型>/<FID>.png` |
| 准备精修（可选） | `refine/plans/`、`scripts/builders/refined/` | 参数计划 `<FID>.json` 和参数化代码 `<FID>.py` |
| 确认精修与汇总 | `refine/reports/`、`refine/` | 逐因子报告 `<FID>.md`、`<FID>.json`，汇总后生成 `精修汇总.md` |
| 组合评估 | `results/portfolio/` | 默认生成 `组合报告.md`、`portfolio_nav.png` 和 `portfolio_metrics.json` |

按书回测时，先看本批的 `run.json`。状态为 `complete` 表示本批已完成。使用 `--check-only` 时，通过后状态为 `checked`，只写复核记录，跳过回测、出图、入库和精选。

开始前读 [跨平台安装与数据接入](references/portable.md)。Windows PowerShell 可使用 `.\pdf2fac.ps1` 替代以下命令的 `python`，macOS 使用激活虚拟环境后的 Python。

数据接口：`scripts/data_source.py`（由使用者实现的 7 个接口函数，schema 见其 docstring），
`scripts/data_loader.py` 负责按月 pickle 缓存。第八个接口 fetch_minute_day 默认关闭，只有使用者的本地 agent 完成接入并设置 PDF2FAC_MINUTE=1 后才可使用。

## 一、PDF 读取与文本化

```bash
python scripts/ocr_pdf.py <pdf_path> --out factor_gen/<书名>/ocr            # 自动选择 Vision 或 RapidOCR，按页缓存
python scripts/ocr_pdf.py <pdf_path> --out factor_gen/<书名>/ocr --text-only # 有文字层直接抽取(秒级)
```

- macOS 优先 Vision，Windows 使用 RapidOCR，也可指定 `--engine rapid`。切换方式时用新目录或 `--force`。输出 `ocr/pages/page_001.txt` + `ocr/full.txt`
- 假文字层陷阱：抽取后按页均字符量抽样校验，异常者降级为 OCR
- AI 读 full.txt 写逐章总结 → `factor_gen/<书名>/summary/AI总结.md`

## 二、Alpha 因子提炼

提炼提示词模板见 `references/extraction-prompt.md`（七结构块 + 按书变体 + 深度推断模式）。
每本书一个提炼子代理，产出六字段硬格式因子卡：

```markdown
### F01. 因子名称
- **类型**: timing | cross_section | rotation | screening
- **定义**: 一句话
- **构建**: 具体公式/逻辑（含明确阈值）
- **频率**: daily | weekly | monthly
- **数据需求**: 所需字段列表
- **原文依据**: 引用原文（页码或段落）
```

类型说明：timing=大盘/情绪择时信号；cross_section=个股打分排序；rotation=行业轮动；
screening=条件筛选股票池。推断型因子须另附 来源类型/推断逻辑，且证据链 ≥2 处独立引用
（聚合器对不足者硬拒入库）。

提炼纪律：只提炼可量化规则；纯心态哲学不提炼；无数据支撑不硬凑；允许零因子报告。

## 三、截断重算和回测执行

**架构：引擎 + builder 分离**——`scripts/factor_engine.py` 统一数据上下文（ctx）与四类内核；
`scripts/builders/<书码>.py` 每书一个文件、每因子一个 `@register('FID')` 函数，
编写规范必读 `references/factor-builder-api.md`，模板见 `scripts/builders/example.py`。

先读 [截断重算与交付核对](references/verification.md)。默认六个交易日中包含 2019-07-17 和 2025-04-16 两个月中日。先截输入再重算，只有每个因子在每个日期都通过才能继续。仅截断日当天出现差异也须暂停。保留原文核对和人工检查，按数据覆盖设定截止日。

```bash
python scripts/run_book.py --book NEW --check-only    # 替换为登记书码，仅核验
python scripts/run_book.py --book NEW                 # 核验、回测、写库、按书精选
python scripts/factor_engine.py --list
python scripts/factor_engine.py --only DEMO-F01 --save
python scripts/factor_engine.py --save               # 旧入口仍会先执行截断重算
```

**四类内核与统一口径：**

| 类型 | 构造 | 核心指标 | 图 |
|---|---|---|---|
| timing 择时 | 信号滞后一日映射为基准仓位 | 年化/超额/夏普/回撤/多头占比 | 净值对比+回撤 |
| cross_section 截面 | 全市场排序分十组 | Rank IC/ICIR/IC>0占比/分组年化 | IC序列+累计IC+十分组 |
| rotation 轮动 | 多 top_n/空 bottom_n 行业 | 多头年化/超额/胜率 | 多头净值+超额净值 |
| screening 筛选 | 信号次日开盘进场持有 N 日 | 组合年化/超额/夏普/笔数/覆盖率 | 净值+超额+回撤 |

**成交与样本口径**

- 截面用 T+1 复权开盘价计算下期收益。筛选次日开盘进入，跌停递延由 exit_defer 显式开启。择时默认次日开盘执行，轮动按行业收益计算。
- 截面、筛选与组合按信号日剔除 ST 和次新股，以首次有效收盘日起算，前 120 个交易日不可入选。买入时排除一字涨停和停牌。
- 费用双边千 3（单边 0.15%）：择时按 |Δ仓位| 计、轮动按行业替换比例计、筛选按进出场笔数计、截面按分组换手计
- 防前视：builder 只用 T 日及之前数据；TTM 财务按公告日 ann_date 时点正确对齐
- warmup：回测起点前推 500 自然日缓冲；按实际可得数据核对基准缺口，报告替代指数及适用区间

数据未接入的因子（如需龙虎榜、封单或尚未启用的分钟线）：builder 内 `raise NotImplementedError('原因')`，
引擎记入失败清单不出图。

## 四、精选导出

```bash
python scripts/filter_factors.py    # 阈值筛选 ∪ curated_factors.txt 人工并集 → results/filtered/
```

类型化阈值（脚本顶部 CRITERIA 可调）：择时 超额≥3%且夏普≥0.3 ｜ 截面 |IC|≥0.03且|ICIR|≥0.5且期数≥30 ｜
轮动 超额≥3%且胜率≥48% ｜ 筛选 超额≥5%且笔数≥30且覆盖率≥5%。
人工并集名单（项目根 `curated_factors.txt`，每行一个 factor_id）与自动阈值取并集，标注 🏷️。
迷你池（中位在池 <30 只/日）截面因子改判筛选口径重测；池子规模标注进精选报告。
产出：`results/filtered/charts/<类型>/*.png` + `精选因子.md`（嵌入图、定义、构造公式）。

## 五、因子精修（人工确认门）

```bash
python scripts/refine_factor.py --list                    # 看待精修计划
python scripts/refine_factor.py --run <FID>               # 打印计划(不执行)
python scripts/refine_factor.py --run <FID> --confirm     # 人工确认后执行
python scripts/refine_factor.py --all --confirm           # 批量 (共享 ctx, 幂等续跑)
python scripts/summarize_refine.py                        # 汇总采纳/否决表
```

- **计划生成（LLM 计划代理）**：读 builder 源码 → 参数化变体 `scripts/builders/refined/<FID>.py`
  （`build(ctx, params)`，params=None 时与原逻辑一致）+ 候选清单 `refine/plans/<FID>.json`
  （2~5 个关键参数，各 4~5 候选，按物理意义放宽）
- **执行**：OAT 单参数扰动（每次只动一个参数，不做组合寻优）；训练期调参、验证期对照，
  中间留一个自然年作隔离缓冲防泄漏
- **防过拟合三件套**：①验证期退化 >10% 自动否决 ②孤立峰检测（邻域绩效突刺的参数标记脆弱）
  ③OAT 不做多参数组合
- 稀疏容错：某候选集训练窗口无有效样本记 None 跳过，不拖垮整个因子
- 采纳回写：`建议采纳` 的参数回写生产 builder（行末注释标注）。
  先重跑受影响因子的截断检查、回测出图及入库，再用 `filter_factors.py` 刷新精选集。验证指标缺失时不得建议采纳。

## 六、组合构建

`scripts/portfolio_cs.py`：精选截面因子 → N 只等权组合。

- 因子符号/权重仅用训练期已实现的收益估计（IC 定号、|ICIR| 加权）；|IC|<0.003 判噪声剔除
- 合成：调仓信号日截面 rank 标准化（NaN→中性 0）→ 符号对齐 → 加权求和 → 取前 N
- 交易：T+1 开盘、双边千 3、排名缓冲区（跌出前 buffer 名才卖）、最短持有期、一字跌停递延
- 在相同数据和费用假设下比较调仓频率、持仓数量与缓冲区对换手和收益的影响。
- 组合评估需同时报：分窗口（训练/验证）超额、IR、跟踪误差、超额回撤、月胜率、月均换手、费率敏感性

组合只可使用复核仍有效的截面因子，显式指定 ID 也需验证。若使用全期精选或验证期挑选配置，报告需披露，不能将同一段数据当作独立样本外。

## 七、因子数据库

SQLite 单文件 `db/factor.db`（免服务，`PDF2FAC_DB` 环境变量可覆盖路径）。
表结构见 `references/db-schema.md`：factor_meta + 四张分类绩效表 + factor_values。
绩效表幂等（一因子一行，重跑先删旧值），截面因子值 pivot 自动落盘 `results/factor_values/<FID>.pkl`。

## 八、标准工作流

1. 数据接口实现（data_source.py 七函数）+ 预热缓存
2. PDF 入库 `factor_gen/<书名>/pdf/` 并文本化
3. 提炼子代理产因子卡 + AI 总结
4. 在 `aggregate_factors.py` 登记书码，核对因子卡和原文。推断型须有至少两处独立证据。按书命令复核通过后自动入库。
5. builder 子代理生成 `scripts/builders/<书码>.py` + 自测（注册数/覆盖率/常识断言/冒烟回测）
6. 按书运行 `run_book.py` 或用 `factor_engine.py --save`，先逐项截断复算，全部通过后逐因子落盘。核对本批 deep.csv、run.json、每个因子的 PNG 和截面值。
7. `filter_factors.py` 精选导出
8. （可选，人工确认）`refine_factor.py` 精修 → 采纳回写 → 回到 6 重跑受影响因子
9. `portfolio_cs.py` 组合构建与评估
10. 底稿留痕：净值/因子值/网格结果全部落盘 results/ 下，改图改表读缓存，改动公式、参数、数据和依赖时重新核验
