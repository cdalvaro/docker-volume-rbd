#!/bin/sh
# Remove everything setup.sh created, once results.tsv is saved. Run as root on the same node.
BENCH_DIR=${BENCH_DIR:-/mnt/cephfs/rbd-bench}
POOL=${POOL:-rbd}
NAMESPACE=${NAMESPACE:-docker}                             # the plugin's RBD_NAMESPACE
docker rm -f rbd-bench >/dev/null 2>&1; sleep 3
for fs in xfs btrfs; do
  umount /mnt/rbd-bench-$fs 2>/dev/null; rmdir /mnt/rbd-bench-$fs 2>/dev/null
  rbd device unmap -o noudev "$POOL/rbd-bench-$fs" 2>/dev/null
  rbd rm --no-progress "$POOL/rbd-bench-$fs" 2>&1 | tail -1
done
docker volume rm rbd-bench >/dev/null 2>&1 && echo "ext4 volume removed"
# The plugin moves it to the trash for 7 days, and a trash purge only removes expired entries.
for id in $(rbd trash ls --pool "$POOL" --namespace "$NAMESPACE" | awk '$2 == "rbd-bench" {print $1}'); do
  rbd trash rm --pool "$POOL" --namespace "$NAMESPACE" --force "$id" >/dev/null 2>&1 && echo "purged $id from the trash"
done
docker image rm -f alpine:3.21 >/dev/null 2>&1 && echo "alpine removed"
rm -rf "$BENCH_DIR/data" "$BENCH_DIR/res"   # only what setup.sh created: BENCH_DIR may have existed before
rmdir "$BENCH_DIR" 2>/dev/null
echo "mapped: $(rbd showmapped 2>/dev/null | grep -c rbd-bench), host mounts: $(wc -l < /proc/1/mountinfo)"
