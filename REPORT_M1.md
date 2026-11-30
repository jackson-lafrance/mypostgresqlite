# M1 measurements

Raw results: `measurements/results.json`. Run again with
`python3 measurements/run.py --modules m1`.

## Page capacity

Capacity is `floor(4088 / (record_bytes + 4))`, including one slot per record.

| Schema | Record bytes | Calculated rows/page | Measured |
| --- | --- | --- | --- |
| Three INTs | 12 | 255 | 255 |
| INT, VARCHAR containing `bob`, INT | 13 | 240 | 240 |
| INT, VARCHAR containing 200 bytes | 206 | 19 | 19 |

All three match. The last, partly filled page is excluded from the capacity count.

## Scan of 500 data pages

| Frames | Rows | Reads | Writes |
| --- | --- | --- | --- |
| 2 | 9500 | 510 | 0 |
| 8 | 9500 | 506 | 0 |
| 64 | 9500 | 506 | 0 |

Extra reads are catalog/directory access. Larger pools retain more metadata.
Repeating each command gives identical counters. The scan test holds at most two
pages pinned.

## Replacement policies

The five supplied traces are missing... (yikes guys)

Sources: 
M1 specification §§3,5,8 supplies the format and experiments
Ramakrishnan and Gehrke, ch. 9 explains page overhead and sequential flooding
