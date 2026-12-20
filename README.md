# docker-volume-rbd

Docker volume plugin for Ceph RBD, built for Swarm: a volume follows its task from node to node
and is **never mounted by two nodes at once**. It is one stdlib Python file (`rbd_volume.py`) on top of the
official Ceph client.

## How it stays safe

Every image is mapped with krbd `-o exclusive`, so the guarantee comes from the kernel, not from this process:

- **Live holder:** it refuses to hand over the lock. A second node's map fails with `EROFS`
  (`peer will not release lock`). The volume is unavailable there, never mounted twice.
- **Dead holder:** once its watch expires (~30 s), the new node **blocklists** it and breaks the lock.
  The first attempts fail, then Swarm's task retry gets the volume.
- **The fence expires.** A blocklist entry lasts `mon_osd_blocklist_default_expire`: one hour by default. A node
  that was cut off but kept running still has its writes queued in the kernel, and sends them once it is back
  and no longer blocklisted, on top of a filesystem that another node has mounted. Lengthen the fence (see
  Requirements) and reboot a node that was isolated before you reconnect it.
- Containers on the same node share one mapping (one reference per `Mount` call, persisted across restarts).
- `Mount` never formats. `mkfs.ext4` only runs in `Create`, on an image it has just created.
- `docker volume rm` moves the image to the RBD trash, where it cannot be purged for 7 days (`rbd trash restore`
  brings it back). Nothing deletes it afterwards: run `rbd trash purge rbd/docker` or schedule it
  (`rbd trash purge schedule add --pool rbd --namespace docker 1d`).
  It is refused while another node holds the lock. `docker volume prune` never touches plugin volumes.
- Every Ceph command is bounded (10 s timeouts) and every step of a call is killed 25 s after the call started.
  dockerd gives up after 30 s when the plugin was enabled with `docker plugin enable`, after 1 to 2 minutes
  otherwise. If Ceph is down, Docker gets errors instead of hanging. Containers that already have a volume do
  block on I/O until Ceph is back: krbd has no request timeout.
- On start, the plugin keeps live mounts and releases stray mappings. Every minute it also releases the volumes
  that no container uses but Docker never asked to unmount: Docker does not retry a failed unmount and sends
  none for the containers it kills when the daemon restarts.
- Volumes are ext4, mounted with `discard`: deleted files return their space to Ceph.

## Requirements

- A Linux Docker host with the `rbd` kernel module loaded at boot (`echo rbd > /etc/modules-load.d/rbd.conf`)
  and network access to the Ceph MONs and OSDs. It does not need to be a Ceph node.
- Ceph prerequisites, once per cluster:

  ```sh
  rbd pool init rbd                    # writes rbd_info; namespace-scoped users get EPERM without it
  rbd namespace create rbd/docker
  ceph auth get-or-create client.docker-rbd mon 'profile rbd' osd 'profile rbd pool=rbd namespace=docker'
  ceph config set mon mon_osd_blocklist_default_expire 86400    # keep a fenced node fenced for a day, not an hour
  ```

- On every node: `ceph.conf` and `ceph.client.docker-rbd.keyring` (mode 0600) in `/etc/ceph`.

## Install

Plugins are single-architecture, so each tag carries its architecture (`amd64` or `arm64`).
Install the same plugin on every node, with the same alias:

```sh
docker plugin install --alias rbd --grant-all-permissions ghcr.io/cdalvaro/docker-volume-rbd:1.0.0-amd64
```

