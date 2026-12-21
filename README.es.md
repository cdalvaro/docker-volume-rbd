# docker-volume-rbd

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="social/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="social/banner-light.svg">
  <img alt="docker-volume-rbd: volúmenes Ceph RBD para Docker Swarm, nunca montados por dos nodos a la vez."
       src="social/banner-light.svg">
</picture>

<p align="center"><a href="README.md">English</a> · <strong>Español</strong></p>

> [!NOTE]
> Este plugin se ha desarrollado con Claude Opus 5.5 y revisado con Claude Fable 5.2 en Claude Code, bajo dirección
> y revisión humanas. Se ha probado a fondo en producción durante varias semanas.
<!-- TODO antes de la 1.0.0: desde cuándo, en qué clúster y con qué servicios. -->

Un plugin de volúmenes de Docker para Ceph RBD, pensado para Swarm. Un volumen sigue a su tarea de un nodo a otro y
**nunca lo montan dos nodos a la vez**: eso lo garantiza el kernel de Linux, no este proceso. El plugin es un único
fichero de Python sin más dependencias que la biblioteca estándar, sobre el cliente oficial de Ceph.

## Qué hace

- Cada volumen es una imagen RBD con aprovisionamiento ligero (*thin*) dentro de un namespace del pool, que se
  formatea en ext4 al crearla.
- Cuando una tarea arranca en un nodo, el plugin mapea la imagen con el cliente RBD del kernel (krbd) y la monta.
  Cuando la tarea se para, la desmonta y la desmapea, para que otro nodo pueda tomar el relevo.
- Los contenedores de un mismo nodo comparten un único mapeo.
- `docker volume rm` lleva la imagen a la papelera de RBD en vez de borrarla.

Está pensado para servicios con un único escritor que tienen que sobrevivir a la caída de un nodo: bases de datos,
aplicaciones con SQLite y, en general, cualquier cosa que espere un sistema de ficheros local con bloqueos fiables.
No es almacenamiento compartido: para ficheros que escriben varios contenedores a la vez, usa CephFS.

## Cómo protege tus datos

Cada imagen se mapea con krbd `-o exclusive`, así que la garantía viene del kernel:

- **Titular vivo:** se niega a ceder el bloqueo. El mapeo desde un segundo nodo falla con `EROFS`
  (`peer will not release lock`): allí el volumen no está disponible, pero nunca se monta dos veces.
- **Titular muerto:** cuando caduca su *watch* (~30 s), el nodo nuevo lo mete en la **blocklist** y rompe el
  bloqueo. Los primeros intentos fallan, y luego el reintento de la tarea en Swarm consigue el volumen.
