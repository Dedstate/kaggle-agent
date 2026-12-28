"""Explicit, isolated mini-eval. No judge model, hidden prompts or user history."""

import argparse
import json
import os
import signal
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from .inference import Inference
from .pi import ALIAS, configure
from .server import api, metrics
from .stores import BUILD, NODE, REVISION, write_json

CASES = {
    "arithmetic": ("Return only the integer result of 317 + 29.", "346"),
    "json": (
        'Return only JSON with key "items" and value the numbers 3, 1, 2 sorted ascending.',
        {"items": [1, 2, 3]},
    ),
    "ru": ("Ответь одним словом. Какой месяц следует за мартом?", "апрель"),
}


def grade(name, answer):
    answer = answer.strip()
    if name == "json":
        try:
            data = json.loads(answer)
            return data == CASES[name][1] and all(type(n) is int for n in data["items"])
        except ValueError:
            return False
    return answer.casefold().rstrip(".") == CASES[name][1]


def agent_case(runtime, port, options, case="pi_read"):
    with tempfile.TemporaryDirectory() as tmp:
        args, cwd, env = configure(runtime, Path(tmp), port, **options)
        (cwd / "fact.txt").write_text("code: cedar-483\n")
        prompt = "Read fact.txt with the read tool. Return just the code found there."
        env["KA_EVAL"] = "1"
        source = cwd / "calc.py"
        if case == "pi_edit":
            source.write_text("def add(a, b):\n    return a - b\n")
            prompt = (
                "Read calc.py. Use edit to replace only the minus sign with a plus sign. "
                "Do not change any other bytes. Finish when CPU Verify passes."
            )
        start = time.monotonic()
        with subprocess.Popen(
            args + ["--no-session", "--mode", "json", "-p", prompt],
            env=env,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as p:
            try:
                raw, err = p.communicate(timeout=180)
            except BaseException:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
                raise
            if p.returncode:
                raise RuntimeError(err.decode(errors="replace")[-600:])
        events = [json.loads(line) for line in raw.split(b"\n") if line]
        tools = [
            e["toolName"] for e in events if e["type"] == "tool_execution_end" and not e["isError"]
        ]
        msgs = [
            e["message"]
            for e in events
            if e["type"] == "message_end" and e["message"]["role"] == "assistant"
        ]
        text = (
            "".join(b["text"] for b in msgs[-1]["content"] if b["type"] == "text") if msgs else ""
        )
        passed = "read" in tools and text.strip() == "cedar-483"
        if case == "pi_edit":
            passed = (
                "edit" in tools
                and "read" in tools
                and source.read_text() == "def add(a, b):\n    return a + b\n"
            )
        return {
            "case": case,
            "passed": passed,
            "seconds": time.monotonic() - start,
            "tools": tools,
            "turns": len(msgs),
            "tokens": sum(m["usage"]["totalTokens"] for m in msgs),
        }


def run(server, runtime, output, options, revision):
    output.mkdir(parents=True, exist_ok=True)
    file = output / f"eval-{uuid.uuid4().hex}.json"
    before = metrics(server.port)
    rows = []
    for case, (prompt, _) in CASES.items():
        body = {
            "model": ALIAS,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": Inference(**options.get("inference", {})).eval_tokens,
            "temperature": 0,
            "seed": 42,
            "cache_prompt": False,
        }
        started = time.monotonic()
        data = json.loads(api(server.port, "v1/chat/completions", body, timeout=180))
        answer = data["choices"][0]["message"].get("content") or ""
        rows.append(
            {
                "case": case,
                "passed": grade(case, answer),
                "seconds": time.monotonic() - started,
                "tokens": data["usage"]["total_tokens"],
                "usage": data["usage"],
                "timings": data["timings"],
                "answer": answer,
            }
        )
    for case in ["pi_read", "pi_edit"] if options["mode"] == "coding" else ["pi_read"]:
        try:
            rows.append(agent_case(runtime, server.port, options, case))
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            rows.append({"case": case, "passed": False, "error": type(exc).__name__})
    after = metrics(server.port)
    counts = {k: v - before.get(k, 0) for k, v in after.items()}
    drafts = counts.get("draft_tokens_total", 0)
    report = {
        "revision": revision,
        "llama": BUILD,
        "node": NODE,
        "model_revision": REVISION,
        "models": {k: p.name for k, p in server.paths.items()},
        "options": options,
        "cases": rows,
        "passed": sum(r["passed"] for r in rows),
        "speculative": counts,
        "acceptance": counts.get("accepted_tokens_total", 0) / drafts if drafts else None,
    }
    write_json(file, report)
    if "draft" in server.paths and (not drafts or not counts.get("accepted_tokens_total")):
        raise RuntimeError(f"No DFlash draft acceptance observed. See {file}")
    return report


def compare(base, candidate):
    old = {row["case"]: row for row in base["cases"]}
    new = {row["case"]: row for row in candidate["cases"]}
    if not old or old.keys() != new.keys():
        raise ValueError("Compare the same set of cases")

    def delta(k, field):
        if field in new[k] and field in old[k]:
            return round(new[k][field] - old[k][field], 3)
        return None

    return {
        "profiles": [r.get("options", {}).get("inference") for r in (base, candidate)],
        "passed_delta": candidate["passed"] - base["passed"],
        "regressions": [k for k in old if old[k]["passed"] and not new[k]["passed"]],
        "acceptance": [base["acceptance"], candidate["acceptance"]],
        "deltas": {k: {"seconds": delta(k, "seconds"), "tokens": delta(k, "tokens")} for k in old},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mini-Eval: candidate minus baseline")
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            compare(json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text())),
            indent=2,
        )
    )
