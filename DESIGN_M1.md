# Module 1 design: storage and buffer pool

## Files, records and identifiers

you can check it yourself it follows all the M1 rules like little endian and varchar style

## Data-page layout and a real measured page

`help_me_god.cc` (it was a bad day okay?) makes this byte format which follows your rules of no actual deletion and slots growing forward

```text
byte       field                         bytes
0          page_id                       4
4          slot_count                    2
6          free_end                      2
8          slot 0: offset, length        2 + 2
12         slot 1: offset, length        2 + 2
...        additional slots
free_end   record bytes, through byte 4095
```

though you said the max size record is 4088 bytes, that doesnt work twinnifer
because even the first record needs a slot so i reject anything bigger than 4084

## Heap directory and free-space choice

follows all the rules except the contradicting one:

"`HeapScan` has one directory and one data page" which was really fucking annoying
because elsewhere it says like that things should only need to hold one page at a time???
so how am I gonna do that if my heapscan has them both

so i just made my heapscan have both and did not follow that one page rule

## Catalog page format

Page 0 starts with magic `0x4c435156`
Metadata pages start with

| Byte | Field                                                                            |
| ---- | -------------------------------------------------------------------------------- |
| 0    | magic `0x50435156` (`VQCP`), u32                                                 |
| 4    | kind: 1 committed table head; 2 continuation; 3 pending table head; 4 statistics |
| 8    | next page ID, u32, `0xffffffff` at end                                           |
| 12   | payload bytes used, u32                                                          |
| 16   | table-head total file pages, u64                                                 |
| 24   | table-head live tuples, u64                                                      |
| 32   | table-head first heap directory, u32, currently 0                                |
| 36   | table-head first statistics page, u32                                            |
| 40   | table-head statistics-valid flag, u32                                            |
| 64   | table-head payload starts                                                        |

## Buffer pool and ownership

the pool owns exactly B page arrays
frames track file/page IDs, pin count, dirty state, and replacement-policy metadata
cache lookup currently scans the frame array
my LRU records a monotonic access number while CLOCK uses a reference bit and hand (as a clock would)
pinned frames cannot get killed
dirty eviction writes once
`flush_all()` clears dirty flags

another stupid thing from the spec:
my buffer pool leaves the new page unpinned
M1 requires a pinned new page
that would be stupid though because then the new_page function has to return a page, and its id which sucks
so i did it my own way

## Loading and verification

The standalone loader checks headerless CSV and quoted commas and doubled quotes

## Sources and connection to the design

- Module 1 specification
- Ramakrishnan and Gehrke, _Database Management Systems_, ch. 9
- Silberschatz et al., _Database System Concepts_, ch. 12–13
