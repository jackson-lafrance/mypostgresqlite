#!/usr/bin/env python3
"""Run the measurements and save raw results. Missing inputs stay marked blocked."""
import argparse
from contextlib import ExitStack
import csv
import hashlib
import json
import math
from pathlib import Path
import platform
import statistics
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from support import Database, build_probe, condition, fixture, scan


def pages(db, table):
    """Parse the COMPLETE heap file, including every directory page."""
    raw = (db.db / (table + ".db")).read_bytes()
    current, result, seen = 0, [], set()
    while current != 0xffffffff:
        if current in seen:
            raise ValueError("directory cycle")
        seen.add(current)
        page_id, following, count = struct.unpack_from("<IIH", raw, current * 4096)
        if page_id != current or count > 681:
            raise ValueError("invalid directory")
        for i in range(count):
            data_id, free = struct.unpack_from("<IH", raw, current * 4096 + 10 + 6 * i)
            header = struct.unpack_from("<IHH", raw, data_id * 4096)
            result.append({"page_id": data_id, "slots": header[1], "free_end": header[2], "free_bytes": free})
        current = following
    return result


def sort_passes(n, b):
    if n == 0:
        return 0
    runs, passes = math.ceil(n / b), 1
    while runs > 1:
        runs = math.ceil(runs / (b - 1)); passes += 1
    return passes


def formula(algorithm, m, n, b):
    def sort_cost(p):
        return 0 if not p else 2 * p * (sort_passes(p, b) - 1) + p
    if algorithm == "nested_loop_join":
        return m + math.ceil(m / (b - 2)) * n
    if algorithm == "hash_join":
        return 3 * (m + n)
    return sort_cost(m) + sort_cost(n) + m + n


def join_plan(algorithm):
    return {"op": algorithm, "condition": condition("R.a", "=", "S.a"), "left": scan("R"), "right": scan("S")}


def observation(db, plan, b):
    result = db.observe(plan, b)
    result.pop("rows", None)
    result["temporary_files_after"] = len(list(db.scratch.iterdir()))
    # Do not hide a failed experiment behind a zero or a fabricated measurement.
    result["status"] = "failed" if "error" in result or result.get("sorted_key_order") is False else "measured"
    return result


