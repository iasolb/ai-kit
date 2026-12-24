#!/usr/bin/env python3
"""machinelib.py: one home for the three machine facts the tools need.

Three functions, nothing else, no side effects at import:

    machine_branch()     the branch THIS machine owns, read from the file
                         named by $WORKBENCH_CONF (default
                         ~/.claude/workbench.conf), "windows" when the file
                         or the key is missing.
    setting(name)        a named path or value for THIS machine: the
                         environment when set, else that key in the same
                         config file, else an error naming both places.
    interpreter()        sys.executable, then $PYTHON_EXECUTABLE, then
                         ~/.local/bin/python, only when sys.executable is empty.
    memory_bank_root()   where the memory bank lives for THIS machine:
                         the REPO_PATH setting when set, else the repository
                         holding the script that was RUN (a link is not
                         followed), else ~/.local/share/memory-bank
                         ($MEMORY_BANK_DEFAULT_ROOT), announced as a fallback
                         rather than returned silently (strict=True turns the
                         fallback into an error).

The reason for one home: each tool that needed these once carried its own
copy, and the copies drifted. On a second machine the drift showed as a
plausible, well-formed finding about something else: a tool ran the lint with
one machine's interpreter hardcoded and refused to commit unless the branch
was literally "windows". Both were the same fault, tooling written for one
machine refusing on the other in the wrong direction
(rules/shared/memory-integrity.md rule 3).

The third fact was the most copied of all: 31 files hardcoded one machine's
path to the memory bank. Machines have different layouts, and that literal is
why neither can be moved. memory_bank_root() is its one home.

LINKED TOOLS. A tool may live in a public kit and be linked into the memory
bank. Python then imports this file from the kit, so its own location says
nothing about the bank; the script that was run does, so the search starts
there and never resolves the link.
"""

import argparse
import os
import sys
import tempfile
import warnings
from pathlib import Path

DEFAULT_MEMORY_BANK_ROOT = Path(
    os.environ.get("MEMORY_BANK_DEFAULT_ROOT")
    or (Path.home() / ".local" / "share" / "memory-bank")
)


def _conf_path() -> Path:
    """The machine's config file: $WORKBENCH_CONF, else ~/.claude/workbench.conf."""
    return Path(
        os.environ.get("WORKBENCH_CONF") or (Path.home() / ".claude" / "workbench.conf")
    )


def _conf_value(key: str) -> str:
    """The non-empty value of `key` in the config file, or '' when absent."""
    try:
        lines = _conf_path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        if line.strip().startswith(key + "="):
            val = line.split("=", 1)[1].strip()
            if val:
                return val
    return ""


def _optional_setting(name: str) -> str:
    """$NAME when set and non-empty, else NAME from the config file, else ''."""
    return os.environ.get(name) or _conf_value(name)


def machine_branch() -> str:
    """The branch THIS machine owns, from ~/.claude/workbench.conf.

    Each machine lives permanently on its own branch (rules/claude/git-github.md):
    `windows` on one machine, `mac` on another. This was once hardcoded to
    "windows", so a tool could never commit from the other machine: it printed
    "REFUSED branch is not windows" and exited 0, which reads as a guard doing
    its job rather than a tool that cannot run here.
    """
    return _conf_value("MACHINE_BRANCH") or "windows"


def setting(name: str) -> str:
    """A named setting for THIS machine: the environment, then the config file.

    The names and their meanings live in dotfiles/env.example in dev-kit. A
    name ending `_REF` names a secret, which never goes through a setting:
    tools/secret.py reads those. Raises RuntimeError rather than returning a
    guess, so a tool that needs a path on a machine that never set it stops
    and says which setting is missing and where it was looked for.
    """
    if name.endswith("_REF"):
        raise RuntimeError(
            "%s is a secret reference: secrets go through tools/secret.py, "
            "not a setting" % name
        )
    value = _optional_setting(name)
    if value:
        return value
    raise RuntimeError(
        "setting %s is not set: not in the environment and not in %s. "
        "Its name and meaning are in dotfiles/env.example in dev-kit."
        % (name, _conf_path())
    )


