# Pdf2Fac：投资书籍 → 可检验 Alpha 因子的蒸馏 Skill

<picture>
  <source media="(max-width: 700px)" srcset="./assets/pipeline-light-compact.png">
  <img src="./assets/pipeline-light.png" alt="Pdf2Fac 2.0 因子蒸馏流程，读取 PDF、提炼因子、编写代码、截断重算、回测与精选、精修与组合。">
</picture>

[全流程概览](#全流程概览) · [使用技能](SKILL.md) · [Windows 和 macOS 安装](references/portable.md) · [截断复核](references/verification.md)

Pdf2Fac 从投资书籍、信件和研报中提炼因子。正式回测前，系统默认选取 6 个历史交易日，其中 2 个在月中。每次只用截至当天可见的数据重算信号，与全期计算的结果核对。整批通过后，系统才会回测并逐个因子出图。

## 全流程概览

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

## 特性

- **文本层**：macOS Vision、跨平台 RapidOCR 和文字层直接提取，支持按页续跑
- **提炼层**：每书一个大模型子代理，六字段硬格式因子卡，原文依据强制、推断需证据链
- **回测层**：择时/截面/轮动/筛选四类内核，按类型处理成交、样本与费用。单边默认 0.15%。
- **精选/精修**：类型化阈值 + 人工并集；OAT 参数扰动 + 训练/验证分样本 + 孤立峰检测
- **组合层**：多因子复合 + 回避增强、排名缓冲区、最短持有期、风险平价配置

## 快速开始

按 [安装说明](references/portable.md) 准备并激活虚拟环境。合成测试无需接入行情。

```bash
python -m unittest discover -s tests -v
```

把 PDF 放进原文目录，将示例中的「新书」换成实际书名。扫描版使用自动识别，有可靠文字层时可将 `--engine auto` 换成 `--text-only`。

```bash
python scripts/ocr_pdf.py "factor_gen/新书/pdf/新书.pdf" --out "factor_gen/新书/ocr" --engine auto
```

实际回测前，由本地 agent 实现 [7 个基础数据接口](scripts/data_source.py)。可选的分钟接口默认关闭。

按 [提炼模板](references/extraction-prompt.md) 写卡，在 [登记脚本](scripts/aggregate_factors.py) 的 `BOOK_CODES` 中登记书码，参照 [因子示例](scripts/builders/example.py) 编写代码。以下用 NEW 代表示例书码。数据截止日和复核日期须符合实际覆盖范围。

```bash
python scripts/run_book.py --book NEW --check-only
python scripts/run_book.py --book NEW
python scripts/filter_factors.py
python scripts/refine_factor.py --list
```

旧的 aggregate_factors.py、factor_engine.py、filter_factors.py 和 portfolio_cs.py 入口保留。回测先截断重算，精选和组合核对当前有效的记录。旧回测缺少记录时请先复测。项目不捆绑行情、账户、模型密钥或已提炼的研报。

## 目录结构

```text
scripts/            文本化、回测、精选、精修和组合脚本
scripts/builders/   每本书的因子代码
references/         提炼提示词、数据接入和各环节说明
tests/              合成数据和自动化测试
factor_gen/         按书存放原文、OCR 文本、总结和因子卡
data_cache/         数据缓存
db/                 SQLite 因子库
results/            截断记录、绩效、逐因子图、截面值、精选和组合报告
refine/             精修计划、逐因子报告和汇总
```

## 许可与声明

仅供研究参考，不构成投资建议。回测绩效含口径假设，不代表未来收益。
