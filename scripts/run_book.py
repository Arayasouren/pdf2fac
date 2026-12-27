"""Run one book, or serve the legacy factor_engine CLI through the same audit."""
import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import re

from PIL import Image

import aggregate_factors as cards
import factor_engine as fe
import init_db
import lookahead_check as audit
import verification as receipts

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ('factor_id', 'cut', 'kind', 'status', 'rows', 'rows_bad', 'cells_bad',
          'nan_bad', 'max_abs', 'max_rel', 'first', 'error')


def select(registry, book, only):
    if len(set(cards.BOOK_CODES.values())) != len(cards.BOOK_CODES):
        raise ValueError('书码重复')
    wanted = set(only.split(',')) if only is not None else None
    ids = {fid for fid in registry if not book or fid.startswith(book + '-')}
    if wanted is not None:
        if wanted - ids:
            raise ValueError(f'未注册或不属于指定书的 ID {wanted - ids}')
        ids = wanted
    metadata = {}
    for title, code in cards.BOOK_CODES.items():
        if book and code != book:
            continue
        path = ROOT / 'factor_gen' / title / 'alpha' / '因子列表.md'
        if not path.exists():
            if book:
                raise ValueError(f'找不到因子卡 {path}')
            continue
        entries = cards.parse_alpha_file(path)
        by_id = {code + '-' + e['local_id'].upper(): e for e in entries}
        if len(entries) != len(by_id) or len(entries) != len(re.findall(
                r'^###\s+', path.read_text(encoding='utf8'), re.M)):
            raise ValueError(f'{title} 因子卡有重复或无法识别的标题')
        scope = {fid for fid in ids if fid.startswith(code + '-')}
        if (wanted is None and scope != by_id.keys()) or scope - by_id.keys():
            raise ValueError(f'{title} 卡片与注册清单不符 {scope ^ by_id.keys()}')
        for fid in scope:
            e = by_id[fid]
            if not all(e.get(k) for k in ('definition', 'construction', 'factor_type',
                                          'frequency', 'original_text', 'data_requirement')):
                raise ValueError(f'{fid} 卡片字段不完整')
            if e['frequency'] not in cards.VALID_FREQ or e['factor_type'] not in cards.VALID_TYPES:
                raise ValueError(f'{fid} 类型或频率不符合规范')
            if e.get('_source_type', '').strip().startswith('推断'):
                if not e.get('_infer_logic') or cards.evidence_count(e) < 2:
                    raise ValueError(f'{fid} 缺推断逻辑或原文证据不足两处')
            metadata[fid] = (path, e)
    if not ids or any(not re.fullmatch(r'[\w.-]+', fid) for fid in ids):
        raise ValueError('因子清单为空或 ID 无效')
    return sorted(ids), metadata


