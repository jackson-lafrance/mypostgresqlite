# Measurements

```sh
make -j4
python3 measurements/run.py
```

For the supplied 20 queries and local PostgreSQL comparison:

```sh
python3 measurements/run.py --modules m4 --local-postgres --inputs inputs.json
```

`inputs.json` needs:
- `optimizer.tables`: objects with `name`, `schema` and `csv` paths
- `optimizer.queries`: the 20 SQL file paths, one query per file
- Optional `optimizer.frames` (32) and `optimizer.buckets` (20)
- Optional `traces`: five trace paths for the M1 policy measurements

I have these guys u can use for measurements:
- `run.py`: run experiments and save `results.json` and plots
- `ablation.py`: disable one rule at a time in a copied optimizer build
- `local_postgres.py`: start a temporary database and load CSV and compare rows
