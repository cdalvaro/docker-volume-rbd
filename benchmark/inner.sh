# Runs inside alpine:3.21 with the four filesystems at /t/{cephfs,ext4,xfs,btrfs}; results in /res.
set -u
apk add --no-cache -q fio sqlite jq coreutils >/dev/null 2>&1 || { echo APK_FAIL > /res/DONE; exit 1; }
R=/res/results.tsv; : > $R; : > /res/errors.txt
ts() { date +%s%N; }
{ echo 'PRAGMA synchronous=FULL;'; i=0; while [ $i -lt 5000 ]; do
    echo "INSERT INTO t(v) VALUES('abcdefghijklmnopqrstuvwxyz0123456789');"; i=$((i+1)); done; } > /tmp/ins.sql
# Prefill: reads of a never-written thin RBD extent return zeros without touching the OSDs.
for L in cephfs ext4 xfs btrfs; do
  echo "prefill $L" > /res/progress
  fio --name=prefill --filename=/t/$L/fio.dat --size=8G --rw=write --bs=1M --iodepth=16 --ioengine=libaio \
      --direct=1 --output-format=json > /dev/null 2>>/res/errors.txt || echo "prefill $L FAILED" >> /res/errors.txt
done
run() {
  r=$1; L=$2; T=/t/$L
  for spec in seqwrite:write:1M:16:libaio:1 seqread:read:1M:16:libaio:1 randwrite:randwrite:4k:16:libaio:1 \
              randread:randread:4k:16:libaio:1 syncwrite:randwrite:4k:1:psync:0; do
    IFS=: read n rw bs qd eng direct <<EOF
$spec
EOF
    extra=""; [ "$n" = syncwrite ] && extra="--fdatasync=1"
    echo "round $r $L $n" > /res/progress
    if fio --name=$n --filename=$T/fio.dat --size=8G --runtime=60 --time_based --ramp_time=5 --rw=$rw --bs=$bs \
           --iodepth=$qd --ioengine=$eng --direct=$direct $extra --output-format=json > /tmp/o.json 2>/tmp/o.err; then
      d=read; case $rw in *write) d=write;; esac
      jq -r --arg r $r --arg l $L --arg n $n --arg d $d '.jobs[0][$d] as $j | .jobs[0].sync as $s |
        [$r, $l, $n, ($j.bw/1024), $j.iops, ($j.clat_ns.percentile["50.000000"]/1000),
         ($j.clat_ns.percentile["99.000000"]/1000),
         (if $n == "syncwrite" then $s.lat_ns.percentile["50.000000"]/1000 else "" end),
         (if $n == "syncwrite" then $s.lat_ns.percentile["99.000000"]/1000 else "" end)] | @tsv' /tmp/o.json >> $R
    else echo "$r $L $n FAILED: $(head -c 300 /tmp/o.err)" >> /res/errors.txt; fi
  done
  mkdir $T/meta && cd $T/meta
  a=$(ts); i=0; while [ $i -lt 10000 ]; do echo x > f$i; i=$((i+1)); done; sync; b=$(ts)
  rm -f f*; sync; c=$(ts); cd / && rmdir $T/meta
  printf '%s\t%s\tmeta\t%s\t%s\n' $r $L $(( (b-a)/1000000 )) $(( (c-b)/1000000 )) >> $R
  rm -f $T/b.db*
  sqlite3 $T/b.db 'PRAGMA journal_mode=WAL; CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);' >/dev/null
  a=$(ts); sqlite3 $T/b.db < /tmp/ins.sql; b=$(ts)
  n=$(sqlite3 $T/b.db 'SELECT count(*) FROM t;'); rm -f $T/b.db*
  printf '%s\t%s\tsqlite\t%s\n' $r $L $(( n*1000000000/(b-a) )) >> $R
}
for r in 1 2 3; do
  case $r in 1) O="cephfs ext4 xfs btrfs";; 2) O="btrfs xfs ext4 cephfs";; 3) O="ext4 cephfs btrfs xfs";; esac
  for L in $O; do run $r $L; done
done
rm -f /t/*/fio.dat
echo ok > /res/DONE