The permissions it asks for (`CAP_SYS_ADMIN`, every device, the host's `/dev` and `/sys`, host networking) make it
as powerful as root on the node, like any plugin that maps and mounts block devices.

Settings, at install time or with `docker plugin set` while disabled:

| Setting | Default | |
|---|---|---|
| `RBD_USER` | `docker-rbd` | Ceph user (`client.<user>`) |
| `RBD_POOL` | `rbd` | Pool |
| `RBD_NAMESPACE` | `docker` | Namespace; every image in it is a volume |
| `ceph.source` | `/etc/ceph` | Host directory with `ceph.conf` and the keyring (e.g. `/var/snap/microceph/current/conf`) |

## Use

```yaml
services:
  app:
    deploy:
      replicas: 1            # one writer
    volumes:
      - data:/data
volumes:
  data:
    driver: rbd
    driver_opts:
      size: 10G              # default 1G; thin-provisioned
```

Or by hand: `docker volume create -d rbd -o size=10G data`.

Volumes are formatted without ext4's 5 % root reserve (`mkfs.ext4 -m 0`), so the service gets everything the
filesystem has. ext4's own metadata and journal still take 2 to 5 % of `size`, more on small volumes: a 10G
volume offers 9.7G. Volumes created by a release candidate keep the reserve. To remove it without unmounting, run
`tune2fs -m 0 "$(findmnt -no SOURCE /var/lib/docker/plugins/<id>/propagated-mount/<volume>)"` on the node that has
the volume mounted.

## Operations

- **Upgrade the plugin:** Docker only upgrades a disabled plugin, and refuses to disable it while the node knows
  any of its volumes, mounted or not. Drain the node first, then `docker plugin disable -f rbd`,
  `docker plugin upgrade --grant-all-permissions rbd <new reference>`, `docker plugin enable rbd`, and set the
  node active again.
- **Plugin enabled but not running:** dockerd sometimes fails to restart a plugin process that died, and ignores
  the error. Recover with `docker plugin disable -f rbd && docker plugin enable rbd`. Running containers keep
  their volumes, and the mapping is released when they stop.
- **Failover after a hard node failure** takes about 35–50 s when the lost node only ran Docker: Swarm marks it
  down after ~15 s, and the RBD lock frees when the dead client's watch expires (~30 s). When the lost node also
  ran Ceph OSDs, Ceph first has to mark them down (20–30 s) and the 30 s watch timer starts again for the images
  whose header object they served: allow 60–90 s. A planned move only costs the container's stop time.
- **Monitoring:** each mounted volume is a filesystem at
  `/var/lib/docker/plugins/<id>/propagated-mount/<volume>` (`fstype="ext4"`; the plugin ID changes when it is
  reinstalled). node_exporter ignores everything under `/var/lib/docker/` by default, so start it with
  `--collector.filesystem.mount-points-exclude='^/(dev|proc|run/credentials/.+|sys|var/lib/docker/(containers|overlay2)/.+|var/lib/containers/storage/.+)($|/)'`
  and alert on `mountpoint=~".+/propagated-mount/.+"`.
- **Backups:** RBD snapshots and `rbd resize` are refused while a volume is mounted, because the exclusive holder
  never releases the lock. `rbd export` is not refused, but it copies a moving target: never use it on a mounted
  volume. Back up with the application's own tool from inside the container (`pg_dump`, `sqlite3 .backup`), or
  offline. Do not `fsfreeze` the mount point: a container that stops while its filesystem is frozen leaves a
  volume that cannot be released until it is thawed. Anything that keeps files open under the host path makes the
  unmount fail while it runs.

- **A volume that will not mount after its first use** (`no ext4 filesystem on the image`): its creation was
  interrupted. `docker volume rm` it and deploy again.

- **A volume that will not start anywhere** (`Read-only file system`: another node holds the lock):
  `rbd status rbd/docker/<volume>` shows the holder as a watcher. On that node,
  `docker plugin disable -f rbd && docker plugin enable rbd` releases every mapping that nothing uses; if the
  volume is still mounted there with no container, `umount /var/lib/docker/plugins/<id>/propagated-mount/<volume>`
  first.

## Limits

- One writer per volume: `replicas: 1` and the default `stop-first` updates.
- No online resize or snapshots (see above).
- ext4 creates `lost+found` at the root: mount PostgreSQL 18+ at `/var/lib/postgresql` (older images: a
  subdirectory). For the same reason Docker never copies the image's files into a new volume: it only seeds
  empty ones.
- The filesystem root is owned by root: non-root images must chown on start.
- A node that was fenced while it kept running has dead mappings: all its RBD volumes fail with I/O errors, and
  new mounts fail too (`Cannot send after transport endpoint shutdown`) until the containers on the dead ones stop.
  Reboot it before the blocklist entry expires (see "How it stays safe").

## Build

The rootfs is `ubuntu:24.04` with the official Ceph client (`CEPH_VERSION` build argument, default 21.2.1):

```sh
docker build -t rbd-rootfs .
mkdir -p build/rootfs && docker export "$(docker create rbd-rootfs true)" | tar -x -C build/rootfs
cp config.json build/ && docker plugin create docker-volume-rbd build
```

Releases are built by `.github/workflows/release.yml`: a `vX.Y.Z` tag pushes `X.Y.Z-<arch>` to GHCR. There is
no `latest` tag: pin a version.

## Development

`python3 -I test_rbd_volume.py` exercises the plugin over its real Unix socket with fake `rbd`, `mkfs`,
`blkid` and `mount` binaries. The fake `rbd device map` refuses an image already mapped elsewhere, as
`-o exclusive` does.

`pre-commit run --all-files` runs ruff (lint and format), pyright and the file hygiene hooks, the same checks as
CI. `pre-commit install` runs them on every commit.

Live tests belong on a test namespace. Gate every plugin enable, disable, restart or kill on the host's mount
count (`wc -l /proc/1/mountinfo`): it must not grow. A recursive or shared bind of `/sys` in `config.json` once
multiplied the host's mounts on every enable.

## License

[MIT](LICENSE)
