"""Hermetic check: the plugin over its real Unix socket, with fake rbd/mkfs/blkid/mount.

The fake `rbd device map` refuses an image that is already mapped anywhere (what
`-o exclusive` does), so double mounts show up as failures here.
Run: python3 -I test_rbd_volume.py
"""

import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

FAKE = r"""#!/usr/bin/env python3
import json, os, sys, time
db_path = os.environ['FAKE_DB']
tool, a = os.path.basename(sys.argv[0]), sys.argv[1:]
key = ([x for x in a if x in ('map', 'unmap')] or [tool])[0]
time.sleep(json.load(open(db_path))['before'].get(key, 0))  # a slow Ceph: nothing has happened yet
db = json.load(open(db_path))
def done(rc=0, out='', err=''):
    json.dump(db, open(db_path + '.new', 'w')); os.replace(db_path + '.new', db_path)
    time.sleep(db['after'].get(key, 0))  # mount(2)/umount(2) finish in the kernel even if the process is killed
    print(out, end=''); print(err, end='', file=sys.stderr); sys.exit(rc)
db['calls'].append([tool] + a)
if tool == 'rbd':
    while a[0].startswith('--'):
        a = a[2:]  # drop --id/--*-timeout pairs
    name = a[-1].split('/')[-1]
    if a[0] == 'info':
        done(0 if name in db['images'] and not name.startswith('late') else 2)  # late*: created by another node just now
    if a[0] == 'create':
        if name in db['images']: done(17, err='exists')
        db['images'][name] = None; done()
    if a[0] == 'rm':
        if name in db['maps']: done(16, err='image still has watchers')  # as on a real cluster: our own lock
        db['images'].pop(name, None); done()
    if a[0] == 'ls':
        done(out=json.dumps(sorted(db['images'])))
    if a[0] == 'trash':
        if name in db['maps']: done(16, err='cannot obtain exclusive lock')
        if name not in db['images']: done(2, err='No such file or directory')
        db['trash'].append(name); del db['images'][name]; done()
    if a[:2] == ['device', 'map']:
        if name in db['maps']:
            done(30, err='rbd: failed to set udev buffer size: (1) Operation not permitted\nrbd: map failed: peer will not release lock')
        dev = '/dev/rbd%d' % db['next']; db['next'] += 1
        db['maps'][name] = dev
        if name.startswith('race'): done(110, err='timed out after the kernel mapped it')
        done(out=dev + '\n')
    if a[:2] == ['device', 'unmap']:
        if db['maps'].get(name, 'other-node') == 'other-node': done(22, err='not a mapped image')  # only local devices
        if db['maps'][name] in list(db['mounts'].values()) + db['pins']: done(16, err='busy')  # pins: a container's own bind
        del db['maps'][name]; done()
    if a[:2] == ['device', 'list']:
        done(out=json.dumps([{'pool': 'rbd', 'namespace': 'docker', 'name': n, 'device': d}
                             for n, d in db['maps'].items() if d != 'other-node']))
by_dev = {d: n for n, d in db['maps'].items()}
if tool.startswith('mkfs.'):
    db['images'][by_dev[a[-1]]] = tool[5:]; done()
if tool == 'blkid':
    fs = db['images'][by_dev[a[-1]]]
    done(0, out=fs + '\n') if fs else done(2)
if tool == 'mount':
    db['mounts'][a[-1]] = a[-2]; done()
if tool == 'umount':
    if a[-1] in db['busy']: done(32, err='target is busy')
    del db['mounts'][a[-1]]; done()
done(99, err='fake: unhandled')
"""

tmp = tempfile.mkdtemp()
bindir = os.path.join(tmp, 'bin')
os.makedirs(bindir)
with open(os.path.join(bindir, 'fake'), 'w') as f:
    f.write(FAKE)
os.chmod(os.path.join(bindir, 'fake'), 0o755)
for tool in ('rbd', 'mkfs.ext4', 'blkid', 'mount', 'umount'):
    os.symlink('fake', os.path.join(bindir, tool))
os.environ['PATH'] = bindir + os.pathsep + os.environ['PATH']
os.environ['FAKE_DB'] = DB = os.path.join(tmp, 'db.json')


