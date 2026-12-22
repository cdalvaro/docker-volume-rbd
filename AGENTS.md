# AGENTS.md

Guidance for coding agents working on this repository.

## What this is

A Docker managed volume plugin (`docker.volumedriver/1.0`) that serves Ceph RBD images as ext4 volumes,
one node at a time.

- `rbd_volume.py`: the whole plugin, stdlib only, Python 3.12 (Ubuntu 24.04 rootfs).
- `config.json`: the plugin manifest (mounts, capabilities, settings).
- `Dockerfile`: the rootfs (official Ceph client from download.ceph.com).
- `test_rbd_volume.py`: the hermetic test.
- `.github/workflows/release.yml`: tests on pushes to `main` and on pull requests; `vX.Y.Z` tags publish
  per-architecture plugins to GHCR.
- `README.md` and `README.es.md`: the user documentation, in English and Spanish.
- `docs/adr/`: architecture decision records (Context, Decision, Alternatives considered, Consequences), English
  only. Status is `proposed`, `accepted` or `superseded by ADR NNNN`.
- `benchmark/`: the CephFS versus RBD benchmark (scripts, raw results, charts, and its own README in both languages).
- `social/`: the README banner, in light and dark variants, and the repository's social preview card
  (`social-card.svg`, rendered to the 1280×640 `social-card.png` that is uploaded in the repository settings).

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
5. **Never report a mount that dockerd has stopped waiting for.** Its limit is 30 s after `docker plugin enable`
   and 1 to 2 minutes after an install or a daemon restart. Every subprocess takes a deadline (`DEADLINE`, one per
   `Mount`, lock wait included); Ceph calls carry 10 s timeouts. `mount(2)` and `umount(2)` cannot be interrupted:
   after a timeout, look at what actually happened. A `Mount` whose answer cannot be delivered is undone.
6. **Fail closed.** If unmount or unmap fails, return the error and keep the state. The volume stays
   unavailable on other nodes, which is correct; pretending it was released is not. dockerd never retries an
   `Unmount`, so `sweep()` does: it only ever runs `umount` and `rbd unmap` without force. The kernel refuses the
   `unmap` while a container still uses the volume. It does not refuse the `umount`: the container has its own
   bind mount, so only the host-side mount goes away and the mapping (and the lock) stay until it stops.
7. **`Remove` moves images to the RBD trash** (7-day expiry) and treats "not found" as success: every node
   keeps its own reference to drop.
8. **Bind `/dev` and `/sys` non-recursively with `private` propagation** in `config.json`. A recursive or shared
   bind replicated host mounts on every enable (tens of thousands of them) and starved a node.
9. **One state entry per `Mount`, duplicates included.** dockerd repeats a running container's mount ID
   (`docker cp`) and sends one `Unmount` per `Mount`. A set would unmount the volume under the container.
10. **A call that answers with an error leaves nothing mounted or mapped**, or records it so that the next `Mount`
    and `sweep()` can finish the job. dockerd only unmounts what it was told is mounted.
11. **Listen on the socket before any slow startup work.** dockerd disables a plugin whose socket does not accept
    a connection within about 10 s of starting it; `reconcile()` runs after the socket exists.

## Change rules

- Keep it one file and stdlib only. Boring code with comments that say *why*.
- A change that reverses a decision in `docs/adr/` needs a new ADR that supersedes it. Never rewrite an accepted
  one; only its status line changes.
- Bug fix: first add a check to `test_rbd_volume.py` that fails on the current code, then fix it.
- The public interface is the volume option `size` and the settings `RBD_USER`, `RBD_POOL`,
  `RBD_NAMESPACE` and `ceph.source`. Changing it is a major version.
- Never commit keyrings, `ceph.conf` from a real cluster, or tokens.
- User documentation exists in English and Spanish (`README.md`/`README.es.md`, `benchmark/README.md`/
  `benchmark/README.es.md`). Change both languages in the same pull request. This file stays in English only.
- Benchmark numbers come from a real run: never edit them by hand. Rerun it and replace the raw results file,
  then regenerate the tables and the charts (`--charts`) with `benchmark/aggregate.py`.

## Testing

- Always run `python3 -I test_rbd_volume.py` (no root, no Ceph, about 10 s). It must print `ok`.
- Always run `pre-commit run --all-files` (ruff, ruff format, pyright and file hygiene). CI runs the same hooks.
- A live test needs a test pool or namespace that holds no real data. Record the host's
  `wc -l /proc/1/mountinfo` before and after every plugin enable, disable, restart or kill, and stop if it
  grows. Remove test volumes, plugins and blocklist entries afterwards.

## Releases

Semantic versioning. Changes to the public interface (above) are a major version. A new Ceph client
(`CEPH_VERSION`) is a patch for a Ceph point release and a minor for a new Ceph major, unless it stops working
with a Ceph release we supported, which is a major. A release that combines several changes takes the largest
bump. The release notes name the Ceph client version.

Push a `vX.Y.Z` tag (or `vX.Y.Z-rc.N`) and CI builds and pushes
`ghcr.io/<owner>/docker-volume-rbd:X.Y.Z-amd64` and `-arm64`. There is no `latest` tag: users pin a version.
