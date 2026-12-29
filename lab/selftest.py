"""Run the known plugins through the lab and compare with the known answers."""
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import judge
import run_plugin
from fixtures import make


def main(only=None):
    wrong = 0
    with tempfile.TemporaryDirectory(prefix="labself-", ignore_cleanup_errors=True) as folder:
        cases = [c for c in make.write(Path(folder) / "plugins") if not only or c[0]["name"] in only]
        with ThreadPoolExecutor(3) as pool:
            records = list(pool.map(lambda c: run_plugin.run_one(c[0], Path(folder) / "homes" / c[0]["name"]), cases))
        for (spec, kinds, verdict), record in zip(cases, records):
            got = judge.judge(record)
            expected = kinds.get(record["os"], set())
            want = verdict or ("breaks" if expected else "works")
            found = {f["kind"] for f in got["failures"]}
            good = got["verdict"] == want and expected <= found and (expected or not found)
            wrong += not good
            print(("ok    " if good else "WRONG ") + f"{spec['name']:22} want {want} {sorted(expected)} got {got['verdict']} {sorted(found)} fired={got['fired']} {record['seconds']}s")
            if not good:
                print(json.dumps(got, indent=1)[:2500])
    print(f"{len(cases) - wrong} of {len(cases)} right on {records[0]['os']}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
