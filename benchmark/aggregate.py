"""Summarise results.tsv: a Markdown table and, with --charts, SVG bar charts (median, with the min-max range)."""

import collections
import statistics
import sys
from pathlib import Path
from xml.etree import ElementTree

TARGETS = ['cephfs', 'ext4', 'xfs', 'btrfs']
NAMES = {'cephfs': 'CephFS', 'ext4': 'ext4', 'xfs': 'XFS', 'btrfs': 'Btrfs'}
# (test, column after the first three, label, Spanish label): fio rows are MiB/s, IOPS, p50, p99,
# sync p50, sync p99 (us)
METRICS = [
    ('seqwrite', 0, 'Sequential write 1M QD16 (MiB/s)', 'Escritura secuencial 1M QD16 (MiB/s)'),
    ('seqread', 0, 'Sequential read 1M QD16 (MiB/s)', 'Lectura secuencial 1M QD16 (MiB/s)'),
    ('randwrite', 1, 'Random write 4k QD16 (IOPS)', 'Escritura aleatoria 4k QD16 (IOPS)'),
    ('randwrite', 3, 'Random write 4k QD16, p99 (ms)', 'Escritura aleatoria 4k QD16, p99 (ms)'),
    ('randread', 1, 'Random read 4k QD16 (IOPS)', 'Lectura aleatoria 4k QD16 (IOPS)'),
    ('randread', 3, 'Random read 4k QD16, p99 (ms)', 'Lectura aleatoria 4k QD16, p99 (ms)'),
    ('syncwrite', 1, '4k write + fdatasync QD1 (IOPS)', 'Escritura 4k + fdatasync QD1 (IOPS)'),
    ('syncwrite', 4, 'fdatasync p50 (ms)', 'fdatasync p50 (ms)'),
    ('syncwrite', 5, 'fdatasync p99 (ms)', 'fdatasync p99 (ms)'),
    ('meta', 0, 'Create 10,000 files (ms)', 'Crear 10 000 ficheros (ms)'),
    ('meta', 1, 'Delete 10,000 files (ms)', 'Borrar 10 000 ficheros (ms)'),
    ('sqlite', 0, 'SQLite commits/s', 'Commits de SQLite por segundo'),
]
TITLE = {
    'en': 'CephFS versus RBD volumes: median of three rounds, whiskers from minimum to maximum',
    'es': 'CephFS frente a volúmenes RBD: mediana de tres rondas, bigotes del mínimo al máximo',
}
# Chart layout: 3 x 4 panels; in each, the bars run from X0 to X0 + BW, with room for the value after them.
PW, PH, GAP, X0, BW = 312, 136, 12, 64, 196
STYLE = """<style>
text{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;fill:#1f2328}
.m{fill:#59636e;font-variant-numeric:tabular-nums}.card{fill:#f6f8fa;stroke:#d1d9e0}.w{fill:none;stroke:#1f2328}
.cephfs{fill:#0969da}.ext4{fill:#cf222e}.xfs{fill:#1a7f37}.btrfs{fill:#8250df}
@media (prefers-color-scheme:dark){text{fill:#f0f6fc}.m{fill:#9198a1}.card{fill:#151b23;stroke:#3d444d}
.w{stroke:#f0f6fc}.cephfs{fill:#4493f8}.ext4{fill:#ff7b72}.xfs{fill:#3fb950}.btrfs{fill:#a371f7}}
</style>"""


def collect(lines):
    """One {target: values} per metric, in METRICS order; latencies converted from us to ms."""
    rows = collections.defaultdict(list)
    for line in lines:
        f = line.split('\t')
        if len(f) >= 4:
            rows[(f[1], f[2])].append([float(x) if x else None for x in f[3:]])
    out = []
    for test, col, label, _ in METRICS:
        scale = 0.001 if '(ms)' in label and test != 'meta' else 1
        out.append({t: [r[col] * scale for r in rows[(t, test)] if r[col] is not None] for t in TARGETS})
    return out


def digits(values):
    return 0 if max(values) >= 100 else 1 if max(values) >= 10 else 2


def cell(values):
    nd = digits(values)
    return f'{statistics.median(values):.{nd}f} ({min(values):.{nd}f}–{max(values):.{nd}f})'


