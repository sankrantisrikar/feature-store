"""Plant one bug at a time in a copy of the store and see whether the tests notice.

  python -m scripts.mutation_check

A clean copy runs first, because a broken harness would look like a catch.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUITES = ["tests/test_point_in_time.py", "tests/test_serving.py", "tests/test_definitions.py"]
BUGS = [  # what goes wrong, file, right text, wrong text
    ("arrival time is ignored", "offline.py", "AND e.arrived_at < q.known_by", "AND true"),
    ("an event that arrives in the same second counts", "offline.py", "e.arrived_at < q.known_by",
     "e.arrived_at <= q.known_by"),
    ("an event that happens in the same second counts", "offline.py", "e.happened_at < q.window_end",
     "e.happened_at <= q.window_end"),
    ("the window is one second short", "offline.py", "e.happened_at >= q.window_end - {feature.window})",
     "e.happened_at > q.window_end - {feature.window})"),
    ("the longest window is one second short", "offline.py", "e.happened_at >= q.window_end - {block}",
     "e.happened_at > q.window_end - {block}"),
    ("only one block of time is searched", "offline.py", "window_end // {block} - 1 AS block",
     "window_end // {block} - 2 AS block"),
    ("ties in 'last' are broken by the first arrival", "offline.py", "(e.happened_at, e.seq)",
     "(e.happened_at, -e.seq)"),
    ("'last' means last to arrive", "offline.py", "max_by({value}, (e.happened_at, e.seq))", "max_by({value}, e.seq)"),
    ("events leaving a window do not trigger an update", "offline.py", "        moments += [", "        _ = ["),
    ("late events do not trigger an update", "offline.py", 'starts = "greatest(happened_at, arrived_at)"',
     'starts = "happened_at"'),
    ("events in the second of the last cutoff are missed", "offline.py", "WHERE m.moment >= $since",
     "WHERE m.moment > $since"),
    ("events that never counted still cause rows", "offline.py", 'f"WHERE {starts} < happened_at + {window}"', 'f""'),
    ("a run is visible in the second it is published", "online.py", "in latest[:2] if published_at < now",
     "in latest[:2] if published_at <= now"),
    ("the time to live is ignored", "online.py", "if now - cutoff > view.ttl:", "if False:"),
    ("the time to live ends one second early", "online.py", "now - cutoff > view.ttl", "now - cutoff >= view.ttl"),
    ("the previous row is not kept", "online.py",
     "AND cutoff < (SELECT max(cutoff) FROM online WHERE view = ?1 AND entity = ?2)", ""),
    ("a run is published row by row", "online.py", '            yield\n        except BaseException:\n'
     '            self.db.execute("ROLLBACK")', '            yield\n        except BaseException:\n'
     '            self.db.execute("COMMIT")'),
    ("a slow job may overwrite a newer run", "online.py", "if (last and last[1]) != run.after:", "if False:"),
    ("the store's clock may go back", "online.py", "if now < self.now():", "if False:"),
    ("a definition may change without a new version", "online.py", "(key,)).fetchone()[0] != body", "(key,)) is None"),
    ("offline picks a run published in the same second", "store.py", "bisect_left(published, t)",
     "bisect_left(published, t + 1)"),
    ("questions about the future are answered", "store.py", "max(times) > now", "False"),
    ("the same-day table ends at the start of the day", "store.py", "(t // DAY + 1) * DAY", "t // DAY * DAY"),
]


def run_tests(bug: tuple | None) -> tuple[bool, str]:
    """Whether the tests pass, and the first test that failed."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder)
        for part in ("featurestore", "tests"):
            shutil.copytree(ROOT / part, copy / part, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "pyproject.toml", copy)
        if bug:
            _, name, right, wrong = bug
            file = copy / "featurestore" / name
            code = file.read_text()
            assert code.count(right) == 1, f"{right!r} must appear once in {name}, not {code.count(right)} times"
            file.write_text(code.replace(right, wrong))
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *SUITES], cwd=copy,
                              capture_output=True, text=True)
        if done.returncode not in (0, 1):
            raise SystemExit(f"The tests did not run:\n{done.stdout}{done.stderr}")
        lines = [line for line in done.stdout.splitlines() if line.startswith("FAILED")]
        failed = [line.split(" - ")[0].split("::")[-1] for line in lines]
        return done.returncode == 0, failed[0] if failed else ""


def main() -> None:
    passed, failed = run_tests(None)
    if not passed:
        raise SystemExit(f"{failed} fails on the clean copy, so this check proves nothing.")
    print("clean copy: all tests pass")
    bugs = []
    for bug in BUGS:
        passed, failed = run_tests(bug)
        bugs.append({"bug": bug[0], "caught": not passed, "by": failed})
        print("MISSED" if passed else "caught", "|", bug[0], "|", failed, flush=True)
    caught = sum(b["caught"] for b in bugs)
    path = ROOT / "results" / "mutations.json"
    path.write_text(json.dumps({"clean_copy_passes": True, "planted": len(bugs), "caught": caught, "bugs": bugs},
                               indent=1) + "\n")
    if caught < len(bugs):
        raise SystemExit(f"{len(bugs) - caught} planted bugs were missed.")


if __name__ == "__main__":
    main()
