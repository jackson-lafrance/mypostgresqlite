# MyPostgreSQLite

VIDEO COMING TONIGHT!!!

ULTIMATE SQL query engine

## Build and run

```sh
make -j4
./build/vql --db ./db --frames 32
```

`--db` just defaults to `db` and the directory and catalog are created if needed
Tables and statistics stay available even when you restart the program
`--frames` defaults to 32 and has to be at least 4

## Shell commands

```sql
CREATE TABLE R (id INT, label VARCHAR(40));
INSERT INTO R VALUES (1, 'first');
LOAD R FROM 'data/r.csv';
ANALYZE R;
SELECT * FROM R ORDER BY id;
EXPLAIN SELECT id FROM R WHERE id > 10;
EXPLAIN ANALYZE SELECT id FROM R WHERE id > 10;
SET frames = 4;
HELP;
QUIT;
-- THIS IS A COMMENT
```

CSV files have no header and one record per line
Quote fields that contain commas with double quotes

Invalid fields stop loading and report the line and column in an error
Earlier valid rows remain loaded since loading isnt a transaction guy

Paths with spaces must be quoted and paths are relative to the current directory

## Measurements

All the queries report result row count, page reads/writes, elapsed milliseconds, estimated root rows, and actual root rows

- Cached pages can produce zero disk reads. And planinng I/O is excluded.
- Time measurements dont count parsing, analysis, and optimization

## Shell Stuff and Things

The shell also accepts redirected input with no prompt
Any command error makes that run return status 1 but if you have later commands they will still run
Incomplete commands at EOF are errors

## Tests and standalone tools

The build creates four standalone tools as well as the shell:

```sh
./build/storage create-table --db ./db --name R --schema 'a:INT,b:VARCHAR(20)'
./build/storage load --db ./db --table R --file data/r.csv
./build/storage scan --db ./db --table R --frames 8 --json
./build/storage layout --db ./db --table R --page 1
./build/storage trace --db ./db --file trace.txt --frames 16 --policy lru --json
./build/sql parse --query 'SELECT * FROM R;' --explain
./build/sql check --db ./db --file query.sql
./build/sql compile --db ./db --file query.sql --json > logical.json
./build/opt analyze --db ./db --table R --buckets 20
./build/opt plan --db ./db --logical logical.json --frames 32 --json > physical.json
./build/opt explain --db ./db --logical logical.json --frames 32
./build/opt dp-table --db ./db --logical logical.json --frames 32
./build/exec run --db ./db --plan physical.json --frames 32 --json
./build/exec trace --db ./db --plan physical.json --frames 32
```

run all the tests with

```sh
python3 tests/run_all.py
```
