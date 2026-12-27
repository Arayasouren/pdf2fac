"""Receipts for the audited batch. Designed to detect stale inputs and mixed runs."""
from functools import lru_cache
from pathlib import Path
import csv
import hashlib
import json

import minute
from lookahead_check import check_matrix

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for part in iter(lambda: f.read(1024 * 1024), b''):
            h.update(part)
    return h.hexdigest()


def signature(paths):
    files = {name: digest(ROOT / name) for name in sorted(set(paths))}
    return dict(files=files, minute=minute.enabled())


def inputs(builder_file, card_file):
    names = ['scripts/' + name + '.py' for name in (
        'factor_engine', 'data_loader', 'data_source', 'minute', 'lookahead_check',
        'run_book', 'audit_dates', 'aggregate_factors', 'verification')]
    names.append('scripts/builders/' + builder_file + '.py')
    if card_file:
        names.append(str(card_file.relative_to(ROOT).as_posix()))
    return signature(names)


def artifacts(fid, kind):
    out = ROOT / 'results'
    result = {'png': digest(out / 'charts' / (fid + '.png'))}
    if kind == 'cross_section':
        result['values'] = digest(out / 'factor_values' / (fid + '.pkl'))
    return result


def record_hash(record):
    data = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def verified_results(records, *, wanted=None):
    """Use the same check for explicit IDs and automatic selection."""
    @lru_cache(None)
    def audit(run):
        directory = ROOT / 'results' / 'verified' / run
        manifest = json.loads((directory / 'run.json').read_text(encoding='utf8'))
        if manifest['status'] != 'complete':
            raise ValueError('此批次未完成')
        with (directory / 'deep.csv').open(encoding='utf-8-sig', newline='') as fh:
            rows = list(csv.DictReader(fh))
        check_matrix(rows, manifest['selected'], manifest['cuts'])
        if digest(directory / 'deep.csv') != manifest['audit_hash']:
            raise ValueError('截断记录已变化')
        return manifest

    accepted = []
    for r in records:
        fid = r['factor_id']
        if wanted is not None and fid not in wanted:
            continue
        try:
            manifest = audit(r['run'])
            if manifest['results'][fid] != record_hash(r):
                raise ValueError('绩效与通过的批次不符')
            code = manifest['inputs'][fid]
            if code != signature(code['files']):
                raise ValueError('代码、卡片或分钟开关已变化')
            if manifest['artifacts'][fid] != artifacts(fid, r['type']):
                raise ValueError('回测图或因子值已变化')
        except (OSError, KeyError, ValueError, TypeError) as exc:
            print(f'[跳过] {fid} 无有效复核记录，请重跑回测 ({exc})')
            continue
        accepted.append(r)
    if wanted is not None and set(wanted) != {r['factor_id'] for r in accepted}:
        raise ValueError('指定因子缺少当前有效的完整复核记录')
    if not accepted:
        raise ValueError('没有通过核验的因子，请先运行回测')
    return accepted
