#!/bin/sh
# Prepare the four targets on this node and start the benchmark container. Run as root on a node with the plugin
# installed as `rbd`, Ceph's admin keyring and mkfs.xfs. Results land in $BENCH_DIR/res.
set -eu
BENCH_DIR=${BENCH_DIR:-/mnt/cephfs/rbd-bench}             # a directory on CephFS
POOL=${POOL:-rbd}                                          # pool for the raw XFS and Btrfs images
OPTS=exclusive,noudev,lock_timeout=15,mount_timeout=10     # the plugin's map options
mkdir -p "$BENCH_DIR/data" "$BENCH_DIR/res"
cp "$(dirname "$0")/inner.sh" "$BENCH_DIR/res/"
echo "host mounts before: $(wc -l < /proc/1/mountinfo)"
docker pull -q alpine:3.21 >/dev/null
docker volume create -d rbd -o size=20G rbd-bench >/dev/null
for fs in xfs btrfs; do rbd create --size 20G "$POOL/rbd-bench-$fs"; done
X=$(rbd device map -o $OPTS "$POOL/rbd-bench-xfs")
B=$(rbd device map -o $OPTS "$POOL/rbd-bench-btrfs")
mkfs.xfs -q -K "$X"
docker run --rm --device "$B" alpine:3.21 sh -c "apk add --no-cache -q btrfs-progs >/dev/null && mkfs.btrfs -q -K $B"
mkdir -p /mnt/rbd-bench-xfs /mnt/rbd-bench-btrfs
mount -t xfs -o noatime,discard "$X" /mnt/rbd-bench-xfs
mount -t btrfs -o noatime "$B" /mnt/rbd-bench-btrfs
docker run -d --name rbd-bench -v "$BENCH_DIR/data:/t/cephfs" -v rbd-bench:/t/ext4 -v /mnt/rbd-bench-xfs:/t/xfs \
  -v /mnt/rbd-bench-btrfs:/t/btrfs -v "$BENCH_DIR/res:/res" alpine:3.21 sh /res/inner.sh >/dev/null
sleep 10
docker exec rbd-bench sh -c 'grep " /t/" /proc/mounts | cut -d" " -f2-4'