# The branch a machine owns and the name an ORDER calls that machine are
# different tokens, and nothing mapped between them until 2026-09-07.
BRANCH_TO_MACHINE = {"windows": "pc", "mac": "mac"}


def machine_name() -> str:
    """What an order's `machine:` field calls THIS host: `pc` or `mac`.

    ORDERS SAY `machine: pc` WHILE THE BRANCH IS `windows`, so the two
    vocabularies never lined up and no caller bridged them. The consequence was
    not a crash, it was silence: `tools/queue-state.py --machine` defaults to
    the empty string, its filter is guarded by `if o.machine and machine`, and
    an empty machine makes that guard permanently false. So the machine filter
    could be shipped, tested, and green while FILTERING NOTHING, which is the
    exact shape of `rules/shared/memory-integrity.md` rule 2: ask what the tool
    would print if the thing were broken, and here it printed the same thing.

    Measured: `queue-state.py` reported `machine=unset` on one machine, so
    every `machine: pc` order was equally launchable on the other, which is how
    three lanes for the wrong machine were provisioned and none launched, three
    times in one afternoon.

    Derived from machine_branch() rather than stored separately, so there is one
    fact with one home and the two can never disagree.
    """
    return BRANCH_TO_MACHINE.get(machine_branch(), machine_branch())


def interpreter() -> str:
    """sys.executable, then its configured fallback only when empty."""
    return (
        sys.executable
        or os.environ.get("PYTHON_EXECUTABLE")
        or str(Path.home() / ".local" / "bin" / "python")
    )


def _root_from(override, start, strict: bool = False) -> Path:
    """The decision behind memory_bank_root(), with the world passed in.

    PURE so all four branches are assertable, including the two that cannot be
    reached from a real checkout: there is always a `.git` above this file here,
    so the fallback and the strict refusal were unreachable code in every test
    that could be written against the wrapper. `start` is the path to search
    upward from; `override` is the REPO_PATH setting's value or ''.
    """
    if override:
        return Path(override)
    # abspath, never resolve(): resolving would follow a linked tool back into
    # the kit it lives in, and the kit is not the bank.
    start = Path(os.path.abspath(start))
    for parent in (start, *start.parents):
        if (parent / ".git").exists():
            return parent
    if strict:
        raise RuntimeError(
            "memory bank root unknown: set REPO_PATH or run from a repository checkout"
        )
    warnings.warn(
        "memory_bank_root(): no REPO_PATH and no repository above "
        "this script, falling back to %s; set REPO_PATH for this machine"
        % DEFAULT_MEMORY_BANK_ROOT,
        RuntimeWarning,
        stacklevel=2,
    )
    return DEFAULT_MEMORY_BANK_ROOT


def _invoked_script() -> Path:
    """The script that was run, as typed (a link stays a link), else this file."""
    argv0 = sys.argv[0] if sys.argv else ""
    if argv0 and argv0 not in ("-c", "-m") and os.path.isfile(argv0):
        return Path(argv0)
    return Path(__file__)


def memory_bank_root(strict: bool = False) -> Path:
    """The memory bank's root for THIS machine, never a silent guess.

    Preference order: the REPO_PATH setting when set (environment, then the
    config file), else the repository holding the script that was run (the
    nearest ancestor with a .git, links not followed), else the default. The
    default is a FALLBACK: falling back emits a RuntimeWarning so the caller
    sees it, and strict=True turns it into a RuntimeError so a caller that
    must not guess cannot get one by accident.
    """
    return _root_from(_optional_setting("REPO_PATH"), _invoked_script(), strict)


# THE THREE SIBLINGS OF THE BANK, AND WHY THEY LIVE HERE (2026-09-07)
#
# `state/`, `worktrees/` and `state/landings.csv` sit BESIDE the memory bank on
# every machine, at a different absolute path on each. Ten tools had each
# hardcoded one machine's spelling as a module-level constant, and a Windows
# literal is not an absolute path on macOS or Linux, it is a RELATIVE one. The
# measured consequence: a launcher silently created two directory trees named
# after a Windows home path under the working directory, wrote every run's
# verdict into them, and one of those trees was staged for commit.
#
# So the resolution has ONE home, here, and the tools point at it. That is
# memory-integrity rule 3 applied to a path, and it is the sweep the personas
# log asked for: "a principle established in one tool and not swept through
# its siblings is half a fix".


