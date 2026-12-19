# Plugin rootfs: the official Ceph client (download.ceph.com publishes it for noble, not for 26.04).
FROM ubuntu:24.04
ARG CEPH_VERSION=21.2.1
ADD --chmod=644 https://download.ceph.com/keys/release.asc /etc/apt/keyrings/ceph.asc
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
 && echo "deb [signed-by=/etc/apt/keyrings/ceph.asc] https://download.ceph.com/debian-${CEPH_VERSION} noble main" \
      > /etc/apt/sources.list.d/ceph.list \
 && printf 'Package: *\nPin: origin download.ceph.com\nPin-Priority: 1001\n' > /etc/apt/preferences.d/ceph \
 && apt-get update && apt-get install -y --no-install-recommends ceph-common e2fsprogs python3 \
 # Ubuntu ships its own ceph-common: without the pin a CEPH_VERSION older than that one is silently ignored
 && rbd --version | grep -qF "ceph version ${CEPH_VERSION} " \
 && rm -rf /var/lib/apt/lists/*
COPY rbd_volume.py /
