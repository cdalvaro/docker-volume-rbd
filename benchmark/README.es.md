# Prueba de rendimiento: CephFS frente a volúmenes RBD

<p align="center"><a href="README.md">English</a> · <strong>Español</strong></p>

¿Dónde conviene que un servicio de Swarm guarde sus datos: en un directorio de CephFS o en un volumen RBD de este
plugin? Y, encima de RBD, ¿es ext4 el sistema de ficheros adecuado, o irían mejor XFS o Btrfs? Esta prueba compara
los cuatro en el mismo nodo, con el mismo contenedor y las mismas pruebas.

Se hizo el 20 de diciembre de 2026 con el plugin `1.0.0-rc.2`. Los datos en bruto están en
[`results-2026-12-20.tsv`](results-2026-12-20.tsv).

## Resultados

Mediana de tres rondas, con el mínimo y el máximo entre paréntesis.

| Prueba | CephFS | ext4 (plugin) | XFS | Btrfs |
|---|---|---|---|---|
| Escritura secuencial 1M QD16 (MiB/s) | 300 (297–300) | 292 (291–293) | 297 (294–297) | 95 (86–235) |
| Lectura secuencial 1M QD16 (MiB/s) | 469 (468–469) | 406 (406–406) | 408 (407–408) | 329 (327–407) |
| Escritura aleatoria 4k QD16 (IOPS) | 5242 (5231–5455) | 4925 (4552–5509) | 5272 (5244–5662) | 2758 (1820–4722) |
| Escritura aleatoria 4k QD16, p99 (ms) | 8.16 (7.57–9.24) | 9.2 (7.2–10.8) | 7.90 (7.11–8.45) | 17.2 (8.2–27.1) |
| Lectura aleatoria 4k QD16 (IOPS) | 25178 (23301–26709) | 20272 (20269–21809) | 20683 (20174–20694) | 15561 (9876–17353) |
| Lectura aleatoria 4k QD16, p99 (ms) | 1.58 (1.38–1.65) | 1.99 (1.56–2.01) | 1.84 (1.81–1.89) | 3.03 (2.90–3.85) |
| Escritura 4k + fdatasync QD1 (IOPS) | 851 (821–879) | 828 (810–871) | 865 (726–886) | 172 (170–179) |
| fdatasync p50 (ms) | 1.16 (1.12–1.20) | 1.17 (1.12–1.17) | 1.12 (1.11–1.17) | 5.14 (5.01–5.28) |
| fdatasync p99 (ms) | 2.54 (2.51–2.77) | 2.80 (2.34–3.13) | 2.57 (2.31–5.54) | 9.9 (9.0–11.3) |
| Crear 10 000 ficheros (ms) | 4351 (4039–4690) | 730 (728–918) | 718 (710–718) | 491 (470–495) |
| Borrar 10 000 ficheros (ms) | 3469 (3109–3923) | 221 (214–227) | 366 (360–368) | 196 (192–204) |
| Commits de SQLite por segundo | 383 (373–402) | 533 (517–540) | 576 (557–576) | 178 (176–182) |

![Gráficos de barras de los doce resultados, un panel por prueba con una barra por destino](results-2026-12-20.es.svg)

Cada barra es la mediana de tres rondas, y su bigote va del mínimo al máximo. En caudal, IOPS y commits, cuanto más
larga mejor; en latencias y tiempos, cuanto más corta.

Los decimales usan punto, como los genera [`aggregate.py`](aggregate.py). Una diferencia solo cuenta si los dos
rangos no se solapan. Con tres rondas, un rango orienta, pero no es un intervalo de confianza.

- **Las escrituras empatan.** CephFS, ext4 y XFS escriben en secuencial a menos de un 3 % unos de otros, más o menos
  lo que da un enlace de 2,5 GbE, y sus escrituras aleatorias de 4k se solapan en torno a 5000 IOPS.
- **CephFS lee más rápido:** un 15 % en lectura secuencial y un 22–24 % en lectura aleatoria de 4k. No hemos
  investigado por qué.
- **Un commit cuesta lo mismo.** `fdatasync` tarda unos 1,15 ms de mediana en CephFS, ext4 y XFS por igual. Ese
  tiempo se va en replicar en tres OSD, no en el sistema de ficheros.
