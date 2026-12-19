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
- Containers on the same node share one mapping (reference count per mount ID, persisted across restarts).
- `Mount` never formats. `mkfs.ext4` only runs in `Create`, on an image it has just created.
- `docker volume rm` moves the image to the RBD trash for 7 days (`rbd trash restore` brings it back).
  It is refused while another node holds the lock. `docker volume prune` never touches plugin volumes.
- Every Ceph call is bounded (10 s timeouts, `Mount` under 25 s; dockerd gives up after 30 s). If Ceph is
  down, Docker gets errors instead of hanging.
- On start, the plugin keeps live mounts and releases stray mappings.
- Volumes are ext4, mounted with `discard`: deleted files return their space to Ceph.

## Requirements

- A Linux Docker host with the `rbd` kernel module loaded at boot (`echo rbd > /etc/modules-load.d/rbd.conf`)
  and network access to the Ceph MONs and OSDs. It does not need to be a Ceph node.
- Ceph prerequisites, once per cluster:

  ```sh
  rbd pool init rbd                    # writes rbd_info; namespace-scoped users get EPERM without it
  rbd namespace create rbd/docker
  ceph auth get-or-create client.docker-rbd mon 'profile rbd' osd 'profile rbd pool=rbd namespace=docker'
  ```

- On every node: `ceph.conf` and `ceph.client.docker-rbd.keyring` (mode 0600) in `/etc/ceph`.

## Install

Plugins are single-architecture, so each tag carries its architecture (`amd64` or `arm64`).
Install the same plugin on every node, with the same alias:

```sh
docker plugin install --alias rbd --grant-all-permissions ghcr.io/cdalvaro/docker-volume-rbd:1.0.0-amd64
```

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

## Operations

- **Upgrade the plugin:** Docker only upgrades a disabled plugin, and refuses to disable it while volumes are
  in use. Drain the node first, then `docker plugin disable rbd`, `docker plugin upgrade rbd <new reference>`,
  `docker plugin enable rbd`, and set the node active again.
- **Plugin enabled but not running:** dockerd sometimes fails to restart a plugin process that died, and ignores
  the error. Recover with `docker plugin disable -f rbd && docker plugin enable rbd`. Running containers keep
  their volumes, and the mapping is released when they stop.
- **Failover after a hard node failure** takes about 35–50 s: Swarm marks the node down after ~15 s, and the RBD
  lock frees when the dead client's watch expires (~30 s). A planned move only costs the container's stop time.
- **Monitoring:** node_exporter reports each mounted volume as
  `mountpoint="/var/lib/docker/plugins/<id>/propagated-mount/<volume>"` with `fstype="ext4"`. Alert on usage
  from there; the plugin ID changes when it is reinstalled.
- **Backups:** RBD snapshots, `rbd export` and `rbd resize` are refused while a volume is mounted, because the
  exclusive holder never releases the lock. Back up at file level from the node that mounts the volume
  (`fsfreeze` the mount point for a consistent copy), or offline.

## Limits

- One writer per volume: `replicas: 1` and the default `stop-first` updates.
- No online resize or snapshots (see above).
- ext4 creates `lost+found` at the root: mount PostgreSQL 18+ at `/var/lib/postgresql` (older images: a
  subdirectory).
- The filesystem root is owned by root: non-root images must chown on start.
- A node that comes back after being blocklisted keeps a dead mapping until reboot or `rbd device unmap -o force`.

## Build

The rootfs is `ubuntu:24.04` with the official Ceph client (`CEPH_VERSION` build argument, default 21.2.1):

```sh
docker build -t rbd-rootfs .
mkdir -p build/rootfs && docker export "$(docker create rbd-rootfs true)" | tar -x -C build/rootfs
cp config.json build/ && docker plugin create docker-volume-rbd build
```

Releases are built by `.github/workflows/release.yml`: a `vX.Y.Z` tag pushes `X.Y.Z-<arch>` (and
`latest-<arch>` for final releases) to GHCR.

## Development

`python3 -I test_rbd_volume.py` exercises the plugin over its real Unix socket with fake `rbd`, `mkfs`,
`blkid` and `mount` binaries. The fake `rbd device map` refuses an image already mapped elsewhere, as
`-o exclusive` does.

Live tests belong on a test namespace. Gate every plugin enable, disable, restart or kill on the host's mount
count (`wc -l /proc/1/mountinfo`): it must not grow. A recursive or shared bind of `/sys` in `config.json` once
multiplied the host's mounts on every enable.

## License

[MIT](LICENSE)
