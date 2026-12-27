#!/usr/bin/env python3
"""
PDF 文本层直取、macOS Vision 或跨平台 RapidOCR。
Usage:
    python3 scripts/ocr_pdf.py <pdf> --out <目录> [--dpi 200]
    python3 scripts/ocr_pdf.py <pdf> --out <目录> --text-only   # 有文字层时直接抽取, 不 OCR

输出:
    <目录>/pages/page_001.txt ...   每页一个文本
    <目录>/full.txt                 按页序合并的全文（带页码分隔）
    <目录>/ocr_stats.json           每页字符数等统计

注意: OCR 模式需 PyMuPDF + pyobjc (macOS); --text-only 仅需 PyMuPDF
     Linux/Windows 无 Vision: --engine rapid 用 RapidOCR (PaddleOCR 模型 + onnxruntime,
     pip install rapidocr onnxruntime), --workers 多进程并行; --engine auto 自动选择。
"""

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import re

import pymupdf as fitz

LANGS = ['zh-Hans', 'en-US']


def _vision_available():
    try:
        import Vision  # noqa: F401
        return True
    except ImportError:
        return False


# ---------- RapidOCR 引擎 (跨平台; 每个 worker 进程各持一个实例) ----------
_RAPID = None
_RAPID_PDF = None


def _rapid_init(pdf_path, dpi, threads, grid=(1, 1)):
    global _RAPID, _RAPID_PDF
    import os
    os.environ.setdefault('OMP_NUM_THREADS', str(threads))
    from rapidocr import RapidOCR
    _RAPID = RapidOCR(params={
        'EngineConfig.onnxruntime.intra_op_num_threads': threads,
        'EngineConfig.onnxruntime.inter_op_num_threads': 1,
        'Global.log_level': 'warning',
    })
    _RAPID_PDF = (fitz.open(str(pdf_path)), dpi, grid)