def execute(args, registry):
    ids, metadata = select(registry, args.book, args.only)
    if (fe.BT_START, fe.BT_END) != (args.start, args.end):
        fe._ctx_cache = None
    fe.BT_START, fe.BT_END = args.start, args.end
    ctx = fe.get_ctx()
    cuts = audit.cut_dates(ctx['ret'].index, args.start, args.end,
                           None if args.cuts is None else args.cuts.split(','))
    run = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    dest = ROOT / 'results' / 'verified' / run
    dest.mkdir(parents=True)
    print(f'本次核验 {dest}', flush=True)
    scope = [k for k in registry if not args.book or k.startswith(args.book + '-')]
    report = dict(status='pending', selected=ids, excluded=sorted(set(scope)-set(ids)),
                  cuts=cuts, start=args.start, end=args.end, book=args.book,
                  inputs={}, artifacts={}, results={}, failed={})

    def save():
        tmp = dest / 'run.tmp'
        tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf8')
        tmp.replace(dest / 'run.json')

    save()
    rows = []
    results = []
    try:
        # Preflight every factor. A failed batch cannot enter the backtest loop.
        with (dest / 'deep.csv').open('w', encoding='utf-8-sig', newline='') as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            writer.writeheader()
            for fid in ids:
                builder, src = registry[fid]
                path, card = metadata.get(fid, (None, None))
                report['inputs'][fid] = receipts.inputs(src, path)
                try:
                    spec = builder(ctx)
                    if card:
                        default = 'monthly' if spec['type'] == 'cross_section' else 'daily'
                        if (spec['type'], spec.get('freq', default)) != cards.normalize(card):
                            raise ValueError('因子卡与实现类型或频率不符')
                    part = list(audit.check_builder(fid, builder, ctx, spec, cuts))
                    report.setdefault('signals', {})[fid] = audit.signal_hash(spec)
                    del spec
                except Exception as ex:
                    part = [dict(factor_id=fid, cut=c, status='error', error=str(ex)) for c in cuts]
                writer.writerows(part)
                fh.flush()
                rows.extend(part)
                if any(r['status'] != 'pass' for r in part):
                    report['failed'][fid] = [r for r in part if r['status'] != 'pass'][0].get(
                        'error', '截断前信号不一致')
                print(fid, ','.join(r['status'] for r in part), flush=True)
        report['audit_hash'] = receipts.digest(dest / 'deep.csv')
        audit.check_matrix(rows, ids, cuts)
        if args.check_only:
            report['status'] = 'checked'
            return dest

        if args.save:
            init_db.main()
            if metadata:
                cards.main(only=set(metadata))
            # The legacy demo has two bundled builders and no external book.
            from save_to_db import save_factor_meta
            for fid, (title, kind, freq) in {
                'DEMO-F01': ('市场温度', 'timing', 'daily'),
                'DEMO-F02': ('20 日反转', 'cross_section', 'monthly'),
            }.items():
                if fid in ids and fid not in metadata and registry[fid][1] == 'example':
                    save_factor_meta(dict(factor_id=fid, factor_name=title, factor_type=kind,
                                          source_book='示例书籍', frequency=freq, definition=title,
                                          construction='见 scripts/builders/example.py'))
        names = fe.get_factor_names()
        if args.save and set(ids) - names.keys():
            raise ValueError(f'请先登记元数据 {set(ids) - names.keys()}')
        for fid in ids:
            builder, src = registry[fid]
            try:
                spec = builder(ctx)
                if (receipts.inputs(src, metadata.get(fid, (None,))[0]) != report['inputs'][fid]
                        or audit.signal_hash(spec) != report['signals'][fid]):
                    raise ValueError('复核后代码、卡片或信号变化')
                r = fe._run_verified(fid, spec, ctx, names, save_db=args.save)
                del spec
                with Image.open(r['chart']) as im:
                    im.verify()
                report['artifacts'][fid] = receipts.artifacts(fid, r['type'])
                r.update(run=run, start=args.start, end=args.end)
                report['results'][fid] = receipts.record_hash(r)
                results.append(r)
                fe.merge_perf([r], [])
                print(f"{fid} {r['type']} {r['chart']}", flush=True)
            except Exception as exc:
                report['failed'][fid] = str(exc)
                raise
        report['status'] = 'complete'
        save()
        if args.book and args.save:
            from filter_factors import export
            picked = export(results, dest)
            report['picked'] = [r['factor_id'] for r in picked]
        return dest
    except Exception as exc:
        report.update(status='failed', error=str(exc))
        if report['failed'] and not args.check_only:
            fe.merge_perf([], [dict(factor_id=fid, reason=why) for fid, why in report['failed'].items()])
        raise
    finally:
        save()


def main(engine_cli=False):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--book', required=not engine_cli, choices=sorted(cards.BOOK_CODES.values()))
    ap.add_argument('--only', help='逗号分隔的完整 ID')
    ap.add_argument('--start', default=fe.BT_START)
    ap.add_argument('--end', default=fe.BT_END)
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--save', action='store_true', default=not engine_cli)
    ap.add_argument('--check-only', action='store_true', help='只记录截断结果，不写绩效或精选')
    ap.add_argument('--cuts', help='逗号分隔的交易日，默认六日')
    args = ap.parse_args()
    for value in [args.start, args.end, *(args.cuts.split(',') if args.cuts else [])]:
        try:
            if datetime.strptime(value, '%Y-%m-%d').date().isoformat() != value:
                raise ValueError
        except ValueError:
            ap.error(f'请用 YYYY-MM-DD 格式填写日期 {value!r}')
    registry = fe.load_builders()
    if args.list:
        for fid, (_, src) in sorted(registry.items()):
            print(f'{fid} <- {src}.py')
        return
    try:
        execute(args, registry)
    except Exception as exc:
        raise SystemExit(f'未完成：{exc}') from exc


if __name__ == '__main__':
    main()
