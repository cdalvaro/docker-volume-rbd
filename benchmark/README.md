# Benchmark: CephFS versus RBD volumes

<p align="center"><strong>English</strong> · <a href="README.es.md">Español</a></p>

Where should a Swarm service keep its data: in a CephFS directory, or in an RBD volume from this plugin? And on top
of RBD, is ext4 the right filesystem, or would XFS or Btrfs be better? This benchmark compares the four on the same
node, with the same container and the same tests.

It ran on 20 December 2026 with plugin `1.0.0-rc.2`. The raw data is in
[`results-2026-12-20.tsv`](results-2026-12-20.tsv).

## Results

Median of three rounds, with the minimum and maximum in brackets.

| Test | CephFS | ext4 (plugin) | XFS | Btrfs |
|---|---|---|---|---|
| Sequential write 1M QD16 (MiB/s) | 300 (297–300) | 292 (291–293) | 297 (294–297) | 95 (86–235) |
| Sequential read 1M QD16 (MiB/s) | 469 (468–469) | 406 (406–406) | 408 (407–408) | 329 (327–407) |
| Random write 4k QD16 (IOPS) | 5242 (5231–5455) | 4925 (4552–5509) | 5272 (5244–5662) | 2758 (1820–4722) |
| Random write 4k QD16, p99 (ms) | 8.16 (7.57–9.24) | 9.2 (7.2–10.8) | 7.90 (7.11–8.45) | 17.2 (8.2–27.1) |
| Random read 4k QD16 (IOPS) | 25178 (23301–26709) | 20272 (20269–21809) | 20683 (20174–20694) | 15561 (9876–17353) |
| Random read 4k QD16, p99 (ms) | 1.58 (1.38–1.65) | 1.99 (1.56–2.01) | 1.84 (1.81–1.89) | 3.03 (2.90–3.85) |
| 4k write + fdatasync QD1 (IOPS) | 851 (821–879) | 828 (810–871) | 865 (726–886) | 172 (170–179) |
| fdatasync p50 (ms) | 1.16 (1.12–1.20) | 1.17 (1.12–1.17) | 1.12 (1.11–1.17) | 5.14 (5.01–5.28) |
| fdatasync p99 (ms) | 2.54 (2.51–2.77) | 2.80 (2.34–3.13) | 2.57 (2.31–5.54) | 9.9 (9.0–11.3) |
| Create 10,000 files (ms) | 4351 (4039–4690) | 730 (728–918) | 718 (710–718) | 491 (470–495) |
| Delete 10,000 files (ms) | 3469 (3109–3923) | 221 (214–227) | 366 (360–368) | 196 (192–204) |
| SQLite commits/s | 383 (373–402) | 533 (517–540) | 576 (557–576) | 178 (176–182) |

![Bar charts of the twelve results, one panel per test, with a bar per target](results-2026-12-20.svg)

Each bar is the median of three rounds, and its whisker runs from the minimum to the maximum. For throughput, IOPS
and commits, a longer bar is better; for latencies and times, a shorter one.

A difference counts only when the two ranges do not overlap. With three rounds, a range is a guide, not a
confidence interval.

- **Writes are even.** CephFS, ext4 and XFS write sequentially within 3 % of each other, at about what a 2.5 GbE
  link carries, and their random 4k writes overlap at around 5,000 IOPS.
- **CephFS reads faster:** 15 % in sequential reads and 22–24 % in random 4k reads. We have not looked into why.
- **A commit costs the same.** `fdatasync` takes about 1.15 ms at the median on CephFS, ext4 and XFS alike. That
  time goes into replicating to three OSDs, not into the filesystem.
- **SQLite is faster on RBD:** 39 % with ext4 and 50 % with XFS. Since `fdatasync` costs the same, the gain comes
  from the rest of each commit. A likely cause, not measured here: on CephFS, file size changes and locks go
  through the metadata server (MDS).
- **Metadata is much faster on RBD:** 6 times faster to create files and 10 to 16 times faster to delete them. A
  local filesystem does that work itself, while CephFS needs the MDS for every file.
- **XFS and ext4 are equivalent.** XFS is 8 % ahead in SQLite and ext4 deletes files 1.7 times faster; every other
  difference is under 2 % or overlaps. That is not enough to change the plugin's filesystem: it stays ext4.
- **Btrfs does not suit this workload** with its defaults (copy-on-write, duplicated metadata, no compression). Its
  `fdatasync` takes 4.4 times longer, SQLite runs at a third of XFS, and its throughput swings by up to 2.7 times
  between rounds. It only wins at creating and deleting files.

How much the rounds vary, for CephFS, ext4 and XFS:

- Throughput, IOPS, SQLite and metadata times mostly stay within 10 % of the median, with a few rounds up to 26 %
  away from it.
- Tail latencies (p99) vary more, typically by ±20 %, and one XFS round doubled its `fdatasync` p99.

Every difference stated above holds with ranges that do not overlap.

## Test system