def _gutters(page, n, axis):
    """按墨迹投影找 n 等分附近 (±20%) 的空白中缝, 返回相对位置列表 (扫描件版心常不居中)。
    axis=0 找竖向中缝 (列切分), axis=1 找横向中缝 (行切分)。"""
    import numpy as np
    if n <= 1:
        return []
    pix = page.get_pixmap(dpi=40, colorspace=fitz.csGRAY)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    prof = (a < 200).sum(axis=axis).astype(float)
    prof = np.convolve(prof, np.ones(3) / 3, mode='same')
    L = len(prof)
    cuts = []
    for k in range(1, n):
        lo, hi = int(L * (k / n - 0.2)), int(L * (k / n + 0.2))
        seg = prof[lo:hi]
        idx = np.flatnonzero(seg <= seg.min() + 0.5)
        # 取最低谷连续段中最长的一段的中点
        runs = np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1)
        best = max(runs, key=len)
        cuts.append((lo + best[len(best) // 2]) / L)
    return cuts


def _runs(mask_1d):
    import numpy as np
    idx = np.flatnonzero(mask_1d)
    if len(idx) == 0:
        return []
    parts = np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1)
    return [(int(p[0]), int(p[-1])) for p in parts]


def _header_cuts(page, grid):
    """多栏版式: 每格顶部有醒目的彩色标题块。横切线取第 k 排色块上沿再上移 1%,
    竖切线取同排相邻色块间隙中点。检测不到 rows/cols 个色块时返回 None。"""
    import numpy as np
    rows, cols = grid
    pix = page.get_pixmap(dpi=40)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[..., :3].astype(int)
    red = (a[..., 0] > 140) & (a[..., 1] < 110) & (a[..., 2] < 110)
    H, W = red.shape
    bands = [r for r in _runs(red.sum(axis=1) > 0.12 * W) if r[1] - r[0] >= 0.03 * H]
    if len(bands) != rows:
        return None
    ys = [max(0.0, bands[k][0] / H - 0.01) for k in range(1, rows)]
    b0, b1 = bands[0]
    colmask = red[b0:b1 + 1].sum(axis=0) > 0.1 * (b1 - b0 + 1)
    merged = []
    for c in _runs(colmask):          # 色块内的细分隔线 (≤2% 页宽) 不算间隙
        if merged and c[0] - merged[-1][1] <= 0.02 * W:
            merged[-1] = (merged[-1][0], c[1])
        else:
            merged.append(c)
    hdr = [c for c in merged if c[1] - c[0] >= 0.1 * W]
    if len(hdr) != cols:
        return None
    xs = [(hdr[k - 1][1] + hdr[k][0]) / 2 / W for k in range(1, cols)]
    return xs, ys


def _cells(page, grid):
    """把页面切成 rows×cols 网格, 按行优先 (左上→右上→左下→右下) 返回裁剪框。
    切线优先用彩色页眉色块定位, 否则用墨迹投影找空白中缝。"""
    rows, cols = grid
    rect = page.rect
    hc = _header_cuts(page, grid)
    if hc:
        xs, ys = [0.0] + hc[0] + [1.0], [0.0] + hc[1] + [1.0]
    else:
        xs = [0.0] + _gutters(page, cols, 0) + [1.0]
        ys = [0.0] + _gutters(page, rows, 1) + [1.0]
    return [fitz.Rect(rect.x0 + xs[c] * rect.width, rect.y0 + ys[r] * rect.height,
                      rect.x0 + xs[c + 1] * rect.width, rect.y0 + ys[r + 1] * rect.height)
            for r in range(rows) for c in range(cols)]


def _rapid_page(pno):
    """worker: 渲染第 pno 页 (1-based) 并 OCR, 返回 (pno, text, err)。
    grid≠1x1 时逐格识别 (多栏版式如一页四格, 整页识别会把左右栏的行交错拼接)。"""
    doc, dpi, grid = _RAPID_PDF
    page = doc[pno - 1]
    texts = []
    try:
        for clip in (_cells(page, grid) if grid != (1, 1) else [page.rect]):
            png = page.get_pixmap(dpi=dpi, clip=clip).tobytes('png')
            res = _RAPID(png)
            texts.append('\n'.join(res.txts or ()))
    except Exception as e:  # 单页失败不拖垮整本
        return pno, '', f'{type(e).__name__}: {e}'
    sep = '\n----------\n' if len(texts) > 1 else ''
    return pno, sep.join(texts), None


def ocr_png(png_path):
    """对单张 PNG 做 Vision OCR，返回识别文本（按块拼接）。"""
    import Vision
    from Foundation import NSURL
    url = NSURL.fileURLWithPath_(str(png_path))
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(LANGS)
    req.setUsesLanguageCorrection_(True)

    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise RuntimeError(f'Vision OCR failed: {err}')

    lines = []
    for obs in req.results() or []:
        cands = obs.topCandidates_(1)
        if cands and len(cands) > 0:
            lines.append(str(cands[0].string()))
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(description='PDF 文字层、Vision 与 RapidOCR')
    ap.add_argument('pdf', help='PDF 文件路径')
    ap.add_argument('--out', required=True, help='输出目录')
    ap.add_argument('--dpi', type=int, default=200, help='渲染 DPI (默认 200)')
    ap.add_argument('--start', type=int, default=1, help='起始页 (1-based, 默认 1)')
    ap.add_argument('--end', type=int, default=0, help='截止页 (1-based, 默认 0=最后一页)')
    ap.add_argument('--text-only', action='store_true',
                    help='直接抽取内嵌文字层, 不做 OCR (有文字层的 PDF 秒级完成)')
    ap.add_argument('--engine', choices=['auto', 'vision', 'rapid'], default='auto',
                    help='OCR 引擎: vision=macOS Vision, rapid=RapidOCR(跨平台), auto=有 Vision 用 Vision')
    ap.add_argument('--workers', type=int, default=2, help='rapid 引擎并行进程数 (默认 2)')
    ap.add_argument('--threads', type=int, default=2, help='rapid 引擎每进程 onnx 线程数 (默认 2)')
    ap.add_argument('--grid', default='1x1',
                    help='rapid 引擎分格识别 RxC (多栏版式用, 如一页四格 2x2), 默认 1x1 整页')
    ap.add_argument('--drop-regex', default='',
                    help='丢弃匹配该正则的整行 (如扫描水印 "淘宝店|公众号")')
    ap.add_argument('--force', action='store_true', help='重新处理指定页面，忽略旧缓存')
    args = ap.parse_args()
    engine = args.engine
    if engine == 'auto' and not args.text_only:
        engine = 'vision' if _vision_available() else 'rapid'
    if not args.text_only:
        if engine == 'vision' and not _vision_available():
            ap.error('Vision 仅可用于已安装 PyObjC Vision 的 macOS 环境，可改用 --engine rapid')
        if engine == 'rapid':
            import importlib.util
            if not all(importlib.util.find_spec(m) for m in ('rapidocr', 'onnxruntime')):
                ap.error('请安装 rapidocr 与 onnxruntime')
            if not re.fullmatch(r'[1-9][0-9]*[xX][1-9][0-9]*', args.grid) or min(args.workers, args.threads) < 1:
                ap.error('请检查 --grid、--workers 和 --threads')
    errors = []
    drop = re.compile(args.drop_regex) if args.drop_regex else None

    def clean(text):
        if not drop:
            return text
        return '\n'.join(ln for ln in text.splitlines() if not drop.search(ln))

    pdf_path = Path(args.pdf).expanduser()
    out_dir = Path(args.out)
    pages_dir = out_dir / 'pages'
    pages_dir.mkdir(parents=True, exist_ok=True)

    doc = fitz.open(str(pdf_path))
    n_pages = len(doc)
    p_start = max(1, args.start)
    p_end = n_pages if args.end <= 0 else min(args.end, n_pages)

    if p_start > p_end:
        ap.error('页码区间无效')
    print(f'=== OCR: {pdf_path.name} ===')
    print(f'页数: {n_pages}, 处理范围: {p_start}~{p_end}, DPI: {args.dpi}, '
          f'引擎: {"text-only" if args.text_only else engine}')
    print(f'输出: {out_dir}\n')

    stats = {}
    t0 = time.time()

    if args.text_only:
        for pno in range(p_start, p_end + 1):
            page_txt = pages_dir / f'page_{pno:03d}.txt'
            if page_txt.exists() and page_txt.stat().st_size > 0 and not args.force:
                stats[pno] = page_txt.stat().st_size
                continue
            text = doc[pno - 1].get_text().strip()
            page_txt.write_text(text, encoding='utf-8')
            stats[pno] = len(text)
            if pno % 50 == 0:
                print(f'  page {pno}/{p_end} ...', flush=True)
    elif engine == 'rapid':
        from concurrent.futures import ProcessPoolExecutor
        todo = []
        for pno in range(p_start, p_end + 1):
            page_txt = pages_dir / f'page_{pno:03d}.txt'
            if page_txt.exists() and page_txt.stat().st_size > 0 and not args.force:
                stats[pno] = page_txt.stat().st_size
                continue  # 断点续跑
            todo.append(pno)
        total = len(todo)
        with ProcessPoolExecutor(max_workers=args.workers, initializer=_rapid_init,
                                 initargs=(pdf_path, args.dpi, args.threads,
                                           tuple(int(x) for x in args.grid.lower().split('x')))) as ex:
            for done, (pno, text, err) in enumerate(ex.map(_rapid_page, todo), 1):
                if err:
                    errors.append(pno)
                    print(f'  page {pno}: OCR ERROR {err}', flush=True)
                text = clean(text)
                (pages_dir / f'page_{pno:03d}.txt').write_text(text, encoding='utf-8')
                stats[pno] = len(text)
                if done % 20 == 0 or done == total:
                    eta = (time.time() - t0) / done * (total - done)
                    print(f'  {done}/{total} pages (ETA {eta/60:.1f}min)', flush=True)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for pno in range(p_start, p_end + 1):
                page_txt = pages_dir / f'page_{pno:03d}.txt'
                if page_txt.exists() and page_txt.stat().st_size > 0 and not args.force:
                    stats[pno] = page_txt.stat().st_size
                    continue  # 断点续跑

                pix = doc[pno - 1].get_pixmap(dpi=args.dpi)
                png = tmp / f'p{pno}.png'
                pix.save(str(png))
                try:
                    text = ocr_png(png)
                except Exception as e:
                    errors.append(pno)
                    text = ''
                    print(f'  page {pno}: OCR ERROR {e}', flush=True)
                png.unlink()

                text = clean(text)
                page_txt.write_text(text, encoding='utf-8')
                stats[pno] = len(text)
                done = pno - p_start + 1
                total = p_end - p_start + 1
                eta = (time.time() - t0) / done * (total - done)
                print(f'  page {pno}/{p_end}: {len(text)} chars '
                  f'({done}/{total}, ETA {eta/60:.1f}min)', flush=True)

    # 合并全文
    full_path = out_dir / 'full.txt'
    with open(full_path, 'w', encoding='utf-8') as f:
        for pno in range(p_start, p_end + 1):
            page_txt = pages_dir / f'page_{pno:03d}.txt'
            if page_txt.exists():
                f.write(f'\n===== 第 {pno} 页 =====\n')
                f.write(page_txt.read_text(encoding='utf-8'))
                f.write('\n')

    (out_dir / 'ocr_stats.json').write_text(
        json.dumps({str(k): v for k, v in stats.items()}, indent=1), encoding='utf-8')

    total_chars = sum(stats.values())
    print(f'\n=== DONE in {time.time()-t0:.0f}s ===')
    print(f'总字符数: {total_chars:,} -> {full_path}')
    doc.close()
    if errors:
        raise SystemExit(f'识别失败页 {errors}，请重跑或人工核实')
    empty = [p for p, c in stats.items() if c == 0]
    if empty:
        print(f'无文字页(纯照片页): {len(empty)} 页')


if __name__ == '__main__':
    main()
