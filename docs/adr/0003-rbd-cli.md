# ADR 0003: The `rbd` command line in bounded subprocesses instead of the Python bindings

**Status:** accepted, 2026-12-19. Evidence re-checked on 2026-12-21.

## Context

The plugin needs eight RBD operations: `create`, `info`, `ls`, `rm`, `trash mv`, `device map`, `device unmap` and
`device list`. Ceph ships Python bindings for librados and librbd (`python3-rados`, `python3-rbd`).

dockerd gives up on a plugin call after 30 seconds, and a call that hangs while Ceph is down must not hang dockerd
([AGENTS.md](../../AGENTS.md), invariant 5).

## Decision

Run the `rbd` command in a subprocess for every operation, with Ceph's own 10-second timeouts and a deadline that
kills the process 25 seconds after the call started.

## Alternatives considered

**The Python bindings.**

- **They cannot map a kernel device.** The bindings have no krbd `map`, `unmap` or device list
  ([`src/pybind/rbd/rbd.pyx`](https://github.com/ceph/ceph/blob/main/src/pybind/rbd/rbd.pyx)). Ceph-CSI uses
  go-ceph for the rest but also runs the `rbd` command to list and map devices
  ([`internal/rbd/rbd_attach.go`](https://github.com/ceph/ceph-csi/blob/devel/internal/rbd/rbd_attach.go)). The
  bindings would only replace `create`, `info`, `ls`, `rm` and `trash mv`, which are rare calls, and the plugin
  would end up with two ways of talking to Ceph.
- **A subprocess can always be killed.** A call stuck inside librados, in the plugin's own process, cannot be
  cancelled, and a crash in the C library takes the plugin down with it. A stuck `rbd` process is killed at the
  deadline, and only that call fails.
- **Standard library only.** The bindings would add packages that must match the Ceph client version, plus a
  long-lived cluster connection to keep alive across Ceph restarts. The command line reads `ceph.conf` and the
  keyring on every call.
- **A hermetic test.** `test_rbd_volume.py` fakes the `rbd` binary, so the whole plugin is tested without Ceph.

## Consequences

- One process per Ceph call. That costs little: the plugin only calls Ceph when Docker creates, inspects, lists,
  mounts, unmounts or removes a volume, when the plugin starts, and when the periodic sweep releases a volume.
- The plugin depends on the command's exit codes (2: not found, 17: already exists, 22: not mapped) and on its JSON
  output. The test covers them.
- Revisit if the bindings learn to map krbd devices, or if the plugin ever needs Ceph calls on a hot path.