| | |
|---|---|
| Nodes | 3 × Beelink EQ12: Intel N100 (4 cores, 4 threads), 32 GB of RAM |
| OSDs | One per node: Kingston DC600M 1.92 TB SATA SSD, BlueStore |
| Network | Public and cluster networks, each on its own 2.5 GbE link |
| Pools | Replica 3 (`min_size` 2) |
| Software | AlmaLinux 10.3 (kernel 6.12), Docker 29.10.2, Ceph 21.2.1 deployed with cephadm |
| Client | One of the three nodes, which also hosts an OSD and production services |

Because the client node hosts an OSD, about a third of the objects have their primary on that node, and that part
of the traffic never crosses the network. That is why reads can go beyond the ~298 MiB/s of a 2.5 GbE link. It is
also what services see, since they run on the same nodes.

## What is compared

A single container mounts the four targets, and the tests run one at a time, never two at once.

| Target | What it is | Format and mount |
|---|---|---|
| CephFS | A directory on CephFS | Kernel client, `noatime` |
| ext4 | A 20 GiB plugin volume | Formatted by the plugin (`rc.2` still left the 5 % root reserve, which does not affect speed), mounted with `noatime,discard` |
| XFS | A 20 GiB RBD image, mapped with the plugin's options (`exclusive,noudev,lock_timeout=15,mount_timeout=10`) | `mkfs.xfs -K`, mounted with `noatime,discard` |
| Btrfs | Same as XFS | `mkfs.btrfs -K`, mounted with `noatime` (the kernel adds `ssd` and `discard=async`) |

XFS and Btrfs are mapped by hand because the plugin only formats ext4.

## Tests

On each target, in this order:

| Test | Parameters | What it stands for |
|---|---|---|
| Sequential write | 1 MiB blocks, QD16, `libaio`, `direct=1` | Copies, large files |
| Sequential read | Same | Same, reading |
| Random write | 4 KiB, QD16, `libaio`, `direct=1` | Databases under concurrent load |
| Random read | Same | Same, reading |
| Write + `fdatasync` | 4 KiB random writes, QD1, `psync`, buffered, `fdatasync` after each one | The latency of a commit |
| Metadata | Create 10,000 small files from the shell and `sync`; delete them and `sync` | Metadata operations; the shell's own time is the same for every target |
| SQLite | 5,000 `INSERT`s, each in its own transaction, `journal_mode=WAL`, `synchronous=FULL` | Services that use SQLite |

- The fio tests use an 8 GiB file (40 % of the volume) and run for 65 s: 5 s of warm-up (`ramp_time`, not counted)
  and 60 s measured.
- **Prefill:** before the first round, each 8 GiB file is written in full once. Reading a never-written extent of
  a thin image returns zeros without touching the OSDs, which would inflate the reads.
- **Three rounds, each in a different order**, so that background load and the cluster's state do not always
  favour the same target: `cephfs ext4 xfs btrfs`, then `btrfs xfs ext4 cephfs`, then `ext4 cephfs btrfs xfs`.
- The cluster keeps serving production traffic during the test. That adds noise, but it is also realistic.
- The whole run takes about 75 minutes.

## Run it yourself

You need root on a node with the plugin installed as `rbd`, Ceph's admin keyring, `mkfs.xfs` and CephFS mounted.
While it runs, the benchmark takes about 100 GiB of raw space: 4 targets × 8 GiB × 3 replicas.

```sh
sudo BENCH_DIR=/mnt/cephfs/rbd-bench ./benchmark/setup.sh   # ends by listing the four mounts the container sees
# Wait for $BENCH_DIR/res/DONE, which must contain "ok". res/progress shows where the run is,
# and res/errors.txt must stay empty.
cp /mnt/cephfs/rbd-bench/res/results.tsv . && python3 benchmark/aggregate.py results.tsv
sudo BENCH_DIR=/mnt/cephfs/rbd-bench ./benchmark/cleanup.sh
```

`setup.sh` and `cleanup.sh` also read `POOL` (default `rbd`, for the XFS and Btrfs images) and `NAMESPACE`
(default `docker`, the plugin's namespace, whose trash `cleanup.sh` purges). After the cleanup, check that nothing
is mapped and that the host has the same number of mounts as before.

| File | Role |
|---|---|
| [`setup.sh`](setup.sh) | Creates and formats the targets and starts the container (host) |
| [`inner.sh`](inner.sh) | Prefills and runs the three rounds, writing `results.tsv` (container) |
| [`aggregate.py`](aggregate.py) | Turns `results.tsv` into the table above, and with `--charts` into the charts; with no argument it checks itself |
| [`cleanup.sh`](cleanup.sh) | Removes everything `setup.sh` created, including the ext4 volume from the trash (host) |

Each line of `results.tsv` is one round, target and test: for fio, MiB/s, IOPS, p50 and p99 latency, and
`fdatasync` p50 and p99 (µs); for metadata, the milliseconds to create and to delete; for SQLite, commits per
second.

## Limitations

- One client node, running one fio job at a time. It does not measure several services at once, or how load
  spreads across nodes.
- Btrfs runs with its defaults. `nodatacow` for databases, or zstd compression, would give different numbers.
- Three rounds per measurement: the ranges are a guide, not confidence intervals.
- A busy moment of another service can skew a single round. The rotating order and the median are there to
  absorb that.