def db(update=None):
    d = json.loads(Path(DB).read_text())
    if update:
        update(d)
        Path(DB + '.new').write_text(json.dumps(d))
        os.replace(DB + '.new', DB)
    return d


# One stray mapping that takes 1.5 s to release: the plugin must be listening long before reconcile() is done.
Path(DB).write_text(
    json.dumps(
        {
            'images': {},
            'maps': {'boot': '/dev/rbd9'},
            'mounts': {},
            'busy': [],
            'pins': [],
            'trash': [],
            'next': 0,
            'calls': [],
            'before': {'unmap': 1.5},
            'after': {},
        }
    )
)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rbd_volume as p

# config.json and the code agree, and /dev and /sys are plain private binds: a recursive or shared bind
# multiplies the host's mounts on every enable.
cfg = json.loads(Path(HERE, 'config.json').read_text())
binds = {m['destination']: m['options'] for m in cfg['mounts']}
assert binds['/dev'] == binds['/sys'] == ['bind', 'private'] and binds['/etc/ceph'] == ['bind', 'private', 'ro']
assert cfg['propagatedmount'] == p.ROOT and cfg['interface']['socket'] == os.path.basename(p.SOCKET)
assert cfg['network'] == {'type': 'host'} and cfg['linux'] == {
    'capabilities': ['CAP_SYS_ADMIN'],
    'allowAllDevices': True,
}
assert {e['name'] for e in cfg['env']} == {'RBD_USER', 'RBD_POOL', 'RBD_NAMESPACE'}
assert p.DEADLINE < 28, 'dockerd waits 30 s for a plugin enabled with `docker plugin enable`'

p.ROOT, p.STATE, p.SOCKET = (
    os.path.join(tmp, 'volumes'),
    os.path.join(tmp, 'state', 'm.json'),
    os.path.join(tmp, 's.sock'),
)
p.ismount = lambda path: path in db()['mounts']
t0 = time.monotonic()
threading.Thread(target=p.main, daemon=True).start()
while not os.path.exists(p.SOCKET):
    time.sleep(0.01)
assert time.monotonic() - t0 < 1, 'dockerd disables a plugin whose socket is not up ~10 s after it starts'


