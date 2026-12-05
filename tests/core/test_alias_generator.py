"""A grammar of small programs that create, store, share, pass and mutate lists, dicts and
instances. Every program runs in CPython and in both translation tiers (handles only, and with
devirtualised locals); the three outputs must agree, or the translation must stop at a TODO.

Deterministic (fixed seed). `PY2RS_GEN=N` runs N programs instead of the default."""

from __future__ import annotations

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest
from rustcheck import CARGO_TOML, check_modules, rt_dep

from python2rust.core import Config, translate_source

pytestmark = pytest.mark.rustc

PRELUDE = """from dataclasses import dataclass


@dataclass
class Box:
    n: int
    items: list[int]


def add_to(rows: list[list[int]], a: list[int]) -> None:
    rows.append(a)


def grow(a: list[int]) -> None:
    a.append(1)


def ident(a: list[int]) -> list[int]:
    return a


def put(d: dict[str, list[int]], k: str, a: list[int]) -> None:
    d[k] = a


def bump(b: Box) -> None:
    b.n += 1
    b.items.append(b.n)


def keep(b: Box) -> Box:
    return b


def first(rows: list[list[int]]) -> list[int]:
    return rows[0]


"""


class Gen:
    """Builds one program; every step is valid for the variables created so far."""

    def __init__(self, rng: random.Random) -> None:
        self.rng, self.lines = rng, []
        self.lists: list[str] = []
        self.rows: list[str] = []
        self.dicts: list[str] = []
        self.boxes: list[str] = []
        self.n = 0

    def name(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n}"

    def emit(self, line: str) -> None:
        self.lines.append("    " + line)

    def step(self) -> None:
        r = self.rng
        options = ["new_list", "new_rows", "new_dict", "new_box"]
        if self.lists:
            options += [
                "alias",
                "chain",
                "mutate_list",
                "copy",
                "closure",
                "grow",
                "ident",
                "read",
            ] * 2
        if self.lists and self.rows:
            options += [
                "append_row",
                "insert_row",
                "add_to",
                "mutate_row",
                "first_row",
                "extend_rows",
            ] * 2
        if self.lists and self.dicts:
            options += ["dict_store", "put", "mutate_dict_value", "setdefault"] * 2
        if self.boxes:
            options += ["bump", "box_attr", "box_items", "keep"] * 2
        if self.boxes and self.lists:
            options += ["box_new", "box_items_store"] * 2
        getattr(self, "s_" + r.choice(options))()

    def pick(self, pool: list[str]) -> str:
        return self.rng.choice(pool)

    # creation
    def s_new_list(self) -> None:
        name = self.name("a")
        values = ", ".join(str(self.rng.randint(0, 3)) for _ in range(self.rng.randint(0, 3)))
        self.emit(f"{name}: list[int] = [{values}]")
        self.lists.append(name)

    def s_new_rows(self) -> None:
        name = self.name("rows")
        self.emit(f"{name}: list[list[int]] = [[7]]")
        self.rows.append(name)

    def s_new_dict(self) -> None:
        name = self.name("d")
        self.emit(f"{name}: dict[str, list[int]] = {{}}")
        self.dicts.append(name)

    def s_new_box(self) -> None:
        name = self.name("b")
        self.emit(f"{name} = Box({self.rng.randint(0, 3)}, [])")
        self.boxes.append(name)

    # sharing
    def s_alias(self) -> None:
        name = self.name("a")
        self.emit(f"{name} = {self.pick(self.lists)}")
        self.lists.append(name)

    def s_chain(self) -> None:
        x, y = self.name("a"), self.name("a")
        self.emit(f"{x} = {y} = [4]")
        self.lists += [x, y]

    def s_copy(self) -> None:
        name = self.name("a")
        source = self.pick(self.lists)
        self.emit(
            f"{name} = {self.rng.choice([f'{source}[:]', f'list({source})', f'{source}.copy()'])}"
        )
        self.lists.append(name)

    def s_append_row(self) -> None:
        self.emit(f"{self.pick(self.rows)}.append({self.pick(self.lists)})")

    def s_insert_row(self) -> None:
        self.emit(f"{self.pick(self.rows)}.insert(0, {self.pick(self.lists)})")

    def s_extend_rows(self) -> None:
        self.emit(f"{self.pick(self.rows)}.extend([{self.pick(self.lists)}])")

    def s_dict_store(self) -> None:
        self.emit(f"{self.pick(self.dicts)}['k'] = {self.pick(self.lists)}")

    def s_put(self) -> None:
        self.emit(f"put({self.pick(self.dicts)}, 'p', {self.pick(self.lists)})")

    def s_add_to(self) -> None:
        self.emit(f"add_to({self.pick(self.rows)}, {self.pick(self.lists)})")

    def s_ident(self) -> None:
        name = self.name("a")
        self.emit(f"{name} = ident({self.pick(self.lists)})")
        self.lists.append(name)

    def s_first_row(self) -> None:
        name = self.name("a")
        self.emit(f"{name} = first({self.pick(self.rows)})")
        self.lists.append(name)

    def s_setdefault(self) -> None:
        name = self.name("a")
        self.emit(f"{name} = {self.pick(self.dicts)}.setdefault('s', {self.pick(self.lists)})")
        self.lists.append(name)

    def s_closure(self) -> None:
        name = self.name("f")
        self.emit(f"{name} = lambda: len({self.pick(self.lists)})")
        self.emit(f"print({name}())")
        self.pending = getattr(self, "pending", [])
        self.pending.append(name)

    def s_box_new(self) -> None:
        name = self.name("b")
        self.emit(f"{name} = Box(1, {self.pick(self.lists)})")
        self.boxes.append(name)

    def s_box_items_store(self) -> None:
        self.emit(f"{self.pick(self.boxes)}.items = {self.pick(self.lists)}")

    def s_keep(self) -> None:
        name = self.name("b")
        self.emit(f"{name} = keep({self.pick(self.boxes)})")
        self.boxes.append(name)

    # mutation
    def s_mutate_list(self) -> None:
        self.emit(f"{self.pick(self.lists)}.append({self.rng.randint(5, 9)})")

    def s_grow(self) -> None:
        self.emit(f"grow({self.pick(self.lists)})")

    def s_mutate_row(self) -> None:
        self.emit(f"{self.pick(self.rows)}[0].append({self.rng.randint(5, 9)})")

    def s_mutate_dict_value(self) -> None:
        d = self.pick(self.dicts)
        self.emit(f"if 'k' in {d}:")
        self.emit(f"    {d}['k'].append(2)")

    def s_bump(self) -> None:
        self.emit(f"bump({self.pick(self.boxes)})")

    def s_box_attr(self) -> None:
        self.emit(f"{self.pick(self.boxes)}.n = {self.rng.randint(10, 19)}")

    def s_box_items(self) -> None:
        self.emit(f"{self.pick(self.boxes)}.items.append({self.rng.randint(20, 29)})")

    def s_read(self) -> None:
        a = self.pick(self.lists)
        self.emit(f"print(len({a}), sum({a}))")

    def program(self, steps: int) -> str:
        for _ in range(steps):
            self.step()
        for f in getattr(self, "pending", []):
            self.emit(f"print({f}())")
        for a in self.lists:
            self.emit(f"print('{a}', len({a}), sum({a}))")
        for rows in self.rows:
            self.emit(f"print('{rows}', len({rows}), sum(len(r) + sum(r) for r in {rows}))")
        for d in self.dicts:
            self.emit(f"print('{d}', len({d}), sum(len(v) + sum(v) for v in {d}.values()))")
        for b in self.boxes:
            self.emit(f"print('{b}', {b}.n, len({b}.items), sum({b}.items))")
        body = "\n".join(self.lines) or "    pass"
        return f"{PRELUDE}def main() -> None:\n{body}\n\n\nmain()\n"


