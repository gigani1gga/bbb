#!/usr/bin/env python3
"""Apply The Fischer Man patches to a Stockfish source tree.

Usage:
    python3 apply_patches.py /path/to/Stockfish/src [--dry-run] [--emit-diffs DIR]

Why a script instead of a static .patch file?  Stockfish moves quickly: option
registration migrated from ucioption.cpp to uci.cpp to engine.cpp over a few
releases and several magic numbers change every week.  This tool anchors each
edit on a *stable* source construct (not on line numbers), verifies that every
anchor matches exactly once, and only writes files when every REQUIRED hook
applied.  Ready-made `git apply` patches for known releases live in
engine/src/patches/<tag>/.

Hooks
-----
 required  options    FischerAggression / AntiHumanContempt / OpponentMode
                      (uci.cpp, engine.cpp or ucioption.cpp - wherever
                      "UCI_ShowWDL" is registered)
 required  evaluate   evaluate.cpp: eval_adjust() before the tablebase clamp
 required  root       search.cpp:   set_root() at the top of start_searching()
 required  makefile   Makefile:     fischer.cpp / fischer.h in SRCS / HEADERS
 optional  reduction  search.cpp:   less LMR for sharp moves of the root side
 optional  ordering   movepick.cpp: move-ordering bonus for sharp quiet moves
"""

from __future__ import annotations

import argparse
import difflib
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
NEW_FILES = ("fischer.h", "fischer.cpp")
MARK = "FISCHER-MAN"
INCLUDE = '#include "fischer.h"'


class PatchError(RuntimeError):
    """An anchor did not match exactly once."""


@dataclass
class Tree:
    """In-memory view of the Stockfish sources; nothing is written until commit()."""

    src: Path
    texts: dict[str, str] = field(default_factory=dict)
    original: dict[str, str] = field(default_factory=dict)

    def load(self, name: str) -> str | None:
        if name not in self.texts:
            path = self.src / name
            if not path.exists():
                return None
            text = path.read_text(encoding="utf-8")
            self.texts[name] = text
            self.original[name] = text
        return self.texts[name]

    def set(self, name: str, text: str) -> None:
        self.texts[name] = text

    def changed(self) -> list[str]:
        return [n for n, t in self.texts.items() if t != self.original[n]]


def sub_once(text: str, pattern: str, repl, what: str, flags: int = re.M) -> str:
    """Replace `pattern` exactly once or raise PatchError."""
    matches = list(re.finditer(pattern, text, flags))
    if len(matches) != 1:
        raise PatchError(f"{what}: anchor matched {len(matches)} times (expected 1): /{pattern}/")
    m = matches[0]
    out = repl(m) if callable(repl) else m.expand(repl)
    return text[: m.start()] + out + text[m.end():]


def add_include(text: str) -> str:
    if INCLUDE in text:
        return text
    lines = text.split("\n")
    last = max((i for i, l in enumerate(lines[:120]) if l.startswith("#include")), default=None)
    if last is None:
        raise PatchError("no #include lines found")
    lines.insert(last + 1, INCLUDE)
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Hooks
# --------------------------------------------------------------------------

OPTION_BLOCK_ADD = """\
{i}// {mark}: opponent-profiling options
{i}{obj}.add("FischerAggression", Option(35, 0, 100, [](const Option& o) {{
{i}    Fischer::set_aggression(int(o));
{i}    return {ret};
{i}}}));
{i}{obj}.add("AntiHumanContempt", Option(20, 0, 100, [](const Option& o) {{
{i}    Fischer::set_contempt(int(o));
{i}    return {ret};
{i}}}));
{i}{obj}.add("OpponentMode", Option("GM var BOT var GM var NOOB", "GM", [](const Option& o) {{
{i}    Fischer::set_mode(std::string(o));
{i}    return {ret};
{i}}}));
"""

OPTION_BLOCK_BRACKET = """\
{i}// {mark}: opponent-profiling options
{i}{obj}["FischerAggression"] << Option(35, 0, 100, [](const Option& o) {{
{i}    Fischer::set_aggression(int(o));
{ret_stmt}{i}}});
{i}{obj}["AntiHumanContempt"] << Option(20, 0, 100, [](const Option& o) {{
{i}    Fischer::set_contempt(int(o));
{ret_stmt}{i}}});
{i}{obj}["OpponentMode"] << Option("GM var BOT var GM var NOOB", "GM", [](const Option& o) {{
{i}    Fischer::set_mode(std::string(o));
{ret_stmt}{i}}});
"""


