# ADR 0002: The kernel RBD client, mapped exclusive, instead of librbd

**Status:** accepted, 2026-12-19. Evidence re-checked on 2026-12-21.

## Context

A volume must never be mounted by two nodes at once, also when a node dies or loses the network. Mounted volumes
must also survive the plugin crashing, restarting or being upgraded.

Docker needs a block device to mount ext4. There are two ways to get one from an RBD image:

- **krbd**, the kernel client: `rbd device map`.
- **rbd-nbd**, librbd in user space behind an NBD device: one `rbd-nbd` process per mapped volume.

## Decision

Map with krbd, `-o exclusive` and a finite `lock_timeout`. A live holder refuses to give up the lock, so a second
node's map fails with `EROFS`. A dead holder is blocklisted and its lock broken once its watch expires.

## Alternatives considered

**librbd through rbd-nbd.**

- **A plugin restart would break every mounted volume.** The `rbd-nbd` processes would live inside the plugin.
  Restarting or upgrading it kills them all, and every container on the node gets I/O errors (Ceph-CSI,
  [rbd-volume-healer.md](https://github.com/ceph/ceph-csi/blob/devel/docs/design/proposals/rbd-volume-healer.md)).
  Ceph-CSI's remedy, the volume healer, rebuilds the mappings from Kubernetes `VolumeAttachment` objects, which do
  not exist in Docker. With krbd the mapping belongs to the kernel: dockerd restarts a crashed plugin without
  unmounting anything, and mounted volumes keep working.
- **Ceph-CSI marks rbd-nbd as Alpha**, not recommended for production
  ([rbd-nbd.md](https://github.com/ceph/ceph-csi/blob/devel/docs/design/proposals/rbd-nbd.md)).
- **The kernel client is not missing anything we need.** Kernels in current distributions (tested on 6.12) map
  images with all of Ceph's default features: layering, exclusive-lock, object-map, fast-diff and deep-flatten.
  krbd does not support journaling, which this plugin does not use.

## Consequences

- Fencing comes from the kernel, not from this process ([AGENTS.md](../../AGENTS.md), invariant 1).
- No snapshots or resizes while a volume is mounted: krbd does not serve the requests that librbd forwards to the
  lock holder, and the exclusive holder never releases the lock. librbd would probably allow online snapshots; it
  is untested, and rbd-nbd's restart problem would have to be solved first.
- New RBD features reach krbd with the kernel, and a kernel upgrade means a reboot (drain the node first).
- krbd has no request timeout: while Ceph is down, containers block on I/O until it is back.
- Linux only.