RANGE_WITH_SHARED_BOUND = """\
def double(v: list[int]) -> None:
    for i in range(len(v)):
        v[i] = v[i] * 2


xs: list[int] = [1, 2]
double(xs)
print(sum(xs))
"""


DICT_LOOP_UPDATE = """\
def update(d: dict[str, int]) -> None:
    for k in d.keys():
        d[k] *= 10


prices = {"a": 1, "b": 2}
update(prices)
print(prices["a"], prices["b"])
"""

SHADOWED_BUILTIN = """\
KEEP: list[list[int]] = []


def sum(xs: list[int]) -> int:
    KEEP.append(xs)
    return 0


def main() -> None:
    xs: list[int] = [1, 2]
    sum(xs)
    xs.append(3)
    print(len(KEEP[0]))


main()
"""


REASSIGN_SHALLOW_COPY = """\
def main() -> None:
    xs: list[int] = [1, 2]
    ys = xs
    xs = xs[:]
    xs.append(3)
    print(len(xs), len(ys))


main()
"""

EXTEND_SELF = """\
def main() -> None:
    xs: list[int] = [1, 2]
    xs.extend(xs)
    print(len(xs), sum(xs))


main()
"""


def programs() -> dict[str, str]:
    count = int(os.environ.get("PY2RS_GEN", "120"))
    rng = random.Random(20260101)
    generated = {f"g{i:04d}": Gen(rng).program(rng.randint(5, 11)) for i in range(count)}
    return {
        "range_with_shared_bound": RANGE_WITH_SHARED_BOUND,
        "dict_loop_update": DICT_LOOP_UPDATE,
        "shadowed_builtin": SHADOWED_BUILTIN,
        "reassign_shallow_copy": REASSIGN_SHALLOW_COPY,
        "extend_self": EXTEND_SELF,
        **generated,
    }


