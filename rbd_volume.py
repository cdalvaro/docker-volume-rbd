"""Docker volume plugin for Ceph RBD: one node mounts a volume at a time.

Safety comes from the kernel, not from this process: every image is mapped with
`-o exclusive`, so a live holder refuses to hand over the lock (the map fails
with EROFS) and a dead holder is blocklisted (fenced) before the new node takes
it. Anything this plugin gets wrong fails closed: the volume stays unavailable,
never mounted twice.
"""

import contextlib
import json
import os
import re
import signal
import subprocess
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler
from os.path import ismount
from socketserver import ThreadingMixIn, UnixStreamServer

POOL = os.environ.get('RBD_POOL', 'rbd')
NAMESPACE = os.environ.get('RBD_NAMESPACE', 'docker')
ROOT = '/mnt/volumes'  # config.json propagatedmount
STATE = '/state/mounts.json'
SOCKET = '/run/docker/plugins/rbd.sock'
DEADLINE = 25  # dockerd abandons a call after 30 s once enabled with `docker plugin enable` (1-2 min otherwise)
JANITOR = 60  # seconds between attempts to release what dockerd will never ask us to release
VALID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}')
MKFS = ['mkfs.ext4', '-q', '-m', '0', '-E', 'nodiscard', '-e', 'remount-ro']  # -m 0: no root reserve on a data volume
# Fail fast instead of hanging dockerd when Ceph is unreachable.
CEPH = [
    '--id',
    os.environ.get('RBD_USER', 'docker-rbd'),
    '--client-mount-timeout',
    '10',
    '--rados-mon-op-timeout',
    '10',
    '--rados-osd-op-timeout',
    '10',
]
# lock_timeout < DEADLINE: a dead holder's watch takes ~30 s to expire, so the
# first attempts fail cleanly and Swarm's task retry gets the volume.
MAP_OPTS = 'exclusive,noudev,lock_timeout=15,mount_timeout=10'

state = {}  # volume -> [mount ids] of containers using it on this node
locks = defaultdict(threading.Lock)  # one per volume
save_lock = threading.Lock()
unreleased = set()  # volumes sweep() already complained about


class Error(Exception):
    pass


def log(*msg):
    print(*msg, flush=True)


def run(args, deadline, ok=(0,), label=None):
    label = label or ' '.join(args[:3])
    try:
        p = subprocess.run(
            args, capture_output=True, text=True, timeout=max(1, deadline - time.monotonic()), check=False
        )
    except subprocess.TimeoutExpired:
        raise Error(f'{label}: timed out') from None
    if p.returncode not in ok:
        # One line for the journal, without rbd's harmless warning (no CAP_NET_ADMIN, noudev mapping).
        err = ' | '.join(l for l in p.stderr.strip().splitlines() if 'udev buffer size' not in l)
        raise Error(f'{label}: {err or f"exit {p.returncode}"}')
    return p


def rbd(*args, deadline, ok=(0,)):
    return run(['rbd', *CEPH, *args], deadline, ok, label=f'rbd {" ".join(args[:2])}')


def deadline():
    return time.monotonic() + DEADLINE


def spec(name):
    return '/'.join(filter(None, (POOL, NAMESPACE, name)))


def mountpoint(name):
    return os.path.join(ROOT, name)


def save():
    with save_lock:
        # One C call: no thread can change `state` halfway (json.dump runs bytecode between items and can be torn).
        data = json.dumps(state)
        try:
            tmp = STATE + '.tmp'
            with open(tmp, 'w') as f:
                f.write(data)
            os.replace(tmp, STATE)
        except OSError as e:
            # A full or read-only disk must not fail a mount that happened: the kernel is the truth and
            # reconcile() copes with a stale file.
            log(f'state not saved: {e}')


@contextlib.contextmanager
def locked(name, dl):
    # Only for Mount: one that starts after dockerd stopped waiting mounts for nobody. Everything else may be late.
    if not locks[name].acquire(timeout=max(0, dl - time.monotonic())):
        raise Error(f'{name}: busy with another call')
    try:
        yield
    finally:
        locks[name].release()


def exists(name, dl):
    return rbd('info', spec(name), deadline=dl, ok=(0, 2)).returncode == 0  # 2 = ENOENT


def map_image(name, dl):
    return rbd('device', 'map', '-o', MAP_OPTS, spec(name), deadline=dl).stdout.strip()


