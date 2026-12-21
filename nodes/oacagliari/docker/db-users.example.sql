-- Database user of the node. Copy to secrets/db-users.sql (mode 600) with
-- your user and password (the same as in vamdcsecrets.py). MariaDB runs it at
-- every start (--init-file, see start-mariadb.sh), so it must be idempotent.
-- The node only reads: SELECT is enough for it. (In our stack the same user
-- also serves the QchiTool web site, which writes, and has ALL PRIVILEGES.)
CREATE USER IF NOT EXISTS 'CHANGE-ME'@'%' IDENTIFIED BY 'CHANGE-ME';
ALTER USER 'CHANGE-ME'@'%' IDENTIFIED BY 'CHANGE-ME';
GRANT SELECT ON pahdata_develop_02.* TO 'CHANGE-ME'@'%';
FLUSH PRIVILEGES;
