# M4 measurements

your 20 query workload is still missing 

if you wanna run it run:

```sh
python3 measurements/run.py --modules m4 --local-postgres --inputs inputs.json
```

The baseline keeps written join order and uses BNL without rewrites. Each rule is
then disabled separately, and results must stay the same before comparing I/O.

## Setup checks only

Saved under `setup_checks` in `measurements/results.json`:
- Local PostgreSQL matches 8/10 fixture queries. AVG-as-text and SELECT * column
  order are the two known differences.
- All seven rule controls change their chosen fixture plan and preserve its rows.
  Fixture I/O stays equal (6/6 or 2/2); this says nothing about the missing workload.
- Engine code is unchanged. A copied optimizer build supplies the test controls.

## Four-table DP example

Generated fixture: four Emp rows; two each in Dept, Third and Fourth; all analyzed,
B=4. Query joins Emp.did=Dept.did, Dept.did=Third.did, Third.did=Fourth.did and
selects Emp.eid. Full output:

```text
subset	best plan (left/outer first)	est_rows	pages	cost
{Emp}	project(Emp)	4	1	1
{Dept}	project(Dept)	2	1	1
{Emp,Dept}	nested_loop_join(project(Dept), project(Emp))	4	1	2
{Third}	project(Third)	2	1	1
{Emp,Third}	nested_loop_join(project(Third), project(Emp))	8	1	2
{Dept,Third}	nested_loop_join(project(Third), project(Dept))	2	1	2
{Emp,Dept,Third}	nested_loop_join(nested_loop_join(project(Third), project(Dept)), project(Emp))	4	1	4
{Fourth}	Fourth	2	1	1
{Emp,Fourth}	nested_loop_join(Fourth, project(Emp))	8	1	2
{Dept,Fourth}	nested_loop_join(Fourth, project(Dept))	4	1	2
{Emp,Dept,Fourth}	nested_loop_join(nested_loop_join(Fourth, project(Dept)), project(Emp))	8	1	4
{Third,Fourth}	nested_loop_join(Fourth, project(Third))	2	1	2
{Emp,Third,Fourth}	nested_loop_join(nested_loop_join(Fourth, project(Emp)), project(Third))	8	1	4
{Dept,Third,Fourth}	nested_loop_join(nested_loop_join(Fourth, project(Third)), project(Dept))	2	1	4
{Emp,Dept,Third,Fourth}	nested_loop_join(nested_loop_join(nested_loop_join(Fourth, project(Third)), project(Dept)), project(Emp))	4	1	6
```

This checks table output, not workload performance. The handout's separate
three-table example prints 550 where its own BNL formula gives 650.
Filter-estimate tests allow one upward rounding row: binary fractions can make an estimate of 200 round to 201

Sources: 
M4 specification §§5,7 defines the checks
Selinger et al., SIGMOD 1979 explains subset DP
Leis et al., VLDB 2015 motivates checking estimates per node
