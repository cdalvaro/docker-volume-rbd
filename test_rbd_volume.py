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

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
db_path = os.environ['FAKE_DB']
db = json.load(open(db_path))
tool, a = os.path.basename(sys.argv[0]), sys.argv[1:]
def done(rc=0, out='', err=''):
    json.dump(db, open(db_path, 'w'))
    print(out, end=''); print(err, end='', file=sys.stderr); sys.exit(rc)
db['calls'].append([tool] + a)
if tool == 'rbd':
    while a[0].startswith('--'):
        a = a[2:]  # drop --id/--*-timeout pairs
    name = a[-1].split('/')[-1]
    if a[0] == 'info':
        done(0 if name in db['images'] else 2)
    if a[0] == 'create':
        if name in db['images']: done(17, err='exists')
        db['images'][name] = None; done()
    if a[0] == 'rm':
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
        if db['maps'][name] in db['mounts'].values(): done(16, err='busy')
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
'''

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
    d = json.load(open(DB))
    if update:
        update(d)
        json.dump(d, open(DB, 'w'))
    return d


json.dump({'images': {}, 'maps': {}, 'mounts': {}, 'busy': [], 'trash': [], 'next': 0, 'calls': []}, open(DB, 'w'))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rbd_volume as p  # noqa: E402

p.ROOT, p.STATE, p.SOCKET = os.path.join(tmp, 'volumes'), os.path.join(tmp, 'state', 'm.json'), os.path.join(tmp, 's.sock')
p.ismount = lambda path: path in db()['mounts']
threading.Thread(target=p.main, daemon=True).start()
while not os.path.exists(p.SOCKET):
    time.sleep(0.01)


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
    return sum(1 for c in db()['calls'] if c[:len(prefix)] == list(prefix))


mp = os.path.join(p.ROOT, 'v1')
assert call('Plugin.Activate') == {'Implements': ['VolumeDriver']}
assert call('VolumeDriver.Capabilities')['Capabilities']['Scope'] == 'global'
assert 'invalid volume name' in err('VolumeDriver.Get', Name='../x')
assert 'unknown options: foo' in err('VolumeDriver.Create', Name='v1', Opts={'foo': '1'})
assert 'unknown options: fstype' in err('VolumeDriver.Create', Name='v1', Opts={'fstype': 'xfs'})

# create formats once, leaves nothing mapped, and is idempotent
assert call('VolumeDriver.Create', Name='v1', Opts={'size': '2G'}) == {}
assert db()['images'] == {'v1': 'ext4'} and db()['maps'] == {}
assert call('VolumeDriver.Create', Name='v1') == {} and n_calls('mkfs.ext4') == 1
assert call('VolumeDriver.Get', Name='v1') == {'Volume': {'Name': 'v1', 'Mountpoint': ''}}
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
assert json.load(open(p.STATE)) == {}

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

# restart: stray mappings are released, live mounts are kept
db(lambda d: d['maps'].update(stray='/dev/rbd90', live='/dev/rbd91') or d['mounts'].update({os.path.join(p.ROOT, 'live'): '/dev/rbd91'}))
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
print('ok')