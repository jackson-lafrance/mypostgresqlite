# MyPostgreSQLite architecture

## Scope and current status

MyPostgreSQLite is the ULTIMATE SQL engine composed of four modules (with disk backing!!)

The shell and standalone tools all use the same core library guys

## End-to-end data flow

```text
SQL text
  src/shell.cc / tools/sql.cc
       |
M3: lexer -> parser -> semantic analysis -> translation
  lib/query/src/{lexer,parser,semantic_analyzer,translator}.cc
       | logical JSON: what result is requested
M4: rewrite -> estimate -> enumerate join orders -> select algorithms
  lib/optimizer/src/{optimizer,estimator,cost_model}.cc
       | physical JSON: how to compute it
M2: Executor -> iterator tree -> open / next / close
  lib/query/src/executor.cc + lib/algebra/src/operators/
       | page/record requests and temporary files
M1: catalog -> heap files/scans -> shared buffer pool -> disk manager
  lib/storage/src/
       | 4096-byte pages
  catalog.db, <table>.db, temporary files

ANALYZE: heap snapshot -> external column sorts -> histograms -> catalog
                                     M4 reads saved statistics ^
```

The shell handles CREATE/INSERT through catalog writes
SELECT goes through the steps just above
EXPLAIN just does the steps until planning
EXPLAIN ANALYZE actually executes and pairs node estimates with actual counters
LOAD loads...
SET frames flushes writes and replaces the session pool and catalog.

## Module boundaries

| Boundary     | Data/API                                            | Ownership                                                          |
| ------------ | --------------------------------------------------- | ------------------------------------------------------------------ |
| SQL → M3     | text and source locations                           | lex and parse the boys into the ast                                |
| M3 → M4      | logical JSON with qualified names                   | translate the ast guy into json                                    |
| M4 → M2      | physical JSON                                       | builder checks fields schemas and conditions before root execution |
| M2 → M1      | pool and scan and record id and temporary file guys | pins on the actual files                                           |
| M1 → disk    | actual page reads n' writes                         | the disk manager owns the fds                                      |
| M4 ↔ catalog | encoded statistics                                  | ANALYZE makes the stats                                            |

I made the logical and physical plans use conditions that are actually json objects,
because why the hell else would i want to parse sql into an AST just to turn it into a string again?

my tuple is a borrowed view and doesnt get copied in memory, so all the guys only use it until the next next() call haha
projection/relabeling can change schema/mapping without copying the bytes cuz i have aura
the blocking operations use temporary files
joins/sorts release their pages when they unblock so that their parent op can run without fucking up the frames
a single buffer pool owns B page arrays and all the operators use the same guy

## Entry points and persistent state

- `build/storage`: create-table, load, scan, layout, trace.
- `build/sql`: parse, check, compile.
- `build/opt`: analyze, plan, explain, dp-table.
- `build/exec`: run, trace.
- `build/vql`: interactive shell or redirected command script.

## Retrospective: changes to evaluate in a fresh implementation

&(DESIGN_LOG.MD)

## References

- Project Spec
- Hellerstein, Stonebraker and Hamilton, _Architecture of a Database System_
- Graefe, “Volcano,” IEEE TKDE 1994