def main_checkout(root: Path) -> Path:
    """The MAIN checkout a driver's lane belongs to, or `root` itself.

    A lane is a linked worktree: its `.git` is a FILE reading
    `gitdir: <main>/.git/worktrees/<lane>`. The bank's siblings sit beside the
    MAIN checkout, so inside a lane `root.parent / "state"` named
    `worktrees/state`, which does not exist, and every tool a driver's gate ran
    looked for its state there (2026-10-04: order 223's gate could never go
    green). A submodule's `.git` file points at `.git/modules/...` instead, and
    is its own checkout, so it is left alone.
    """
    marker = root / ".git"
    if not marker.is_file():
        return root
    text = marker.read_text(encoding="utf-8", errors="replace").strip()
    if not text.startswith("gitdir:"):
        return root
    gitdir = Path(text.split(":", 1)[1].strip())
    if not gitdir.is_absolute():
        gitdir = (root / gitdir).resolve()
    parts = gitdir.parts
    for i in range(len(parts) - 1):
        if parts[i] == ".git" and parts[i + 1] == "worktrees":
            return Path(*parts[:i])
    return root


def state_dir() -> Path:
    """`state/`, beside the bank's main checkout. Verdicts, timings, logs."""
    return main_checkout(memory_bank_root()).parent / "state"


def worktrees_root() -> Path:
    """`worktrees/`, beside the bank's main checkout. One directory per lane."""
    return main_checkout(memory_bank_root()).parent / "worktrees"


def driver_logs_dir() -> Path:
    """`state/drivers/`, where a run's verdict and timing land."""
    return state_dir() / "drivers"


def landings_csv() -> Path:
    """`state/landings.csv`, the append-only record of landed lanes."""
    return state_dir() / "landings.csv"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="machinelib", description="the three machine facts the tools share"
    )
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument(
        "--show", action="store_true", help="print what this machine resolves to"
    )
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.show:
        print(f"branch      {machine_branch()}")
        print(f"machine     {machine_name()}")
        print(f"interpreter {interpreter()}")
        print(f"bank        {memory_bank_root()}")
        print(f"state       {state_dir()}")
        print(f"worktrees   {worktrees_root()}")
        return 0
    ap.error("nothing to do: --self-test or --show")
    return 2