- **SQLite va más rápido en RBD:** un 39 % con ext4 y un 50 % con XFS. Como `fdatasync` cuesta lo mismo, la
  ganancia sale del resto de cada commit. Una causa probable, que aquí no se ha medido: en CephFS, los cambios de
  tamaño de un fichero y los bloqueos pasan por el servidor de metadatos (MDS).
- **Los metadatos van mucho más rápido en RBD:** crear ficheros es 6 veces más rápido, y borrarlos, entre 10 y 16
  veces. Un sistema de ficheros local hace ese trabajo él solo, mientras que CephFS necesita al MDS para cada
  fichero.
- **XFS y ext4 son equivalentes.** XFS saca un 8 % en SQLite y ext4 borra ficheros 1,7 veces más rápido; las demás
  diferencias no llegan al 2 % o se solapan. No basta para cambiar el sistema de ficheros del plugin: sigue siendo
  ext4.
- **Btrfs no encaja con esta carga** con sus valores por defecto (copy-on-write, metadatos duplicados y sin
  compresión). Su `fdatasync` tarda 4,4 veces más, SQLite va a un tercio de XFS, y su caudal oscila hasta 2,7 veces
  entre rondas. Solo gana al crear y borrar ficheros.

Cuánto varían las rondas en CephFS, ext4 y XFS:

- Caudal, IOPS, SQLite y tiempos de metadatos se quedan casi siempre a menos de un 10 % de la mediana, con alguna
  ronda suelta hasta un 26 % por encima o por debajo.
- Las latencias de cola (p99) varían más, normalmente un ±20 %, y en una ronda de XFS el p99 de `fdatasync` se
  dobló.

Todas las diferencias que se citan arriba se sostienen con rangos que no se solapan.

## Sistema de prueba

| | |
|---|---|
| Nodos | 3 × Beelink EQ12: Intel N100 (4 núcleos, 4 hilos), 32 GB de RAM |
| OSD | Una por nodo: SSD SATA Kingston DC600M de 1,92 TB, BlueStore |
| Red | Red pública y red de clúster, cada una en su propio enlace de 2,5 GbE |
| Pools | Réplica 3 (`min_size` 2) |
| Software | AlmaLinux 10.3 (kernel 6.12), Docker 29.10.2 y Ceph 21.2.1 desplegado con cephadm |
| Cliente | Uno de los tres nodos, que también aloja una OSD y servicios en producción |

Como el nodo cliente aloja una OSD, más o menos un tercio de los objetos tienen su primaria en ese nodo, y esa parte
del tráfico no pasa por la red. Por eso las lecturas pueden superar los ~298 MiB/s de un enlace de 2,5 GbE. Es
también lo que ven los servicios, porque corren en esos mismos nodos.

## Qué se compara

Un solo contenedor monta los cuatro destinos, y las pruebas van de una en una: nunca coinciden dos.

| Destino | Qué es | Formato y montaje |
|---|---|---|
| CephFS | Un directorio de CephFS | Cliente del kernel, `noatime` |
| ext4 | Un volumen del plugin de 20 GiB | Lo formatea el plugin (la `rc.2` todavía dejaba la reserva del 5 % para root, que no afecta a la velocidad), montado con `noatime,discard` |
| XFS | Una imagen RBD de 20 GiB, mapeada con las opciones del plugin (`exclusive,noudev,lock_timeout=15,mount_timeout=10`) | `mkfs.xfs -K`, montada con `noatime,discard` |
| Btrfs | Igual que XFS | `mkfs.btrfs -K`, montada con `noatime` (el kernel añade `ssd` y `discard=async`) |

XFS y Btrfs se mapean a mano porque el plugin solo formatea ext4.

## Pruebas

En cada destino, por este orden:

| Prueba | Parámetros | Qué representa |
|---|---|---|
| Escritura secuencial | Bloques de 1 MiB, QD16, `libaio`, `direct=1` | Copias, ficheros grandes |
| Lectura secuencial | Igual | Lo mismo, leyendo |
| Escritura aleatoria | 4 KiB, QD16, `libaio`, `direct=1` | Bases de datos con carga concurrente |
| Lectura aleatoria | Igual | Lo mismo, leyendo |
| Escritura + `fdatasync` | Escrituras aleatorias de 4 KiB, QD1, `psync`, con caché, `fdatasync` tras cada una | La latencia de un commit |
| Metadatos | Crear 10 000 ficheros pequeños desde el shell y hacer `sync`; borrarlos y `sync` | Operaciones de metadatos; el tiempo del propio shell es el mismo en todos los destinos |
| SQLite | 5000 `INSERT`, cada uno en su transacción, `journal_mode=WAL`, `synchronous=FULL` | Servicios que usan SQLite |

- Las pruebas de fio usan un fichero de 8 GiB (el 40 % del volumen) y duran 65 s: 5 s de calentamiento
  (`ramp_time`, que no cuentan) y 60 s medidos.
- **Relleno previo:** antes de la primera ronda, cada fichero de 8 GiB se escribe entero una vez. Leer un trozo
  nunca escrito de una imagen *thin* devuelve ceros sin pasar por las OSD, y las lecturas saldrían infladas.
- **Tres rondas, cada una en un orden distinto**, para que la carga de fondo y el estado del clúster no favorezcan
  siempre al mismo destino: `cephfs ext4 xfs btrfs`, luego `btrfs xfs ext4 cephfs` y luego `ext4 cephfs btrfs xfs`.
- El clúster sigue dando servicio en producción durante la prueba. Eso mete ruido, pero también es realista.
- La prueba completa dura unos 75 minutos.

## Repetirla

Hace falta root en un nodo con el plugin instalado como `rbd`, el keyring de admin de Ceph, `mkfs.xfs` y CephFS
montado. Mientras dura, la prueba ocupa unos 100 GiB brutos: 4 destinos × 8 GiB × 3 réplicas.

```sh
sudo BENCH_DIR=/mnt/cephfs/rbd-bench ./benchmark/setup.sh   # al final muestra los cuatro montajes que ve el contenedor
# Espera a que aparezca $BENCH_DIR/res/DONE, que debe contener "ok". res/progress dice por dónde va,
# y res/errors.txt tiene que quedarse vacío.
cp /mnt/cephfs/rbd-bench/res/results.tsv . && python3 benchmark/aggregate.py results.tsv
sudo BENCH_DIR=/mnt/cephfs/rbd-bench ./benchmark/cleanup.sh
```

`setup.sh` y `cleanup.sh` leen también `POOL` (por defecto `rbd`, para las imágenes XFS y Btrfs) y `NAMESPACE` (por
defecto `docker`, el namespace del plugin, cuya papelera purga `cleanup.sh`). Después de la limpieza, comprueba que
no queda nada mapeado y que el host tiene el mismo número de montajes que antes.

| Fichero | Para qué sirve |
|---|---|
| [`setup.sh`](setup.sh) | Crea y formatea los destinos y arranca el contenedor (host) |
| [`inner.sh`](inner.sh) | Hace el relleno previo y las tres rondas, y escribe `results.tsv` (contenedor) |
| [`aggregate.py`](aggregate.py) | Convierte `results.tsv` en la tabla de arriba, y con `--charts` en los gráficos; sin argumentos, se comprueba a sí mismo |
| [`cleanup.sh`](cleanup.sh) | Borra todo lo que creó `setup.sh`, incluido el volumen ext4 de la papelera (host) |

Cada línea de `results.tsv` es una ronda, un destino y una prueba: en fio, MiB/s, IOPS, latencia p50 y p99, y
`fdatasync` p50 y p99 (µs); en metadatos, los milisegundos de creación y de borrado; en SQLite, los commits por
segundo.

## Limitaciones

- Un solo nodo cliente, con un solo trabajo de fio cada vez. No mide varios servicios a la vez, ni cómo se reparte
  la carga entre nodos.
- Btrfs va con sus valores por defecto. Con `nodatacow` en las bases de datos o con compresión zstd saldrían otros
  números.
- Tres rondas por medida: los rangos orientan, pero no son intervalos de confianza.
- Un pico de otro servicio puede desviar una ronda concreta. El orden cambiante y la mediana están para absorberlo.