def hook_options(tree: Tree) -> str:
    header = tree.load("ucioption.h") or ""
    optional_cb = "std::optional<std::string>" in header
    pat_add = r'^(?P<i>[ \t]*)(?P<obj>[\w.>-]+)\.add\(\s*"UCI_ShowWDL"\s*,\s*Option\(false\)\s*\);[ \t]*$'
    pat_br = r'^(?P<i>[ \t]*)(?P<obj>\w+)\["UCI_ShowWDL"\]\s*<<\s*Option\(false\);[ \t]*$'

    for name in ("engine.cpp", "uci.cpp", "ucioption.cpp"):
        text = tree.load(name)
        if text is None:
            continue
        if MARK in text and "FischerAggression" in text:
            return f"{name}: already patched"
        for pat, style in ((pat_add, "add"), (pat_br, "bracket")):
            if not re.search(pat, text, re.M):
                continue

            def repl(m: re.Match) -> str:
                ind, obj = m.group("i"), m.group("obj")
                if style == "add":
                    block = OPTION_BLOCK_ADD.format(
                        i=ind, obj=obj, mark=MARK, ret="std::nullopt" if optional_cb else "void()"
                    )
                    if not optional_cb:  # old style: callbacks return void
                        block = block.replace("return void();", "").replace("\n\n", "\n")
                else:
                    ret_stmt = f"{ind}    return std::nullopt;\n" if optional_cb else ""
                    block = OPTION_BLOCK_BRACKET.format(i=ind, obj=obj, mark=MARK, ret_stmt=ret_stmt)
                return m.group(0) + "\n\n" + block.rstrip("\n")

            text = sub_once(text, pat, repl, f"{name} options")
            tree.set(name, add_include(text))
            return f"{name}: 3 UCI options registered ({style} style)"
    raise PatchError('could not find the "UCI_ShowWDL" option registration in engine.cpp/uci.cpp/ucioption.cpp')


def hook_evaluate(tree: Tree) -> str:
    text = tree.load("evaluate.cpp")
    if text is None:
        raise PatchError("evaluate.cpp not found")
    if MARK in text:
        return "evaluate.cpp: already patched"
    pat = r"^(?P<i>[ \t]*)v\s*=\s*std::clamp\(\s*v\s*,\s*VALUE_TB_LOSS_IN_MAX_PLY\s*\+\s*1\s*,\s*VALUE_TB_WIN_IN_MAX_PLY\s*-\s*1\s*\);"

    def repl(m: re.Match) -> str:
        i = m.group("i")
        return (
            f"{i}// {MARK}: sharp / anti-human bias (no-op when OpponentMode=BOT)\n"
            f"{i}v = Fischer::eval_adjust(pos, v);\n\n{m.group(0)}"
        )

    text = sub_once(text, pat, repl, "evaluate.cpp clamp")
    tree.set("evaluate.cpp", add_include(text))
    return "evaluate.cpp: eval_adjust() hooked before the tablebase clamp"


def hook_root(tree: Tree) -> str:
    text = tree.load("search.cpp")
    if text is None:
        raise PatchError("search.cpp not found")
    if MARK in text:
        return "search.cpp: root hook already patched"
    pat = r"^void Search::Worker::start_searching\(\)\s*\{[ \t]*$"
    text = sub_once(
        text,
        pat,
        lambda m: f"{m.group(0)}\n    Fischer::set_root(rootPos);  // {MARK}: remember which colour is us\n",
        "search.cpp start_searching",
    )
    tree.set("search.cpp", add_include(text))
    return "search.cpp: set_root() at the top of start_searching()"


def hook_reduction(tree: Tree) -> str:
    text = tree.load("search.cpp")
    assert text is not None
    if "fischerSharp" in text:
        return "search.cpp: reduction hook already patched"
    unit = 1024 if re.search(r"\br\s*/\s*1024\b|\br\s*>>\s*10\b", text) else 1
    pat_move = r"^(?P<i>[ \t]*)ss->moveCount\s*=\s*\+\+moveCount;[ \t]*$"
    pat_r = r"^(?P<i>[ \t]*)r\s*-=\s*ss->statScore[^;]*;[ \t]*$"
    text = sub_once(
        text,
        pat_move,
        lambda m: (
            f"{m.group(0)}\n\n{m.group('i')}// {MARK}: flag sharp moves of the root side (before do_move)\n"
            f"{m.group('i')}const bool fischerSharp = Fischer::active()\n"
            f"{m.group('i')}                        && pos.side_to_move() == Fischer::root_color()\n"
            f"{m.group('i')}                        && Fischer::is_sharp(pos, move);"
        ),
        "search.cpp moveCount",
    )
    text = sub_once(
        text,
        pat_r,
        lambda m: (
            f"{m.group(0)}\n\n{m.group('i')}// {MARK}: search sharp moves deeper\n"
            f"{m.group('i')}if (fischerSharp)\n"
            f"{m.group('i')}    r -= Fischer::reduction_relief({unit});"
        ),
        "search.cpp LMR statScore",
    )
    tree.set("search.cpp", text)
    return f"search.cpp: LMR relief for sharp moves (unit={unit})"


