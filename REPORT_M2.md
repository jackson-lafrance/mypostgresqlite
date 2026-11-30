# M2 measurements

Raw results: `measurements/results.json`. Rerun with
`python3 measurements/run.py --modules m2`.
Inputs have unique matching keys and 206-byte records: 19 rows per heap page.
Counts are disk-manager calls from fresh execution pools, not device traffic.

## Join costs

Each cell is **measured reads / measured writes / formula I/O**.
Both inputs have N data pages. BNL means block nested loop; SMJ means sort merge.

| N | Frames | BNL | SMJ | Hash |
| --- | --- | --- | --- | --- |
| 4 | 4 | 22 / 8 / 12 | 388 / 146 / 16 | 122 / 110 / 24 |
| 4 | 16 | 10 / 0 / 8 | 12 / 2 / 16 | 45 / 35 / 24 |
| 4 | 64 | 10 / 0 / 8 | 10 / 0 / 16 | 64 / 54 / 24 |
| 4 | 256 | 10 / 0 / 8 | 10 / 0 / 16 | 10 / 0 / 24 |
| 64 | 4 | 2242 / 128 / 2112 | 8324 / 3242 / 1024 | 2486 / 1616 / 384 |
| 64 | 16 | 514 / 128 / 384 | 850 / 504 / 512 | 820 / 642 / 384 |
| 64 | 64 | 322 / 128 / 192 | 514 / 388 / 256 | 862 / 726 / 384 |
| 64 | 256 | 130 / 0 / 128 | 132 / 2 / 256 | 460 / 330 / 384 |
| 256 | 4 | 33538 / 512 / 33024 | 34642 / 14072 / 5120 | 16836 / 5280 / 1536 |
| 256 | 16 | 5634 / 512 / 5120 | 4064 / 2558 / 3072 | 4132 / 3194 / 1536 |
| 256 | 64 | 2050 / 512 / 1536 | 2050 / 1542 / 2048 | 3900 / 3223 / 1536 |
| 256 | 256 | 1282 / 512 / 768 | 2042 / 1538 / 1024 | 2285 / 1765 / 1536 |

The formulas are BNL `M+ceil(M/(B-2))*N`, hash `3*(M+N)`, and
SMJ `sort(M)+sort(N)+M+N`, where sort cost is `2*N*(passes-1)+N`.
Compare total measured reads+writes with the formula.

BNL stages both inputs, adding reads/writes. Sort also writes workspace/index pages
and materializes its final merge. Hash can fall back to BNL on oversized partitions.
These costs exceed the ideal formulas. Caching explains some lower counts for small
inputs at large B. BNL's comparison count is always the product of the input row counts.

## Sort

| Input pages | Frames | Formula passes | Actual passes* | Reads | Writes | Peak pins |
| --- | --- | --- | --- | --- | --- | --- |
| 8 | 3 | 3 | 4 | 3628 | 1231 | 3 |
| 32 | 4 | 3 | 5 | 34377 | 11556 | 4 |
| 80 | 4 | 4 | 5 | 89374 | 30041 | 4 |
| 80 | 16 | 2 | 3 | 2951 | 235 | 7 |
| 320 | 16 | 3 | 4 | 12716 | 1275 | 16 |
| 320 | 64 | 2 | 3 | 1001 | 707 | 13 |

*Derived from observed run/merge calls, including the final file scan. The index
page and 512-record run limit create more runs than the ideal model. The final
merge is written instead of streamed; tests check that implemented merge schedule. The B=3
case runs the sort library directly on an eight-page temporary input.

## Crossover

![Vary frames, 256-page inputs](measurements/join-crossover-frames.svg)

![Vary size, B=4](measurements/join-crossover-size.svg)

For 256-page inputs, hash wins at B=4 and BNL at the next sampled value, B=16.
At B=4, BNL wins for 64-page inputs and hash for 256-page inputs. These are sampled
ranges, not exact thresholds. Larger B lets BNL avoid inner rescans; hash reduces
fallback join sizes when the inputs are large.

## Skew and budget

Each input has 400 rows. At B=4:

| Heavy-key share | Partition pages per side | BNL fallback pairs | Output rows | Reads | Writes |
| --- | --- | --- | --- | --- | --- |
| 0% | 8, 7, 8 | 3 | 400 | 701 | 562 |
| 40% | 13, 5, 5 | 3 | 25840 | 530 | 376 |

The heavy partition grows, but concentrated writes reduce total I/O in this fixture.
More output still costs CPU work; this does not mean skew generally helps.

The 80-page sort at B=4 completes with four peak pins, zero remaining pins and no temporary files

Sources: 
M2 specification §§2,5 supplies the formulas and experiments
Ramakrishnan and Gehrke, ch. 12–14 explains staging, merge passes and join overflow.