def storage_measurements(inputs):
    result = {"capacity": [], "policies": [], "scan_cost": []}
    with tempfile.TemporaryDirectory(prefix="vql-m1-measure-") as directory:
        db = Database(directory)
        cases = [("Ints", "a:INT,b:INT,c:INT", 12, lambda i: (i, i, i)),
                 ("Short", "a:INT,b:VARCHAR(5),c:INT", 13, lambda i: (i, "bob", i)),
                 ("Long", "a:INT,b:VARCHAR(200)", 206, lambda i: (i, "x" * 200))]
        for table, schema, width, row in cases:
            computed = 4088 // (width + 4)
            db.table(table, schema, [row(i) for i in range(computed * 3 + 1)])
            layout = pages(db, table)
            result["capacity"].append({"table": table, "record_bytes": width,
                                       "computed_records_per_page": computed,
                                       "measured_full_page_slots": layout[0]["slots"],
                                       "data_pages": len(layout), "page_1": layout[0]})
        # M1 §8 explicitly defines this experiment as a 500-data-page heap.
        db.table("Scan500", "a:INT,b:VARCHAR(200)", [(i, "x" * 200) for i in range(19 * 500)])
        for b in (2, 8, 64):
            command = ("storage", "scan", "--db", db.db, "--table", "Scan500", "--frames", b, "--json")
            output = json.loads(db.run(*command).stdout)
            repeated = json.loads(db.run(*command).stdout)
            result["scan_cost"].append({"frames": b, "data_pages": len(pages(db, "Scan500")),
                                        "rows": len(output["rows"]), "stats": output["stats"],
                                        "identical_on_repeat": output == repeated})
        supplied = inputs.get("traces", [])
        if supplied and len(supplied) != 5:
            raise ValueError("M1 requires exactly five supplied traces")
        for index in range(5):
            for policy in ("lru", "clock"):
                for b in (4, 16, 64, 256):
                    item = {"trace": index + 1, "policy": policy, "frames": b}
                    if not supplied:
                        item.update(status="blocked", reason="Instructor trace file not supplied")
                    else:
                        path = Path(supplied[index])
                        output = json.loads(db.run("storage", "trace", "--db", db.db, "--file", path,
                                                   "--frames", b, "--policy", policy, "--json").stdout)
                        item.update(output, status="measured")
                        item["hit_rate"] = output["hits"] / max(1, output["hits"] + output["misses"])
                        item["input_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                    result["policies"].append(item)
        # This input is reconstructed from M1 §8, NOT passed off as an instructor file.
        trace3 = db.file("trace", "".join(f"{p}\n" for _ in range(10) for p in range(80)))
        result["specified_sequential_pattern"] = []
        for policy in ("lru", "clock"):
            output = json.loads(db.run("storage", "trace", "--db", db.db, "--file", trace3,
                                       "--frames", 64, "--policy", policy, "--json").stdout)
            output["source"] = "Reconstructed 80-page sequential scan repeated ten times; not an official trace file"
            result["specified_sequential_pattern"].append(output)
    return result


def execution_measurements():
    result = {"joins": [], "sort": [], "skew": []}
    for n_pages in (4, 64, 256):
        with tempfile.TemporaryDirectory(prefix="vql-m2-join-") as directory:
            db = Database(directory)
            row_count = n_pages * 19  # 206-byte record + 4-byte slot.
            for table, payload in (("R", "x"), ("S", "y")):
                db.table(table, "a:INT,p:VARCHAR(200)", [(i, payload * 200) for i in range(row_count)])
            m, n = len(pages(db, "R")), len(pages(db, "S"))
            for b in (4, 16, 64, 256):
                for algorithm in ("nested_loop_join", "sort_merge_join", "hash_join"):
                    print(f"M2 join {algorithm} M={m} N={n} B={b}", flush=True)
                    measured = observation(db, join_plan(algorithm), b)
                    measured["expected_output_rows"] = row_count
                    measured["row_count_matches"] = measured.get("totals", {}).get("tuples_out") == row_count
                    if not measured["row_count_matches"]:
                        measured["status"] = "failed"
                    measured.update(algorithm=algorithm, left_pages=m, right_pages=n,
                                    left_rows=row_count, right_rows=row_count, frames=b,
                                    formula_page_io=formula(algorithm, m, n, b))
                    result["joins"].append(measured)
    for n_pages, b in ((8, 3), (32, 4), (80, 4), (80, 16), (320, 16), (320, 64)):
        with tempfile.TemporaryDirectory(prefix="vql-m2-sort-") as directory:
            db = Database(directory)
            print(f"M2 sort N={n_pages} B={b}", flush=True)
            if b == 3:
                # The executor requires >=4; test the specified sort-only example
                # directly on an eight-page, one-reader input, without heap directories.
                sample = json.loads(db.probe("unit", "sort_example", db.path).stdout)
                item = {"status": "measured", "disk_reads": sample["total_page_reads"],
                        "disk_writes": sample["total_page_writes"],
                        "totals": {**sample["counters"], "page_reads": sample["total_page_reads"], "page_writes": sample["total_page_writes"]},
                        "nodes": [{**sample["counters"], "label": "sort", "depth": 0},
                                  {**sample["input_counters"], "label": "temporary input", "depth": 1}],
                        "initial_sort_runs": sample["initial_runs"], "materialized_merge_calls": sample["materialized_merges"],
                        "peak_pinned_pages": sample["peak_pinned_pages"], "remaining_pinned_pages": sample["remaining_pinned_pages"],
                        "temporary_files_after": len(list(db.scratch.iterdir())), "sorted_key_order": True,
                        "input_method": "sort-only worked example: flushed eight-page temporary input; all eight input pages reread"}
            else:
                db.table("R", "a:INT,p:VARCHAR(200)", [(i, "x" * 200) for i in reversed(range(n_pages * 19))])
                item = observation(db, {"op": "sort", "keys": [["R.a", "asc"]], "child": scan("R")}, b)
            item["expected_output_rows"] = n_pages * 19
            item["row_count_matches"] = item.get("totals", {}).get("tuples_out") == n_pages * 19
            if not item["row_count_matches"]:
                item["status"] = "failed"
            runs = item["initial_sort_runs"]
            levels, expected_merges, current = 0, 0, runs
            while current > 1:
                expected_merges += current // (b - 1) + int(current % (b - 1) > 1)
                current = math.ceil(current / (b - 1)); levels += 1
            item.update(input_pages=n_pages, frames=b, formula_passes=sort_passes(n_pages, b),
                        materialized_merge_levels=levels,
                        observed_merge_schedule_matches=item["materialized_merge_calls"] == expected_merges,
                        # Code materializes every merge, then streams a final file scan.
                        measured_algorithm_passes=(1 + levels + int(runs > 0)),
                        pass_method="Observed generation/merge call counts; levels derived from fixed B-1 fan-in and checked against merge calls. Includes final file-read pass.")
            result["sort"].append(item)
    # Forty percent of each input has the same key. Keep row width large so that
    # the heavy partition exceeds B-1 pages without an enormous output bag.
    for skew in (False, True):
        with tempfile.TemporaryDirectory(prefix="vql-m2-skew-") as directory:
            db = Database(directory)
            total, heavy = 400, 160
            for table, payload in (("R", "x"), ("S", "y")):
                rows = [(0 if skew and i < heavy else i + 1, payload * 200) for i in range(total)]
                db.table(table, "a:INT,p:VARCHAR(200)", rows)
            item = json.loads(db.probe("hash", db.db, 4).stdout)
            item.update(skew_fraction=.4 if skew else 0, frames=4, rows_per_input=total)
            result["skew"].append(item)
    # The join grid supplies both required crossover experiments: B at fixed size,
    # and size at fixed B. Preserve ties; never pick a winner silently.
    result["crossovers"] = []
    for size in (4, 64, 256):
        for b in (4, 16, 64, 256):
            matching = [r for r in result["joins"] if r["left_pages"] == size and r["frames"] == b and r["status"] == "measured"]
            if not matching:
                continue
            best = min(r["disk_reads"] + r["disk_writes"] for r in matching)
            result["crossovers"].append({"input_pages_each": size, "frames": b, "best_page_io": best,
                "winners": [r["algorithm"] for r in matching if r["disk_reads"] + r["disk_writes"] == best]})
    return result


def lower_baseline(node):
    """Written-order BNL, no rewrite or projection pushdown. BNL accepts all predicates."""
    op = node["op"]
    output = {k: v for k, v in node.items() if k not in ("child", "left", "right", "positions", "hidden_positions", "key_positions", "drop_hidden")}
    for key in ("child", "left", "right"):
        if key in node:
            output[key] = lower_baseline(node[key])
    output["op"] = {"scan": "seqscan", "select": "filter", "join": "nested_loop_join", "cross": "nested_loop_join"}.get(op, op)
    if op == "cross":
        output["condition"] = {"kind": "comparison", "operator": "=", "left": {"kind": "integer", "value": 1}, "right": {"kind": "integer", "value": 1}}
    if op in ("distinct", "group_by"):
        output["mode"] = "sort"
    if op == "project" and "hidden_columns" in node:
        hidden = output.pop("hidden_columns")
        output["columns"] = node["columns"] + hidden
        if "aliases" in node:
            output["aliases"] = node["aliases"] + hidden
    if op == "sort" and node.get("drop_hidden"):
        original = node["child"]
        return {"op": "project", "columns": original.get("aliases", original["columns"]), "child": output}
    return output


def workload_database(db, specification):
    for table in specification["tables"]:
        db.run("storage", "create-table", "--db", db.db, "--name", table["name"], "--schema", table["schema"])
        db.run("storage", "load", "--db", db.db, "--table", table["name"], "--file", table["csv"])


def qerror(estimated, actual):
    if estimated == actual == 0:
        return 1
    if min(estimated, actual) == 0:
        return "infinity"
    return max(estimated, actual) / min(estimated, actual)


def measure_ablation(db, logical_inputs, baseline_results, frames):
    import ablation
    from support import bag
    binary = ablation.build()
    rows = []
    for rule, description in ablation.RULES.items():
        row = {"disabled_rule": rule, "description": description, "status": "measured", "queries": []}
        for filename, logical in logical_inputs:
            item = {"query": Path(filename).name}
            try:
                normal = db.optimize(logical, frames)
                control = ablation.optimize(db, logical, frames, 0, binary)
                if control != normal:
                    raise RuntimeError("All-enabled measurement build differs from normal optimizer")
                plan = ablation.optimize(db, logical, frames, rule, binary)
                observed = observation(db, plan, frames)
                same = bag(db.execute(plan, frames)["rows"]) == bag(db.execute(normal, frames)["rows"])
                item.update(observed, output_bag_matches_all_rules=same,
                            all_enabled_control_matches=True, physical_plan_changed=plan != normal)
                if not same:
                    item["status"] = "failed"
            except Exception as exc:
                item.update(status="failed", error=str(exc))
            if item["status"] != "measured":
                row["status"] = "failed"
            row["queries"].append(item)
        if len(logical_inputs) != 20 or any(q["status"] != "measured" for q in baseline_results):
            row["status"] = "failed"
        row["without_rule_total_io"] = sum(q.get("disk_reads", 0) + q.get("disk_writes", 0) for q in row["queries"])
        row["with_all_rules_total_io"] = sum(q.get("optimized", {}).get("disk_reads", 0) + q.get("optimized", {}).get("disk_writes", 0) for q in baseline_results)
        row["total_note"] = "Partial/incorrect runs are not valid workload totals; inspect status before interpreting them"
        rows.append(row)
    return {"status": "measured" if all(r["status"] == "measured" for r in rows) else "failed", "rules": rows,
            "provenance": json.loads((ROOT / "build/measurements/ablation-provenance.json").read_text())}


def optimizer_measurements(inputs):
    import ablation
    ablation.build()
    result = {"ablation_controls": {"status": "ready", "method": "Measurement-only copied optimizer with seven guarded rules; production code unchanged"}}
    official = inputs.get("optimizer")
    if not official:
        for key in ("estimation", "optimization_payoff", "rewrite_ablation", "correlation"):
            result[key] = {"status": "blocked", "reason": "Supplied 20-query workload and dataset not found locally"}
        if inputs.get("_local_postgres"):
            result["postgresql"] = {"status": "blocked", "reason": "Need the supplied 20 queries and data; local PostgreSQL setup was checked separately"}
    else:
        if len(official["queries"]) != 20:
            raise ValueError("M4 requires exactly twenty supplied queries")
        result["queries"] = []
        with tempfile.TemporaryDirectory(prefix="vql-m4-workload-") as directory, ExitStack() as stack:
            db = Database(directory)
            workload_database(db, official)
            for table in official["tables"]:
                db.analyze(table["name"], official.get("buckets", 20))
            pg = None
            if official.get("local_postgres"):
                from local_postgres import LocalPostgres
                pg = stack.enter_context(LocalPostgres())
                pg.load(db, official["tables"])
                result["postgresql"] = {"version": pg.version, "location": "local, temporary Unix-socket-only cluster"}
            logical_inputs = []
            for filename in official["queries"]:
                item = {"query": Path(filename).name}
                try:
                    sql = Path(filename).read_text()
                    logical = db.compile(sql)
                    logical_inputs.append((filename, logical))
                    plan = db.optimize(logical, official.get("frames", 32))
                    baseline_plan = lower_baseline(logical)
                    optimized = observation(db, plan, official.get("frames", 32))
                    baseline = observation(db, baseline_plan, official.get("frames", 32))
                    errors = [qerror(n["estimated_rows"], n["tuples_out"]) for n in optimized.get("nodes", []) if "estimated_rows" in n]
                    chosen_io = optimized["disk_reads"] + optimized["disk_writes"]
                    baseline_io = baseline["disk_reads"] + baseline["disk_writes"]
                    from support import bag
                    actual = db.execute(plan, official.get("frames", 32))
                    same_rows = bag(actual["rows"]) == bag(db.execute(baseline_plan, official.get("frames", 32))["rows"])
                    item.update(query_sha256=hashlib.sha256(sql.encode()).hexdigest(),
                                optimized=optimized, baseline=baseline, q_errors=errors,
                                output_bags_match=same_rows,
                                chosen_over_baseline_io=chosen_io / baseline_io if baseline_io else None,
                                status="measured" if same_rows and optimized["status"] == baseline["status"] == "measured" else "failed")
                    if pg:
                        item["postgresql"] = pg.compare(sql, actual["rows"])
                        if not item["postgresql"]["matches_postgresql_bag"]:
                            item["status"] = "failed"
                except Exception as exc:
                    item.update(status="failed", error=str(exc))
                result["queries"].append(item)
            if pg:
                matches = sum(q.get("postgresql", {}).get("matches_postgresql_bag", False) for q in result["queries"])
                result["postgresql"].update(status="measured" if matches == 20 else "failed", matches=matches, queries=20)
            errors = [e for q in result["queries"] for e in q.get("q_errors", [])]
            finite = [float("inf") if e == "infinity" else e for e in errors]
            median = statistics.median(finite) if finite else None
            complete = all(q["status"] == "measured" for q in result["queries"]) and bool(errors)
            result["estimation"] = {"status": "measured" if complete else "failed", "median_q_error": "infinity" if median == float("inf") else median,
                                     "worst_q_error": "infinity" if float("inf") in finite else max(finite, default=None),
                                     "note": "Summaries cover successful node observations only; inspect failed query records"}
            ratios = [q["chosen_over_baseline_io"] for q in result["queries"] if q.get("chosen_over_baseline_io") is not None]
            result["optimization_payoff"] = {"status": "measured" if complete else "failed",
                "baseline": "written-order BNL, no rewrites; fresh pools, estimator/catalog metadata can be warm",
                "ratio_range": [min(ratios), max(ratios)] if ratios else None}
            result["rewrite_ablation"] = measure_ablation(db, logical_inputs, result["queries"], official.get("frames", 32))
            correlation = official.get("correlation")
            result["correlation"] = {"status": "blocked", "reason": "Requires identified correlated columns, failing query and a verified better alternative plan"}
            if correlation:
                try:
                    sql = Path(correlation["query"]).read_text()
                    chosen_plan = db.optimize(db.compile(sql), official.get("frames", 32))
                    better_plan = json.loads(Path(correlation["better_plan"]).read_text())
                    chosen = observation(db, chosen_plan, official.get("frames", 32))
                    better = observation(db, better_plan, official.get("frames", 32))
                    from support import bag
                    same = bag(db.execute(chosen_plan, official.get("frames", 32))["rows"]) == bag(db.execute(better_plan, official.get("frames", 32))["rows"])
                    extra = chosen["disk_reads"] + chosen["disk_writes"] - better["disk_reads"] - better["disk_writes"]
                    result["correlation"] = {"status": "measured" if same and extra > 0 else "failed", "columns": correlation["columns"],
                        "chosen": chosen, "better": better, "output_bags_match": same, "extra_page_io": extra,
                        "failed_assumption": "Predicate independence; validate the query really refers to the supplied correlated columns",
                        "preventive_statistic": "Joint value frequencies or multicolumn dependency information"}
                except Exception as exc:
                    result["correlation"] = {"status": "failed", "error": str(exc)}
    # M4 requires one FULL four-relation DP table; the spec does not require this
    # particular table to come from the unavailable twenty-query workload.
    with tempfile.TemporaryDirectory(prefix="vql-m4-dp-") as directory:
        db = Database(directory); fixture(db)
        for table in ("Emp", "Dept", "Third", "Fourth"):
            db.analyze(table)
        sql = "SELECT Emp.eid FROM Emp JOIN Dept ON Emp.did=Dept.did JOIN Third ON Dept.did=Third.did JOIN Fourth ON Third.did=Fourth.did;"
        logical = db.compile(sql)
        path = db.file("json", json.dumps(logical))
        result["four_relation_dp"] = {"status": "measured", "source": "generated deterministic fixture", "sql": sql,
            "table": db.run("opt", "dp-table", "--db", db.db, "--logical", path, "--frames", 4).stdout}
    return result


def integration_measurements(inputs):
    official = inputs.get("integration")
    if not official:
        return {"status": "pending", "reason": "The hidden 25-query workload has not been released; user requested the supplied 20-query comparison locally instead"}
    if len(official["queries"]) != 25:
        raise ValueError("Integration requires exactly twenty-five supplied queries")
    result = {"queries": [], "postgresql": {"status": "blocked", "reason": "Set PG environment connection settings for the OpenStack reference database; runner does not create or alter it"}}
    with tempfile.TemporaryDirectory(prefix="vql-integration-measure-") as directory:
        db = Database(directory); workload_database(db, official)
        for table in official["tables"]:
            db.analyze(table["name"])
        for filename in official["queries"]:
            item = {"query": Path(filename).name}
            try:
                sql = Path(filename).read_text()
                started = time.monotonic()
                process = db.run("vql", "--db", db.db, "--frames", official.get("frames", 32), input=sql + "\nQUIT;\n", expected=None)
                item.update(exit_code=process.returncode, shell_output=process.stdout, error=process.stderr,
                            process_wall_ms=(time.monotonic() - started) * 1000,
                            status="measured" if process.returncode == 0 else "failed")
                logical = db.compile(sql)
                plan = db.optimize(logical, official.get("frames", 32))
                actual = db.execute(plan, official.get("frames", 32))
                item["rows"] = len(actual["rows"])
                if official.get("compare_postgresql"):
                    # Connection settings stay in environment; do not store credentials.
                    reference = subprocess.run(["psql", "-X", "--csv", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql],
                                               capture_output=True, text=True, timeout=120)
                    if reference.returncode:
                        item["reference_error"] = "psql failed; inspect connection/access separately"
                        item["status"] = "failed"
                    else:
                        from collections import Counter
                        expected = list(csv.reader(reference.stdout.splitlines()))
                        item["matches_postgresql_bag"] = Counter(tuple(map(str, row)) for row in actual["rows"]) == Counter(tuple(row) for row in expected)
                        if not item["matches_postgresql_bag"]:
                            item["status"] = "failed"
            except Exception as exc:
                item.update(status="failed", error=str(exc))
            result["queries"].append(item)
    result["status"] = "measured" if all(q["status"] == "measured" for q in result["queries"]) else "failed"
    if official.get("compare_postgresql"):
        result["postgresql"] = {"status": "compared" if all(q.get("matches_postgresql_bag") for q in result["queries"]) else "failed", "note": "Reference database location comes from user PG environment settings; verify it is the required OpenStack instance"}
    return result


def svg_plot(path, points, xlabel):
    colors = {"nested_loop_join": "#b33", "sort_merge_join": "#36a", "hash_join": "#393"}
    maxx = max((p[0] for data in points.values() for p in data), default=1)
    maxy = max((p[1] for data in points.values() for p in data), default=1)
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="720" height="390" viewBox="0 0 720 390">',
             '<rect width="720" height="390" fill="white"/>',
             '<path d="M70 30V330H690" fill="none" stroke="black"/>',
             f'<text x="330" y="380">{xlabel}</text>', '<text x="5" y="20">Page reads + writes</text>']
    for index, (name, data) in enumerate(points.items()):
        coords = " ".join(f"{70 + x/maxx*600:.2f},{330-y/maxy*280:.2f}" for x, y in data)
        lines.append(f'<polyline points="{coords}" fill="none" stroke="{colors[name]}" stroke-width="2"/>')
        lines.append(f'<text x="{80 + index*200}" y="355" fill="{colors[name]}">{name}</text>')
        for x, y in data:
            px, py = 70+x/maxx*600, 330-y/maxy*280
            lines.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="3" fill="{colors[name]}"/>')
            lines.append(f'<text x="{px:.2f}" y="{max(12,py-5):.2f}" font-size="10">{y}</text>')
    for x in sorted({p[0] for data in points.values() for p in data}):
        lines.append(f'<text x="{70+x/maxx*600:.2f}" y="345" font-size="10">{x}</text>')
    lines.append('</svg>')
    path.write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inputs", type=Path, help="JSON paths to instructor-provided input files")
    parser.add_argument("--output", type=Path, default=ROOT / "measurements/results.json")
    parser.add_argument("--modules", nargs="+", choices=("m1", "m2", "m4", "integration"),
                        default=["m1", "m2", "m4", "integration"])
    parser.add_argument("--local-postgres", action="store_true", help="Compare the supplied 20 M4 queries in an isolated local PostgreSQL cluster")
    args = parser.parse_args()
    inputs = json.loads(args.inputs.read_text()) if args.inputs else {}
    if args.local_postgres:
        inputs["_local_postgres"] = True
        if inputs.get("optimizer"):
            inputs["optimizer"]["local_postgres"] = True
    build_probe()
    fresh = {"metadata": {"platform": platform.platform(), "python": platform.python_version(),
                           "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                           "engine_state": "local uncommitted worktree; source SHA-256 recorded below",
                           "source_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                             for p in sorted((ROOT / "lib").rglob("*.cc"))},
                           "io_method": "fresh execution buffer pool per probe; planning I/O excluded; operating-system cache does not alter disk-manager call counts",
                           "instrumentation": "GNU ld wraps fetch/unpin for peak pin counts; unchanged sort source compiled separately with function-entry counters; no production source edits"}}
    result = json.loads(args.output.read_text()) if args.output.exists() else {}
    if result and len(set(args.modules)) < 4:
        if result.get("metadata", {}).get("source_sha256") != fresh["metadata"]["source_sha256"]:
            parser.error("Engine changed: use a new --output or rerun all modules")
    result["metadata"] = fresh["metadata"]
    if not inputs.get("integration") and "integration" in result:
        result["integration"] = integration_measurements(inputs)
    for name, action in (("m1", lambda: storage_measurements(inputs)), ("m2", execution_measurements),
                         ("m4", lambda: optimizer_measurements(inputs)), ("integration", lambda: integration_measurements(inputs))):
        if name not in args.modules:
            continue
        print("Measuring " + name, flush=True)
        try:
            result[name] = action()
        except Exception as exc:
            result[name] = {"status": "failed", "error": str(exc)}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    joins = result.get("m2", {}).get("joins", [])
    for filename, predicate, x, label in (("join-crossover-frames.svg", lambda r: r["left_pages"] == 256, "frames", "Frames B (256-page inputs)"),
                                           ("join-crossover-size.svg", lambda r: r["frames"] == 4, "left_pages", "Data pages per input (B=4)")):
        if "m2" not in args.modules:
            continue
        groups = {algorithm: sorted((r[x], r["disk_reads"] + r["disk_writes"]) for r in joins if r["algorithm"] == algorithm and predicate(r) and r["status"] == "measured")
                  for algorithm in ("nested_loop_join", "sort_merge_join", "hash_join")}
        svg_plot(args.output.parent / filename, groups, label)
    print("Saved " + str(args.output), flush=True)
    # Missing required inputs and failed experiments must not look like success.
    def incomplete(value):
        if isinstance(value, dict):
            return value.get("status") in ("blocked", "failed") or any(incomplete(v) for v in value.values())
        return isinstance(value, list) and any(incomplete(v) for v in value)
    return 1 if any(incomplete(result.get(name, {})) for name in args.modules) else 0


if __name__ == "__main__":
    raise SystemExit(main())