TIERS = {"handles": Config(devirtualize=False), "optimised": Config()}


def build(translated: dict[str, str], work: Path, target: Path, release: bool) -> Path:
    (work / "src").mkdir(parents=True, exist_ok=True)
    (work / "Cargo.toml").write_text(CARGO_TOML.format(rt_dep=rt_dep()))
    arms = []
    for name, rust in translated.items():
        (work / "src" / f"{name}.rs").write_text(rust)
        arms.append(f'Some("{name}") => {{ {name}::py2rs_main(); }}')
    mods = "".join(f"#[allow(unused)] mod {n};\n" for n in translated)
    (work / "src" / "main.rs").write_text(
        f"{mods}fn main() {{ match std::env::args().nth(1).as_deref() {{ {', '.join(arms)}, _ => {{}} }} }}\n"
    )
    env = {**os.environ, "CARGO_TARGET_DIR": str(target)}
    cmd = ["cargo", "build", "--quiet", "--color=never", *(["--release"] if release else [])]
    done = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    return target / ("release" if release else "debug") / "scratch"


def run(exe: Path, name: str) -> tuple[str, str]:
    done = subprocess.run([str(exe), name], capture_output=True, text=True, check=False)
    return done.stdout, done.stderr


@pytest.mark.parametrize("tier", sorted(TIERS))
def test_generated_programs_agree_with_cpython(tier: str, tmp_path: Path, target_dir: Path) -> None:
    sources = programs()
    py = tmp_path / "py"
    py.mkdir()
    expected = {}
    for name, text in sources.items():
        (py / f"{name}.py").write_text(text)
        done = subprocess.run(
            [sys.executable, "-I", str(py / f"{name}.py")], capture_output=True, text=True
        )
        assert done.returncode == 0, (name, done.stderr[-400:], text)
        expected[name] = done.stdout
    results = {n: translate_source(t, f"{n}.py", TIERS[tier]) for n, t in sources.items()}
    translated = sum(1 for r in results.values() if not r.todos)
    assert translated >= 0.9 * len(results), f"only {translated} of {len(results)} translate"
    errors = check_modules({n: r.rust for n, r in results.items()}, tmp_path / "check", target_dir)
    broken = sorted(n for n, errs in errors.items() if errs)
    assert not [n for n in broken if not results[n].todos], (broken[:5], errors[broken[0]][:3])
    runnable = {n: r.rust for n, r in results.items() if n not in broken}
    for release in (False, True):
        exe = build(runnable, tmp_path / f"crate-{release}", target_dir, release)
        wrong = []
        for name in runnable:
            out, err = run(exe, name)
            if out == expected[name]:
                continue
            if results[name].todos and "python2rust t" in err and expected[name].startswith(out):
                continue  # stopped at a reached TODO, everything before it was right
            wrong.append((name, release, out.strip()[-120:], expected[name].strip()[-120:]))
        assert not wrong, (wrong[:3], sources[wrong[0][0]])
