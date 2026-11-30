"""Tests for VQL's implemented API. Coverage: tests/REQUIREMENTS.md.

Use AS aliases, structured conditions and the project's documented output formats.
Expected values are independent of the implementation; no failures are skipped.
"""
import json
import struct
import tempfile
import unittest
from support import (Database, bag, build_probe, column, compare, condition,
                     fixture, literal, nodes, scan)


class ContractCase(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.addCleanup(self.db.close)

    def assertRows(self, result, expected):
        self.assertEqual(bag(result["rows"]), bag(expected))
        self.assertEqual(result["totals"]["tuples_out"], len(expected))

    def assertClean(self, observed, frames=4):
        self.assertNotIn("error", observed, observed)
        self.assertEqual(observed["remaining_pinned_pages"], 0, observed)
        self.assertLessEqual(observed["peak_pinned_pages"], frames, observed)
        self.assertFalse(list(self.db.scratch.iterdir()))


class StorageTests(ContractCase):
    def test_page_bytes_and_slots(self):
        """M1 §§2,3: layout example, stable/dead slots, capacity, record bound."""
        self.db.probe("unit", "page", self.db.path)

    def test_disk_page_io(self):
        """M1 §1: fixed-page access, bounds, round trip, exact I/O counts."""
        self.db.probe("unit", "disk", self.db.path)

    def test_buffer_pinning_dirty_flush_errors(self):
        """M1 §5,9: both policies, pinned eviction, double unpin, dirty flush."""
        self.db.probe("unit", "buffer", self.db.path)

    def test_new_page_is_pinned_on_fetch(self):
        """Selected API: new_page returns an ID; fetch pins its zero-filled, dirty page."""
        self.db.probe("unit", "new_page_fetch", self.db.path)

    def test_heap_delete_all_and_catalog_counts(self):
        """M1 §4,6,10: get/delete/dead RID, live counts, empty deleted heap."""
        result = json.loads(self.db.probe("unit", "heap", self.db.path).stdout)
        self.assertIn("deleted", result["dead_rid_error"].lower())

    def test_scan_larger_than_twenty_b_has_two_pin_bound(self):
        """M1 §10: stream a >20B-page heap with at most two pins."""
        self.db.probe("unit", "scan", self.db.path)

    def test_reference_policy_trace_and_determinism(self):
        """M1 §5.3,7,10: published trace and repeatable required JSON fields."""
        trace = self.db.file("txt", "1\n2\n3\n1\n4\n2\n")
        for policy, expected in (("lru", (1, 5, 2)), ("clock", (2, 4, 1))):
            with self.subTest(policy=policy):
                values = []
                for _ in range(2):
                    result = json.loads(self.db.run("storage", "trace", "--db", self.db.db,
                                                    "--file", trace, "--frames", 3,
                                                    "--policy", policy, "--json").stdout)
                    values.append(result)
                    self.assertEqual(tuple(result[k] for k in ("hits", "misses", "evictions")), expected)
                    self.assertEqual(result["reads"], expected[1])
                    self.assertEqual(result["writes"], 0)
                    self.assertEqual((result["policy"], result["frames"]), (policy, 3))
                self.assertEqual(*values)

    def test_csv_schema_persistence_layout_and_record_encoding(self):
        """M1 §§1,2,6,7: CSV quoting, catalog restart, raw byte/layout contract."""
        self.db.table("R", "a:INT,b:VARCHAR(20),c:INT", [(42, "bob", 7), (-1, 'a,"b', 9)])
        result = json.loads(self.db.run("storage", "scan", "--db", self.db.db,
                                       "--table", "R", "--frames", 2, "--json").stdout)
        self.assertEqual(result["schema"], [["a", "INT"], ["b", "VARCHAR", 20], ["c", "INT"]])
        self.assertEqual(result["rows"], [[42, "bob", 7], [-1, 'a,"b', 9]])
        self.assertEqual(set(result["stats"]), {"hits", "misses", "evictions", "reads", "writes"})
        raw = (self.db.db / "R.db").read_bytes()
        self.assertEqual(len(raw) % 4096, 0)
        self.assertEqual(struct.unpack_from("<IIH", raw), (0, 0xffffffff, 1))
        self.assertEqual(struct.unpack_from("<IHH", raw, 4096), (1, 2, 4096 - 13 - 14))
        self.assertEqual(raw[4096 + 4083:8192], struct.pack("<iH", 42, 3) + b"bob" + struct.pack("<i", 7))
        layout = self.db.run("storage", "layout", "--db", self.db.db, "--table", "R", "--page", 1).stdout
        self.assertIn("slot 0 at byte 8: offset=4083 length=13", layout)

    def test_csv_errors_stop_at_line_and_column(self):
        """M1 §§6,9: invalid INT/overlong VARCHAR stop loading with context."""
        for bad, column_name in (("bad,x", "a"), ("2,toolong", "b")):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as directory:
                db = Database(directory)
                db.table("R", "a:INT,b:VARCHAR(2)", [])
                path = db.file("csv", "1,ok\n" + bad + "\n3,no\n")
                result = db.run("storage", "load", "--db", db.db, "--table", "R", "--file", path, expected=1)
                self.assertIn("line 2", result.stderr)
                self.assertIn(column_name, result.stderr)
                rows = json.loads(db.run("storage", "scan", "--db", db.db, "--table", "R", "--json").stdout)["rows"]
                self.assertEqual(rows, [[1, "ok"]])

    def test_oversized_record_error_names_table_and_row(self):
        """M1 §9: record overflow diagnostics, not only field-width errors."""
        schema = ",".join(f"s{i}:VARCHAR(255)" for i in range(16))
        self.db.table("Wide", schema, [])
        path = self.db.file("csv", ",".join(["x" * 255] * 16) + "\n")
        result = self.db.run("storage", "load", "--db", self.db.db, "--table", "Wide", "--file", path, expected=1)
        self.assertIn("Wide", result.stderr)
        self.assertIn("line 1", result.stderr)


class ExecutionTests(ContractCase):
    def setUp(self):
        super().setUp()
        self.db.table("R", "a:INT,b:VARCHAR(240)", [(1, "x"), (2, "y"), (2, "y"), (3, "z")])
        self.db.table("S", "a:INT,b:VARCHAR(240)", [(2, "p"), (2, "q"), (4, "r")])
        self.db.table("E", "a:INT,b:VARCHAR(240)", [])

    def join(self, algorithm, left="R", right="S", op="="):
        return {"op": algorithm, "condition": condition(left + ".a", op, right + ".a"),
                "left": scan(left), "right": scan(right)}

    def test_pipeline_bag_projection_filter_counts_order_limit(self):
        """M2 §§2.1-3,2.10: bag projection, condition count, sort keys, early LIMIT."""
        predicate = {"kind": "logical", "operator": "and",
                     "left": compare(column("R.a"), ">", literal(1)),
                     "right": compare(column("R.a"), "<", literal(4))}
        plan = {"op": "project", "columns": ["R.a"],
                "child": {"op": "filter", "condition": predicate, "child": scan("R")}}
        result = self.db.execute(plan)
        self.assertRows(result, [[2], [2], [3]])
        self.assertEqual(result["totals"]["comparisons"], 4)
        plan = {"op": "sort", "keys": [["R.a", "desc"], ["R.b", "asc"]], "child": scan("R")}
        self.assertEqual(self.db.execute(plan)["rows"], [[3, "z"], [2, "y"], [2, "y"], [1, "x"]])
        self.db.table("Text", "s:VARCHAR(8)", [("é",), ("z",), ("Z",)])
        self.assertEqual(self.db.execute({"op": "sort", "keys": [["Text.s", "asc"]], "child": scan("Text")})["rows"], [["Z"], ["z"], ["é"]])
        for n in (0, 1):
            limited = {"op": "limit", "count": n, "child": scan("R")}
            observed = self.db.observe(limited)
            self.assertClean(observed)
            self.assertEqual([node["tuples_out"] for node in observed["nodes"]], [n, n])

    def test_distinct_both_modes(self):
        """M2 §2.4: full-row duplicates removed by either implementation."""
        for mode in ("sort", "hash"):
            with self.subTest(mode=mode):
                self.assertRows(self.db.execute({"op": "distinct", "mode": mode, "child": scan("R")}),
                                [[1, "x"], [2, "y"], [3, "z"]])

    def test_grouping_both_modes_all_aggregates_and_global(self):
        """M2 §2.6: COUNT/SUM/AVG/MIN/MAX, grouped and zero-key groups."""
        for mode in ("sort", "hash"):
            with self.subTest(mode=mode):
                plan = {"op": "group_by", "mode": mode, "keys": ["R.a"],
                        "aggregates": [["count", "*"], ["sum", "R.a"], ["avg", "R.a"],
                                       ["min", "R.b"], ["max", "R.b"]], "child": scan("R")}
                self.assertRows(self.db.execute(plan), [[1, 1, 1, "1.0000", "x", "x"],
                                                       [2, 2, 4, "2.0000", "y", "y"],
                                                       [3, 1, 3, "3.0000", "z", "z"]])
                plan["keys"] = []
                plan["aggregates"] = [["count", "R.a"], ["sum", "R.a"], ["avg", "R.a"],
                                      ["min", "R.a"], ["max", "R.a"]]
                self.assertRows(self.db.execute(plan), [[4, 8, "2.0000", 1, 3]])

    def test_avg_is_four_decimal_text(self):
        """AVG uses VARCHAR(16), including four digits after the decimal point."""
        filtered = {"op": "filter", "condition": compare(column("R.a"), ">", literal(1)), "child": scan("R")}
        for mode in ("sort", "hash"):
            for child, expected in ((scan("R"), "2.0000"), (filtered, "2.3333")):
                with self.subTest(mode=mode, expected=expected):
                    plan = {"op": "group_by", "mode": mode, "keys": [],
                            "aggregates": [["avg", "R.a"]], "child": child}
                    result = self.db.execute(plan)
                    self.assertRows(result, [[expected]])
                    self.assertEqual(result["schema"], [["avg_R_a", "VARCHAR", 16]])

    def test_three_joins_duplicate_keys_schema_and_comparisons(self):
        """M2 §§2.7-9,6: four duplicate matches, same bag/schema; BNL compares every pair."""
        expected = [[2, "y", 2, "p"], [2, "y", 2, "p"],
                    [2, "y", 2, "q"], [2, "y", 2, "q"]]
        for algorithm in ("nested_loop_join", "sort_merge_join", "hash_join"):
            with self.subTest(algorithm=algorithm):
                result = self.db.execute(self.join(algorithm))
                self.assertRows(result, expected)
                self.assertEqual([c[0] for c in result["schema"]], ["R.a", "R.b", "S.a", "S.b"])
                path = self.db.file("json", json.dumps(self.join(algorithm)))
                trace = self.db.run("exec", "trace", "--db", self.db.db, "--plan", path, "--frames", 4).stdout
                self.assertEqual(len(trace.strip().splitlines()), 3)
                self.assertTrue(trace.startswith(algorithm))
                self.assertTrue(all("tuples_out=" in line and "comparisons=" in line and "reads=" in line and "writes=" in line for line in trace.splitlines()))
                observed = self.db.observe(self.join(algorithm))
                self.assertClean(observed)
                if algorithm == "nested_loop_join":
                    self.assertEqual(observed["nodes"][0]["comparisons"], 4 * 3)

    def test_inequality_join(self):
        """M2 §2.7: BNL accepts non-equality conditions."""
        self.assertRows(self.db.execute(self.join("nested_loop_join", op="<")),
                        [[a, b, c, d] for a, b in ((1, "x"), (2, "y"), (2, "y"), (3, "z"))
                         for c, d in ((2, "p"), (2, "q"), (4, "r")) if a < c])

    def test_set_operators_names_types_and_bags(self):
        """M2 §2.10: concatenate bags; UNION/INTERSECT/EXCEPT deduplicate; left names."""
        left = {"op": "project", "columns": ["R.a"], "child": scan("R")}
        right = {"op": "project", "columns": ["S.a"], "child": scan("S")}
        for op, rows in (("union_all", [[1], [2], [2], [3], [2], [2], [4]]),
                         ("union", [[1], [2], [3], [4]]), ("intersect", [[2]]), ("except", [[1], [3]])):
            with self.subTest(op=op):
                result = self.db.execute({"op": op, "left": left, "right": right})
                self.assertRows(result, rows)
                self.assertEqual(result["schema"], [["R.a", "INT"]])

    def test_empty_inputs_through_every_operator(self):
        """M2 §§2.6,6: every operator and both modes handle empty input."""
        unary = [scan("E"), {"op": "filter", "condition": compare(column("E.a"), "=", literal(1)), "child": scan("E")},
                 {"op": "project", "columns": ["E.a"], "child": scan("E")},
                 {"op": "sort", "keys": [["E.a", "asc"]], "child": scan("E")},
                 {"op": "limit", "count": 1, "child": scan("E")}]
        for mode in ("sort", "hash"):
            unary.extend([{"op": "distinct", "mode": mode, "child": scan("E")},
                          {"op": "group_by", "mode": mode, "keys": ["E.a"],
                           "aggregates": [["count", "*"]], "child": scan("E")}])
        for plan in unary:
            with self.subTest(plan=plan):
                self.assertRows(self.db.execute(plan), [])
                self.assertClean(self.db.observe(plan))
        for algorithm in ("nested_loop_join", "sort_merge_join", "hash_join"):
            for left, right in (("E", "R"), ("R", "E")):
                with self.subTest(algorithm=algorithm, left=left, right=right):
                    plan = self.join(algorithm, left, right)
                    self.assertRows(self.db.execute(plan), [])
                    self.assertClean(self.db.observe(plan))
        for op in ("union_all", "union", "intersect", "except"):
            for empty_left in (True, False):
                plan = {"op": op, "left": scan("E" if empty_left else "R"),
                        "right": scan("R" if empty_left else "E")}
                expected = [] if op == "intersect" or (op == "except" and empty_left) else [[1, "x"], [2, "y"], [3, "z"]]
                if op == "union_all":
                    expected = [[1, "x"], [2, "y"], [2, "y"], [3, "z"]]
                with self.subTest(op=op, empty_left=empty_left):
                    self.assertRows(self.db.execute(plan), expected)
                    self.assertClean(self.db.observe(plan))
        for mode in ("sort", "hash"):
            plan = {"op": "group_by", "mode": mode, "keys": [], "aggregates": [["count", "*"]], "child": scan("E")}
            self.assertRows(self.db.execute(plan), [[0]])
            for aggregate in ("sum", "avg", "min", "max"):
                with self.subTest(mode=mode, aggregate=aggregate):
                    plan["aggregates"] = [[aggregate, "E.a"]]
                    path = self.db.file("json", json.dumps(plan))
                    self.db.run("exec", "run", "--db", self.db.db, "--plan", path, "--frames", 4, "--json", expected=1)
                    self.assertFalse(list(self.db.scratch.iterdir()))

    def test_spilling_unary_and_set_operators_at_four_frames(self):
        """M2 §§1.2,2.4-6,2.10: >=20B input, bounded pins, full results and cleanup."""
        rows = [(i % 97, str(i % 97).zfill(3) + "x" * 237) for i in range(1400)]
        self.db.table("Big", "a:INT,b:VARCHAR(240)", rows)
        self.db.table("Big2", "a:INT,b:VARCHAR(240)", rows[350:] + [(1000, "z" * 240)])
        sort_plan = {"op": "sort", "keys": [["Big.a", "asc"]], "child": scan("Big")}
        self.assertEqual([r[0] for r in self.db.execute(sort_plan)["rows"]], sorted(r[0] for r in rows))
        self.assertClean(self.db.observe(sort_plan))
        for mode in ("sort", "hash"):
            for op in ("distinct", "group_by"):
                plan = {"op": op, "mode": mode, "child": scan("Big")}
                if op == "group_by":
                    plan.update(keys=["Big.a"], aggregates=[["count", "*"]])
                    expected = [[key, sum(r[0] == key for r in rows)] for key in range(97)]
                else:
                    expected = sorted(set(rows))
                with self.subTest(op=op, mode=mode):
                    self.assertRows(self.db.execute(plan), expected)
                    self.assertClean(self.db.observe(plan))
        for op in ("union", "intersect", "except"):
            plan = {"op": op, "left": scan("Big"), "right": scan("Big2")}
            l, r = set(rows), set(rows[350:] + [(1000, "z" * 240)])
            expected = {"union": l | r, "intersect": l & r, "except": l - r}[op]
            with self.subTest(op=op):
                self.assertRows(self.db.execute(plan), sorted(expected))
                self.assertClean(self.db.observe(plan))

        # This sort materializes every merge, carrying singleton runs forward.
        observed = self.db.observe(sort_plan)
        runs = observed["initial_sort_runs"]
        expected_materialized_merges = 0
        while runs > 1:  # B=4 gives fan-in 3, including the final merge.
            expected_materialized_merges += runs // 3 + int(runs % 3 > 1)
            runs = (runs + 2) // 3
        with self.subTest(requirement="materialized merge schedule"):
            self.assertEqual(observed["materialized_merge_calls"], expected_materialized_merges)
        with self.subTest(requirement="N=8 B=3 worked example"):
            self.db.probe("unit", "sort_example", self.db.path)

    def test_duplicate_runs_over_budget_hash_overflow_and_large_output(self):
        """M2 §§2.8-9,6: duplicate run exceeds B, overflow, output larger than inputs."""
        self.db.table("L", "a:INT,b:VARCHAR(240)", [(1, "l" * 240)] * 80)
        self.db.table("T", "a:INT,b:VARCHAR(240)", [(1, "r" * 240)] * 80)
        for algorithm in ("nested_loop_join", "sort_merge_join", "hash_join"):
            with self.subTest(algorithm=algorithm):
                plan = self.join(algorithm, "L", "T")
                result = self.db.execute(plan)
                self.assertRows(result, [[1, "l" * 240, 1, "r" * 240]] * 6400)
                self.assertClean(self.db.observe(plan))
                sorted_plan = {"op": "sort", "keys": [["L.a", "asc"]], "child": plan}
                self.assertClean(self.db.observe(sorted_plan))

    def test_invalid_plan_errors_before_execution(self):
        """M2 §4: malformed JSON, node/field/value errors, unknown names, types."""
        malformed = self.db.file("json", '{"op": "sort",')
        result = self.db.run("exec", "run", "--db", self.db.db, "--plan", malformed, "--json", expected=1)
        self.assertTrue(result.stderr.strip())
        self.assertEqual(result.stdout, "")
        bad_plans = [({"op": "sort", "child": scan("R")}, "sort"),
                     ({"op": "filter", "condition": 3, "child": scan("R")}, "filter"),
                     ({"op": "merge_join"}, "merge_join"),
                     ({"op": "sort", "keys": [["R.a", "sideways"]], "child": scan("R")}, "sort"),
                     ({"op": "project", "columns": ["R.missing"], "child": scan("R")}, "project"),
                     (scan("Missing"), "seqscan"),
                     (self.join("nested_loop_join", "R", "R"), "nested_loop_join"),
                     ({"op": "filter", "condition": compare(column("R.a"), "=", literal("x")), "child": scan("R")}, "filter"),
                     ({"op": "union", "left": scan("R"), "right": {"op": "project", "columns": ["S.a"], "child": scan("S")}}, "union"),
                     ({"op": "intersect", "left": {"op": "project", "columns": ["R.a"], "child": scan("R")},
                       "right": {"op": "project", "columns": ["S.b"], "child": scan("S")}}, "intersect"),
                     ({"op": "group_by", "mode": "sort", "keys": [], "aggregates": [["sum", "R.b"]], "child": scan("R")}, "group_by")]
        for algorithm in ("hash_join", "sort_merge_join"):
            bad_plans.append((self.join(algorithm, op="<"), algorithm))
        # Every required physical node: omit each required field, then give each
        # one the wrong JSON type. Child errors identify their structural path.
        templates = [scan("R"),
                     {"op": "filter", "condition": compare(column("R.a"), ">", literal(1)), "child": scan("R")},
                     {"op": "project", "columns": ["R.a"], "child": scan("R")},
                     {"op": "rename", "to": "X", "child": scan("R")},
                     {"op": "sort", "keys": [["R.a", "asc"]], "child": scan("R")},
                     {"op": "distinct", "mode": "sort", "child": scan("R")},
                     {"op": "group_by", "mode": "sort", "keys": ["R.a"], "aggregates": [["count", "*"]], "child": scan("R")},
                     {"op": "limit", "count": 1, "child": scan("R")}]
        templates.extend(self.join(algorithm) for algorithm in ("nested_loop_join", "sort_merge_join", "hash_join"))
        templates.extend({"op": op, "left": scan("R"), "right": scan("S")} for op in ("union_all", "union", "intersect", "except"))
        for template in templates:
            for field in (key for key in template if key != "op"):
                for invalid in ((None, 42, 1.5) if field == "count" else (None, 42)):
                    changed = dict(template)
                    if invalid is None:
                        del changed[field]
                    elif field == "count":
                        changed[field] = -1 if invalid == 42 else invalid
                    else:
                        changed[field] = invalid
                    bad_plans.append((changed, "root" if field in ("child", "left", "right") else template["op"]))
        for plan, label in bad_plans:
            with self.subTest(plan=plan):
                path = self.db.file("json", json.dumps(plan))
                result = self.db.run("exec", "run", "--db", self.db.db, "--plan", path, "--json", expected=1)
                self.assertIn(label, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(list(self.db.scratch.iterdir()))

    def test_structured_predicate_plan(self):
        """Physical plans use structured JSON conditions."""
        predicate = compare(column("R.a"), ">", literal(1))
        self.assertRows(self.db.execute({"op": "filter", "condition": predicate, "child": scan("R")}),
                        [[2, "y"], [2, "y"], [3, "z"]])

    def test_cleanup_after_callback_failure(self):
        """M2 §1.1: failed execution releases buffers and temporary files."""
        for plan in (scan("R"), {"op": "sort", "keys": [["R.a", "asc"]], "child": scan("R")},
                     self.join("nested_loop_join"), self.join("sort_merge_join"), self.join("hash_join")):
            with self.subTest(plan=plan["op"]):
                observed = self.db.observe(plan, callback_failure=True)
                self.assertIn("test callback failure", observed.get("error", ""))
                self.assertEqual(observed["remaining_pinned_pages"], 0, observed)
                self.assertFalse(list(self.db.scratch.iterdir()))

    def test_execution_counters_are_repeatable(self):
        """Project §1.4/M2 §1.2: same data, plan and B produce identical counts."""
        for algorithm in ("nested_loop_join", "sort_merge_join", "hash_join"):
            with self.subTest(algorithm=algorithm):
                self.assertEqual(self.db.execute(self.join(algorithm)), self.db.execute(self.join(algorithm)))


class SQLTests(ContractCase):
    def setUp(self):
        super().setUp()
        fixture(self.db)

    def reject(self, sql, category, *words):
        result = self.db.compile(sql, expected=1)
        self.assertIn("error: " + category + ":", result.stderr)
        self.assertRegex(result.stderr, r"at line \d+, column \d+")
        for word in words:
            self.assertIn(word, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_01_self_join_renames(self):
        sql = "SELECT e.name, m.name FROM Emp AS e JOIN Emp AS m ON e.mgr=m.eid;"
        p = self.db.compile(sql)
        self.assertEqual([(n["to"], n["child"]["table"]) for n in nodes(p) if n["op"] == "rename"],
                         [("e", "Emp"), ("m", "Emp")])
        self.assertRows(self.db.query(sql), [["Ada", "Ada"], ["Bob", "Ada"], ["Cal", "Ada"], ["Dee", "Bob"]])

    def test_02_star_three_shared_names(self):
        p = self.db.compile("SELECT * FROM Emp JOIN Dept ON Emp.did=Dept.did JOIN Third ON Dept.did=Third.did;")
        self.assertEqual(p["columns"], ["Emp.eid", "Emp.name", "Emp.did", "Emp.age", "Emp.salary", "Emp.mgr", "Emp.city",
                                       "Dept.did", "Dept.title", "Dept.budget", "Dept.city", "Third.did", "Third.flag"])

    def test_03_ambiguous_name(self):
        self.reject("SELECT did FROM Emp, Dept;", "ambiguity", "Emp", "Dept")

    def test_04_union_versus_all(self):
        for word, op, rows in (("UNION", "union", [["Ottawa"], ["Toronto"]]),
                               ("UNION ALL", "union_all", [["Ottawa"]] * 3 + [["Toronto"]] * 3)):
            with self.subTest(word=word):
                sql = f"SELECT city FROM Emp {word} SELECT city FROM Dept;"
                self.assertEqual(self.db.compile(sql)["op"], op)
                self.assertRows(self.db.query(sql), rows)

    def test_05_where_and_having_positions(self):
        sql = "SELECT did,COUNT(*) AS n FROM Emp WHERE age>25 GROUP BY did HAVING COUNT(*)>1 ORDER BY n DESC LIMIT 10;"
        p = self.db.compile(sql)
        chain = []
        while "child" in p:
            chain.append(p["op"]); p = p["child"]
        self.assertEqual(chain, ["limit", "sort", "project", "select", "group_by", "select"])
        self.assertRows(self.db.query(sql), [[10, 2]])

    def test_06_non_grouped_column(self):
        self.reject("SELECT name,COUNT(*) FROM Emp GROUP BY did;", "aggregate")

    def test_07_aggregate_in_where(self):
        self.reject("SELECT did FROM Emp WHERE COUNT(*)>1;", "aggregate")

    def test_08_subquery_alias_join(self):
        sql = "SELECT t.did,t.n,Dept.title FROM (SELECT did,COUNT(*) AS n FROM Emp GROUP BY did) AS t JOIN Dept ON t.did=Dept.did;"
        p = self.db.compile(sql)
        self.assertTrue(any(n["op"] == "rename" and n["to"] == "t" for n in nodes(p)))
        self.assertRows(self.db.query(sql), [[10, 2, "CS"], [20, 2, "Math"]])

    def test_09_order_by_hidden_column(self):
        self.assertEqual(self.db.query("SELECT name FROM Emp ORDER BY age;")["rows"], [["Cal"], ["Bob"], ["Ada"], ["Dee"]])

    def test_10_comparison_type_error(self):
        self.reject("SELECT name FROM Emp WHERE age>'30';", "type")

    def test_11_unknown_table_and_column(self):
        table = self.db.compile("SELECT * FROM Missing;", expected=1).stderr
        column_error = self.db.compile("SELECT missing FROM Emp;", expected=1).stderr
        self.assertIn("Missing", table); self.assertIn("missing", column_error)
        self.assertNotEqual(table, column_error)
        self.reject("SELECT * FROM Missing;", "name")
        self.reject("SELECT missing FROM Emp;", "name")

    def test_12_duplicate_alias(self):
        self.reject("SELECT * FROM Emp,Emp;", "name")

    def test_13_count_without_group_by_empty_and_nonempty(self):
        self.assertRows(self.db.query("SELECT COUNT(*) FROM Emp;"), [[4]])
        self.assertRows(self.db.query("SELECT COUNT(*) FROM Empty;"), [[0]])

    def test_14_set_schema_error(self):
        self.reject("SELECT age FROM Emp UNION SELECT title FROM Dept;", "schema")

    def test_15_four_table_forms_preserve_predicate_positions(self):
        comma = self.db.compile("SELECT Emp.eid FROM Emp,Dept,Third,Fourth WHERE Emp.did=Dept.did AND Dept.did=Third.did AND Third.did=Fourth.did;")
        joined = self.db.compile("SELECT Emp.eid FROM Emp JOIN Dept ON Emp.did=Dept.did JOIN Third ON Dept.did=Third.did JOIN Fourth ON Third.did=Fourth.did;")
        self.assertEqual(sum(n["op"] == "cross" for n in nodes(comma)), 3)
        self.assertEqual(sum(n["op"] == "join" for n in nodes(joined)), 3)
        self.assertEqual(comma["child"]["op"], "select")
        self.assertEqual(joined["child"]["op"], "join")

    def test_grammar_lexical_precedence_associativity_and_diagnostics(self):
        """M3 §§1,2,6: hand-written lexical rules and grammar decisions."""
        sql = "-- comment\nSeLeCt name FROM Emp WHERE NOT age=40 AND age>=+30 OR age<>20 ORDER BY age DESC;"
        self.assertEqual(self.db.query(sql)["rows"], [["Dee"], ["Ada"], ["Bob"]])
        self.assertEqual(self.db.query("SELECT name FROM Emp WHERE name='Ada' OR name='O''Brien';")["rows"], [["Ada"]])
        p = self.db.compile("SELECT did FROM Emp UNION SELECT did FROM Dept EXCEPT SELECT did FROM Third;")
        self.assertEqual((p["op"], p["left"]["op"]), ("except", "union"))
        self.reject("SELECT * FROM emp;", "name")
        self.reject("SELECT @ FROM Emp;", "lexical")
        self.reject("SELECT FROM Emp;", "syntax")
        sqlfile = self.db.file("sql", "SELECT * FROM Emp; SELECT * FROM Dept;")
        self.assertEqual(self.db.run("sql", "check", "--db", self.db.db, "--file", sqlfile).stdout, "")
        parsed = self.db.run("sql", "parse", "--query", "SELECT * FROM Emp;", "--explain").stdout
        self.assertIn("Select", parsed)
        for sql, category in (("CREATE TABLE Emp (a INT);", "schema"),
                              ("CREATE TABLE Bad (a INT,a INT);", "schema"),
                              ("CREATE TABLE Bad (a VARCHAR(256));", "schema"),
                              ("INSERT INTO Emp VALUES (1);", "schema"),
                              ("INSERT INTO Empty VALUES ('wrong','x');", "type"),
                              ("SELECT SUM(name) FROM Emp;", "type")):
            with self.subTest(sql=sql):
                self.reject(sql, category)
        self.assertEqual(self.db.query("SELECT age AS name FROM Emp ORDER BY name;")["rows"], [[20], [30], [40], [50]])

    def test_canonical_plans_with_structured_conditions(self):
        """Check complete logical plan shapes using the project's JSON format."""
        def unary(op, child, **fields):
            return dict(op=op, child=child, **fields)
        emp, dept = {"op": "scan", "table": "Emp"}, {"op": "scan", "table": "Dept"}
        e, d = unary("rename", emp, to="e"), unary("rename", dept, to="d")
        joined = dict(op="join", condition=condition("e.did", "=", "d.did"), left=e, right=d)
        grouped = unary("group_by", unary("select", emp, condition=compare(column("Emp.age"), ">", literal(25))),
                        keys=["Emp.did"], aggregates=[["count", "*", "n"], ["avg", "Emp.salary", "avg_sal"]])
        subquery = unary("rename", unary("project", unary("group_by", emp, keys=["Emp.did"],
                          aggregates=[["count", "*", "n"]]), columns=["Emp.did", "n"]), to="t")
        all_columns = ["e.eid", "e.name", "e.did", "e.age", "e.salary", "e.mgr", "e.city",
                       "d.did", "d.title", "d.budget", "d.city"]
        cases = [
            ("SELECT name,age FROM Emp WHERE age>30;", unary("project", unary("select", emp, condition=compare(column("Emp.age"), ">", literal(30))), columns=["Emp.name", "Emp.age"])),
            ("SELECT e.name,d.title FROM Emp AS e JOIN Dept AS d ON e.did=d.did WHERE d.budget>1000;",
             unary("project", unary("select", joined, condition=compare(column("d.budget"), ">", literal(1000))), columns=["e.name", "d.title"])),
            ("SELECT * FROM Emp AS e,Dept AS d WHERE e.did=d.did;",
             unary("project", unary("select", dict(op="cross", left=e, right=d), condition=condition("e.did", "=", "d.did")), columns=all_columns)),
            ("SELECT did,COUNT(*) AS n,AVG(salary) AS avg_sal FROM Emp WHERE age>25 GROUP BY did HAVING COUNT(*)>5 ORDER BY n DESC LIMIT 10;",
             unary("limit", unary("sort", unary("project", unary("select", grouped, condition=compare({"kind": "aggregate", "name": "n"}, ">", literal(5))), columns=["Emp.did", "n", "avg_sal"]), keys=[["n", "desc"]]), count=10)),
            ("SELECT e.name,m.name FROM Emp AS e JOIN Emp AS m ON e.mgr=m.eid;",
             unary("project", dict(op="join", condition=condition("e.mgr", "=", "m.eid"), left=e, right=unary("rename", emp, to="m")), columns=["e.name", "m.name"])),
            ("SELECT t.did,t.n FROM (SELECT did,COUNT(*) AS n FROM Emp GROUP BY did) AS t WHERE t.n>3;",
             unary("project", unary("select", subquery, condition=compare(column("t.n"), ">", literal(3))), columns=["t.did", "t.n"])),
        ]
        for word, op in (("UNION", "union"), ("UNION ALL", "union_all")):
            cases.append((f"SELECT city FROM Emp {word} SELECT city FROM Dept;",
                          dict(op=op, left=unary("project", emp, columns=["Emp.city"]), right=unary("project", dept, columns=["Dept.city"]))))
        for sql, expected in cases:
            with self.subTest(sql=sql):
                self.assertEqual(self.db.compile(sql), expected)

    def test_bags_distinct_grouping_and_fully_resolved_plans(self):
        """M3 §§3-5: projection bags, explicit DISTINCT, no redundant group DISTINCT."""
        self.assertRows(self.db.query("SELECT city FROM Emp;"), [["Ottawa"], ["Ottawa"], ["Toronto"], ["Toronto"]])
        self.assertRows(self.db.query("SELECT DISTINCT city FROM Emp;"), [["Ottawa"], ["Toronto"]])
        p = self.db.compile("SELECT DISTINCT did,COUNT(*) FROM Emp GROUP BY did;")
        self.assertNotIn("distinct", [n["op"] for n in nodes(p)])
        for n in nodes(self.db.compile("SELECT name FROM Emp WHERE age>30;")):
            self.assertNotIn(n["op"], ("seqscan", "filter", "hash_join", "nested_loop_join", "sort_merge_join"))
            if "columns" in n:
                self.assertTrue(all("." in c for c in n["columns"]))


class OptimizerTests(ContractCase):
    def setUp(self):
        super().setUp()
        fixture(self.db)

    def test_cost_formulas_and_default_selectivities(self):
        """M4 §§2,4,5.1: formula arithmetic and documented DP extension costs."""
        self.db.probe("unit", "costs", self.db.path)
        observed = json.loads(self.db.probe("unit", "estimator", self.db.path).stdout)
        expected = {"equality_selectivity": .02, "equality_rows": 200,
                    "range_selectivity": .2, "range_rows": 2000, "and_rows": 40,
                    "or_selectivity": .44, "not_selectivity": .8,
                    "join_rows": 10000, "output_pages": 2}
        for name, value in expected.items():
            with self.subTest(formula=name):
                if isinstance(value, float):
                    self.assertAlmostEqual(observed[name], value)
                elif name in ("equality_rows", "range_rows", "and_rows"):
                    # Binary fractions can sit just above an integer before ceil.
                    self.assertIsInstance(observed[name], int)
                    self.assertGreaterEqual(observed[name], value)
                    self.assertLessEqual(observed[name], value + 1)
                else:
                    self.assertEqual(observed[name], value)

    def test_statistics_exact_histograms_persistence_idempotence(self):
        """M4 §1,8: exact rows/pages/width/NDV/bounds, buckets and stable ANALYZE."""
        self.db.table("R", "a:INT,b:VARCHAR(8)", [(1, "a"), (1, "bb"), (2, "a"), (3, "ccc")])
        self.db.analyze("R", 2)
        first = json.loads(self.db.probe("statistics", self.db.db, "R").stdout)
        self.assertEqual((first["num_tuples"], first["num_pages"], first["total_bytes"], first["bucket_count"]), (4, 1, 31, 2))
        for col, ndv, low, high in ((first["columns"][0], 3, 1, 3), (first["columns"][1], 3, "a", "ccc")):
            self.assertEqual((col["ndv"], col["minimum"], col["maximum"]), (ndv, low, high))
            self.assertEqual([b["num_tuples"] for b in col["histogram"]], [2, 2])
            self.assertEqual(col["num_values"], 4)
        before = (self.db.db / "catalog.db").read_bytes()
        self.db.analyze("R", 2)
        self.assertEqual(json.loads(self.db.probe("statistics", self.db.db, "R").stdout), first)
        self.assertEqual((self.db.db / "catalog.db").read_bytes(), before)
        self.db.run("vql", "--db", self.db.db, input="INSERT INTO R VALUES (4,'d'); QUIT;")
        self.assertIsNone(json.loads(self.db.probe("statistics", self.db.db, "R").stdout))
        self.db.analyze("Empty", 2)
        empty = json.loads(self.db.probe("statistics", self.db.db, "Empty").stdout)
        self.assertEqual(empty["num_tuples"], 0)
        self.assertTrue(all(c["ndv"] == 0 and c["histogram"] == [] for c in empty["columns"]))

    def test_large_analyze_uses_external_sort_and_cleans_up(self):
        """M4 §1: ANALYZE cannot retain a large column in an unbounded list."""
        self.db.table("Big", "a:INT,b:VARCHAR(240)", [(i % 101, "x" * 240) for i in range(1400)])
        self.db.run("opt", "analyze", "--db", self.db.db, "--table", "Big", "--frames", 4, "--buckets", 7)
        stats = json.loads(self.db.probe("statistics", self.db.db, "Big").stdout)
        self.assertEqual(stats["num_tuples"], 1400)
        self.assertEqual([c["ndv"] for c in stats["columns"]], [101, 1])
        self.assertEqual(len(stats["columns"][0]["histogram"]), 7)
        self.assertFalse(list(self.db.scratch.iterdir()))

    def test_rewrite_example_and_comma_join_equivalence(self):
        """M4 §3 example and §8: push filters/projections; equivalent join syntax."""
        comma = "SELECT e.name FROM Emp AS e,Dept AS d WHERE e.did=d.did AND e.age>30 AND d.budget>1000;"
        joined = "SELECT e.name FROM Emp AS e JOIN Dept AS d ON e.did=d.did WHERE e.age>30 AND d.budget>1000;"
        p = self.db.optimize(self.db.compile(comma))
        self.assertEqual(p, self.db.optimize(self.db.compile(joined)))
        self.assertRows(self.db.execute(p), [["Ada"]])
        join_nodes = [n for n in nodes(p) if n["op"].endswith("_join")]
        self.assertEqual(len(join_nodes), 1)
        join = join_nodes[0]
        self.assertTrue(any(n["op"] == "filter" for n in nodes(join["left"])))
        self.assertTrue(any(n["op"] == "filter" for n in nodes(join["right"])))

    def test_rewrite_preconditions_rename_union_grouping_and_required_columns(self):
        """M4 §3 all seven rules: correctness and pushdown barriers."""
        queries = [
            ("SELECT name FROM Emp WHERE age>20 AND salary>100;", [["Bob"], ["Dee"]]),
            ("SELECT e.name FROM Emp AS e WHERE e.age>30;", [["Ada"], ["Dee"]]),
            ("SELECT t.did FROM (SELECT did FROM Emp UNION ALL SELECT did FROM Dept) AS t WHERE t.did=10;", [[10], [10], [10]]),
            ("SELECT t.did FROM (SELECT did FROM Emp UNION SELECT did FROM Dept) AS t WHERE t.did=10;", [[10]]),
            ("SELECT did,COUNT(*) AS n FROM Emp GROUP BY did HAVING did=10;", [[10, 2]]),
            ("SELECT did,COUNT(*) AS n FROM Emp GROUP BY did HAVING COUNT(*)>1;", [[10, 2], [20, 2]]),
            ("SELECT name FROM Emp ORDER BY age;", [["Cal"], ["Bob"], ["Ada"], ["Dee"]]),
            ("SELECT t.eid FROM (SELECT eid FROM Emp ORDER BY age LIMIT 2) AS t WHERE t.eid>1;", [[3], [2]]),
            ("SELECT * FROM Emp WHERE age>30;", [[1, "Ada", 10, 40, 100, 1, "Ottawa"], [4, "Dee", 20, 50, 400, 2, "Toronto"]]),
            ("SELECT e.name FROM Emp AS e JOIN Dept AS d ON e.did=d.did WHERE e.age>d.budget;", []),
        ]
        for sql, expected in queries:
            with self.subTest(sql=sql):
                p = self.db.optimize(self.db.compile(sql))
                self.assertRows(self.db.execute(p), expected)
                self.assertClean(self.db.observe(p))
        p = self.db.optimize(self.db.compile("SELECT * FROM Emp;"))
        self.assertEqual(p["op"], "seqscan")

    def test_dp_up_to_six_relations_and_full_four_relation_table(self):
        """M4 §5: left-deep DP, every subset printed, executable winner."""
        for count in (4, 6):
            aliases = [f"e{i}" for i in range(count)]
            sql = "SELECT e0.eid FROM Emp AS e0 " + " ".join(
                f"JOIN Emp AS {aliases[i]} ON {aliases[i-1]}.eid={aliases[i]}.eid" for i in range(1, count)) + ";"
            logical = self.db.compile(sql)
            path = self.db.file("json", json.dumps(logical))
            table = self.db.run("opt", "dp-table", "--db", self.db.db, "--logical", path, "--frames", 4).stdout
            self.assertEqual(len(table.strip().splitlines()) - 1, (1 << count) - 1)
            plan = self.db.optimize(logical)
            self.assertRows(self.db.execute(plan), [[1], [2], [3], [4]])
            for node in nodes(plan):
                if node["op"].endswith("_join"):
                    self.assertFalse(any(n["op"].endswith("_join") for n in nodes(node["right"])))

    def test_missing_statistics_explain_and_physical_contract(self):
        """M4 §§6,8: defaults, per-node estimates/costs and unedited M2 input."""
        logical = self.db.compile("SELECT Emp.name FROM Emp JOIN Dept ON Emp.did=Dept.did;")
        path = self.db.file("json", json.dumps(logical))
        text = self.db.run("opt", "explain", "--db", self.db.db, "--logical", path, "--frames", 4).stdout
        plan = self.db.optimize(logical)
        self.assertEqual(len(text.strip().splitlines()), len(list(nodes(plan))))
        self.assertTrue(all("est_rows=" in line and "est_cost=" in line for line in text.splitlines()))
        self.assertRows(self.db.execute(plan), [["Ada"], ["Bob"], ["Cal"], ["Dee"]])


if __name__ == "__main__":
    build_probe()
    unittest.main(verbosity=2)
