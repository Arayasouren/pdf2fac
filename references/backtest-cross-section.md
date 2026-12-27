# 截面选股因子回测指南

## 回测逻辑

截面因子：每期在全部/子集股票上计算因子值，按因子值分组，考察分组收益差异。

## 核心指标

| 指标 | 含义 | 优秀标准 |
|------|------|----------|
| IC_mean | Rank IC均值 | \|IC\| > 0.03 |
| ICIR | IC/IC_std | \|ICIR\| > 0.5 |
| 覆盖率 | 有因子值的股票占比 | > 80% |
| 单调性 | 分组收益是否单调 | > 0.8 |
| 多空收益 | G5-G1(或G1-G5)年化 | > 10% |

## 数据加载

用项目数据层 `scripts/data_loader.py`（由使用者在 data_source.py 中接入数据源）：

```python
import sys
import pandas as pd
sys.path.insert(0, 'scripts')
from data_loader import load_stock_market

# 全A日行情, 按月分块拉取 + pickle 缓存 (首次慢, 之后秒回)
# 列: date/stock_id/open/high/low/close/volume/amt/pct_chg/
#     adj_close/max_updown_close/trade_status
sm = load_stock_market('2010-01-01', '2024-12-31')
sm = sm[sm['trade_status'] == 1]          # 剔除停牌/指数行
ret = sm.pivot_table(index='date', columns='stock_id', values='pct_chg')
```

如需限定指数成分股，先由使用者接入按历史生效日期提供的成分名单，再按信号日匹配。
交易日取日行情的有效日期，并核对实际市场日历。发布版未内置成分股数据库。

## IC分析框架

```python
from scipy import stats

def calc_ic_series(factor_df, return_df, method='rank'):
    """
    factor_df: DataFrame, index=date, columns=stock_id, values=factor_value
    return_df: DataFrame, index=date, columns=stock_id, values=next_period_return
    method: 'rank' for Rank IC (Spearman), 'normal' for Pearson IC

    Returns: (IC序列, 覆盖率序列)
    """
    common_dates = factor_df.index.intersection(return_df.index)
    ic_series = {}
    coverage = {}

    for dt in common_dates:
        f = factor_df.loc[dt].dropna()
        r = return_df.loc[dt].dropna()
        common = f.index.intersection(r.index)

        if len(common) < 30:
            continue

        coverage[dt] = len(common) / len(r)

        if method == 'rank':
            ic, _ = stats.spearmanr(f[common], r[common])
        else:
            ic, _ = stats.pearsonr(f[common], r[common])

        ic_series[dt] = ic

    return pd.Series(ic_series), pd.Series(coverage)

def calc_group_returns(factor_df, return_df, n_groups=5):
    """按因子值分组, 计算各组平均收益"""
    common_dates = factor_df.index.intersection(return_df.index)
    group_rets = {g: [] for g in range(1, n_groups+1)}

    for dt in common_dates:
        f = factor_df.loc[dt].dropna()
        r = return_df.loc[dt].dropna()
        common = f.index.intersection(r.index)

        if len(common) < n_groups * 10:
            continue

        f_common = f[common]
        r_common = r[common]

        # 等频分组
        labels = pd.qcut(f_common.rank(method='first'), n_groups, labels=range(1, n_groups+1))

        for g in range(1, n_groups+1):
            mask = labels == g
            group_rets[g].append(r_common[mask].mean())

    return {g: pd.Series(rets) for g, rets in group_rets.items()}
```

## 调仓频率说明

- **日频因子**: 每日计算IC, 用次日收益率
- **周频因子**: 每周五计算, 用下周收益率
- **月频因子**: 每月末计算, 用下月收益率

频率在因子提炼时根据因子特性标记，回测时对齐。
个股日行情接口中的 `pct_chg` 是**百分比**（1.5 = 1.5%），计算累计收益时除以 100。

## 输出

每个截面因子 × 每个选股域 = 一行绩效记录，存入 `factor_cs_perf` 表。
字段名与表列对齐（factor_id/universe/frequency/ic_mean/.../monotonicity），
便于 `save_to_db.py` 直接导入。正式回测见 [统一入口](../scripts/run_book.py)。
