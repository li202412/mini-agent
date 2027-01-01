"""Build a curated SWE-bench Verified subset JSONL from the dataset parquet.

The project keeps a runtime dependency on nothing but ``httpx`` + ``rich``, so
this helper runs pyarrow ephemerally:

    uv run --with pyarrow python scripts/build_swe_subset.py \
        --parquet .cache/swe-bench-verified.parquet \
        --out docs/swe-bench-verified-subset.jsonl \
        --count 15 --seed 42 --repos sympy/sympy

The gold ``patch`` and ``hints_text`` columns are dropped; the subset JSONL
carries exactly the fields the loader and judge need.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_swe_subset",
        description="Curate a deterministic SWE-bench Verified subset JSONL.",
    )
    parser.add_argument("--parquet", type=Path, required=True, help="SWE-bench parquet file")
    parser.add_argument("--out", type=Path, required=True, help="output JSONL path")
    parser.add_argument("--count", type=int, required=True, help="subset size")
    parser.add_argument("--seed", type=int, default=42, help="sampling seed (default 42)")
    parser.add_argument(
        "--repos",
        default="",
        help="comma-separated repo filter (e.g. sympy/sympy,django/django)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    import pyarrow.parquet as pq  # ephemeral dependency, imported lazily

    table = pq.read_table(args.parquet)
    repos_filter = {repo.strip() for repo in args.repos.split(",") if repo.strip()}

    rows: list[dict[str, object]] = []
    for index in range(table.num_rows):
        row = {name: table.column(name)[index].as_py() for name in table.column_names}
        if repos_filter and row["repo"] not in repos_filter:
            continue
        rows.append(row)
    if not rows:
        print("error: no rows matched the repo filter", file=sys.stderr)
        return 2

    rows.sort(key=lambda row: row["instance_id"])
    if args.count > len(rows):
        print(f"error: requested {args.count} rows but only {len(rows)} available", file=sys.stderr)
        return 2
    rows = random.Random(args.seed).sample(rows, args.count)
    rows.sort(key=lambda row: row["instance_id"])

    with args.out.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            record = {
                "instance_id": row["instance_id"],
                "repo": row["repo"],
                "base_commit": row["base_commit"],
                "problem_statement": row["problem_statement"],
                "test_patch": row["test_patch"],
                "fail_to_pass": json.loads(row["FAIL_TO_PASS"]),
                "pass_to_pass": json.loads(row["PASS_TO_PASS"]),
                "version": str(row.get("version") or ""),
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"wrote {args.count} instances to {args.out} (seed={args.seed}, repos={args.repos!r})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
