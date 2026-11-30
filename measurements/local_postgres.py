"""Temporary local PostgreSQL for result comparisons. PostgreSQL must be installed."""
from collections import Counter
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile


def quote(text, mark='"'):
    return mark + str(text).replace(mark, mark * 2) + mark


def query_text(sql):
    """Remove the final semicolon/comments without changing quoted strings."""
    text, quoted, ended, i = [], None, False, 0
    while i < len(sql):
        ch = sql[i]
        if quoted:
            text.append(ch)
            if ch == quoted:
                if i + 1 < len(sql) and sql[i + 1] == quoted:
                    text.append(ch)
                    i += 1
                else:
                    quoted = None
        elif sql.startswith("--", i):
            i = sql.find("\n", i)
            if i == -1:
                break
            text.append("\n")
        elif ch == ";":
            if ended:
                raise ValueError("Use one query per SQL file")
            ended = True
        elif ended:
            if not ch.isspace():
                raise ValueError("Use one query per SQL file")
        else:
            text.append(ch)
            if ch in ("'", '"'):
                quoted = ch
        i += 1
    if quoted:
        raise ValueError("Unterminated SQL string/identifier")
    return "".join(text).strip()


class LocalPostgres:
    def __init__(self):
        candidates = list((Path.home() / ".local/opt").glob("vql-postgresql-*/usr/bin"))
        found = os.environ.get("PG_BIN") or (str(Path(shutil.which("initdb")).parent) if shutil.which("initdb") else None)
        if not found and candidates:
            found = str(max(candidates, key=lambda p: p.stat().st_mtime))
        if not found:
            raise RuntimeError("Install PostgreSQL or set PG_BIN to its bin directory")
        self.bin = Path(found)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        libraries = self.env.get("LD_LIBRARY_PATH", "")
        self.env["LD_LIBRARY_PATH"] = str(self.bin.parent / "lib") + (":" + libraries if libraries else "")
        self.root = None

    def command(self, name, *args):
        return subprocess.run([str(self.bin / name), *map(str, args)], env=self.env,
                              capture_output=True, text=True, check=True, timeout=120).stdout

    def __enter__(self):
        self.root = Path(tempfile.mkdtemp(prefix="vql-postgres-"))
        self.data, self.socket = self.root / "data", self.root / "socket"
        self.socket.mkdir(mode=0o700)
        try:
            self.command("initdb", "-D", self.data, "--no-locale", "--encoding=UTF8",
                         "--auth-local=trust", "--auth-host=reject", "--username=vql_reference")
            options = shlex.join(["-c", "listen_addresses=", "-c", f"unix_socket_directories={self.socket}", "-p", "55432"])
            self.command("pg_ctl", "-D", self.data, "-l", self.root / "postgres.log", "-o", options, "-w", "start")
            self.version = self.sql("SELECT version();").strip()
            return self
        except Exception:
            self.close()
            raise

    def close(self):
        if self.root:
            if (self.data / "postmaster.pid").exists():
                self.command("pg_ctl", "-D", self.data, "-m", "fast", "-w", "stop")
            # If shutdown fails, leave the directory intact rather than delete live data.
            shutil.rmtree(self.root)
            self.root = None

    def __exit__(self, *_):
        self.close()

    def sql(self, text):
        return self.command("psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-h", self.socket,
                            "-p", "55432", "-U", "vql_reference", "-d", "postgres", "-c", text)

    def load(self, db, tables):
        seen = set()
        for table in tables:
            name = table["name"].lower()
            schema = json.loads(db.run("storage", "scan", "--db", db.db, "--table", table["name"], "--limit", 0, "--json").stdout)["schema"]
            names = [field[0].lower() for field in schema]
            if name in seen or len(set(names)) != len(names):
                raise ValueError("Names collide under PostgreSQL case folding")
            seen.add(name)
            columns = [quote(n) + " " + ("INTEGER" if f[1] == "INT" else f"VARCHAR({int(f[2])})") for n, f in zip(names, schema)]
            self.sql(f"CREATE TABLE {quote(name)} ({','.join(columns)});")
            path = quote(Path(table["csv"]).resolve(), "'")
            self.sql(f"COPY {quote(name)} FROM {path} WITH (FORMAT csv, FORCE_NOT_NULL ({','.join(map(quote, names))}));")

    def rows(self, sql):
        text = "BEGIN READ ONLY; SELECT COALESCE(json_agg(row_to_json(r)), '[]'::json) FROM (" + query_text(sql) + "\n) r; COMMIT;"
        # Keep duplicate output names in SELECT * joins; do not turn rows into dicts.
        return json.loads(self.sql(text), object_pairs_hook=lambda fields: [value for _, value in fields])

    def compare(self, sql, actual):
        expected = self.rows(sql)
        def bag(rows):
            return Counter(json.dumps(row, ensure_ascii=False) for row in rows)
        left, right = bag(actual), bag(expected)
        return {"matches_postgresql_bag": left == right, "vql_rows": len(actual), "postgresql_rows": len(expected),
                "vql_only_examples": list((left - right).items())[:3], "postgresql_only_examples": list((right - left).items())[:3]}


if __name__ == "__main__":
    with LocalPostgres() as pg:
        print(pg.version)
        print(pg.rows("SELECT 1 AS ready;"))
