"""MCP tools for the agent-first workflow. Same documents as the CLI; files stay inside the server root."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from python2rust.errors import UsageError
from python2rust.workflow import interview
from python2rust.workflow import state as workflow

Run = Callable[[Callable[[], dict[str, Any]]], Any]


def register(
    server: Any, base: Path, run: Run, allow_compile: bool, guard: Callable[[Path, str], str]
) -> None:
    root = str(base)

    @server.tool()
    async def init_questions() -> dict[str, Any]:
        """Start here: the interview a human must answer before a port begins (same JSON as `python2rust init --questions`).

        Returns every question with id, why_it_matters, options with consequences, a default and
        `ask_human`. Ask the human ALL questions in ONE message, showing options, consequences and
        defaults. Never answer an ask_human question yourself. Then call init_apply with the answers.
        """
        return await run(interview.questions_doc)

    @server.tool()
    async def init_apply(
        answers: dict[str, Any] | None = None, defaults: bool = False, force: bool = False
    ) -> dict[str, Any]:
        """Validate the human's answers and write python2rust.toml and .python2rust/state.json in the server root.

        `answers` maps question id to value (see init_questions). Unknown ids, bad values or missing
        ask_human answers are errors naming the id and the allowed values. Set defaults=true ONLY when the
        human told you to take the defaults. Refuses to overwrite an existing setup unless force=true.
        `run_python` (the user's consent to execute their code) cannot be answered here: leave it out, it
        defaults to `no`; passing it is an error. The user configures model backends, commands,
        model names, and functional-judge mode through the CLI. Next call: plan.
        """
        return await run(
            lambda: workflow.init_apply(
                root, answers or {}, defaults=defaults, force=force, human=False
            )[0]
        )

    @server.tool()
    async def plan(paths: list[str] | None = None) -> dict[str, Any]:
        """Plan the port: units in dependency order with size, tests, risks and difficulty (same JSON as `python2rust plan`).

        Static analysis only: the user's Python is never imported or run. `paths` are files or directories
        below the server root (default: the scope answer). Import cycles are grouped into one unit. Writes
        .python2rust/plan.json. The coverage numbers say so when they come from the test stub. Next: next_unit.
        """
        return await run(
            lambda: workflow.plan_project(root, [guard(base, p) for p in paths or []])[0]
        )

    @server.tool()
    async def next_unit() -> dict[str, Any]:
        """The next unit to port as a self-contained brief: files, tests, mapping decisions, commands, acceptance.

        Same JSON as `python2rust next`: `markdown` renders it, `commands` are the exact CLI calls for this
        unit, `acceptance` says what must pass. It also records the unit as current and refreshes
        PORTING.md in the server root. Port the unit, then call mark_done.
        """
        return await run(lambda: workflow.next_unit(root)[0])

    @server.tool()
    async def mark_done(unit: str) -> dict[str, Any]:
        """Record a unit as done, only if the rungs of the chosen output tier pass (same JSON as `python2rust done`).

        Re-translates the unit with the stored patches, runs cargo for check/clippy/test as the tier needs
        and lists exactly what is `missing` otherwise. Never runs the user's Python: equivalence is reported
        under `not_verified` with the exact CLI command (`done UNIT --run-python`, for the human to run or allow).
        The recorded `tier` says which rungs really ran (`compiled`, `tested`, `verified`, `production`). Never claim a unit is done while
        `missing` is not empty. Items for human review stay queued. Needs --allow-compile (cargo runs code).
        """

        def work() -> dict[str, Any]:
            if not allow_compile:
                raise UsageError(
                    "mark_done runs cargo, which executes code: start the server with --allow-compile"
                )
            return workflow.done_unit(root, unit, deps_from=None)[0]  # never run_python

        return await run(work)

    @server.tool()
    async def status() -> dict[str, Any]:
        """Where the port stands: phase, current unit, blockers, the exact next command, open questions, review queue.

        Same JSON as `python2rust status`. Call it whenever you are unsure what to do next. `next_command` is
        the command to run (null when complete); `review_queue` lists what a human must review; a non-empty
        `open_questions` means a human decision was only defaulted.
        """
        return await run(lambda: workflow.status_project(root)[0])
