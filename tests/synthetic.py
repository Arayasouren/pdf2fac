"""Deterministic offline fixture. Installed only in a temporary test directory."""
import numpy as np
import pandas as pd

STOCKS = [f'S{i:02d}' for i in range(60)]


def panel(start, end):
    return pd.MultiIndex.from_product([pd.bdate_range(start, end), STOCKS],
                                      names=['date', 'stock_id']).to_frame(index=False)


def fetch_stock_market(start, end):
    x = panel(start, end)
    d = (x.date - pd.Timestamp('2000-01-01')).dt.days
    i = np.arange(len(x)) % len(STOCKS)
    c = 30 + np.sin(d/7 + i) + np.cos(d/20 + i/10)
    return x.assign(open=c + .05, close=c, high=c + .1, low=c - .1,
                    trade_status=1, adj_close=c, volume=100, amt=1000,
                    max_updown_close=0, pct_chg=np.sin(d+i))


def fetch_indices(start, end):
    dates = pd.bdate_range(start, end)
    out = {}
    for i, name in enumerate(('HS300','ZZ500','ZZ1000','ZZ2000','ZZ800','WAllA')):
        close = 100 + np.cos(np.arange(len(dates))/10+i)
        out[name] = pd.DataFrame(dict(date=dates, open=close+.1, close=close,
                                      high=close+.2, low=close-.2, volume=20, amount=50))
    return out


def fetch_industry_index(start, end, level=1):
    return fetch_indices(start, end)


def fetch_stock_industry():
    return pd.Series('HS300', index=STOCKS)


def fetch_stock_equity(start, end):
    return panel(start, end).assign(float_share_cap=100, tot_share_cap=110)


def fetch_stock_ttm(start, end):
    x = panel(start, end)
    return x.assign(ann_date=x.date, roe_ttm=0.05)


def fetch_st_status(start, end):
    return pd.DataFrame(dict(date=pd.bdate_range(start, end), stock_id='S59', is_ST=1))
