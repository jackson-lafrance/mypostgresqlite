"""Integration requirements from PROJECT_SPEC §6, using isolated databases."""
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import time
import unittest
from support import BIN, Database


class ShellTests(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.addCleanup(self.db.close)

    def shell(self, sql, expected=0, frames=4):
        return self.db.run("vql", "--db", self.db.db, "--frames", frames,
                           input=sql, expected=expected)

    def test_sql_commands_and_execution_measurements(self):
        """CREATE/INSERT/SELECT, ANALYZE, EXPLAIN, EXPLAIN ANALYZE, SET frames."""
        result = self.shell("""CREATE TABLE R (a INT,b VARCHAR(20));
INSERT INTO R VALUES (2,'two'); INSERT INTO R VALUES (1,'one');
ANALYZE R;
EXPLAIN SELECT a FROM R WHERE a>1;
EXPLAIN ANALYZE SELECT a FROM R WHERE a>1;
SET frames=8;
SELECT * FROM R ORDER BY a;
QUIT;
""")
        self.assertIn("Created R", result.stdout)
        self.assertIn("Analyzed R", result.stdout)
        self.assertIn("Physical plan:", result.stdout)
        self.assertIn("actual_rows=", result.stdout)
        self.assertIn("frames=8", result.stdout)
        self.assertIn('1\t"one"', result.stdout)
        self.assertIn('2\t"two"', result.stdout)
        self.assertRegex(result.stdout, r"rows=2 page_reads=\d+ page_writes=\d+ elapsed_ms=\d+\.\d+ est_rows=\d+ actual_rows=2")
        self.assertFalse(list(self.db.scratch.iterdir()))

    def test_saved_tables_statistics_and_restart(self):
        """Integration uses persistent catalog/storage/statistics across processes."""
        self.shell("CREATE TABLE R (a INT); INSERT INTO R VALUES (7); ANALYZE R; QUIT;")
        first = json.loads(self.db.probe("statistics", self.db.db, "R").stdout)
        result = self.shell("SELECT * FROM R; EXPLAIN SELECT * FROM R; QUIT;")
        self.assertIn("rows=1", result.stdout)
        self.assertIn("est_rows=1", result.stdout)
        self.assertEqual(json.loads(self.db.probe("statistics", self.db.db, "R").stdout), first)

    def test_load_csv_quoted_path_and_field_errors(self):
        """LOAD command, headerless CSV, quoted commas, line/column errors."""
        path = self.db.path / "rows with spaces.csv"
        path.write_text('1,"a,b"\n2,"a""b"\n')
        result = self.shell(f"CREATE TABLE R (a INT,b VARCHAR(20)); LOAD R FROM '{path}'; SELECT * FROM R; QUIT;")
        self.assertIn("Loaded 2 rows", result.stdout)
        self.assertIn('1\t"a,b"', result.stdout)
        path.write_text("3,ok\nbad,no\n5,no\n")
        result = self.shell(f"LOAD R FROM '{path}'; SELECT * FROM R; QUIT;", expected=1)
        self.assertIn("line 2", result.stderr)
        self.assertIn("column a", result.stderr)
        self.assertIn("rows=3", result.stdout)

    def test_multiline_quotes_comments_and_redirected_errors(self):
        """A usable SQL prompt splits statements without splitting strings/comments."""
        result = self.shell("""-- ignored ;
CREATE TABLE R (a INT,b VARCHAR(20));
INSERT INTO R VALUES
(1,'a;--b');
INSERT INTO R VALUES (2,'it''s');
SELECT * FROM R ORDER BY a;
SELECT missing FROM R;
SELECT COUNT(*) FROM R;
QUIT;
""", expected=1)
        self.assertIn('1\t"a;--b"', result.stdout)
        self.assertIn('2\t"it\'s"', result.stdout)
        self.assertIn("missing", result.stderr)
        self.assertIn("rows=1", result.stdout)
        self.assertNotIn("vql>", result.stdout)
        incomplete = self.shell("SELECT * FROM R", expected=1)
        self.assertTrue(incomplete.stderr.strip())

    def test_integrated_query_subset(self):
        """SELECT DISTINCT, aggregates/HAVING, joins/subqueries, sets and LIMIT."""
        self.shell("CREATE TABLE R (a INT); CREATE TABLE S (a INT); INSERT INTO R VALUES (1); INSERT INTO R VALUES (1); INSERT INTO R VALUES (2); INSERT INTO S VALUES (1); QUIT;")
        for query, count in (("SELECT DISTINCT a FROM R;", 2),
                             ("SELECT a,COUNT(*) AS n FROM R GROUP BY a HAVING COUNT(*)>1;", 1),
                             ("SELECT R.a FROM R JOIN S ON R.a=S.a;", 2),
                             ("SELECT t.a FROM (SELECT a FROM R) AS t JOIN S ON t.a=S.a;", 2),
                             ("SELECT a FROM R UNION SELECT a FROM S;", 2),
                             ("SELECT a FROM R UNION ALL SELECT a FROM S;", 4),
                             ("SELECT a FROM R INTERSECT SELECT a FROM S;", 1),
                             ("SELECT a FROM R EXCEPT SELECT a FROM S;", 1),
                             ("SELECT a FROM R ORDER BY a DESC LIMIT 1;", 1)):
            with self.subTest(query=query):
                self.assertIn(f"rows={count} ", self.shell(query + " QUIT;").stdout)

    def test_real_terminal_prompt_and_quit(self):
        """PROJECT_SPEC §6: an interactive binary, not only redirected scripts."""
        master, slave = pty.openpty()
        process = subprocess.Popen([str(BIN / "vql"), "--db", str(self.db.db), "--frames", "4"],
                                   stdin=slave, stdout=slave, stderr=slave, env=self.db.env)
        os.close(slave)
        try:
            output = b""
            deadline = time.monotonic() + 5
            while b">" not in output and time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    output += os.read(master, 4096)
            self.assertIn(b">", output)
            os.write(master, b"QUIT;\n")
            self.assertEqual(process.wait(timeout=5), 0)
        finally:
            if process.poll() is None:
                process.kill(); process.wait()
            os.close(master)


if __name__ == "__main__":
    # The existing Makefile passes the binary path; support that interface.
    if len(sys.argv) > 1 and Path(sys.argv[1]).name == "vql":
        sys.argv.pop(1)
    unittest.main(verbosity=2)
