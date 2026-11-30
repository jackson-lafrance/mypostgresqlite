# Module 2 design: execution

## Interface, schemas and row lifetime

`lib/algebra/include/operator.h` defines `open`, `next`, `close`, `schema` and `counters`

`Executor` in `lib/query/src/executor.cc` validates a JSON tree, binds names/types, constructs operators, then pulls the root until end of stream

schemas are ordered (NOW WITH qualified columns)
join output is left columns followed by right columns
duplicate qualified names are not allowed in this house
set inputs match types by position & output names come from the left input
comparisons require equal types & VARCHAR comparisons use byte order

liek i said before a tuple borrows encoded record bytes plus a schema/mapping
so the caller must consume a row before advancing or closing its source

also like a isaid before projection can change the field mapping without copying values
operators that need to retain (runic pyramid) data encode it into bounded pages or temporary files

## JSON contract and an important difference

my operators are `seqscan`, `filter`, `project`, `rename`, `sort`, `distinct`, `group_by`, the three little joins, `union_all`, `union`, `intersect`, `except`, and `limit`.

one other thing that i decided to do
AVG is a `VARCHAR(16)` containing four decimal digits, rather than a real value
because that wouldve sucked to implement since EVERY other value is either an int or string

## How operators run

| Operator         | Current mechanism                                                               |
| ---------------- | ------------------------------------------------------------------------------- |
| seqscan          | Borrow one heap row and pin a directory and at most one data page               |
| filter           | Evaluate one predicate per input row                                            |
| project/rename   | Change the row/schema view n preserve duplicates                                |
| limit            | Stop asking the child after n output rows                                       |
| union_all        | Drain left and then right                                                       |
| sort distinct    | Sort full rows and emit only the first of each equal run                        |
| hash distinct    | Partition on row hash and one page distinct batches and defer remainder to disk |
| sort group_by    | Sort grouping keys and maintain one group's keys/aggregate state                |
| hash group_by    | Partition by group key and bounded state batches with remainder files           |
| union            | Concatenate then do sort based distinct                                         |
| intersect/except | External sorts and merge/set comparison and do not retain a whole input set     |

COUNT counts rows
SUM/AVG accept INT only
MIN/MAX accept either type

## External sort and its actual page accounting

`sort_operator.cc` stages tuple bytes in pool pages and stores eight byte record positions in one 4096-byte index page
a run contains has at most B-1 data pages and 512 index entries
it uses insertion sort on those guys then writes a run
it doesn't load all the records into a list or anything evil like that

I know your M2 requires the final merge to stream directly to the parent, but that kinda sucks
because other operators need to use this and have the final merge already completed
and it doesn't change any other behaviour really so I did not add that in

## Three joins and overflow

**Block nested loop:**
`JoinInputs` first saves each input to a temporary file
the join pins up to B-2 outer pages, an inner-reader page and an output page
it compares every input pair in the game
Before returning a row, it releases outer and inner pins so that his Daddy operators can use more frames
cursor positions let him find his place again on the next `next()`
the output page holds the borrowed result
cuz of all the stupid rules though input staging costs extra I/O beyond the textbook formula

**Sort merge:**
sort inputs then compare ordered cursors
matching keys mark the right side position
each equal left key rewinds to that mark and emits every matching right row
and i know what your asking, how does it work wihtout memory, let me tell you
sorted input files have diskbacked rewind even when an equal key run exceeds memory
output uses a page balbalba
and again we have pausing when necessary

**Grace (jeff buckley reference) hash:**
partition each side into B-1 disk files using the same key hash
the build table uses B-2 pool pages a bucket head page and up to B-3 row/link pages and a partridge in a pear tree
a probe reader and output page use the other two B guys
if a left partition goes over B-1 pages or row/link/index overhead prevents it fitting i use BNL
there is no recursive repartitioning
At B=4 the metadata allowance is pretty restrictive

## Sources and connection to the design

- Graefe, “Volcano—An Extensible and Parallel Query Evaluation System,” IEEE TKDE, 1994
- Shapiro, “Join Processing in Database Systems with Large Main Memories,” ACM TODS, 1986
- Ramakrishnan and Gehrke, ch. 12–14
