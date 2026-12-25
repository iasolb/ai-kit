"""agents-in-flight.sh, every branch, against the real hook text.

    python hooks/agents-in-flight.test.py

The hook's GitHub call is replaced by a stub exiting 0 (nothing in flight),
3 (in flight) or 4 (could not ask); everything else is the hook as shipped.
Written 2026-10-26 with the idle branch: before it, a quarterback turn with
nothing in flight ended silently, and an unreachable GitHub blocked forever.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

HOOK = pathlib.Path(__file__).resolve().parent / "agents-in-flight.sh"
CALL = '"$PY" "$repo/tools/agents-in-flight.py" 2>&1'
# (tool exit, quarterback?, stop_hook_active) -> hook exit
CASES = {
    (0, True, False): 2,
    (0, True, True): 0,
    (0, False, False): 0,
    (3, True, False): 2,
    (3, False, True): 2,
    (4, True, False): 2,
    (4, True, True): 0,
    (4, False, False): 2,
}


def main() -> int:
    src = HOOK.read_text(encoding="utf-8")
    if CALL not in src:
        print("FAIL  the hook no longer calls the tool the way this test stubs it")
        return 1
    bash = shutil.which("bash")
    bad = 0
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        qb = tmp / "qb.jsonl"
        qb.write_text(
            '{"type":"user","message":{"content":"<command-name>/quarterback</command-name>"}}\n'
        )
        plain = tmp / "plain.jsonl"
        plain.write_text('{"type":"user","message":{"content":"hi"}}\n')
        env = {**os.environ, "TMPDIR": str(tmp)}
        for n, ((rc, is_qb, active), want) in enumerate(CASES.items()):
            stub = tmp / f"hook{rc}.sh"
            stub.write_text(
                src.replace(CALL, f"sh -c 'exit {rc}'"), encoding="utf-8", newline="\n"
            )
            payload = json.dumps(
                {
                    "transcript_path": str(qb if is_qb else plain),
                    "stop_hook_active": active,
                    "session_id": f"case{n}",
                }
            )
            got = subprocess.run(
                [bash, str(stub)],
                input=payload,
                capture_output=True,
                text=True,
                env=env,
            ).returncode
            ok = got == want
            bad += not ok
            print(
                f"{'PASS' if ok else 'FAIL'}  tool exit {rc}, {'quarterback' if is_qb else 'other session'}, "
                f"{'second' if active else 'first'} stop: hook exits {got}, want {want}"
            )
        # The pathfinder block fires once per change to the goals file, per session.
        stub = tmp / "hook0.sh"
        idle = json.dumps(
            {
                "transcript_path": str(qb),
                "stop_hook_active": False,
                "session_id": "repeat",
            }
        )
        run = lambda: (  # noqa: E731
            subprocess.run(
                [bash, str(stub)], input=idle, capture_output=True, text=True, env=env
            ).returncode
        )
        first, again = run(), run()
        ok = first == 2 and again == 0
        bad += not ok
        print(
            f"{'PASS' if ok else 'FAIL'}  an idle quarterback is blocked once, then not again while the goals "
            f"are unchanged (got {first} then {again})"
        )
    print(f"\n{'PASS' if not bad else 'FAIL'}: {bad} failing")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