- **El aislamiento caduca.** Una entrada de la blocklist dura `mon_osd_blocklist_default_expire`, una hora por
  defecto. Un nodo que se quedó aislado pero siguió funcionando conserva en el kernel sus escrituras pendientes, y
  las envía al volver y salir de la blocklist, sobre un sistema de ficheros que ya ha montado otro nodo. Alarga el
  aislamiento (ver [Requisitos](#requisitos)) y reinicia un nodo aislado antes de reconectarlo.
- `Mount` nunca formatea. `mkfs.ext4` solo se ejecuta en `Create`, sobre una imagen que acaba de crear.
- Todo comando de Ceph tiene un límite (10 s), y cada paso de una llamada se corta 25 s después de empezar, antes
  de que dockerd se rinda (a los 30 s tras `docker plugin enable`, entre 1 y 2 minutos en los demás casos). Si Ceph
  está caído, Docker recibe errores en vez de quedarse colgado. Los contenedores que ya tienen un volumen sí se
  bloquean en la E/S hasta que Ceph vuelve: krbd no tiene tiempo límite por petición.
- Al arrancar, el plugin conserva los montajes vivos y libera los mapeos huérfanos. Además, cada minuto libera los
  volúmenes que ningún contenedor usa pero que Docker nunca pidió desmontar: Docker no reintenta un desmontaje
  fallido, y no manda ninguno por los contenedores que mata al reiniciarse el demonio.
- Los volúmenes borrados pasan 7 días en la papelera de RBD (`rbd trash restore` los recupera), y no se pueden
  borrar mientras otro nodo tiene el bloqueo. `docker volume prune` nunca toca los volúmenes del plugin.

## Limitaciones

- **Un solo escritor por volumen.** Usa `replicas: 1` y el orden de actualización por defecto, `stop-first`. Con
  `start-first`, dos contenedores en el mismo nodo escribirían a la vez en el volumen; en nodos distintos, el
  segundo no arrancaría.
- **Monta con `nocopy`.** Sin él, una actualización que cambia la tarea de nodo falla una vez. Al preparar la
  tarea nueva, Docker monta el volumen para copiarle los ficheros de la imagen, pero el nodo viejo aún tiene el
  bloqueo: el mapeo falla con EROFS, Swarm reintenta la tarea y, con el `failure_action` por defecto, la
  actualización queda en pausa. Con `nocopy`, el volumen solo se monta al arrancar el contenedor, cuando la tarea
  vieja ya ha parado. No se pierde nada: Docker solo copia en un volumen vacío, y por `lost+found` uno nuevo nunca
  lo está.
- **Sin ampliación en caliente ni snapshots.** `rbd resize` y los snapshots de RBD se rechazan mientras el volumen
  está montado, porque el titular exclusivo nunca suelta el bloqueo. Para ampliar un volumen hay que parar el
  servicio (ver [Operaciones](#operaciones)).
- **Sin copias de seguridad integradas.** Haz las copias con la herramienta de la propia aplicación desde dentro
  del contenedor (`pg_dump`, `sqlite3 .backup`) o con el servicio parado. Un `rbd export` de un volumen montado
  copia algo que está cambiando.
- **Solo ext4**, con `lost+found` en la raíz: monta PostgreSQL 18+ en `/var/lib/postgresql` (con imágenes
  anteriores, en un subdirectorio). Por la misma razón, Docker nunca copia los ficheros de la imagen en un volumen
  nuevo, porque solo inicializa los que están vacíos.
- **La raíz del sistema de ficheros es de root:** las imágenes que no corren como root tienen que hacer `chown` al
  arrancar.
- **El failover lleva su tiempo.** Tras la caída brusca de un nodo, un volumen tarda unos 35–50 s en moverse:
  Swarm da el nodo por caído a los ~15 s, y el bloqueo se libera cuando caduca el *watch* del cliente muerto
  (~30 s). Si el nodo perdido también tenía OSD de Ceph, Ceph tiene que marcarlas antes como caídas y el
  temporizador del *watch* vuelve a empezar: cuenta con 60–90 s. Un traslado planificado solo cuesta lo que tarde
  en pararse el contenedor.
- **Un nodo aislado que siguió funcionando** tiene mapeos muertos: todos sus volúmenes RBD fallan con errores de
  E/S, y los montajes nuevos también (`Cannot send after transport endpoint shutdown`) hasta que se paren los
  contenedores que usan los muertos. Reinícialo antes de que caduque su entrada de la blocklist.
- **Solo Linux** (necesita krbd), en `amd64` y `arm64`.

## Requisitos

- Un host Linux con Docker, el módulo `rbd` del kernel cargado al arrancar
  (`echo rbd > /etc/modules-load.d/rbd.conf`) y acceso de red a los MON y las OSD de Ceph. No hace falta que sea un
  nodo de Ceph.
- Requisitos en Ceph, una vez por clúster:

  ```sh
  rbd pool init rbd                    # escribe rbd_info; sin él, un usuario limitado a un namespace recibe EPERM
  rbd namespace create rbd/docker
  ceph auth get-or-create client.docker-rbd mon 'profile rbd' osd 'profile rbd pool=rbd namespace=docker'
  ceph config set mon mon_osd_blocklist_default_expire 86400    # un nodo aislado sigue aislado un día, no una hora
  ```

- En cada nodo: `ceph.conf` y `ceph.client.docker-rbd.keyring` (modo 0600) en `/etc/ceph`.

## Instalación

Los plugins son de una sola arquitectura, así que cada etiqueta lleva la suya (`amd64` o `arm64`). Instala la misma
versión en todos los nodos, con el mismo alias:

```sh
docker plugin install --alias rbd --grant-all-permissions ghcr.io/cdalvaro/docker-volume-rbd:1.0.0-amd64
```

Los permisos que pide (`CAP_SYS_ADMIN`, todos los dispositivos, `/dev` y `/sys` del host, red del host) le dan el
mismo poder que root en el nodo, como a cualquier plugin que mapea y monta dispositivos de bloques. No hay etiqueta
`latest`: fija una versión.

## Configuración

### Ajustes del plugin

Se fijan al instalarlo (`docker plugin install ... RBD_NAMESPACE=apps`) o con `docker plugin set` con el plugin
desactivado. Usa los mismos valores en todos los nodos.

| Ajuste | Por defecto | Significado |
|---|---|---|
| `RBD_USER` | `docker-rbd` | Usuario de Ceph (`client.<usuario>`) |
| `RBD_POOL` | `rbd` | Pool |
| `RBD_NAMESPACE` | `docker` | Namespace; cada imagen que contiene es un volumen |
| `ceph.source` | `/etc/ceph` | Directorio del host con `ceph.conf` y el keyring (p. ej. `/var/snap/microceph/current/conf`) |

### Opciones del volumen

| Opción | Por defecto | Significado |
|---|---|---|
| `size` | `1G` | Tamaño de la imagen, en el formato de `rbd create --size` (`512M`, `10G`, `1T`). Solo cuenta al crear el volumen. |

Cualquier otra opción se rechaza. Las imágenes son *thin*, así que un `size` generoso no cuesta nada hasta que se
escribe.

Los volúmenes se formatean sin la reserva del 5 % para root que ext4 deja por defecto (`mkfs.ext4 -m 0`), así que el
servicio dispone de todo lo que tiene el sistema de ficheros. Los metadatos y el journal de ext4 siguen ocupando
entre un 2 y un 5 % de `size`, más en volúmenes pequeños: un volumen de 10G ofrece 9,7G. Los volúmenes creados con
una versión candidata conservan la reserva. Para quitarla sin desmontar, ejecuta
`tune2fs -m 0 "$(findmnt -no SOURCE /var/lib/docker/plugins/<id>/propagated-mount/<volumen>)"` en el nodo que
tiene el volumen montado.

Los volúmenes se montan con `noatime,discard`, así que lo que se borra devuelve su espacio a Ceph.

## Uso

```yaml
services:
  app:
    deploy:
      replicas: 1            # un solo escritor
    volumes:
      - type: volume
        source: data
        target: /data
        volume:
          nocopy: true       # montar solo al arrancar el contenedor (ver Limitaciones)
volumes:
  data:
    driver: rbd
    driver_opts:
      size: 10G
```

O a mano: `docker volume create -d rbd -o size=10G data`. Con `docker service create`, añade
`volume-nocopy=true` a `--mount`.

## Operaciones

- **Actualizar el plugin:** Docker solo actualiza un plugin desactivado, y se niega a desactivarlo mientras el nodo
  conozca alguno de sus volúmenes, montado o no. Vacía antes el nodo (*drain*) y después ejecuta
  `docker plugin disable -f rbd`, `docker plugin upgrade --grant-all-permissions rbd <nueva referencia>` y
  `docker plugin enable rbd`, y vuelve a activar el nodo. De uno en uno.
- **Ampliar un volumen:** para el servicio (`docker service scale <servicio>=0`) y espera a que
  `rbd status <pool>/<namespace>/<volumen>` no muestre ningún *watcher*. Después, desde cualquier máquina con acceso
  de administrador a Ceph, ejecuta `rbd resize --pool <pool> --namespace <namespace> --image <volumen> --size <nuevo tamaño>`.
  Arranca de nuevo el servicio y, en el nodo donde corra, amplía ext4 en caliente con
  `resize2fs "$(findmnt -no SOURCE /var/lib/docker/plugins/<id>/propagated-mount/<volumen>)"`.
- **Vaciar la papelera:** nada borra los volúmenes eliminados al pasar sus 7 días. Ejecuta
  `rbd trash purge --pool rbd --namespace docker` o prográmalo
  (`rbd trash purge schedule add --pool rbd --namespace docker 1d`).
- **Monitorización:** cada volumen montado es un sistema de ficheros en
  `/var/lib/docker/plugins/<id>/propagated-mount/<volumen>` (`fstype="ext4"`; el ID del plugin cambia al
  reinstalarlo). node_exporter ignora por defecto todo lo que hay bajo `/var/lib/docker/`, así que arráncalo con
  `--collector.filesystem.mount-points-exclude='^/(dev|proc|run/credentials/.+|sys|var/lib/docker/(containers|overlay2)/.+|var/lib/containers/storage/.+)($|/)'`
  y pon la alerta sobre `mountpoint=~".+/propagated-mount/.+"`. Que avise mucho antes de que el volumen se llene:
  ampliarlo obliga a parar el servicio.
- **Copias de seguridad:** ver [Limitaciones](#limitaciones). No hagas `fsfreeze` del punto de montaje: un
  contenedor que se para con su sistema de ficheros congelado deja un volumen que no se puede liberar hasta
  descongelarlo. Cualquier cosa que mantenga ficheros abiertos bajo la ruta del host hace fallar el desmontaje
  mientras dure.

### Resolución de problemas

- **El plugin está activado pero no corre:** a veces dockerd no consigue reiniciar un proceso del plugin que ha
  muerto, e ignora el error. Se arregla con `docker plugin disable -f rbd && docker plugin enable rbd`. Los
  contenedores en marcha conservan sus volúmenes, y el mapeo se libera cuando se paran.
- **Un volumen no se monta después de usarlo por primera vez** (`no ext4 filesystem on the image`): su creación se
  interrumpió. Bórralo con `docker volume rm` y despliega de nuevo.
- **Un volumen no arranca en ningún nodo** (`Read-only file system`: otro nodo tiene el bloqueo):
  `rbd status rbd/docker/<volumen>` muestra al titular como *watcher*. En ese nodo,
  `docker plugin disable -f rbd && docker plugin enable rbd` libera todos los mapeos que no usa nadie. Si el volumen
  sigue montado allí sin ningún contenedor, ejecuta antes
  `umount /var/lib/docker/plugins/<id>/propagated-mount/<volumen>`.

## Rendimiento

En tres nodos pequeños (Intel N100, una OSD en SSD SATA por nodo, réplica 3 y 2,5 GbE), un volumen ext4 de este
plugin escribe a menos de un 3 % de CephFS y va claramente más rápido donde lo notan los servicios con un único
escritor. CephFS mantiene ventaja en lectura:

| Mediana de tres rondas | CephFS | Volumen RBD (ext4) |
|---|---|---|
| Commits de SQLite por segundo (WAL, `synchronous=FULL`) | 383 | **533** |
| Crear / borrar 10 000 ficheros | 4,4 s / 3,5 s | **0,7 s / 0,2 s** |
| Latencia de `fdatasync`, mediana | 1,16 ms | 1,17 ms |
| Escritura / lectura secuencial (MiB/s) | **300** / **469** | 292 / 406 |
| Escritura / lectura aleatoria, 4k QD16 (IOPS) | 5242 / **25 178** | 4925 / 20 272 |

La negrita marca las diferencias cuyos rangos entre rondas no se solapan. El método, el sistema de prueba, los
resultados de XFS y Btrfs y los scripts para repetirla están en [benchmark/](benchmark/README.es.md).

## Cómo contribuir

Las issues y las pull requests son bienvenidas. Antes de abrir una:

- Lee [AGENTS.md](AGENTS.md), en inglés: recoge los invariantes que impiden que dos nodos monten el mismo sistema de
  ficheros. También valen para las personas.
- Antes de proponer otro diseño, lee los [registros de decisiones de arquitectura](docs/adr/), en inglés: por qué
  un plugin propio y no Ceph-CSI, por qué el cliente del kernel y no librbd, y por qué el comando `rbd` y no la
  librería de Python.
- Ejecuta `python3 -I test_rbd_volume.py` (sin root ni Ceph, unos 10 s). Prueba el plugin a través de su socket Unix
  real con binarios falsos de `rbd`, `mkfs`, `blkid` y `mount`, y tiene que imprimir `ok`. Cada corrección de un
  fallo empieza con una comprobación allí que falle con el código actual.
- Ejecuta `pre-commit run --all-files`: ruff (lint y formato), pyright y los hooks de higiene de ficheros, las
  mismas comprobaciones que la CI. `pre-commit install` las lanza en cada commit.
- Prueba en vivo solo en un pool o namespace sin datos reales. Apunta el número de montajes del host
  (`wc -l /proc/1/mountinfo`) antes y después de cada activación, desactivación, reinicio o muerte del plugin, y
  para si crece: un bind recursivo o compartido de `/sys` en `config.json` llegó a multiplicar los montajes del host
  en cada activación.
- Mantén al día la documentación en inglés y en español: cambia las dos en la misma pull request.

### Compilación

El rootfs es `ubuntu:24.04` con el cliente oficial de Ceph (argumento de compilación `CEPH_VERSION`, por defecto
21.2.1):

```sh
docker build -t rbd-rootfs .
mkdir -p build/rootfs && docker export "$(docker create rbd-rootfs true)" | tar -x -C build/rootfs
cp config.json build/ && docker plugin create docker-volume-rbd build
```

Las versiones las compila `.github/workflows/release.yml`: una etiqueta `vX.Y.Z` sube `X.Y.Z-<arquitectura>` a GHCR.

## Licencia

[MIT](LICENSE)