def self_test() -> int:
    """Every branch of the three facts, with the world passed in.

    THIS FILE HAD NO TEST UNTIL 2026-09-16, which is the worst place in the
    repo for that gap: eleven tools import it, and each fact here exists
    BECAUSE a hardcoded copy of it was wrong on the other machine. An untested
    shared dependency is the same fault one layer down.
    """
    fails, checks = [], 0

    def want(label, cond):
        nonlocal checks
        checks += 1
        print("  %s  %s" % ("ok  " if cond else "FAIL", label))
        if not cond:
            fails.append(label)

    real_conf = os.environ.get("WORKBENCH_CONF")
    real_root = os.environ.get("REPO_PATH")
    try:
        with tempfile.TemporaryDirectory(prefix="machinelib-") as td:
            d = Path(td)

            # ---- machine_branch: read the file, never assume the machine.
            conf = d / "workbench.conf"
            os.environ["WORKBENCH_CONF"] = str(conf)
            want(
                "a missing conf file falls back to windows, not a crash",
                machine_branch() == "windows",
            )
            conf.write_text("MACHINE_BRANCH=mac\n", encoding="utf-8")
            want("the conf file's branch is read", machine_branch() == "mac")

            # THE HARDCODED "windows" IS THE BUG THIS REPLACED. A tool printed
            # "REFUSED branch is not windows" and exited 0 on the other machine,
            # which reads as a guard working rather than a tool that cannot run.
            conf.write_text(
                "OTHER=1\nMACHINE_BRANCH=mac\nTRAILING=2\n", encoding="utf-8"
            )
            want("the key is found among other keys", machine_branch() == "mac")
            conf.write_text("MACHINE_BRANCH=\n", encoding="utf-8")
            want(
                "an EMPTY value falls back rather than returning ''",
                machine_branch() == "windows",
            )
            conf.write_text("MACHINE_BRANCH=  mac  \n", encoding="utf-8")
            want("surrounding whitespace is stripped", machine_branch() == "mac")

            # ---- machine_name: the bridge between two vocabularies.
            # IT MUST NEVER RETURN EMPTY. An empty machine made queue-state's
            # filter `if o.machine and machine` permanently false, so the filter
            # shipped green while filtering NOTHING.
            conf.write_text("MACHINE_BRANCH=windows\n", encoding="utf-8")
            want(
                "the windows branch is the machine an order calls pc",
                machine_name() == "pc",
            )
            conf.write_text("MACHINE_BRANCH=mac\n", encoding="utf-8")
            want(
                "the mac branch is the machine an order calls mac",
                machine_name() == "mac",
            )
            conf.write_text("MACHINE_BRANCH=laptop3\n", encoding="utf-8")
            want(
                "an UNKNOWN branch passes through and is never empty",
                machine_name() == "laptop3",
            )
            conf.unlink()
            want("and no conf file at all still names a machine", bool(machine_name()))

            # ---- setting: one name, env first, then the config file.
            os.environ.pop("REPO_PATH", None)
            conf.write_text("REPO_PATH=/from/file\n", encoding="utf-8")
            os.environ["REPO_PATH"] = "/from/env"
            want(
                "setting: the environment wins over the config file",
                setting("REPO_PATH") == "/from/env",
            )
            os.environ.pop("REPO_PATH")
            want(
                "setting: the config file is the fallback when env is unset",
                setting("REPO_PATH") == "/from/file",
            )
            conf.write_text("OTHER=1\n", encoding="utf-8")
            try:
                setting("REPO_PATH")
                missing_msg = ""
            except RuntimeError as exc:
                missing_msg = str(exc)
            want(
                "setting: a missing name refuses, naming the setting, the file "
                "looked in, and dotfiles/env.example in dev-kit",
                "REPO_PATH" in missing_msg
                and str(conf) in missing_msg
                and "dotfiles/env.example in dev-kit" in missing_msg,
            )
            os.environ["GITHUB_TOKEN_REF"] = "op://vault/item/field"
            try:
                setting("GITHUB_TOKEN_REF")
                ref_msg = ""
            except RuntimeError as exc:
                ref_msg = str(exc)
            finally:
                os.environ.pop("GITHUB_TOKEN_REF", None)
            want(
                "setting: a _REF name is refused even when set, pointing at secret.py",
                "tools/secret.py" in ref_msg,
            )

            # ---- memory_bank_root: the fallback is never silent.
            want(
                "an explicit override wins outright",
                _root_from("/somewhere/else", d) == Path("/somewhere/else"),
            )
            repo = d / "repo"
            (repo / "tools").mkdir(parents=True)
            (repo / ".git").mkdir()
            want(
                "the repository containing the file is found by walking up",
                _root_from("", repo / "tools" / "x.py") == repo,
            )

            # ---- a LINKED tool: the file lives in a kit, the link in the bank.
            # Following the link would find the kit's .git and call the kit the
            # bank, silently. Red-proven 2026-12-23 with resolve() put back.
            kit = d / "kit"
            (kit / "claude" / "tools").mkdir(parents=True)
            (kit / ".git").mkdir()
            real_tool = kit / "claude" / "tools" / "x.py"
            real_tool.write_text("", encoding="utf-8")
            linked = repo / "tools" / "linked.py"
            try:
                os.symlink(real_tool, linked)
                can_link = True
            except OSError:
                can_link = False
            if can_link:
                want(
                    "a link in the bank resolves to the BANK, not the kit",
                    _root_from("", linked) == repo,
                )
                saved_argv = sys.argv[:]
                try:
                    sys.argv = [str(linked)]
                    want(
                        "the script that was RUN is where the search starts",
                        _invoked_script() == linked,
                    )
                    sys.argv = ["-c"]
                    want(
                        "with no script (python -c) it falls back to this file",
                        _invoked_script() == Path(__file__),
                    )
                finally:
                    sys.argv = saved_argv
            else:
                print(
                    "  skip  no links allowed here, the linked-tool checks did not run"
                )

            # A `.git` FILE, NOT A DIRECTORY, IS THE SUBMODULE AND WORKTREE CASE
            # and it is the one that has broken hooks here before.
            sub = d / "sub"
            (sub / "tools").mkdir(parents=True)
            (sub / ".git").write_text("gitdir: ../real/.git", encoding="utf-8")
            want(
                "a .git FILE counts too, so a submodule or worktree resolves",
                _root_from("", sub / "tools" / "x.py") == sub,
            )

            # ---- the siblings sit beside the MAIN checkout, even from a lane.
            # Red-proven 2026-10-04 by making main_checkout return root.
            main = d / "workspace" / "memory-bank"
            (main / ".git" / "worktrees" / "tools-x.py").mkdir(parents=True)
            lane = d / "workspace" / "worktrees" / "tools-x.py"
            lane.mkdir(parents=True)
            (lane / ".git").write_text(
                "gitdir: %s\n"
                % (main / ".git" / "worktrees" / "tools-x.py").as_posix(),
                encoding="utf-8",
            )
            want(
                "a driver's lane resolves to the main checkout it belongs to",
                main_checkout(lane) == main,
            )
            want("the main checkout resolves to itself", main_checkout(main) == main)
            want(
                "a SUBMODULE (.git/modules) is its own checkout, never redirected",
                main_checkout(sub) == sub,
            )

            # THE TWO BRANCHES A REAL CHECKOUT CAN NEVER REACH, which is why
            # the decision was pulled out as a pure function at all.
            bare = d / "bare" / "deep"
            bare.mkdir(parents=True)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                got = _root_from("", bare / "x.py")
            want(
                "with no repo and no override it falls back to the default",
                got == DEFAULT_MEMORY_BANK_ROOT,
            )
            want(
                "and the fallback WARNS, so it is never a silent guess",
                any(issubclass(w.category, RuntimeWarning) for w in caught),
            )
            try:
                _root_from("", bare / "x.py", strict=True)
                raised = False
            except RuntimeError:
                raised = True
            want("strict=True REFUSES instead of guessing", raised)

            # ---- the three siblings sit beside the bank, wherever it is.
            # BESIDE the bank, not inside it: `state/` and `worktrees/` are
            # siblings of the checkout on every machine. Writing these the
            # obvious way round is how this test first went red.
            os.environ["REPO_PATH"] = str(repo)
            beside = repo.parent
            want(
                "state/ sits BESIDE the bank, never inside it",
                state_dir() == beside / "state",
            )
            want(
                "worktrees/ sits beside the bank too",
                worktrees_root() == beside / "worktrees",
            )
            want(
                "driver logs sit under state/",
                driver_logs_dir() == beside / "state" / "drivers",
            )
            want(
                "landings.csv sits under state/",
                landings_csv() == beside / "state" / "landings.csv",
            )
            want(
                "and all four MOVE when the bank moves, which is the point",
                str(state_dir()).startswith(str(beside)),
            )

            # ---- interpreter: this python, not a hardcoded one.
            want(
                "the interpreter is the one actually running",
                interpreter() == sys.executable,
            )
            want(
                "and it is an absolute path, so no bare-python call is made",
                Path(interpreter()).is_absolute(),
            )
    finally:
        for key, val in (
            ("WORKBENCH_CONF", real_conf),
            ("REPO_PATH", real_root),
        ):
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    if fails:
        print(f"\nmachinelib self-test: {len(fails)} of {checks} FAILED")
        for f in fails:
            print(f"  - {f}")
        return 1
    print(f"\nmachinelib self-test: {checks} assertions passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
