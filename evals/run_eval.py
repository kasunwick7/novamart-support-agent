"""Run the evaluation cases against the live agent in Foundry and write the results.

    uv run python -m evals.run_eval                              # every case, 3 runs; writes evals/results/
    uv run python -m evals.run_eval --case lawyer --case poem    # only these cases; prints, writes nothing

Needs `az login` and a published agent (uv run python -m novamart.setup_agent).

Each run of a case is a fresh conversation with a fresh Session, sent through the
same run_turn the CLI uses, so the real tool loop, reply check and retries are what
gets graded (by evals/checks.py). The runs go in rounds: every case once, then every
case again, so a bad minute on Foundry hits different cases, not all runs of one.

Only a full run writes files, so the committed results always come from one complete
run on one agent version: results.md (the table), results.jsonl (every run, with the
reply) and escalations.log (the escalations this run made: the submitted copy), all
written together at the end, so an interrupted run changes none of them.
"""

import argparse
import json
import logging
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from azure.core.exceptions import ClientAuthenticationError

from evals.checks import CaseError, error_record, load_cases, render_markdown, run_record, summarise
from evals.pacing import TokenPacer
from novamart import escalations
from novamart.chat import run_turn, start_conversation
from novamart.config import ConfigError, Settings, load_settings
from novamart.logging_setup import LOGGER_NAME, log_event, set_conversation_id, setup_logging
from novamart.retry import CLIENT_OPTIONS
from novamart.session import Session

EVALS_DIR = Path(__file__).parent
CASES_FILE = EVALS_DIR / "cases.jsonl"
RESULTS_DIR = EVALS_DIR / "results"
RUNS_PER_CASE = 3
# Start a conversation only when the last minute spent at most this many tokens
# (the deployment allows 20,000 a minute; a turn uses about 5,000-8,000).
PACE_TOKENS = 8000

Conversation = Callable[[dict[str, Any]], tuple[list[Any], Session]]


def run_conversation(openai: Any, settings: Settings, case: dict[str, Any]) -> tuple[list[Any], Session]:
    """One run of a case: a new conversation and Session, each message sent in turn."""
    conversation_id = start_conversation(openai, date.today())
    set_conversation_id(conversation_id)  # log lines of this run carry its ID, as in the CLI
    session = Session()
    turns = [run_turn(openai, settings, conversation_id, text, session) for text in case["turns"]]
    return turns, session


def evaluate(
    cases: list[dict[str, Any]],
    runs: int,
    converse: Conversation,
    pacer: TokenPacer,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Every case `runs` times, in rounds, paced; one record per run. Never stops on an error."""
    records = []
    total = len(cases) * runs
    for run in range(1, runs + 1):
        for case in cases:
            if wait := pacer.seconds_until_under(PACE_TOKENS):
                pacer.total_wait_s += wait
                sleep(wait)
            try:
                turns, session = converse(case)
                record = run_record(case, run, turns, session)
            except ClientAuthenticationError:
                raise  # not signed in: every run would fail the same way, so stop now
            except Exception as exc:
                # Counted as not passed and labelled; the type only, as in chat().
                log_event("eval_run_failed", level=logging.ERROR, case=case["id"], run=run, error=type(exc).__name__)
                record = error_record(case, run, exc)
            records.append(record)
            outcome = "pass" if record["passed"] else "FAIL " + "; ".join(record["failures"])
            print(f"[{len(records)}/{total}] {case['id']} run {run}: {outcome}", flush=True)
    return records


def select(cases: list[dict[str, Any]], ids: list[str] | None) -> list[dict[str, Any]]:
    """The cases named with --case (all when none); an unknown id is an error."""
    if not ids:
        return cases
    unknown = set(ids) - {c["id"] for c in cases}
    if unknown:
        raise CaseError(f"unknown case ids {sorted(unknown)}")
    return [c for c in cases if c["id"] in ids]


def write_results(results_dir: Path, records: list[dict[str, Any]], markdown: str, escalations_log: Path) -> None:
    """results.md, results.jsonl and this run's escalations.log, written together once the run is complete.

    The run's escalations went to a temporary file, so an interrupted run never leaves
    the committed files half from one run and half from another.
    """
    results_dir.mkdir(parents=True, exist_ok=True)
    target = results_dir / "escalations.log"
    if escalations_log.exists():
        shutil.copyfile(escalations_log, target)
    else:
        target.unlink(missing_ok=True)  # no escalation this run: none from an older run either
    (results_dir / "results.md").write_text(markdown, encoding="utf-8")
    with open(results_dir / "results.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_live(cases: list[dict[str, Any]], runs: int, settings: Settings, pacer: TokenPacer) -> list[dict[str, Any]]:
    """Connect to Foundry the same way the CLI does and evaluate. The only function that needs Azure."""
    from azure.ai.projects import AIProjectClient
    from azure.identity import DefaultAzureCredential

    with (
        DefaultAzureCredential() as credential,
        AIProjectClient(endpoint=settings.project_endpoint, credential=credential) as project,
        project.get_openai_client(**CLIENT_OPTIONS) as openai,  # no hidden SDK retries, as in the CLI
    ):
        return evaluate(cases, runs, lambda case: run_conversation(openai, settings, case), pacer)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the NovaMart evaluation against the live agent.")
    parser.add_argument("--runs", type=int, default=RUNS_PER_CASE, help=f"runs per case (default {RUNS_PER_CASE})")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable); writes no files")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    # Everything that can be wrong locally fails here, before any model call.
    try:
        cases = select(load_cases(CASES_FILE), args.case)
        settings = load_settings()
    except (CaseError, ConfigError) as exc:
        print(f"Cannot run the evaluation: {exc}", file=sys.stderr)
        return 2
    full_run = not args.case

    logger = setup_logging()
    pacer = TokenPacer()  # listens to the token counts in the log, as in the live tests
    logger.addHandler(pacer)
    try:
        with tempfile.TemporaryDirectory() as scratch:
            # Escalations go to a temporary file during the run, never the repo-root
            # escalations.log the CLI writes; a full run's copy is moved into the results at the end.
            escalations.ESCALATIONS_LOG = Path(scratch) / "escalations.log"
            print(f"{len(cases)} cases × {args.runs} runs against agent {settings.agent_name}", flush=True)
            records = run_live(cases, args.runs, settings, pacer)

            meta = {
                "date": date.today().isoformat(),
                "agent": settings.agent_name,
                "model": settings.model_deployment,
                "runs_per_case": str(args.runs),
            }
            markdown = render_markdown(summarise(cases, records), meta)
            print()
            print(markdown)
            print(f"Paced to the token limit: waited {pacer.total_wait_s:.0f} s in total.")
            if full_run:
                write_results(RESULTS_DIR, records, markdown, escalations.ESCALATIONS_LOG)
                print(f"Written to {RESULTS_DIR}")
    except ClientAuthenticationError:
        print("Not signed in to Azure. Run: az login --tenant 3riveinterview.onmicrosoft.com", file=sys.stderr)
        return 1
    finally:
        logging.getLogger(LOGGER_NAME).removeHandler(pacer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
