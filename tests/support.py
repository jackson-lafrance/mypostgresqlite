"""Shared test/measurement plumbing. Uses only Python's standard library."""
from collections import Counter
import csv
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "build"
FETCH = "_ZN3vql7storage10BufferPool10fetch_pageEmm"
UNPIN = "_ZN3vql7storage10BufferPool10unpin_pageEmmb"


def build_probe():
    """Link test-only observers; do not edit production sources or objects."""
    target = BIN / "tests" / "contract_probe"
    target.parent.mkdir(parents=True, exist_ok=True)
    sources = list((ROOT / "lib").rglob("*.cc"))
    objects = [BIN / p.relative_to(ROOT).with_suffix(".o") for p in sources]
    inputs = [ROOT / "tests/contract_probe.cc", *objects,
              *list((ROOT / "lib").rglob("*.h")), ROOT / "tests/support.py"]
    if target.exists() and target.stat().st_mtime >= max(p.stat().st_mtime for p in inputs):
        return target
    flags = ["-std=c++20", "-O1", "-g", "-Wall", "-Wextra", "-Wpedantic"]
    includes = [f"-I{ROOT / 'lib' / m / 'include'}" for m in
                ("storage", "algebra", "query", "optimizer")]
    jsonflags = shlex.split(subprocess.check_output(
        ["pkg-config", "--cflags", "--libs", "jsoncpp"], text=True))
    # Function-entry counters observe the unchanged sort implementation. Inline
    # standard-library functions are excluded. The normal binaries are untouched.
    instrumented = target.parent / "sort_observed.o"
    sort_source = ROOT / "lib/algebra/src/operators/sort_operator.cc"
    subprocess.run([os.environ.get("CXX", "g++"), *flags, *includes,
                    *[f for f in jsonflags if f.startswith("-I")],
                    "-finstrument-functions", "-finstrument-functions-exclude-file-list=/usr/include",
                    "-c", str(sort_source), "-o", str(instrumented)], check=True)
    objects = [instrumented if p == BIN / sort_source.relative_to(ROOT).with_suffix(".o")
               else p for p in objects]
    subprocess.run([os.environ.get("CXX", "g++"), *flags, "-fno-access-control", *includes,
                    *[f for f in jsonflags if f.startswith("-I")],
                    str(ROOT / "tests/contract_probe.cc"), *map(str, objects),
                    f"-Wl,--wrap={FETCH}", f"-Wl,--wrap={UNPIN}",
                    *[f for f in jsonflags if not f.startswith("-I")],
                    "-o", str(target)], check=True)
    return target


def bag(rows):
    return Counter(tuple(row) for row in rows)


def column(name):
    return {"kind": "column", "name": name}


def literal(value):
    return {"kind": "integer" if isinstance(value, int) else "varchar", "value": value}


def compare(left, op, right):
    return {"kind": "comparison", "operator": op, "left": left, "right": right}


def condition(left, op, right):
    return compare(column(left), op, column(right))


def scan(table):
    return {"op": "seqscan", "table": table}


def nodes(plan):
    yield plan
    for key in ("child", "left", "right"):
        if isinstance(plan.get(key), dict):
            yield from nodes(plan[key])


class Database:
    def __init__(self, directory=None):
        self.temp = tempfile.TemporaryDirectory(prefix="vql-contract-") if directory is None else None
        self.path = Path(self.temp.name if self.temp else directory)
        self.path.mkdir(parents=True, exist_ok=True)
        self.db = self.path / "db"
        self.scratch = self.path / "temporary-pages"
        self.scratch.mkdir(exist_ok=True)
        self.env = dict(os.environ, TMPDIR=str(self.scratch))
        self.serial = 0

    def close(self):
        if self.temp:
            self.temp.cleanup()

    def run(self, tool, *args, expected=0, input=None, timeout=120):
        command = [str(BIN / tool), *map(str, args)]
        result = subprocess.run(command, input=input, capture_output=True, text=True,
                                env=self.env, timeout=timeout)
        if expected is not None and result.returncode != expected:
            raise AssertionError(f"{shlex.join(command)}\nexit={result.returncode}, expected={expected}"
                                 f"\nstdout: {result.stdout[:2000]}\nstderr: {result.stderr[:2000]}")
        return result

    def file(self, suffix, content):
        self.serial += 1
        path = self.path / f"input-{self.serial}.{suffix}"
        path.write_text(content)
        return path

    def table(self, name, schema, rows):
        self.run("storage", "create-table", "--db", self.db, "--name", name,
                 "--schema", schema)
        self.serial += 1
        path = self.path / f"input-{self.serial}.csv"
        with path.open("w", newline="") as stream:
            csv.writer(stream, lineterminator="\n").writerows(rows)
        self.run("storage", "load", "--db", self.db, "--table", name, "--file", path)

    def compile(self, sql, expected=0):
        path = self.file("sql", sql)
        result = self.run("sql", "compile", "--db", self.db, "--file", path,
                          "--json", expected=expected)
        return json.loads(result.stdout) if expected == 0 else result

    def optimize(self, plan, frames=4):
        path = self.file("json", json.dumps(plan))
        return json.loads(self.run("opt", "plan", "--db", self.db,
                                  "--logical", path, "--frames", frames, "--json").stdout)

    def execute(self, plan, frames=4):
        path = self.file("json", json.dumps(plan))
        result = json.loads(self.run("exec", "run", "--db", self.db,
                                     "--plan", path, "--frames", frames, "--json").stdout)
        if list(self.scratch.iterdir()):
            raise AssertionError(f"Temporary pages leaked: {list(self.scratch.iterdir())}")
        return result

    def query(self, sql, frames=4):
        return self.execute(self.optimize(self.compile(sql), frames), frames)

    def probe(self, mode, *args, expected=0):
        build_probe()
        return self.run("tests/contract_probe", mode, *args, expected=expected)

    def observe(self, plan, frames=4, callback_failure=False):
        path = self.file("json", json.dumps(plan))
        result = self.probe("execute", self.db, frames, path,
                            "throw" if callback_failure else "normal")
        return json.loads(result.stdout)

    def analyze(self, table, buckets=20):
        self.run("opt", "analyze", "--db", self.db, "--table", table, "--buckets", buckets)


def fixture(db):
    db.table("Emp", "eid:INT,name:VARCHAR(20),did:INT,age:INT,salary:INT,mgr:INT,city:VARCHAR(20)",
             [(1, "Ada", 10, 40, 100, 1, "Ottawa"),
              (2, "Bob", 10, 30, 200, 1, "Ottawa"),
              (3, "Cal", 20, 20, 300, 1, "Toronto"),
              (4, "Dee", 20, 50, 400, 2, "Toronto")])
    db.table("Dept", "did:INT,title:VARCHAR(20),budget:INT,city:VARCHAR(20)",
             [(10, "CS", 2000, "Ottawa"), (20, "Math", 500, "Toronto")])
    db.table("Third", "did:INT,flag:INT", [(10, 1), (20, 2)])
    db.table("Fourth", "did:INT", [(10,), (20,)])
    db.table("Empty", "a:INT,b:VARCHAR(20)", [])
