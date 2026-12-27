"""Optional intraday data, reduced to one value per stock per day."""
import os

import pandas as pd

FIELDS = 'datetime stock_id open high low close volume amount'.split()


def enabled():
    return os.environ.get('PDF2FAC_MINUTE', '0') == '1'


def feature(calendar, columns, reduce_day):
    """reduce_day 接收当天的全部分钟线，返回以 stock_id 为索引的 Series。"""
    if not enabled():
        raise NotImplementedError('分钟功能默认关闭，完成数据接入后设置 PDF2FAC_MINUTE=1')
    import data_source
    rows = {}
    for day in calendar:
        frame = data_source.fetch_minute_day(str(day.date()))
        if not isinstance(frame, pd.DataFrame) or not set(FIELDS).issubset(frame.columns):
            raise ValueError(f'{day.date()} 分钟数据缺字段，要求 {FIELDS}')
        if frame.empty:
            continue
        bars = frame[FIELDS].copy()
        stamp = bars['datetime'] = pd.to_datetime(bars['datetime'])
        if (stamp.dt.tz is not None or not stamp.dt.normalize().eq(day).all()
                or bars['stock_id'].isna().any() or bars.duplicated(['datetime','stock_id']).any()):
            raise ValueError(f'{day.date()} 分钟数据跨日、缺代码或有重复')
        values = reduce_day(bars.sort_values(['stock_id', 'datetime']))
        if not isinstance(values, pd.Series) or not values.index.is_unique:
            raise ValueError('分钟聚合结果须为股票代码唯一的 Series')
        rows[day] = values.astype(float)
    if not rows:
        raise ValueError('当前区间无分钟数据')
    return pd.DataFrame.from_dict(rows, orient='index').reindex(index=calendar, columns=columns)