class UnixConn(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(p.SOCKET)


def call(method, **req):
    c = UnixConn('plugin')
    c.request('POST', '/' + method, json.dumps(req))
    return json.loads(c.getresponse().read())


def err(method, **req):
    e = call(method, **req).get('Err', '')
    assert e, f'{method} {req} should fail'
    return e


def n_calls(*prefix):
    return sum(1 for c in db()['calls'] if c[: len(prefix)] == list(prefix))


mp = os.path.join(p.ROOT, 'v1')
assert call('Plugin.Activate') == {'Implements': ['VolumeDriver']}  # answered once reconcile() is over
assert db()['maps'] == {}
db(lambda d: d['before'].clear())
assert call('VolumeDriver.Capabilities')['Capabilities']['Scope'] == 'global'
for bad in ('../x', '-x', 'a/b', 'a\n', '', 'x' * 101, 'a@b'):
    assert 'invalid volume name' in err('VolumeDriver.Get', Name=bad), bad
assert call('VolumeDriver.Unmount', Name='never-mounted', ID='Z') == {}
assert 'unknown options: foo' in err('VolumeDriver.Create', Name='v1', Opts={'foo': '1'})
assert 'unknown options: fstype' in err('VolumeDriver.Create', Name='v1', Opts={'fstype': 'xfs'})

# create formats once, leaves nothing mapped, and is idempotent
assert call('VolumeDriver.Create', Name='v1', Opts={'size': '2G'}) == {}
assert db()['images'] == {'v1': 'ext4'} and db()['maps'] == {}
assert call('VolumeDriver.Create', Name='v1') == {} and n_calls('mkfs.ext4') == 1
assert call('VolumeDriver.Get', Name='v1') == {'Volume': {'Name': 'v1', 'Mountpoint': ''}}
assert call('VolumeDriver.Path', Name='v1') == {'Mountpoint': ''}
assert ['mkfs.ext4', '-q', '-m', '0', '-E', 'nodiscard', '-e', 'remount-ro', '/dev/rbd0'] in db()['calls']

# another node creates the image between our `rbd info` and `rbd create`: it is theirs, never formatted here
db(lambda d: d['images'].update(late1='theirs'))
assert call('VolumeDriver.Create', Name='late1') == {} and db()['maps'] == {}
assert db()['images'] == {'v1': 'ext4', 'late1': 'theirs'}
db(lambda d: d['images'].pop('late1'))
assert 'no such volume' in err('VolumeDriver.Get', Name='nope')

# two containers on one node share one mapping; only the last unmount releases it
assert call('VolumeDriver.Mount', Name='v1', ID='A') == {'Mountpoint': mp}
assert call('VolumeDriver.Mount', Name='v1', ID='B') == {'Mountpoint': mp}
assert sum(c[-4:-2] == ['map', '-o'] for c in db()['calls']) == 2  # create (mkfs) + first mount
assert call('VolumeDriver.Path', Name='v1') == {'Mountpoint': mp}
assert any(c[:4] == ['mount', '-t', 'ext4', '-o'] and c[4] == 'noatime,discard' for c in db()['calls'])
assert call('VolumeDriver.Unmount', Name='v1', ID='A') == {} and mp in db()['mounts']
assert 'mounted on this node' in err('VolumeDriver.Remove', Name='v1')
assert call('VolumeDriver.Unmount', Name='v1', ID='B') == {}
assert db()['mounts'] == {} and db()['maps'] == {} and p.state == {}
assert json.loads(Path(p.STATE).read_text()) == {}

# docker cp on a running container repeats the container's mount ID, and dockerd unmounts once per Mount
assert call('VolumeDriver.Mount', Name='v1', ID='H') == {'Mountpoint': mp}
assert call('VolumeDriver.Mount', Name='v1', ID='H') == {'Mountpoint': mp}
assert call('VolumeDriver.Unmount', Name='v1', ID='H') == {} and mp in db()['mounts']
assert call('VolumeDriver.Unmount', Name='v1', ID='H') == {} and db()['mounts'] == {} and db()['maps'] == {}

# the mount IDs survive a plugin restart
call('VolumeDriver.Mount', Name='v1', ID='I')
call('VolumeDriver.Mount', Name='v1', ID='J')
p.state.clear()
p.reconcile()
assert p.state == {'v1': ['I', 'J']}
assert call('VolumeDriver.Unmount', Name='v1', ID='I') == {} and mp in db()['mounts']
assert call('VolumeDriver.Unmount', Name='v1', ID='J') == {} and db()['maps'] == {}

# a state file that cannot be written does not fail a mount (nor leave one behind)
os.chmod(os.path.dirname(p.STATE), 0o500)
try:
    assert call('VolumeDriver.Mount', Name='v1', ID='N') == {'Mountpoint': mp}
    assert call('VolumeDriver.Unmount', Name='v1', ID='N') == {} and db()['maps'] == {}
finally:
    os.chmod(os.path.dirname(p.STATE), 0o700)

# another node holds the lock: the mount fails and leaves no trace here
db(lambda d: d['maps'].update(v1='other-node'))
e = err('VolumeDriver.Mount', Name='v1', ID='C')
assert 'peer will not release lock' in e and 'udev' not in e and '\n' not in e
assert p.state == {} and db()['mounts'] == {}
db(lambda d: d['maps'].pop('v1'))

# an image without a filesystem is never formatted on mount
db(lambda d: d['images'].update(raw=None))
assert 'refusing to mount' in err('VolumeDriver.Mount', Name='raw', ID='D')
assert db()['images']['raw'] is None and 'raw' not in db()['maps']

# a map that fails after the kernel created the device leaves nothing mapped (or created)
db(lambda d: d['images'].update(race1='ext4'))
assert 'timed out' in err('VolumeDriver.Mount', Name='race1', ID='R')
assert 'race1' not in db()['maps'] and p.state.get('race1') is None
assert 'timed out' in err('VolumeDriver.Create', Name='race2')
assert 'race2' not in db()['maps'] and 'race2' not in db()['images']
db(lambda d: d['images'].pop('race1'))

# a cleanup that fails after a failed Mount is recorded, so sweep() finishes it later, whatever the failure:
# fork/exec errors (ENOMEM, EAGAIN) raise OSError, not Error
real_unmap = p.unmap
db(lambda d: d['images'].update(race3='ext4'))
for failure in (p.Error('rbd device unmap: busy'), OSError(12, 'Cannot allocate memory')):

    def broken_unmap(name, dl, failure=failure):
        raise failure

    p.unmap = broken_unmap
    try:
        err('VolumeDriver.Mount', Name='race3', ID='S')
    finally:
        p.unmap = real_unmap
    assert 'race3' in db()['maps'] and p.state.get('race3') == [], failure
    p.sweep()
    assert 'race3' not in db()['maps'] and 'race3' not in p.state, failure
db(lambda d: d['images'].pop('race3'))

# the same for Create: the mapping (and its lock) is recorded for sweep(), and the formatted image stays, so a
# retried Create finds it
for failure in (p.Error('rbd device unmap: busy'), OSError(12, 'Cannot allocate memory')):

    def broken_unmap(name, dl, failure=failure):
        raise failure

    p.unmap = broken_unmap
    try:
        err('VolumeDriver.Create', Name='c1')
    finally:
        p.unmap = real_unmap
    assert db()['images'].get('c1') == 'ext4' and 'c1' in db()['maps'] and p.state.get('c1') == [], failure
    p.sweep()
    assert 'c1' not in db()['maps'] and 'c1' not in p.state, failure
    assert call('VolumeDriver.Create', Name='c1') == {} and db()['images']['c1'] == 'ext4'
    db(lambda d: d['images'].pop('c1'))

# when the map (or mkfs) fails and the cleanup fails too, the original cause still reaches the journal
logged, real_log = [], p.log
p.log, p.unmap = (lambda *m: logged.append(' '.join(map(str, m)))), broken_unmap
try:
    err('VolumeDriver.Create', Name='race4')
finally:
    p.log, p.unmap = real_log, real_unmap
assert any('race4' in l and 'timed out' in l for l in logged), logged
p.sweep()
assert 'race4' not in db()['maps'] and 'race4' not in p.state
db(lambda d: d['images'].pop('race4'))

# a busy umount keeps the mapping (and the lock); a later mount reuses it
call('VolumeDriver.Mount', Name='v1', ID='E')
db(lambda d: d['busy'].append(mp))
assert 'busy' in err('VolumeDriver.Unmount', Name='v1', ID='E')
assert 'v1' in db()['maps'] and mp in db()['mounts']
db(lambda d: d['busy'].clear())
assert call('VolumeDriver.Mount', Name='v1', ID='F') == {'Mountpoint': mp}
assert call('VolumeDriver.Unmount', Name='v1', ID='F') == {} and db()['maps'] == {}

# a mount whose earlier unmap half failed is finished before remapping
p.state['v1'] = []
assert call('VolumeDriver.Mount', Name='v1', ID='G') == {'Mountpoint': mp}
assert call('VolumeDriver.Unmount', Name='v1', ID='G') == {} and db()['maps'] == {}

# every subprocess dies at the deadline, and a call does not queue behind another one for longer than that
p.DEADLINE = 1
db(lambda d: d['before'].update(map=6))
t0 = time.monotonic()
assert 'timed out' in err('VolumeDriver.Mount', Name='v1', ID='K') and time.monotonic() - t0 < 5
db(lambda d: d['before'].clear())
p.locks['v1'].acquire()
assert 'busy' in err('VolumeDriver.Mount', Name='v1', ID='K')
p.locks['v1'].release()

# mount(2) and umount(2) cannot be interrupted: after the deadline they may still have completed
db(lambda d: d['after'].update(mount=3))
assert 'timed out' in err('VolumeDriver.Mount', Name='v1', ID='L')
assert db()['mounts'] == {} and db()['maps'] == {} and p.state == {}  # rolled back, the next node can have it
db(lambda d: d['after'].clear())
assert call('VolumeDriver.Mount', Name='v1', ID='M') == {'Mountpoint': mp}
db(lambda d: d['after'].update(umount=3))
assert call('VolumeDriver.Unmount', Name='v1', ID='M') == {} and db()['maps'] == {}  # unmounted, so unmapped too
db(lambda d: d['after'].clear())
p.DEADLINE = 25

# dockerd gives up and hangs up before the answer: for it the mount failed, so it is undone
db(lambda d: d['before'].update(map=1))
c = UnixConn('plugin')
c.request('POST', '/VolumeDriver.Mount', json.dumps({'Name': 'v1', 'ID': 'O'}))
c.sock.close()
n = n_calls('umount')
t0 = time.monotonic()
while n_calls('umount') == n or db()['maps'] or p.state:  # state.pop() runs after the unmap, in the plugin's thread
    assert time.monotonic() - t0 < 10, 'the abandoned mount is still there'
    time.sleep(0.1)
db(lambda d: d['before'].clear())
call('Plugin.Activate')
assert db()['mounts'] == {} and p.state == {}

# what dockerd never asks to release (it does not retry a failed Unmount, and sends none for the containers
# it kills when it restarts) is released by sweep(); what a container still uses is not
call('VolumeDriver.Mount', Name='v1', ID='P')
db(lambda d: d['busy'].append(mp))
assert 'busy' in err('VolumeDriver.Unmount', Name='v1', ID='P')
p.sweep()
assert 'v1' in db()['maps']
# the dropped ID is saved at once: a plugin restart before sweep() must not bring it back
assert json.loads(Path(p.STATE).read_text()).get('v1') == []
p.state.clear()
p.reconcile()
assert p.state == {'v1': []}
db(lambda d: d['busy'].clear())
p.sweep()
assert db()['maps'] == {} and p.state == {}
call('VolumeDriver.Mount', Name='v1', ID='Q')
p.sweep()
assert mp in db()['mounts'] and p.state == {'v1': ['Q']}
db(
    lambda d: d['pins'].append(d['maps']['v1']) or d['mounts'].clear()
)  # `plugin disable -f`: host mounts gone, container alive
p.sweep()
assert 'v1' in db()['maps'] and p.state == {'v1': ['Q']}
db(lambda d: d['pins'].clear())  # dockerd restarted and killed the container: no Unmount follows
p.sweep()
assert db()['maps'] == {} and p.state == {}

# a volume released outside sweep() is forgotten by it, so the next time it gets stuck it is logged again
call('VolumeDriver.Mount', Name='v1', ID='T')
db(lambda d: d['busy'].append(mp))
assert 'busy' in err('VolumeDriver.Unmount', Name='v1', ID='T')
p.sweep()
assert 'v1' in p.unreleased
db(lambda d: d['busy'].clear())
call('VolumeDriver.Mount', Name='v1', ID='U')  # adopts the leftover mapping
assert call('VolumeDriver.Unmount', Name='v1', ID='U') == {} and p.state == {}
assert 'v1' not in p.unreleased

# restart: stray mappings are released, live mounts are kept
db(
    lambda d: (
        d['maps'].update(stray='/dev/rbd90', live='/dev/rbd91')
        or d['mounts'].update({os.path.join(p.ROOT, 'live'): '/dev/rbd91'})
    )
)
p.state.clear()
p.reconcile()
assert p.state == {'live': []} and 'stray' not in db()['maps']

# list, then remove goes to the trash (recoverable), refused while the lock is held elsewhere
assert {v['Name'] for v in call('VolumeDriver.List')['Volumes']} == {'v1', 'raw'}
db(lambda d: d['maps'].update(raw='other-node'))
assert 'cannot obtain exclusive lock' in err('VolumeDriver.Remove', Name='raw')
assert call('VolumeDriver.Remove', Name='v1') == {} and db()['trash'] == ['v1']
assert call('VolumeDriver.Remove', Name='v1') == {}  # second node dropping its reference
assert 'no such volume' in err('VolumeDriver.Get', Name='v1')

# invariants 1 and 5 on every call made above: maps are exclusive with a finite lock timeout, the Ceph CLI is
# bounded, and removed images go to the trash for 7 days
calls = db()['calls']
maps = [c for c in calls if c[-4:-2] == ['map', '-o']]
assert maps and all({'exclusive', 'noudev', 'lock_timeout=15'} <= set(c[-2].split(',')) for c in maps)
assert all(
    c[1:9]
    == [
        '--id',
        'docker-rbd',
        '--client-mount-timeout',
        '10',
        '--rados-mon-op-timeout',
        '10',
        '--rados-osd-op-timeout',
        '10',
    ]
    for c in calls
    if c[0] == 'rbd'
)
assert all(c[-5:-1] == ['trash', 'mv', '--expires-at', '7 days'] for c in calls if 'trash' in c)
print('ok')
