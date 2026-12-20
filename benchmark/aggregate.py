"""Summarise results.tsv as a Markdown table: median over the rounds, with the min-max range."""

import collections
import statistics
import sys
from pathlib import Path

TARGETS = ['cephfs', 'ext4', 'xfs', 'btrfs']
# (test, column after the first three, label): fio rows are MiB/s, IOPS, p50, p99, sync p50, sync p99 (us)
METRICS = [
    ('seqwrite', 0, 'Sequential write 1M QD16 (MiB/s)'),
    ('seqread', 0, 'Sequential read 1M QD16 (MiB/s)'),
    ('randwrite', 1, 'Random write 4k QD16 (IOPS)'),
    ('randwrite', 3, 'Random write 4k QD16, p99 (ms)'),
    ('randread', 1, 'Random read 4k QD16 (IOPS)'),
    ('randread', 3, 'Random read 4k QD16, p99 (ms)'),
    ('syncwrite', 1, '4k write + fdatasync QD1 (IOPS)'),
    ('syncwrite', 4, 'fdatasync p50 (ms)'),
    ('syncwrite', 5, 'fdatasync p99 (ms)'),
    ('meta', 0, 'Create 10,000 files (ms)'),
    ('meta', 1, 'Delete 10,000 files (ms)'),
    ('sqlite', 0, 'SQLite commits/s'),
]


def cell(values, scale):
    values = [v * scale for v in values]
    nd = 0 if max(values) >= 100 else 1 if max(values) >= 10 else 2
    return f'{statistics.median(values):.{nd}f} ({min(values):.{nd}f}–{max(values):.{nd}f})'


def table(lines):
    rows = collections.defaultdict(list)
    for line in lines:
        f = line.split('\t')
        if len(f) >= 4:
            rows[(f[1], f[2])].append([float(x) if x else None for x in f[3:]])
    out = ['| Test | ' + ' | '.join(TARGETS) + ' |', '|---|' + '---|' * len(TARGETS)]
    for test, col, label in METRICS:
        scale = 0.001 if '(ms)' in label and test != 'meta' else 1  # latencies come in us
        cells = []
        for target in TARGETS:
            values = [r[col] for r in rows[(target, test)] if r[col] is not None]
            cells.append(cell(values, scale) if values else '–')
        out.append(f'| {label} | ' + ' | '.join(cells) + ' |')
    return '\n'.join(out)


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
    print('ok')


if __name__ == '__main__':
    if len(sys.argv) == 1:
        check()
    else:
        print(table(Path(sys.argv[1]).read_text().splitlines()))