def unmap(name, dl):
    # By image spec, never by /dev/rbdN: the kernel reuses device numbers.
    rbd('device', 'unmap', '-o', 'noudev', spec(name), deadline=dl, ok=(0, 22))  # 22 = not mapped


def release(name, dl):
    """Unmount and unmap. Raises while something still uses the volume: the state and the lock stay here."""
    if ismount(mountpoint(name)):
        try:
            run(['umount', mountpoint(name)], dl)  # EBUSY keeps the lock: unavailable, not corrupt
        except Error:
            if ismount(mountpoint(name)):  # umount(2) cannot be interrupted: one that timed out may still have finished
                raise
    unmap(name, dl)
    state.pop(name, None)
    unreleased.discard(name)  # released by any path: sweep() complains again the next time it gets stuck
    save()
    with contextlib.suppress(OSError):
        os.rmdir(mountpoint(name))


def create(name, opts):
    size = opts.pop('size', '1G')
    if opts:
        raise Error(f'unknown options: {", ".join(sorted(opts))}')
    with locks[name]:
        dl = deadline()
        if exists(name, dl):
            return
        if rbd('create', '--size', size, spec(name), deadline=dl, ok=(0, 17)).returncode == 17:
            return  # EEXIST: another node won the race; never format it
        failure = None
        try:
            run([*MKFS, map_image(name, dl)], dl)
        except Exception as e:  # whatever failed, the unmap below must still run  # noqa: BLE001
            failure = e
        try:
            unmap(name, deadline())  # also when map timed out after the kernel created the device
        except Exception as e:  # OSError too
            # Still mapped, with the lock: record it for the janitor, as after a failed Mount cleanup. No rbd rm: it
            # fails on our own watcher, and mkfs may well have finished (a retried Create then finds the image).
            if failure:  # the unmap error is what gets returned: keep the original cause in the journal
                log(f'{name}: create failed: {failure}')
            log(f'{name}: cleanup failed: {e}')
            state[name] = []
            save()
            raise
        if failure:
            rbd('rm', spec(name), deadline=deadline(), ok=(0, 2))  # only the image created above
            raise failure


def mount(name, mount_id):
    dl = deadline()
    with locked(name, dl):
        ids = state.get(name)
        if ids is not None and ismount(mountpoint(name)):
            # One entry per Mount, duplicates included: dockerd repeats the ID of a running container
            # (docker cp) and sends one Unmount for each Mount.
            ids.append(mount_id)
            save()
            return mountpoint(name)
        if ids is not None:  # stale: a previous unmount half failed; finish it first
            unmap(name, dl)
            del state[name]
            save()
        try:
            device = map_image(name, dl)
            fstype = run(['blkid', '-p', '-o', 'value', '-s', 'TYPE', device], dl, ok=(0, 2)).stdout.strip()
            if fstype != 'ext4':
                raise Error(f'{name}: no ext4 filesystem on the image, refusing to mount')
            os.makedirs(mountpoint(name), exist_ok=True)
            # discard: deletes return space to Ceph (thin images track real usage)
            run(['mount', '-t', 'ext4', '-o', 'noatime,discard', device, mountpoint(name)], dl)
        except Exception:
            try:
                release(name, deadline())  # also unmounts: a mount(2) that timed out may still have completed
            except Exception as e:  # OSError too: fork/exec fails on a loaded node  # noqa: BLE001
                log(f'{name}: cleanup failed: {e}')
                state[name] = []  # still mapped: the next Mount adopts or releases it, and so does the janitor
                save()
            raise
        state[name] = [mount_id]
        save()
        return mountpoint(name)


def unmount(name, mount_id):
    with locks[name]:
        ids = state.get(name)
        if ids is None:
            return
        if mount_id in ids:
            ids.remove(mount_id)
            save()  # before release(): if it fails, a restart must not bring this ID back and pin the volume
        if not ids:
            release(name, deadline())


def path(name):
    return mountpoint(name) if name in state and ismount(mountpoint(name)) else ''


def get(name):
    if name not in state and not exists(name, deadline()):
        raise Error(f'{name}: no such volume')
    return {'Name': name, 'Mountpoint': path(name)}


def list_volumes():
    names = json.loads(rbd('ls', '--format', 'json', spec(''), deadline=deadline()).stdout or '[]')
    return [{'Name': n, 'Mountpoint': path(n)} for n in names]


