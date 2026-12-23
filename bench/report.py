"""Copy numbers from results/*.json into the tables in the README and docs.

  python -m bench.report           rewrite the tables
  python -m bench.report --check   fail if a table no longer matches its result file
"""
import json
import re
import sys

from bench.common import RESULTS, ROOT

DOCUMENTS = [ROOT / "README.md", ROOT / "docs" / "benchmarks.md"]
JOINS = {"same_day": "Same-day table", "event_time": "Event time only", "known": "**Known at that moment**",
         "served": "**As served**", "previous_day": "Previous-day table"}


def read(name: str) -> dict:
    return json.loads((RESULTS / f"{name}.json").read_text())


def number(value: float, digits: int = 3) -> str:
    return f"{value:,.{digits}f}".replace("-", "−")


def signed(value: float) -> str:
    return ("+" if round(value, 3) > 0 else "") + number(value).replace("−0.000", "0.000")


def with_range(triple: list, show=number) -> str:
    return f"{show(triple[0])} ({show(triple[1])} to {show(triple[2])})"


def percent(value: float) -> str:
    return f"{value * 100:.1f}%"


def p_value(p: float) -> str:
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def table(heads: list[str], rows: list[list[str]]) -> str:
    lines = [heads, ["---"] + ["---:"] * (len(heads) - 1), *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def leak_table() -> str:
    joins = read("leak")["joins"]
    return table(["Training join", "AUC claimed offline", "AUC on later live orders", "Claim too high by"], [
        [name, with_range(joins[j]["claimed"]), with_range(joins[j]["live"]),
         with_range(joins[j]["inflation"]["difference"], signed)] for j, name in JOINS.items()])


def leak_details_table() -> str:
    joins = read("leak")["joins"]
    return table(["Training join", "Same orders, served values", "p (claim too high)", "Live AUC minus *known*", "p",
                  "Log loss claimed", "Log loss live"], [
        [name, number(joins[j]["same_orders"][0]), p_value(joins[j]["inflation"]["p"]),
         with_range(joins[j]["live_minus_known"]["difference"], signed), p_value(joins[j]["live_minus_known"]["p"]),
         number(joins[j]["claimed_loss"][0]), number(joins[j]["live_loss"][0])] for j, name in JOINS.items()])


def agree_table() -> str:
    return table(["Events reported late", "Run every", "Served values checked", "Differ from *served*",
                  "Differ from *known*", "Differ from *event time only*"], [
        [f"{row['late_share']:.0%}", f"{row['run_every_minutes']} min", f"{row['compared']:,}",
         percent(row["rate"]["served"]), percent(row["rate"]["known"]), percent(row["rate"]["event_time"])]
        for row in read("consistency")["settings"]])


def reads_table() -> str:
    labels = {"online": "Online store", "serve_and_log": "Online store, and log what was served",
              "raw_sqlite": "Compute on request, indexed SQLite", "duckdb": "Compute on request, DuckDB event log"}
    rows = []
    for view, data in read("speed")["reads"].items():
        for name, label in labels.items():
            t = data["milliseconds"][name]
            rows.append([f"{view}, {data['median_events_in_window']:.0f} events in the window", label,
                         *(number(t[k] * 1000, 0) for k in ("p50", "p95", "p99")), f"{t['n']:,}"])
    return table(["View", "Way", "p50 (µs)", "p95 (µs)", "p99 (µs)", "Reads"], rows)


def seconds(t: dict, unit: float = 1, digits: int = 2) -> str:
    return f"{number(t['median'] * unit, digits)} ({number(t['min'] * unit, digits)} to {number(t['max'] * unit, digits)})"


def work_table() -> str:
    speed = read("speed")
    rows = []
    for view, data in speed["training"].items():
        t = data["seconds"]
        rows.append([f"{data['rows']:,} training rows, {view} view", f"{seconds(t['this_store'])} s",
                     f"{seconds(t['plain_join'])} s", "plain SQL join",
                     f"{number(t['plain_join']['median'] / t['this_store']['median'], 1)}×"])
    for period, data in speed["backfill"].items():
        t = data["seconds"]
        rows.append([f"Backfill, {period} of hourly runs", f"{seconds(t['changed_only'])} s",
                     f"{seconds(t['full_grid'])} s", "every courier at every run",
                     f"{number(t['full_grid']['median'] / t['changed_only']['median'], 1)}×"])
    runs = {name: data["seconds"] for name, data in speed["runs"].items()}
    rows.append(["One run, 15 minutes of new events", f"{seconds(runs['changed_only'], 1000, 0)} ms",
                 f"{seconds(runs['everything'], 1000, 0)} ms", "every courier",
                 f"{number(runs['everything']['median'] / runs['changed_only']['median'], 1)}×"])
    return table(["Work", "This store", "Simpler way", "What that is", "Faster by"], rows)


def mutations_table() -> str:
    return table(["Planted bug", "Caught", "First test to fail"], [
        [b["bug"], "yes" if b["caught"] else "**no**", f"`{b['by']}`" if b["by"] else ""]
        for b in read("mutations")["bugs"]])


def runs_table() -> str:
    rows = []
    for name in ("leak", "consistency", "speed"):
        about = read(name)["about"]
        before, after = about["load_average_before_and_after"]
        rows.append([f"`results/{name}.json`", about["date"][:16].replace("T", " "), f"`{about['commit']}`",
                     f"{about['seconds']} s", f"{before} → {after}"])
    return table(["File", "Date (UTC)", "Commit", "Time", "Load average"], rows)


TABLES = {"leak": leak_table, "leak-details": leak_details_table, "agree": agree_table, "reads": reads_table,
          "work": work_table, "mutations": mutations_table, "runs": runs_table}


def fill(text: str) -> str:
    def replace(match: re.Match) -> str:
        return f"<!-- table:{match[1]} -->\n{TABLES[match[1]]()}\n<!-- end -->"

    return re.sub(r"<!-- table:([a-z-]+) -->\n.*?<!-- end -->", replace, text, flags=re.S)


def main() -> None:
    stale = []
    for path in DOCUMENTS:
        old = path.read_text()
        new = fill(old)
        if new != old:
            stale.append(path.name)
            if "--check" not in sys.argv:
                path.write_text(new)
    if "--check" in sys.argv and stale:
        raise SystemExit(f"Tables do not match results/ in: {', '.join(stale)}. Run: python -m bench.report")
    print("Tables updated." if stale else "Tables match the result files.")


if __name__ == "__main__":
    main()
