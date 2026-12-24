"""Opt-in sequential evaluation. Review the saved responses manually."""

import csv
import hashlib
import json
import sys
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from src.chatbot import Chatbot
from src.config import load_config
from src.gemini_client import GeminiError, create_client

HERE = Path(__file__).resolve().parent
IDENTITIES = HERE.parent / "docs/2026-12-23/indexed-articles.csv"


def evaluate():
    config = replace(load_config(), max_retries=0)
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    with IDENTITIES.open(encoding="utf-8") as csv_file:
        expected = {(row["article_id"], row["locale"]) for row in csv.DictReader(csv_file)}
    with create_client(config) as client:
        bot = Chatbot(config, client)
        active = {(d.article_id, d.locale): d.content_hash for d in bot.documents
                  if d.is_managed and d.state == "STATE_ACTIVE"}
        if set(active) != expected or len(active) != len(bot.documents):
            raise GeminiError("Inventory differs from the evaluation sample")
        for case in cases:
            if "reference_id" in case and active[case["reference_id"], "en-us"] != case["reference_hash"]:
                raise GeminiError("Reference content changed. Review the expected answers.")

        now = datetime.now(UTC)
        path = HERE.parent / "reports" / f"evaluation-{now:%Y%m%dT%H%M%SZ}.json"
        path.parent.mkdir(exist_ok=True)
        report = dict(started_at=now.isoformat(), model=config.gemini_model,
                      prompt_sha256=hashlib.sha256(bot.instruction.encode()).hexdigest(),
                      inventory_size=len(active), results=[])
        print(path, flush=True)
        for i, case in enumerate(cases):
            if i:
                time.sleep(30)
            started = time.monotonic()
            row = dict(case)
            try:
                response = bot.ask(case["question"])
                row.update(asdict(response))
            except GeminiError as exc:
                row.update(error=str(exc), duration_seconds=time.monotonic() - started)
            report["results"].append(row)
            report["last_response_at"] = datetime.now(UTC).isoformat()
            payload = json.dumps(report, ensure_ascii=False, indent=2)
            if config.gemini_api_key in payload:
                raise GeminiError("Sensitive output suppressed")
            path.write_text(payload + "\n", encoding="utf-8")
            print(case["id"], row.get("error") or "recorded", flush=True)
            if "error" in row:
                return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(evaluate())
    except GeminiError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit("Evaluation stopped. Check configuration and local files.") from None
