# ADR 0001: A dedicated volume plugin instead of Ceph-CSI or an existing plugin

**Status:** accepted, 2026-12-19. Evidence re-checked on 2026-12-21.

## Context

Single-writer services on Docker Swarm (databases, SQLite applications) need a block volume that follows their
task from node to node and is never mounted by two nodes at once. CephFS works as shared storage but is slow for
these workloads (see [Performance](../../README.md#performance)).

## Decision

Write a small plugin for the Docker volume plugin API (`docker.volumedriver/1.0`): one Python file, standard
library only, on top of the official Ceph client.

## Alternatives considered

**Ceph-CSI through Swarm cluster volumes.** Docker 23.0 added CSI support to Swarm, with drivers packaged as
Docker plugins. Ceph-CSI does not work there yet:

- Two Swarm bugs block it, both still open: [moby/swarmkit#3215](https://github.com/moby/swarmkit/issues/3215)
  (plugin names with image tags are not resolved) and [moby/moby#49780](https://github.com/moby/moby/issues/49780)
  (Swarm and Ceph-CSI read the CSI staging path differently).
- Swarm support in Ceph-CSI ([ceph/ceph-csi#3769](https://github.com/ceph/ceph-csi/issues/3769)) was requested in
  April 2023 and is still open. The furthest attempt (November 2025) needs patched builds of swarmkit and Ceph-CSI,
  is described by its author as far from production use, and has RBD mappings that get stuck on unstage.
- Ceph-CSI leaves single-node access to the orchestrator: fencing with RBD's exclusive lock is an open request
  ([ceph/ceph-csi#578](https://github.com/ceph/ceph-csi/issues/578)). This plugin wants that guarantee from Ceph
  itself ([ADR 0002](0002-krbd-exclusive.md)).
- Repackaging the Ceph-CSI image, hardened builds included, changes none of the above.

**Existing Docker volume plugins for RBD.**

- [wetopi/docker-volume-rbd](https://github.com/wetopi/docker-volume-rbd), the most used one (reviewed on
  2026-12-19): `master` does not build (4.1.0 is a tag outside the branch); no fencing (it only warns about other
  watchers); no per-container reference count (issues #16 and #22: failed remaps, leaked mappings); unmount errors
  are swallowed; no Ceph timeouts, so dockerd hangs while Ceph is down (#32); uses `client.admin`; no commits since
  February 2024.
- REX-Ray, yp-engineering/rbd-docker-plugin, flaviostutz/cepher and djmaze/docker-volume-ceph-rbd are abandoned.
  The last one has had no commits since 2017 and its README says it does not lock volumes.

## Consequences

- We own the code, so it stays small and readable: one file, the invariants in [AGENTS.md](../../AGENTS.md) and a
  hermetic test.
- The plugin API has no attach/detach step, so the plugin has to provide fencing and reference counting itself.
- Revisit when Swarm fixes the two bugs above and Ceph-CSI ships Swarm packaging. On Kubernetes, use Ceph-CSI: the
  images are plain RBD images with ext4 on the whole device.