def table(lines):
    out = ['| Test | ' + ' | '.join(TARGETS) + ' |', '|---|' + '---|' * len(TARGETS)]
    for metric, cells in zip(METRICS, collect(lines), strict=True):
        out.append(f'| {metric[2]} | ' + ' | '.join(cell(v) if v else '–' for v in cells.values()) + ' |')
    return '\n'.join(out)


def chart(lines, lang='en'):
    w, h = 3 * PW + 2 * GAP, 4 * PH + 3 * GAP
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img">',
        f'<title>{TITLE[lang]}</title>',
        STYLE,
    ]
    for i, (metric, cells) in enumerate(zip(METRICS, collect(lines), strict=True)):
        out.append(f'<g transform="translate({i % 3 * (PW + GAP)} {i // 3 * (PH + GAP)})">')
        out.append(f'<rect class="card" x="0.5" y="0.5" width="{PW - 1}" height="{PH - 1}" rx="8"/>')
        out.append(f'<text x="12" y="24" font-size="13" font-weight="600">{metric[3 if lang == "es" else 2]}</text>')
        top = max((max(v) for v in cells.values() if v), default=1)
        for j, (target, v) in enumerate(cells.items()):
            y = 38 + 22 * j
            out.append(f'<text x="12" y="{y + 10}" font-size="12">{NAMES[target]}</text>')
            if not v:
                out.append(f'<text class="m" x="{X0}" y="{y + 10}" font-size="11">–</text>')
                continue
            lo, mid, hi = (X0 + BW * x / top for x in (min(v), statistics.median(v), max(v)))
            out.append(
                f'<g><title>{NAMES[target]}: {cell(v)}</title>'
                f'<rect class="{target}" x="{X0}" y="{y}" width="{mid - X0:.1f}" height="12" rx="2"/>'
                f'<path class="w" d="M{lo:.1f} {y + 6}H{hi:.1f}M{lo:.1f} {y + 2}v8M{hi:.1f} {y + 2}v8"/>'
                f'<text class="m" x="{hi + 5:.1f}" y="{y + 10}" font-size="11">'
                f'{statistics.median(v):.{digits(v)}f}</text></g>'
            )
        out.append('</g>')
    out.append('</svg>')
    return '\n'.join(out) + '\n'


def check():
    sample = [
        '1\text4\tsyncwrite\t2.3\t600\t11\t26\t1300\t6600',
        '2\text4\tsyncwrite\t2.5\t640\t10\t25\t1200\t4000',
        '3\text4\tsyncwrite\t2.4\t610\t12\t27\t1250\t5000',
        '1\tcephfs\tmeta\t1201\t704',
    ]
    t = table(sample)
    assert '| 4k write + fdatasync QD1 (IOPS) | – | 610 (600–640) | – | – |' in t, t
    assert '| fdatasync p99 (ms) | – | 5.00 (4.00–6.60) | – | – |' in t, t
    assert '| Create 10,000 files (ms) | 1201 (1201–1201) |' in t, t
    svg = chart(sample)
    bars = [
        r for r in ElementTree.fromstring(svg).iter('{http://www.w3.org/2000/svg}rect') if r.get('class') in TARGETS
    ]
    assert len(bars) == 5, len(bars)  # ext4: three syncwrite metrics; cephfs: create and delete
    assert '<title>ext4: 5.00 (4.00–6.60)</title>' in svg  # the tooltip says what the table says
    assert f'width="{BW * 5.0 / 6.6:.1f}"' in svg  # a bar is the median over the panel's largest maximum
    assert 'Crear 10 000 ficheros (ms)' in chart(sample, 'es')
    print('ok')


if __name__ == '__main__':
    if len(sys.argv) == 1:
        check()
    elif sys.argv[2:] == ['--charts']:
        tsv = Path(sys.argv[1])
        for lang, suffix in (('en', '.svg'), ('es', '.es.svg')):
            out = tsv.with_name(tsv.stem + suffix)
            out.write_text(chart(tsv.read_text().splitlines(), lang))
            print(out)
    else:
        print(table(Path(sys.argv[1]).read_text().splitlines()))
