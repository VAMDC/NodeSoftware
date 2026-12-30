# Running the OA Cagliari PAH node with Docker

How we deploy this node (https://vamdc-pah.oa-cagliari.inaf.it/tap/, and its
read-only mirror). Nothing here is needed to read the
node code; it is meant for whoever wants to run the node, or another node,
the same way. No credentials are in this directory: the files named
`*.example*` are templates.

## Images on Docker Hub

The images are public and contain no secrets (a check for keys, passwords and
certificates runs before every push):

| image | what |
|---|---|
| `gmulas/vamdc-pah-dev` | the node: Debian trixie, Apache with mod_wsgi, Python 3.13, Django 5.2, NodeSoftware with this branch in `/var/www/wsgi/VAMDC` |
| `gmulas/mariadb-qchitool-pah-dev` | MariaDB with the schema of the database (no data) |

Tags: `latest`, and a dated tag for every build we deploy (`YYYYMMDD` or
`YYYYMMDD.N`, e.g. `20261220.2`). The tag `mirror` is the one our mirror
follows. The data model is shared with the QchiTool web site, which writes the
database; the node only reads it.

How the node image is built:

- Python packages: only what the node imports, `requirements.in`, at the exact
  versions of the last tested build, `requirements.lock` (`pip install -r
  requirements.in -c requirements.lock`).
- Apache: `apache-vhost-in-container.conf` is the only site enabled, with
  `usage-stats.conf` (client address from the proxy, see below); `mod_wsgi`
  for Python 3.13; no `mod_http2` (see the proxy notes).
- `nodes/oacagliari/settings.py` in the image is `settings_docker.py`, and
  `django-vamdc.wsgi` is the WSGI entry point. Both follow the NodeSoftware
  conventions of this branch: the node directory is on `sys.path` and the
  settings module is `settings`. Their comments name files of
  our stack (`qchitool-pah-dev-stack.yaml`, `secrets/...`): here these are
  `compose.example.yaml` and `vamdcsecrets.example.py`.
- `versionOfSoftware` in `/tap/capabilities`: the image has no `.git`, so
  before the build run `nodes/oacagliari/docker/stamp-version.sh` in the git
  checkout of NodeSoftware. It writes `nodes/oacagliari/NODESOFTWARE_VERSION`
  (e.g. `NodeSoftware gmulas/oacagliari-security 713c1875`, with `-dirty` if
  tracked files differ from the commit), which the build copies with the
  rest and `settings_docker.py` reads. With `-o FILE` it writes elsewhere,
  e.g. into a tree to deploy. Without the file the node shows the
  NodeSoftware default (`unknown` in an image).

## Configuration

All that belongs to one installation is outside the image:

- **`vamdcsecrets.py`**, mounted by compose (as a compose secret) at
  `/var/www/wsgi/VAMDC/nodes/oacagliari/vamdcsecrets.py`: database name, user
  and password, `SECRET_KEY`, and any Django setting to override (it is
  imported last). Template: `vamdcsecrets.example.py`. The node refuses to
  start if `SECRET_KEY` is still the public default of NodeSoftware.
- **`db-users.sql`**, mounted in the database container: the database user,
  created by MariaDB at every start (`start-mariadb.sh`, `--init-file`).
  Template: `db-users.example.sql`.
- **Environment** (a `.env` file next to the compose file):

  | variable | default | what |
  |---|---|---|
  | `VAMDC_DEBUG` | `0` | Django `DEBUG` |
  | `VAMDC_QUERY_STORE` | `0` | `1`: notify the VAMDC Query Store of every answered data request (requests without User-Agent never are). Only on public servers, not on test copies |
  | `VAMDC_MIRRORS` | empty | comma-separated base URLs of mirrors (e.g. `https://mirror.example.org/tap/`), added as `accessURL`s in the VOSI capabilities. On the primary node only |
  | `MARIADB_INNODB_BUFFER_POOL_SIZE` | MariaDB default (128M) | e.g. `2G` |
  | `IMAGE_TAG` | `latest` | tag of the images |

## Starting it

```
mkdir -p secrets && chmod 700 secrets
cp vamdcsecrets.example.py secrets/vamdcsecrets.py   # then edit it
cp db-users.example.sql    secrets/db-users.sql      # then edit it
docker compose -f compose.example.yaml pull
docker compose -f compose.example.yaml up -d
```

The database starts with the schema only. To load data from a `mysqldump`, as
the MariaDB root user (local socket inside the container), for example:

```
docker compose -f compose.example.yaml exec -T mariadb-qchitool-pah-dev \
    mariadb pahdata_develop_02 < dump.sql
```

Updating: `pull` again (or change `IMAGE_TAG`) and `up -d`; the data are in
the volumes and are not touched. If a new image needs a change of the database
schema, the matching QchiTool release migrates it, and must run first.

## Reverse proxy

The container answers plain http on port 80 (published on 127.0.0.1:8080 in
the example); the host, or a front machine, gives the public name, http and
https, and the certificate. Examples: `proxy-apache.conf.example`,
`proxy-nginx.conf.example`. What matters:

1. **Keep the original `Host` header** (Apache `ProxyPreserveHost On`, nginx
   `proxy_set_header Host $host`): the node builds the URLs it publishes from
   it.
2. **Set `X-Forwarded-Proto`** to the scheme the client used, always
   overwriting any value sent by the client. The node trusts it
   (`SECURE_PROXY_SSL_HEADER`) for the addresses it writes in
   `/tap/capabilities` and `/tap/availability`: without it they are `http://`
   even when the node is called with https.
3. **Serve both http and https, without redirecting http to https:** the VAMDC
   registry and some clients use the http address.
4. **Long timeout:** a large query can take minutes before the first byte
   (Apache `ProxyTimeout 600`, nginx `proxy_read_timeout 600s`).
5. **Large answers, unbuffered:** XSAMS documents can be tens of MB (nginx
   `proxy_buffering off`).
6. **Pass the client address** in `X-Forwarded-For` (Apache does it by
   itself). The container logs it (`mod_remoteip`, `usage-stats.conf`); with
   rootless docker it is the only record of it.
7. **Do not rewrite the answers** (no `mod_proxy_html`, no `sub_filter`).
8. **Drop the backend's `Upgrade` header** (nginx `proxy_hide_header
   Upgrade`): an `Upgrade: h2,h2c` passed on by nginx makes HTTP/2 answers
   invalid, and clients get an empty page. The image no longer enables
   `mod_http2`, but the proxy should not depend on it.

Checks:

```
curl -s https://vamdc.example.org/tap/capabilities | grep -o 'https\?://[^<]*tap/'
curl -s http://vamdc.example.org/tap/capabilities  | grep -o 'https\?://[^<]*tap/'
curl -sI -H 'User-Agent:' "https://vamdc.example.org/tap/sync?LANG=VSS2&FORMAT=XSAMS&QUERY=select+*+where+MoleculeStoichiometricFormula+%3D+'C10H8'"
```

The first must print the https address, the second the http one; the third
(without User-Agent, so not sent to the Query Store) must answer 200 with the
`VAMDC-COUNT-*` headers.

## Notes

- The node and the database are on a private docker network; only the node's
  port is published, and only to the host's proxy.
- The container runs four WSGI processes with four threads each
  (`WSGIDaemonProcess ... processes=4 threads=4`), so that one long query
  does not hold up the others.
- `HEAD` requests reach the node as `HEAD` (`WSGIMapHEADToGET Off`): the node
  answers with the `VAMDC-*` headers only, without building the document.
