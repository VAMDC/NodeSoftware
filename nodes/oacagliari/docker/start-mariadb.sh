#!/bin/sh
# Start MariaDB in the container. The database user and its password are not
# in the image: they come from /run/secrets/db-users.sql (compose secret,
# secrets/db/users.sql), run by MariaDB at every start with --init-file.
# mariadbd refuses to use the mounted file directly (permission denied even if
# readable), so it gets a private copy owned by mysql, in the container only.
cd / && umask 077 && chown -R mysql:mysql /var/lib/mysql && export HOME=/etc/mysql/
mkdir -p /run/mysqld && chown mysql:mysql /run/mysqld
# InnoDB buffer pool size from the environment (compose file, set per host in
# .env), e.g. 4G; not set = MariaDB default (128M)
set --
case "$MARIADB_INNODB_BUFFER_POOL_SIZE" in
    "") ;;
    *[!0-9KMGkmg]*) echo "start-mariadb: invalid MARIADB_INNODB_BUFFER_POOL_SIZE, ignored" >&2 ;;
    *) set -- "--innodb-buffer-pool-size=$MARIADB_INNODB_BUFFER_POOL_SIZE" ;;
esac
if [ -r /run/secrets/db-users.sql ]; then
    cp /run/secrets/db-users.sql /run/mysqld/db-users.sql
    chown mysql:mysql /run/mysqld/db-users.sql && chmod 600 /run/mysqld/db-users.sql
    exec /usr/bin/mariadbd-safe --skip-syslog --init-file=/run/mysqld/db-users.sql "$@"
fi
echo "start-mariadb: /run/secrets/db-users.sql missing: no database user is created" >&2
exec /usr/bin/mariadbd-safe --skip-syslog "$@"
