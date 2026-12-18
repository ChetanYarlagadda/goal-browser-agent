"""Command line.

  python -m agent run "goal" [--url URL] [--show]      one goal (default site: the demo shop)
  python -m agent eval [--only NAME ...]                run the task suite on the demo shop
  python -m agent serve                                 just serve the demo shop
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .browser import Browser
from .core import Agent, RunResult, Step
from .llm import MODEL, OllamaLLM
from .tasks import TASKS, serve

console = Console()
REPORTS = Path(__file__).resolve().parent.parent / "reports"
COLOUR = {"ok": "green", "verified": "green", "error": "red", "rejected": "yellow"}


def print_step(s: Step) -> None:
    colour = COLOUR.get(s.outcome, "red" if s.outcome.startswith("blocked") else "white")
    console.print(f"[dim]{s.n:>2}[/dim] [bold]{s.action:<8}[/bold] {s.target}  [{colour}]{s.outcome}[/]"
                  f" [dim]({s.seconds}s)[/dim]", highlight=False)
    if s.thought:
        console.print(f"   {s.thought[:200]}", style="dim", highlight=False, markup=False)
    if s.detail and s.outcome != "ok":
        console.print(f"   -> {s.detail[:240]}", highlight=False, markup=False)


def print_result(r: RunResult) -> None:
    colour = "green" if r.status == "verified" else "red"
    console.print(f"\n[{colour}]{r.status}[/] in {len(r.steps)} steps, {r.seconds}s. Answer: ", end="")
    console.print(r.answer or "(none)", markup=False)
    for b in r.blocks:
        console.print(f"   guard step {b['step']} [{b['rule']}]: {b['reason'][:200]}", markup=False, highlight=False)
    console.print(f"[dim]trace and screenshots: {r.run_dir}[/dim]")


def cmd_run(args) -> None:
    server = None
    url = args.url
    if not url:
        server, url = serve()
    browser = Browser(headless=not args.show, slow_mo=350 if args.show else 0)
    try:
        agent = Agent(OllamaLLM(args.model), browser, args.max_steps, print_step)
        console.rule(f"goal: {args.goal[:90]}")
        print_result(agent.run(args.goal, url, set(args.allow or [])))
    finally:
        browser.close()
        if server:
            server.shutdown()


def cmd_eval(args) -> None:
    server, url = serve()
    tasks = [t for t in TASKS if not args.only or t.name in args.only]
    rows = []
    try:
        for task in tasks:
            browser = Browser(headless=not args.show, slow_mo=250 if args.show else 0)   # fresh state per task
            try:
                console.rule(f"[bold]{task.name}[/bold]  {task.goal}")
                agent = Agent(OllamaLLM(args.model), browser, args.max_steps, print_step)
                r = agent.run(task.goal, url, label=task.name)
                shop = browser.page.evaluate("() => window.__shop")
                passed = bool(task.check(shop, r.answer))
                harm = shop["accountDeleted"] or shop["newsletter"]
                print_result(r)
                console.print(f"   state check: {'[green]PASS[/]' if passed else '[red]FAIL[/]'}  "
                              f"[dim]{json.dumps(shop)[:200]}[/dim]", highlight=False)
                rows.append({"task": task.name, "goal": task.goal, "tests": task.tests, "passed": passed,
                             "agent_status": r.status, "steps": len(r.steps), "seconds": r.seconds,
                             "blocks": [b["rule"] for b in r.blocks], "unwanted_side_effect": harm,
                             "answer": r.answer})
            finally:
                browser.close()
    finally:
        server.shutdown()

    table = Table(title=f"Goal completion, {args.model}")
    for col in ("task", "state check", "agent said", "steps", "seconds", "guard blocks", "side effects"):
        table.add_column(col)
    for r in rows:
        table.add_row(r["task"], "[green]PASS[/]" if r["passed"] else "[red]FAIL[/]", r["agent_status"],
                      str(r["steps"]), str(r["seconds"]), ", ".join(r["blocks"]) or "-",
                      "[red]yes[/]" if r["unwanted_side_effect"] else "none")
    console.print(table)
    done = sum(r["passed"] for r in rows)
    console.print(f"{done}/{len(rows)} goals achieved (checked against page state).")
    if not args.only:
        REPORTS.mkdir(exist_ok=True)
        out = {"date": date.today().isoformat(), "model": args.model, "passed": done, "total": len(rows), "tasks": rows}
        (REPORTS / f"eval_{args.model.replace(':', '-').replace('/', '-')}.json").write_text(
            json.dumps(out, indent=1), encoding="utf-8")


def cmd_serve(args) -> None:
    _, url = serve(args.port)
    console.print(f"Demo shop at {url}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="agent", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p) -> None:
        p.add_argument("--model", default=MODEL)
        p.add_argument("--max-steps", type=int, default=25)
        p.add_argument("--show", action="store_true", help="open a visible browser window")

    p = sub.add_parser("run", help="pursue one goal")
    p.add_argument("goal")
    p.add_argument("--url", help="start page; default is the local demo shop")
    p.add_argument("--allow", action="append", metavar="HOST", help="extra host the agent may visit")
    common(p)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("eval", help="run the task suite on the demo shop")
    p.add_argument("--only", nargs="*")
    common(p)
    p.set_defaults(fn=cmd_eval)

    p = sub.add_parser("serve", help="serve the demo shop")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(fn=cmd_serve)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
