"""Run a builder again on each historical prefix. No model or static scanner required."""
from itertools import product
import numpy as np
import pandas as pd

from audit_dates import DEFAULT_CUTS


def cut_dates(calendar, start, end, requested=None):
    days = calendar[(calendar >= pd.Timestamp(start)) & (calendar <= pd.Timestamp(end))]
    cuts = [pd.Timestamp(c) for c in (DEFAULT_CUTS if requested is None else requested)]
    if (len(set(cuts)) != len(cuts) or len(cuts) < 2
            or not any(8 <= c.day <= 22 for c in cuts)):
        raise ValueError('至少两个不同交易日，须含月中交易日（8 至 22 日）')
    for c in cuts:
        if c not in days or c >= days.max():
            raise ValueError(f'{c} 不在有效交易区间或无后续行情，请用 --cuts 指定覆盖范围内的日期')
    return [c.date().isoformat() for c in cuts]


def slice_ctx(full, cut):
    """Rebind lazy loaders and discard every derived cache from the full run."""
    import factor_engine as fe
    c = pd.Timestamp(cut)

    def prefix(v):
        if isinstance(v, dict):
            return {k: prefix(x) for k, x in v.items()}
        if isinstance(v, (pd.Series, pd.DataFrame)) and isinstance(v.index, pd.DatetimeIndex):
            return v.loc[:c]
        return v

    ctx = {k: prefix(v) for k, v in full.items()
           if not k.startswith(('_', 'get_')) and k not in ('minute', 'sm')}
    sm = full.get('sm')
    ctx['sm'] = None if sm is None else sm.loc[sm.date <= c]
    if '_ttm_raw' in full:
        raw = full['_ttm_raw']
        ctx['_ttm_raw'] = raw.loc[raw.ann_date <= c]
    ctx['_cutoff'] = c
    fe._attach_ttm(ctx)
    return ctx


def _normalize(spec):
    t = spec['type']
    if t in ('cross_section', 'rotation'):
        obj = spec['factor']
    elif t == 'timing':
        obj = spec.get('position') if spec.get('position') is not None else spec.get('signal')
        if isinstance(obj, pd.Series):
            obj = obj.to_frame('v')
    elif t == 'screening':
        obj = spec['signals']
    else:
        raise ValueError(t)
    return t, obj


def _cmp_full(a, b, c):
    """全样本输出 a 与截断输出 b 在截断日及以前逐格比较 (绝对容差 1e-8，相对容差 1e-5)。返回 dict。"""
    if {'date', 'stock_id'} <= set(a.columns):
        # 截取前 N 只时同日顺序会影响持仓，不能只比较集合。
        def signals(frame):
            dates = pd.to_datetime(frame['date'], errors='raise')
            if dates.isna().any() or frame['stock_id'].isna().any():
                raise ValueError('信号日期或股票缺失')
            pairs = pd.DataFrame({'date': dates, 'id': frame['stock_id'].astype(str)})
            return pairs.loc[dates <= c].groupby('date')['id'].agg(tuple).to_dict()
        sa, sb = signals(a), signals(b)
        days = sa.keys() | sb.keys()
        if not days:
            raise ValueError('截断日前无信号')
        diff = [d for d in days if sa.get(d) != sb.get(d)]
        return {'rows': len(days), 'rows_bad': len(diff), 'cells_bad': len(diff),
                'nan_bad': 0, 'max_abs': np.nan, 'max_rel': np.nan, 'first': min(diff, default=None)}
    for frame in (a, b):
        if not isinstance(frame.index, pd.DatetimeIndex) or not frame.index.is_monotonic_increasing or not frame.index.is_unique or not frame.columns.is_unique:
            raise ValueError('日期须升序且唯一，列不可重复')
    a, b = a.loc[:c], b.loc[:c]
    idx = a.index.union(b.index)
    cols = a.columns.union(b.columns)
    A = a.reindex(index=idx, columns=cols).to_numpy(dtype='float64', na_value=np.nan)
    B = b.reindex(index=idx, columns=cols).to_numpy(dtype='float64', na_value=np.nan)
    na, nb = np.isnan(A), np.isnan(B)
    if np.isinf(A).any() or np.isinf(B).any():
        raise ValueError('存在无穷值')
    if na.all() and nb.all():
        raise ValueError('截断日前无有效值')
    both = ~na & ~nb
    d = np.zeros_like(A)
    d[both] = np.abs(A[both] - B[both])
    rel = np.zeros_like(A)
    rel[both] = d[both] / np.maximum(1e-12, np.abs(A[both]))
    bad = (na != nb) | (both & (d > 1e-8 + 1e-5 * np.abs(A)))
    rb = np.where(bad.any(axis=1))[0]
    return {'rows': len(idx), 'rows_bad': len(rb), 'cells_bad': int(bad.sum()), 'nan_bad': int((na != nb).sum()),
            'max_abs': float(d.max()) if both.any() else np.nan, 'max_rel': float(rel.max()) if both.any() else np.nan,
            'first': idx[rb[0]] if len(rb) else None}

def check_builder(fid, builder, full, base, cuts):
    kind, reference = _normalize(base)
    fields = ('type', 'freq', 'direction', 'bench', 'long_thresh', 'short_thresh',
              'top_n', 'bottom_n', 'min_common', 'min_stocks', 'hold_days',
              'max_stocks', 'exit_mode', 'exit_defer')
    for date in cuts:
        row = dict(factor_id=fid, cut=date, kind=kind, status='error')
        c = pd.Timestamp(date)
        try:
            short = builder(slice_ctx(full, c))
            changed = [k for k in fields if base.get(k) != short.get(k)]
            if (base.get('position') is None) != (short.get('position') is None):
                changed.append('position')
            if changed:
                raise ValueError(f'截断后参数变化 {changed}')
            _, candidate = _normalize(short)
            row.update(_cmp_full(reference, candidate, c))
            if not row['cells_bad']:
                row['status'] = 'pass'
            elif row['rows_bad'] == 1 and row['first'] == c:
                row['status'] = 'cut_row'
            else:
                row['status'] = 'FAIL'
        except Exception as exc:
            row['error'] = f'{type(exc).__name__}: {exc}'
        yield row


def check_matrix(rows, ids, cuts):
    expected = set(product(ids, cuts))
    actual = {(r['factor_id'], r['cut']) for r in rows}
    if not expected or actual != expected or len(rows) != len(expected):
        raise ValueError('截断记录缺失、重复或多余')
    bad = [r for r in rows if r['status'] != 'pass' or int(r['cells_bad']) != 0]
    if bad:
        r = bad[0]
        raise ValueError(f"{r['factor_id']} {r['cut']} {r['status']} {r.get('error', '')}，详见 deep.csv")



def signal_hash(spec):
    """Bind the actual backtest to the signal and settings checked in preflight."""
    import hashlib
    import json
    _, frame = _normalize(spec)
    options = {k: v for k, v in spec.items() if k not in ('factor','position','signal','signals')}
    h = hashlib.sha256(json.dumps(options, sort_keys=True, default=str).encode())
    h.update(pd.util.hash_pandas_object(frame.columns).values.tobytes())
    h.update(pd.util.hash_pandas_object(frame, index=True).values.tobytes())
    return h.hexdigest()
