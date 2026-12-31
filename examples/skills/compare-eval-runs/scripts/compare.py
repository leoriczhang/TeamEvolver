"""Compare paired outcomes from two CSV inputs, using the standard library."""
import argparse
import csv
import json


def load(path):
    rows = {}
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        header = reader.fieldnames or []
        if header.count("task_id") != 1 or header.count("result") != 1:
            raise ValueError(f"{path} 需要唯一的 task_id 列和 result 列")
        for row in reader:
            key = (row["task_id"] or "").strip()
            if not key:
                raise ValueError(f"{path} 第 {reader.line_num} 行缺少题号")
            if key in rows:
                raise ValueError(f"{path} 存在重复题号 {key}。请核对重试聚合口径。")
            rows[key] = (row["result"] or "").strip().lower()
    return rows


def compare(a, b):
    common = a.keys() & b.keys()
    known = {"pass", "fail"}
    valid = {k for k in common if a[k] in known and b[k] in known}
    fixes = sorted(k for k in valid if a[k] == "fail" and b[k] == "pass")
    regressions = sorted(k for k in valid if a[k] == "pass" and b[k] == "fail")
    n = len(valid)
    return {
        "paired": n, "baseline_count": len(a), "candidate_count": len(b),
        "baseline_pct": 100 * sum(a[k] == "pass" for k in valid) / n if n else None,
        "candidate_pct": 100 * sum(b[k] == "pass" for k in valid) / n if n else None,
        "delta_pp": 100 * (len(fixes) - len(regressions)) / n if n else None,
        "regressions": regressions, "fixes": fixes, "baseline_only": sorted(a.keys() - b.keys()),
        "candidate_only": sorted(b.keys() - a.keys()), "unknown": sorted(common - valid),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    args = parser.parse_args()
    try:
        print(json.dumps(compare(load(args.baseline), load(args.candidate)), ensure_ascii=False))
    except (ValueError, OSError, csv.Error) as error:
        parser.error(str(error))
