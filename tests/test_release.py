from contextlib import closing
import csv
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

BUILDERS = """
@register('DEMO-F03')
def mini(ctx):
    return dict(type='cross_section', freq='daily', factor=ctx['piv']['close'].iloc[:, :5])

@register('DEMO-F04')
def rotation(ctx):
    return dict(type='rotation', top_n=2, bottom_n=2, factor=ctx['citic_close'])

@register('DEMO-F05')
def screen(ctx):
    days = ctx['ret'].index[::5]
    return dict(type='screening', signals=pd.DataFrame(dict(date=days, stock_id='S01')))
"""


class Release(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'中文 路径'
        self.scripts = self.root/'scripts'
        shutil.copytree(ROOT/'scripts', self.scripts, ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(ROOT/'tests/synthetic.py', self.scripts/'data_source.py')
        self.builder = self.scripts/'builders/example.py'
        with self.builder.open('a', encoding='utf8') as f:
            f.write(BUILDERS)
        path = self.root/'factor_gen/示例书籍/alpha/因子列表.md'
        path.parent.mkdir(parents=True)
        kinds = ['timing','cross_section','cross_section','rotation','screening']
        text = ['# 合成样本']
        for i, kind in enumerate(kinds, start=1):
            text.append(f"""### F{i:02}. 测试
- **类型**: {kind}
- **频率**: {'monthly' if i==2 else 'daily'}
- **定义**: 测试
- **数据需求**: close
- **构建**: 合成数据
- **原文依据**: 测试样本""")
        path.write_text('\n'.join(text), encoding='utf8')
        self.output = self.root/'results'
        self.env = dict(os.environ, PYTHONUTF8='1', PDF2FAC_MINUTE='0',
                        PDF2FAC_DB=str(self.root/'db/test.db'))

    def cli(self, name, *args, ok=True):
        p = subprocess.run([sys.executable, str(self.scripts/(name+'.py')), *args],
                           cwd=self.root, env=self.env, capture_output=True, encoding='utf8')
        self.assertEqual(p.returncode == 0, ok, p.stdout[-1600:]+p.stderr[-2200:])
        return p.stdout+p.stderr

    def test_all_types_and_guards(self):
        self.cli('run_book', '--book','DEMO','--start','2022-01-01','--end','2025-12-31',
                 '--cuts','2023-07-12,2024-05-31,2025-04-16')
        perf = json.loads((self.output/'chart_perf.json').read_text(encoding='utf8'))
        rows = {r['factor_id']:r for r in perf['results']}
        self.assertEqual(len(list((self.output/'charts').glob('*.png'))),5)
        self.assertEqual(rows['DEMO-F03']['type'],'screening')
        self.assertEqual(rows['DEMO-F03']['pool_median'],5)
        self.assertEqual(rows['DEMO-F02']['type'],'cross_section')
        with closing(sqlite3.connect(self.env['PDF2FAC_DB'])) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM factor_meta WHERE status='backtested'").fetchone()[0],5)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM factor_screening_perf").fetchone()[0],2)
        self.cli('filter_factors')
        self.cli('portfolio_cs','--factors','DEMO-F03',ok=False)
        self.cli('portfolio_cs','--factors','DEMO-F02')
        with self.builder.open('a',encoding='utf8') as f:
            f.write('\n# changed\n')
        self.cli('filter_factors',ok=False)
        self.cli('portfolio_cs','--factors','DEMO-F02',ok=False)

    def test_refine_confirmation(self):
        self.cli('factor_engine','--only','DEMO-F02','--end','2025-12-31')
        self.cli('filter_factors')
        self.assertFalse(Path(self.env['PDF2FAC_DB']).exists())
        build = self.scripts/'builders/refined/DEMO-F02.py'
        build.parent.mkdir(exist_ok=True)
        build.write_text("""def build(ctx, params=None):
    factor = -ctx['piv']['adj_close'].pct_change((params or {}).get('days',20))
    return dict(type='cross_section',freq='monthly',factor=factor)
""",encoding='utf8')
        plan = self.root/'refine/plans/DEMO-F02.json'
        plan.parent.mkdir(parents=True)
        plan.write_text(json.dumps(dict(factor_id='DEMO-F02', params=[
            dict(name='days',default=20,candidates=[15,20,25])])),encoding='utf8')
        self.cli('refine_factor','--run','DEMO-F02')
        report = self.root/'refine/reports/DEMO-F02.json'
        self.assertFalse(report.exists())
        self.cli('refine_factor','--run','DEMO-F02','--confirm')
        info = json.loads(report.read_text(encoding='utf8'))
        self.assertEqual(len(info['scan']),3)
        self.assertIsNotNone(info['default']['valid'])
        self.cli('summarize_refine')
        self.assertTrue((self.root/'refine/精修汇总.md').is_file())
        audit, = (self.output/'verified').glob('*/deep.csv')
        audit.unlink()
        self.cli('refine_factor','--run','DEMO-F02','--confirm',ok=False)

    def test_default_dates_and_missing_audit(self):
        self.cli('factor_engine','--only','DEMO-F02','--end','2025-12-31','--save')
        path, = (self.output/'verified').glob('*/deep.csv')
        with path.open(encoding='utf-8-sig') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 6)
        self.assertTrue({'2019-07-17','2025-04-16'} <= {r['cut'] for r in rows})
        path.write_text('\n'.join(path.read_text(encoding='utf8').splitlines()[:-1]),encoding='utf8')
        self.cli('filter_factors',ok=False)
        self.cli('portfolio_cs','--factors','DEMO-F02',ok=False)

    def test_leak_blocks_legacy(self):
        with self.builder.open('a',encoding='utf8') as f:
            f.write("\nBUILDERS['DEMO-F02']=lambda ctx: dict(type='cross_section',factor=ctx['ret'].shift(-1))\n")
        output = self.cli('factor_engine','--only','DEMO-F02','--save','--start','2025-01-01',
                          '--end','2025-12-31','--cuts','2025-04-16,2025-06-30',ok=False)
        self.assertIn('cut_row',output)
        self.assertFalse(list((self.output/'charts').glob('*.png')))
        self.assertFalse(Path(self.env['PDF2FAC_DB']).exists())


    def test_text_and_ocr(self):
        import pymupdf
        source = self.root / '样本.pdf'
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=370, height=120)
            page.insert_text((20,70), 'FACTOR 2025', fontsize=36)
            pdf.save(source)
        out = self.root / '识别'
        self.cli('ocr_pdf',str(source),'--out',str(out),'--text-only')
        self.assertIn('FACTOR 2025',(out/'full.txt').read_text(encoding='utf8'))
        # auto uses RapidOCR on Windows and native Vision on macOS
        self.cli('ocr_pdf',str(source),'--out',str(out),'--engine','auto','--force','--workers','1')
        self.assertIn('2025',(out/'full.txt').read_text(encoding='utf8'))

    def test_check_only(self):
        self.cli('run_book','--book','DEMO','--only','DEMO-F02','--check-only',
                 '--start','2025-01-01','--end','2025-12-31','--cuts','2025-04-16,2025-06-30')
        manifest, = (self.output/'verified').glob('*/run.json')
        self.assertEqual(json.loads(manifest.read_text(encoding='utf8'))['status'],'checked')
        self.assertFalse((self.output/'chart_perf.json').exists())
        self.assertFalse(Path(self.env['PDF2FAC_DB']).exists())
