from pathlib import Path
import os
import sys
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import data_source
import factor_engine as fe
import lookahead_check as audit
import minute
import refine_factor


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.dates = pd.bdate_range('2025-04-14', periods=6, name='date')
        self.f = pd.DataFrame({'A': np.arange(1.,7)}, index=self.dates)
        self.ctx = {'ret':self.f, 'piv':{'close':self.f}, 'sm':self.f.reset_index()}

    def test_minute_disabled(self):
        with patch.dict(os.environ, {'PDF2FAC_MINUTE':'0'}), patch.object(data_source,'fetch_minute_day') as get:
            fe._attach_ttm(self.ctx)
            with self.assertRaises(NotImplementedError):
                self.ctx['minute'](lambda df: df.close)
            get.assert_not_called()

    def test_minute_required(self):
        with patch.dict(os.environ, {'PDF2FAC_MINUTE':'1'}), patch.object(
                data_source,'fetch_minute_day',side_effect=NotImplementedError('未接入')):
            with self.assertRaises(NotImplementedError):
                minute.feature(self.dates, self.f.columns, lambda d: d.close)

    def test_minute_uses_only_cut_days(self):
        def provider(day):
            return pd.DataFrame([[day+' 10:00','A',1,1,1,1,1,1]], columns=minute.FIELDS)
        with patch.dict(os.environ, {'PDF2FAC_MINUTE':'1'}), patch.object(
                data_source,'fetch_minute_day',side_effect=provider) as fetch:
            ctx = audit.slice_ctx(self.ctx, '2025-04-16')
            result = ctx['minute'](lambda d:d.groupby('stock_id').close.last())
            self.assertEqual(fetch.call_count,3)
            self.assertEqual(result['A'].sum(),3)
            self.assertEqual(len(ctx['sm']),3)
            fetch.side_effect=lambda day: provider('2025-04-21')
            with self.assertRaises(ValueError):
                ctx['minute'](lambda d:d.groupby('stock_id').close.last())

    def test_evidence(self):
        from aggregate_factors import evidence_count
        for evidence, count in [('第2页和第2页',1),('第2页和第3页',2),('A；A',1),('A；B',2)]:
            self.assertEqual(evidence_count(dict(original_text=evidence)),count)

    def test_new_stocks(self):
        prices = pd.DataFrame({'A':np.ones(123),'B':[np.nan]*2+[1.]*121,'C':np.nan})
        prices.loc[35:45,'B']=np.nan
        mask = fe.new_stock_mask(prices)
        self.assertTrue(mask.loc[119,'A'])
        self.assertFalse(mask.loc[120,'A'])
        self.assertTrue(mask.loc[121,'B'])
        self.assertFalse(mask.loc[122,'B'])
        self.assertTrue(mask['C'].all())

    def test_two_mid_months(self):
        d = pd.bdate_range('2010-01-01','2026-01-01')
        dates = audit.cut_dates(d, d[0], d[-1])
        self.assertEqual(len(dates),6)
        self.assertIn('2025-04-16',dates)
        self.assertIn('2019-07-17',dates)
        with self.assertRaises(ValueError):
            audit.cut_dates(d,d[0],d[-1],['2025-04-16','2025-04-19'])
        with self.assertRaises(ValueError):
            audit.cut_dates(d,d[0],d[-1],['2025-04-16']*2)

    def test_lazy_announcements(self):
        raw = pd.DataFrame(dict(ann_date=self.dates, stock_id='A', roe_ttm=range(6)))
        with patch('data_loader.load_stock_ttm',return_value=raw):
            ctx = audit.slice_ctx(self.ctx, self.dates[2])
            v = ctx['get_ttm']('roe_ttm')
            self.assertEqual(v.iloc[-1,0],2)
            self.assertEqual(len(ctx['_ttm_raw']),3)

    def test_error_cases(self):
        for f in [self.f.iloc[:0],self.f*np.inf,self.f*np.nan,pd.concat([self.f]*2)]:
            with self.assertRaises(ValueError):
                audit._cmp_full(f,f,self.dates[2])
        with self.assertRaises(ValueError):
            audit.check_matrix([],['D'],['2025-04-16'])
        for x, status in [(lambda c:c['ret'].shift(-1),'cut_row'),
                          (lambda c:c['ret'] - c['ret'].mean(),'FAIL'),
                          (lambda c:c['ret'].rolling(2).mean(),'pass')]:
            fn = lambda ctx: dict(type='cross_section',factor=x(ctx))
            row, = audit.check_builder('D',fn,self.ctx,fn(self.ctx),['2025-04-16'])
            self.assertEqual(row['status'],status)

    def test_signal_order(self):
        a = pd.DataFrame(dict(date=self.dates[0],stock_id=['A','B']))
        for b in (a.iloc[::-1],pd.concat([a,a.iloc[:1]])):
            self.assertGreater(audit._cmp_full(a,b,self.dates[2])['cells_bad'],0)

    def test_refine_window(self):
        saved = fe.BT_START, fe.BT_END
        with patch.object(refine_factor,'_evaluate',side_effect=lambda spec,ctx:len(ctx['ret'])):
            self.assertEqual(refine_factor.eval_spec({},self.ctx,'2025-04-14','2025-04-16'),3)
        self.assertEqual((fe.BT_START,fe.BT_END),saved)