def hook_ordering(tree: Tree) -> str:
    text = tree.load("movepick.cpp")
    if text is None:
        raise PatchError("movepick.cpp not found")
    if MARK in text:
        return "movepick.cpp: already patched"
    pat = r"^(?P<i>[ \t]*)// bonus for checks[ \t]*$"
    text = sub_once(
        text,
        pat,
        lambda m: (
            f"{m.group('i')}// {MARK}: favour sharp quiet moves\n"
            f"{m.group('i')}m.value += Fischer::ordering_bonus(pos, m);\n\n{m.group(0)}"
        ),
        "movepick.cpp QUIETS scoring",
    )
    tree.set("movepick.cpp", add_include(text))
    return "movepick.cpp: ordering_bonus() added to quiet-move scoring"


def hook_makefile(tree: Tree) -> str:
    text = tree.load("Makefile")
    if text is None:
        raise PatchError("Makefile not found")
    if "fischer.cpp" in text:
        return "Makefile: already patched"
    text = sub_once(text, r"^SRCS\s*=\s*", "SRCS = fischer.cpp ", "Makefile SRCS")
    text = sub_once(text, r"^HEADERS\s*=\s*", "HEADERS = fischer.h ", "Makefile HEADERS")
    tree.set("Makefile", text)
    return "Makefile: fischer.cpp / fischer.h added"


HOOKS = (
    ("options", True, hook_options),
    ("evaluate", True, hook_evaluate),
    ("root", True, hook_root),
    ("makefile", True, hook_makefile),
    ("reduction", False, hook_reduction),
    ("ordering", False, hook_ordering),
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", type=Path, help="Stockfish `src` directory")
    ap.add_argument("--dry-run", action="store_true", help="verify anchors, write nothing")
    ap.add_argument("--emit-diffs", type=Path, metavar="DIR", help="write per-file unified diffs (git apply compatible)")
    args = ap.parse_args(argv)

    src = args.src.resolve()
    if not (src / "search.cpp").exists() or not (src / "Makefile").exists():
        print(f"error: {src} does not look like Stockfish's src/ directory", file=sys.stderr)
        return 2

    tree = Tree(src)
    failed_required = False
    print(f"Patching Stockfish sources in {src}\n")
    for name, required, fn in HOOKS:
        try:
            msg = fn(tree)
            print(f"  [ ok ] {name:<10} {msg}")
        except PatchError as exc:
            tag = "FAIL" if required else "skip"
            print(f"  [{tag}] {name:<10} {exc}")
            failed_required |= required

    if failed_required:
        print("\nA required hook failed - nothing was written. See engine/src/patches/README.md "
              "for the manual edit that corresponds to each hook.", file=sys.stderr)
        return 1

    if args.emit_diffs:
        args.emit_diffs.mkdir(parents=True, exist_ok=True)
        for fname in tree.changed():
            diff = difflib.unified_diff(
                tree.original[fname].splitlines(keepends=True),
                tree.texts[fname].splitlines(keepends=True),
                fromfile=f"a/src/{fname}",
                tofile=f"b/src/{fname}",
            )
            (args.emit_diffs / f"{fname.replace('/', '_')}.patch").write_text("".join(diff), encoding="utf-8")
        print(f"\nDiffs written to {args.emit_diffs}")

    if args.dry_run:
        print("\nDry run: all required anchors matched, nothing written.")
        return 0

    for fname in NEW_FILES:
        shutil.copyfile(HERE / "src" / fname, src / fname)
    for fname in tree.changed():
        (src / fname).write_text(tree.texts[fname], encoding="utf-8")

    print(f"\nDone. Modified: {', '.join(sorted(tree.changed())) or '(nothing - already patched)'}; "
          f"added: {', '.join(NEW_FILES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
