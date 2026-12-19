# AGENTS.md

Guidance for coding agents working on this repository.

## What this is

A Docker managed volume plugin (`docker.volumedriver/1.0`) that serves Ceph RBD images as ext4 volumes,
one node at a time.

- `rbd_volume.py`: the whole plugin, stdlib only, Python 3.12 (Ubuntu 24.04 rootfs).
- `config.json`: the plugin manifest (mounts, capabilities, settings).
- `Dockerfile`: the rootfs (official Ceph client from download.ceph.com).
- `test_rbd_volume.py`: the hermetic test.
- `.github/workflows/release.yml`: tests on pushes to `main` and on pull requests; `v*` tags publish
  per-architecture plugins to GHCR.

## Invariants: do not break these

1. **Fencing comes from the kernel.** Map with `-o exclusive` and a finite `lock_timeout`. Never drop
   `exclusive` or add a code path that mounts without it: that is how two nodes corrupt one filesystem.
2. **Never format on `Mount`.** `mkfs` only runs in `Create`, on an image created in that same call. A missing
   or unknown filesystem is an error, not an invitation to format.
3. **Unmap by image spec** (`pool/namespace/name`), never by `/dev/rbdN`: the kernel reuses device numbers.
   Exit code 22 means "not mapped here" and counts as success.
4. **Clean up a failed `map` as well as a failed mount.** A map can time out after the kernel has already
   created the device. Unmapping by spec in the error path prevents an orphan mapping that would hold the
   lock forever.
5. **Bound everything under dockerd's 30 s plugin timeout.** Every subprocess takes a deadline (`DEADLINE`);
   Ceph calls carry 10 s timeouts. A blocked plugin blocks Docker.
6. **Fail closed.** If unmount or unmap fails, return the error and keep the state. The volume stays
   unavailable on other nodes, which is correct; pretending it was released is not.
7. **`Remove` moves images to the RBD trash** (7-day expiry) and treats "not found" as success: every node
   keeps its own reference to drop.
8. **Bind `/dev` and `/sys` non-recursively with `private` propagation** in `config.json`. A recursive or shared
   bind replicated host mounts on every enable (tens of thousands of them) and starved a node.

## Change rules

- Keep it one file and stdlib only. Boring code with comments that say *why*.
- Bug fix: first add a check to `test_rbd_volume.py` that fails on the current code, then fix it.
- The public interface is the volume option `size` and the settings `RBD_USER`, `RBD_POOL`,
  `RBD_NAMESPACE` and `ceph.source`. Changing it is a major version.
- Never commit keyrings, `ceph.conf` from a real cluster, or tokens.

## Testing

- Always run `python3 -I test_rbd_volume.py` (no root, no Ceph). It must print `ok`.
- A live test needs a test pool or namespace that holds no real data. Record the host's
  `wc -l /proc/1/mountinfo` before and after every plugin enable, disable, restart or kill, and stop if it
  grows. Remove test volumes, plugins and blocklist entries afterwards.

## Releases

Semantic versioning. Push a `vX.Y.Z` tag (or `vX.Y.Z-rc.N`) and CI builds and pushes
`ghcr.io/<owner>/docker-volume-rbd:X.Y.Z-amd64` and `-arm64`. Only final releases also move `latest-<arch>`.
