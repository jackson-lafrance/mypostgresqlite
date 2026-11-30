# Module 3 design: SQL front end

## Pipeline of doom and despair

`lib/query/src/lexer.cc` converts source bytes to tokens and source locations
`parser.cc` builds the ast boys with recursive descent
`semantic_analyzer.cc` resolves names and checks types against da catalog
`translator.cc` turns ast into logical jason

`GRAMMAR_SQL.md` is my EBNF and rules thing

if you forgot:
conditions bind comparisons before NOT, then AND, then OR
repeated AND/OR and set operators form left associated trees
parentheses override all these groupings
all set operators have the same precedence for some reason u made this a rule

## Scope construction and resolution

Resolution goes like this

```text
qualified t.c: find visible table t then column c within that table
unqualified c: collect every scope entry containing c
               zero -> unknown column one -> bind it more -> ambiguous case triangle
SELECT *: append all fields in FROM order then each table's column order
ORDER BY: try a select list output alias first then the FROM scope
```

## Aggregation and type checking

A SELECT is aggregating if it has GROUP BY or a select-list aggregate
Bare selected columns must be grouping keys
HAVING can use grouping keys and aggregates
WHERE cannot use aggregates
SUM and AVG require INT. COUNT(*) is allowed but other star aggregates are rejected
Comparisons require equal types even including equality comparison

an aggregate with AS uses that alias as its output name
otherwise i just use like `agg_1`, `agg_2`, etc., in select-list order
HAVING reuses a matching aggregate binding
HAVING only aggregates get generated names
the translator can use `_vql_agg_N` (those who know still water) to avoid an internal name collision

u already know the average thing.  I better not lose marks for that!! C++ is hard : (

## Public-contract differences 

basically the AS thing, the AVG thing, and the conditions in the json being like proper objects instead of turning them back to strings

## Sources and connection to the design

- Nystrom, *Crafting Interpreters*, “Parsing Expressions” and “Resolving and Binding” <https://craftinginterpreters.com/parsing-expressions.html> <https://craftinginterpreters.com/resolving-and-binding.html>
- PostgreSQL documentation, SELECT <https://www.postgresql.org/docs/current/sql-select.html>