def remove(name):
    with locks[name]:
        if name in state:
            raise Error(f'{name}: mounted on this node')
        # Recoverable for a week with `rbd trash restore`; fails while another node holds the lock.
        # ENOENT is success: every node that used the volume keeps its own reference to remove.
        rbd('trash', 'mv', '--expires-at', '7 days', spec(name), deadline=deadline(), ok=(0, 2))


def reconcile():
    """After a restart or reboot, keep what is still mounted and release stray mappings."""
    try:
        with open(STATE) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    dl = time.monotonic() + 60
    for d in json.loads(rbd('device', 'list', '--format', 'json', deadline=dl).stdout or '[]'):
        name = d['name']
        if (d['pool'], d['namespace']) != (POOL, NAMESPACE):
            continue
        if not ismount(mountpoint(name)):
            try:
                unmap(name, dl)
                continue
            except Error as e:
                log(f'{name}: stray mapping kept: {e}')
        state[name] = saved.get(name, [])
    save()


def sweep():
    """Release the volumes that nobody will ask us to release.

    dockerd logs a failed Unmount and never retries it, and sends none for the containers it kills when it
    restarts. Such a volume would keep its exclusive lock on this node until someone mounted it here again.
    """
    for name in list(state):
        if not locks[name].acquire(blocking=False):
            continue  # a call is working on it
        try:
            ids = state.get(name)
            if ids is not None and not (ids and ismount(mountpoint(name))):  # nobody recorded, or not mounted here
                release(name, deadline())  # EBUSY while a container still has it open: try again next time
                log(f'{name}: released, no container was using it')
        except Exception as e:  # the janitor survives anything and tries again next round  # noqa: BLE001
            if name not in unreleased:
                unreleased.add(name)
                log(f'{name}: not released yet: {e}')
        else:
            unreleased.discard(name)
        finally:
            locks[name].release()


def janitor():
    while True:
        time.sleep(JANITOR)
        sweep()


def volume_name(req):
    name = req.get('Name') or ''
    if not VALID.fullmatch(name):
        raise Error(f'invalid volume name {name!r}')
    return name


ROUTES = {
    '/Plugin.Activate': lambda r: {'Implements': ['VolumeDriver']},
    '/VolumeDriver.Capabilities': lambda r: {'Capabilities': {'Scope': 'global'}},
    '/VolumeDriver.Create': lambda r: create(volume_name(r), dict(r.get('Opts') or {})) or {},
    '/VolumeDriver.Remove': lambda r: remove(volume_name(r)) or {},
    '/VolumeDriver.Mount': lambda r: {'Mountpoint': mount(volume_name(r), r.get('ID') or '')},
    '/VolumeDriver.Unmount': lambda r: unmount(volume_name(r), r.get('ID') or '') or {},
    '/VolumeDriver.Path': lambda r: {'Mountpoint': path(volume_name(r))},
    '/VolumeDriver.Get': lambda r: {'Volume': get(volume_name(r))},
    '/VolumeDriver.List': lambda r: {'Volumes': list_volumes()},
}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        req = {}
        try:
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            req = json.loads(body or b'{}') or {}
            resp = ROUTES[self.path](req)
        except Exception as e:  # dockerd always gets an answer  # noqa: BLE001
            log(f'{self.path}: {e!r}')
            resp = {'Err': str(e) or repr(e)}
        data = json.dumps(resp).encode()
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'application/vnd.docker.plugins.v1+json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError as e:
            log(f'{self.path}: caller hung up before the answer: {e}')
            # dockerd gave up (its own timeout): for it this mount failed, so it will never unmount it.
            if self.path == '/VolumeDriver.Mount' and 'Err' not in resp:
                try:
                    unmount(req['Name'], req.get('ID') or '')
                except Error as e:
                    log(f'{req["Name"]}: could not undo the mount: {e}')  # sweep() keeps trying

    def log_message(self, format, *args):
        pass


class Server(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128  # calls wait here while reconcile() runs


def main():
    os.makedirs(ROOT, exist_ok=True)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    # Listen first: dockerd disables a plugin whose socket does not accept connections ~10 s after it starts.
    server = Server(SOCKET, Handler)
    if threading.current_thread() is threading.main_thread():
        # As PID 1 of its PID namespace this process never receives a signal it has no handler for: without one,
        # `docker plugin disable` and every dockerd shutdown wait 10 s and end in SIGKILL.
        signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    reconcile()
    log(f'rbd volume plugin serving {spec("")} with {len(state)} mounted volume(s)')
    threading.Thread(target=janitor, daemon=True).start()
    server.serve_forever()


if __name__ == '__main__':
    main()
