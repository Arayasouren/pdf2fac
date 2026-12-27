# Windows 与 macOS 安装和数据接入

推荐 Python 3.11–3.13。在项目根目录运行。无需安装任何指定的模型服务或数据库客户端。只做 OCR 时可以单独安装 PyMuPDF 和所需 OCR 依赖。

## Windows PowerShell

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\pdf2fac.ps1 scripts/factor_engine.py --list
.\pdf2fac.ps1 -m unittest discover -s tests -v
```

缺少 3.13 时可替换为本机的 3.11 或 3.12。启动脚本用项目虚拟环境并传递 UTF-8，保留 Python 的退出码。也可直接运行 `.\.venv\Scripts\python.exe -X utf8 scripts/factor_engine.py --list`。

## macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/factor_engine.py --list
python -m unittest discover -s tests -v
```

macOS 默认安装 PyObjC Vision。如需改用 RapidOCR，另执行 `python -m pip install "rapidocr>=3.3,<4" "onnxruntime>=1.18"`。下文以激活环境后的 `python` 为例，Windows 可将其替换为 `.\pdf2fac.ps1`。

## PDF 文本化

```bash
python scripts/ocr_pdf.py "book.pdf" --out "factor_gen/新书/ocr" --text-only
python scripts/ocr_pdf.py "book.pdf" --out "factor_gen/新书/ocr" --engine auto --force
python scripts/ocr_pdf.py "book.pdf" --out "factor_gen/新书/ocr" --engine rapid --workers 2 --threads 2 --start 1 --end 3 --force
```

以上命令按需选用。先核对公式、页码和表格。扫描页优先用 auto，在可用时选 Vision，否则选 RapidOCR。多栏页可试 `--grid 2x2`。切换引擎要换目录或加 `--force`。指定页区间时 full.txt 只合并该区间，交付前对完整页区间再运行一次。测试只用合成材料，真实图书和模型凭据不得放入公开包。

## 七个基础接口

请使用者的本地 agent 按 [data_source.py](../scripts/data_source.py) 的签名、日期和单位实现日行情、指数、行业行情、股票行业、股本、TTM 财务、ST 标记。股票代码统一为字符串，交易日期为本地无时区日期。财务按公告日查询，不能用报告期代替。没有 ST 记录时仍须返回规定表头。代码或数据订正后刷新本地 `data_cache/` 并重新回测。不要加载外部不可信的 pickle。

## 可选分钟接口

第八个接口 `fetch_minute_day(date)` 默认不调用。需要分钟信号时先确认当地有权限的数据源与日期覆盖，再由使用者的本地 agent 实现并验证该接口。确认开关、取数、时间戳和单位都可用后才能提炼为可执行的分钟因子。

1. 输入一个交易日 YYYY-MM-DD，返回当日分钟表。必需列为 datetime、stock_id、open、high、low、close、volume（股）和 amount（元）。无当日数据返回同列空表。
2. 只为需要分钟数据的进程启用。PowerShell 用 `$env:PDF2FAC_MINUTE='1'`，macOS 用 `export PDF2FAC_MINUTE=1`。改回 0 即关闭。日频 builder 不调用分钟接口。
3. 示例在单日内计算成交额合计，返回按股票代码索引的 Series。引擎将结果按交易日和股票对齐，截断重算仅查询当日及以前的分钟线。

```python
@register('NEW-F01')
def intraday(ctx):
    def aggregate(bars):
        return bars.groupby('stock_id')['amount'].sum(min_count=1)
    return dict(type='cross_section', freq='daily', factor=ctx['minute'](aggregate))
```

开关关闭、接口未实现、返回跨日或重复的分钟记录时，依赖分钟数据的因子无法通过。单日空表保留缺失，全期无数据会失败。不会自动用日线近似。开关和实现文件计入本批复核记录，后续筛选时需使用相同配置。
