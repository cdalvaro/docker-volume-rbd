# docker-volume-rbd

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="social/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="social/banner-light.svg">
  <img alt="docker-volume-rbd: Ceph RBD volumes for Docker Swarm, never mounted by two nodes at once."
       src="social/banner-light.svg">
</picture>

<p align="center"><strong>English</strong> · <a href="README.es.md">Español</a></p>

> [!NOTE]
> This plugin was developed with Claude Opus 5.5 and reviewed with Claude Fable 5.2 in Claude Code, under human
> direction and review. It has been tested extensively in production for several weeks.
<!-- TODO before 1.0.0: since when, on which cluster and with which services. -->

A Docker volume plugin for Ceph RBD, built for Swarm. A volume follows its task from node to node and is **never
mounted by two nodes at once**: the Linux kernel enforces that, not this process. The plugin is a single Python
file with no dependencies beyond the standard library, on top of the official Ceph client.

## What it does

- Each volume is a thin-provisioned RBD image in one pool namespace, formatted as ext4 when it is created.
- When a task starts on a node, the plugin maps the image with the kernel RBD client (krbd) and mounts it. When
  the task stops, it unmounts and unmaps it, so the next node can take over.
- Containers on the same node share one mapping.
- `docker volume rm` moves the image to the RBD trash instead of deleting it.

It is meant for services with a single writer that must survive the loss of a node: databases, SQLite
applications, anything that expects a local filesystem with working locks. It is not shared storage: for files
that several containers write at the same time, use CephFS.

## How it keeps your data safe

Every image is mapped with krbd `-o exclusive`, so the guarantee comes from the kernel:

- **Live holder:** it refuses to hand over the lock. A second node's map fails with `EROFS`
  (`peer will not release lock`): the volume is unavailable there, never mounted twice.
- **Dead holder:** once its watch expires (~30 s), the new node **blocklists** it and breaks the lock. The first
  attempts fail, then Swarm's task retry gets the volume.
- **The fence expires.** A blocklist entry lasts `mon_osd_blocklist_default_expire`, one hour by default. A node
  that was cut off but kept running still has its writes queued in the kernel, and sends them once it is back and
  no longer blocklisted, on top of a filesystem that another node has mounted. Lengthen the fence (see
  [Requirements](#requirements)) and reboot an isolated node before you reconnect it.
- `Mount` never formats. `mkfs.ext4` only runs in `Create`, on an image it has just created.
- Every Ceph command is bounded (10 s timeouts) and every step of a call is killed 25 s after the call started,
  before dockerd gives up on it (30 s after `docker plugin enable`, 1 to 2 minutes otherwise). If Ceph is down,
  Docker gets errors instead of hanging. Containers that already have a volume do block on I/O until Ceph is
  back: krbd has no request timeout.
- On start, the plugin keeps live mounts and releases stray mappings. Every minute it also releases the volumes
  that no container uses but that Docker never asked to unmount: Docker does not retry a failed unmount, and
  sends none for the containers it kills when the daemon restarts.
- Removed volumes stay in the RBD trash for 7 days (`rbd trash restore` brings them back), and removal is
  refused while another node holds the lock. `docker volume prune` never touches plugin volumes.

## Limitations

- **One writer per volume.** Use `replicas: 1` and the default `stop-first` update order. With `start-first`,
  two containers on the same node would write to the volume at once; on different nodes, the second one would
  not start.
- **Mount with `nocopy`.** Without it, an update that moves the task to another node fails once. While preparing
  the new task, Docker mounts the volume to copy the image's files into it, but the old node still holds the lock:
  the map fails with EROFS, Swarm retries the task, and with the default `failure_action` the update pauses. With
  `nocopy`, the volume is only mounted when the container starts, after the old task has stopped. Nothing is lost:
  Docker only copies into an empty volume, and `lost+found` means a new volume never is.
- **No online resize and no snapshots.** `rbd resize` and RBD snapshots are refused while a volume is mounted,
  because the exclusive holder never releases the lock. Grow a volume with the service stopped (see
  [Operations](#operations)).
- **No built-in backups.** Back up with the application's own tool from inside the container (`pg_dump`,
  `sqlite3 .backup`) or with the service stopped. `rbd export` of a mounted volume copies a moving target.
- **ext4 only**, with `lost+found` at its root: mount PostgreSQL 18+ at `/var/lib/postgresql` (older images: a
  subdirectory). For the same reason Docker never copies the image's files into a new volume, since it only
  seeds empty ones.
- **The filesystem root is owned by root:** non-root images must `chown` it on start.
- **Failover takes time.** After a hard node failure, a volume moves in about 35–50 s: Swarm marks the node down
  after ~15 s, and the lock frees when the dead client's watch expires (~30 s). If the lost node also ran Ceph
  OSDs, Ceph first has to mark them down and the watch timer starts again: allow 60–90 s. A planned move only
  costs the container's stop time.
- **A fenced node that kept running** has dead mappings: all its RBD volumes fail with I/O errors, and new mounts
  fail too (`Cannot send after transport endpoint shutdown`) until the containers on the dead ones stop. Reboot
  it before the blocklist entry expires.
- **Linux only** (it needs krbd), on `amd64` and `arm64`.

## Requirements

- A Linux Docker host with the `rbd` kernel module loaded at boot (`echo rbd > /etc/modules-load.d/rbd.conf`) and
  network access to the Ceph MONs and OSDs. It does not need to be a Ceph node.
- Ceph prerequisites, once per cluster:

  ```sh
  rbd pool init rbd                    # writes rbd_info; namespace-scoped users get EPERM without it
  rbd namespace create rbd/docker
  ceph auth get-or-create client.docker-rbd mon 'profile rbd' osd 'profile rbd pool=rbd namespace=docker'
  ceph config set mon mon_osd_blocklist_default_expire 86400    # keep a fenced node fenced for a day, not an hour
  ```

- On every node: `ceph.conf` and `ceph.client.docker-rbd.keyring` (mode 0600) in `/etc/ceph`.

## Install

Plugins are single-architecture, so each tag carries its architecture (`amd64` or `arm64`). Install the same
version on every node, with the same alias:

```sh
docker plugin install --alias rbd --grant-all-permissions ghcr.io/cdalvaro/docker-volume-rbd:1.0.0-amd64
```

The permissions it asks for (`CAP_SYS_ADMIN`, every device, the host's `/dev` and `/sys`, host networking) make
it as powerful as root on the node, like any plugin that maps and mounts block devices. There is no `latest` tag:
pin a version.

## Configuration

### Plugin settings

Set them at install time (`docker plugin install ... RBD_NAMESPACE=apps`) or with `docker plugin set` while the
plugin is disabled. Use the same values on every node.

| Setting | Default | Meaning |
|---|---|---|
| `RBD_USER` | `docker-rbd` | Ceph user (`client.<user>`) |
| `RBD_POOL` | `rbd` | Pool |
| `RBD_NAMESPACE` | `docker` | Namespace; every image in it is a volume |
| `ceph.source` | `/etc/ceph` | Host directory with `ceph.conf` and the keyring (e.g. `/var/snap/microceph/current/conf`) |

### Volume options

| Option | Default | Meaning |
|---|---|---|
| `size` | `1G` | Image size, as `rbd create --size` takes it (`512M`, `10G`, `1T`). Only used when the volume is created. |

Any other option is rejected. Images are thin, so a generous `size` costs nothing until it is written.

Volumes are formatted without ext4's 5 % root reserve (`mkfs.ext4 -m 0`), so the service gets everything the
filesystem has. ext4's own metadata and journal still take 2 to 5 % of `size`, more on small volumes: a 10G
volume offers 9.7G. Volumes created by a release candidate keep the reserve. To remove it without unmounting, run
`tune2fs -m 0 "$(findmnt -no SOURCE /var/lib/docker/plugins/<id>/propagated-mount/<volume>)"` on the node that has
the volume mounted.

Volumes are mounted with `noatime,discard`, so deleted files return their space to Ceph.

## Use

```yaml
services:
  app:
    deploy:
      replicas: 1            # one writer
    volumes:
      - type: volume
        source: data
        target: /data
        volume:
          nocopy: true       # mount only when the container starts (see Limitations)
volumes:
  data:
    driver: rbd
    driver_opts:
      size: 10G
```

Or by hand: `docker volume create -d rbd -o size=10G data`. With `docker service create`, add
`volume-nocopy=true` to `--mount`.

## Operations

- **Upgrade the plugin:** Docker only upgrades a disabled plugin, and refuses to disable it while the node knows
  any of its volumes, mounted or not. Drain the node first, then run `docker plugin disable -f rbd`,
  `docker plugin upgrade --grant-all-permissions rbd <new reference>` and `docker plugin enable rbd`, and set the
  node active again. One node at a time.
- **Grow a volume:** stop the service (`docker service scale <service>=0`) and wait until
  `rbd status <pool>/<namespace>/<volume>` shows no watchers. Then, from any machine with Ceph admin access, run
  `rbd resize --pool <pool> --namespace <namespace> --image <volume> --size <new size>`. Start the service again
  and, on the node where it runs, grow ext4 online with
  `resize2fs "$(findmnt -no SOURCE /var/lib/docker/plugins/<id>/propagated-mount/<volume>)"`.
- **Empty the trash:** nothing deletes removed volumes after their 7 days. Run
  `rbd trash purge --pool rbd --namespace docker` or schedule it
  (`rbd trash purge schedule add --pool rbd --namespace docker 1d`).
- **Monitoring:** each mounted volume is a filesystem at `/var/lib/docker/plugins/<id>/propagated-mount/<volume>`
  (`fstype="ext4"`; the plugin ID changes when it is reinstalled). node_exporter ignores everything under
  `/var/lib/docker/` by default, so start it with
  `--collector.filesystem.mount-points-exclude='^/(dev|proc|run/credentials/.+|sys|var/lib/docker/(containers|overlay2)/.+|var/lib/containers/storage/.+)($|/)'`
  and alert on `mountpoint=~".+/propagated-mount/.+"`. Alert well before a volume is full: growing it means
  stopping the service.
- **Backups:** see [Limitations](#limitations). Do not `fsfreeze` the mount point: a container that stops while
  its filesystem is frozen leaves a volume that cannot be released until it is thawed. Anything that keeps files
  open under the host path makes the unmount fail while it runs.

### Troubleshooting

- **The plugin is enabled but not running:** dockerd sometimes fails to restart a plugin process that died, and
  ignores the error. Recover with `docker plugin disable -f rbd && docker plugin enable rbd`. Running containers
  keep their volumes, and the mapping is released when they stop.
- **A volume will not mount after its first use** (`no ext4 filesystem on the image`): its creation was
  interrupted. `docker volume rm` it and deploy again.
- **A volume will not start anywhere** (`Read-only file system`: another node holds the lock):
  `rbd status rbd/docker/<volume>` shows the holder as a watcher. On that node,
  `docker plugin disable -f rbd && docker plugin enable rbd` releases every mapping that nothing uses. If the
  volume is still mounted there with no container, run
  `umount /var/lib/docker/plugins/<id>/propagated-mount/<volume>` first.

## Performance

On three small nodes (Intel N100, one SATA SSD OSD each, replica 3, 2.5 GbE), an ext4 volume from this plugin
writes within 3 % of CephFS and is clearly faster where single-writer services feel it. CephFS keeps an edge on
reads:

| Median of three rounds | CephFS | RBD volume (ext4) |
|---|---|---|
| SQLite commits/s (WAL, `synchronous=FULL`) | 383 | **533** |
| Create / delete 10,000 files | 4.4 s / 3.5 s | **0.7 s / 0.2 s** |
| `fdatasync` latency, median | 1.16 ms | 1.17 ms |
| Sequential write / read (MiB/s) | **300** / **469** | 292 / 406 |
| Random write / read, 4k QD16 (IOPS) | 5,242 / **25,178** | 4,925 / 20,272 |

Bold marks the differences whose ranges across rounds do not overlap. The method, the test system, the XFS and
Btrfs results and the scripts to run it yourself are in [benchmark/](benchmark/README.md).

## Contributing

Issues and pull requests are welcome. Before you open one:

- Read [AGENTS.md](AGENTS.md): it lists the invariants that keep two nodes from mounting one filesystem. They
  apply to people too.
- Before proposing a different design, read the [architecture decision records](docs/adr/): why a dedicated
  plugin instead of Ceph-CSI, why the kernel client instead of librbd, and why the `rbd` command instead of the
  Python bindings.
- Run `python3 -I test_rbd_volume.py` (no root, no Ceph, about 10 s). It exercises the plugin over its real Unix
  socket with fake `rbd`, `mkfs`, `blkid` and `mount` binaries, and must print `ok`. A bug fix starts with a check
  there that fails on the current code.
- Run `pre-commit run --all-files`: ruff (lint and format), pyright and the file hygiene hooks, the same checks as
  CI. `pre-commit install` runs them on every commit.
- Test live only on a pool or namespace that holds no real data. Record the host's mount count
  (`wc -l /proc/1/mountinfo`) before and after every plugin enable, disable, restart or kill, and stop if it grows:
  a recursive or shared bind of `/sys` in `config.json` once multiplied the host's mounts on every enable.
- Keep the English and Spanish documentation in step: change both in the same pull request.

### Build

The rootfs is `ubuntu:24.04` with the official Ceph client (`CEPH_VERSION` build argument, default 21.2.1):

```sh
docker build -t rbd-rootfs .
mkdir -p build/rootfs && docker export "$(docker create rbd-rootfs true)" | tar -x -C build/rootfs
cp config.json build/ && docker plugin create docker-volume-rbd build
```

Releases are built by `.github/workflows/release.yml`: a `vX.Y.Z` tag pushes `X.Y.Z-<arch>` to GHCR.

## License

[MIT](LICENSE)
