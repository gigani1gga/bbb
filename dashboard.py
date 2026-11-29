"""Rich terminal dashboard: board, Hook, Tackle Box, Bait and move history."""

from __future__ import annotations

from dataclasses import dataclass, field

import chess
from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from bait_selector import BaitDecision
from hook_profiler import Classification, Profile
from tackle_box import TackleBox

PROFILE_STYLE = {
    Profile.UNKNOWN: "grey62",
    Profile.NOOB: "bold green",
    Profile.HUMAN: "bold yellow",
    Profile.BOT: "bold red",
}
SPARK = "▁▂▃▄▅▆▇█"
RIGHT_WIDTH = 78
BOARD_WIDTH = 38


@dataclass
class UIState:
    board: chess.Board
    our_color: chess.Color
    last_move: chess.Move | None = None
    sans: list[str] = field(default_factory=list)
    hook: Classification = field(default_factory=Classification)
    loss_window: list[float] = field(default_factory=list)
    decision: BaitDecision | None = None
    forced: Profile | None = None
    status: str = ""
    engine_label: str = ""
    human_label: str = ""
    native: bool = False
    tackle: TackleBox | None = None
    sim: str | None = None


# ----------------------------------------------------------------------------
def _bar(value: float, width: int = 20) -> str:
    filled = max(0, min(width, round(value * width)))
    return "█" * filled + "░" * (width - filled)


def _spark(values: list[float], ceiling: float = 200.0) -> str:
    if not values:
        return "-"
    return "".join(SPARK[min(len(SPARK) - 1, int(min(v, ceiling) / ceiling * (len(SPARK) - 1) + 0.5))] for v in values)


# ----------------------------------------------------------------------------
def board_panel(state: UIState) -> Panel:
    b = state.board
    flip = state.our_color == chess.BLACK
    ranks = list(range(8)) if flip else list(range(7, -1, -1))
    files = list(range(7, -1, -1)) if flip else list(range(8))
    hl = {state.last_move.from_square, state.last_move.to_square} if state.last_move else set()

    text = Text()
    for r in ranks:
        text.append(f" {r + 1} ", style="dim")
        for f in files:
            sq = chess.square(f, r)
            piece = b.piece_at(sq)
            dark = (f + r) % 2 == 0
            bg = "green4" if sq in hl else ("grey23" if dark else "grey42")
            if piece:
                fg = "bright_white" if piece.color == chess.WHITE else "yellow"
                text.append(f" {piece.symbol()} ", style=f"bold {fg} on {bg}")
            else:
                text.append(" · ", style=f"grey50 on {bg}")
        text.append("\n")
    text.append("   " + "".join(f" {chess.FILE_NAMES[f]} " for f in files), style="dim")

    side = "White" if b.turn == chess.WHITE else "Black"
    us = "us" if b.turn == state.our_color else "opponent"
    suffix = " - CHECK" if b.is_check() else ""
    return Panel(text, title=f"Board - {side} ({us}) to move{suffix}", width=BOARD_WIDTH, border_style="cyan")


def hook_panel(state: UIState) -> Panel:
    h = state.hook
    shown = state.forced or h.profile
    t = Text()
    t.append("Opponent: ", style="bold")
    t.append(f" {shown.label} ", style=f"{PROFILE_STYLE[shown]} reverse")
    if state.forced:
        t.append("  (forced by you)", style="magenta")
    elif h.locked:
        t.append("  LOCKED", style="bold")
    else:
        t.append("  tracking...", style="dim")
    conf = h.confidence
    t.append(f"\nConfidence {_bar(conf)} {conf:.0%}\n", style=PROFILE_STYLE[shown])

    acpl = "-" if h.acpl is None else f"{h.acpl:5.1f}"
    cv = "-" if h.time_cv is None else f"{h.time_cv:4.2f}"
    top1 = "-" if h.top1_rate is None else f"{h.top1_rate:.0%}"
    t.append(f"ACPL {acpl}   clock CV {cv}   top-1 match {top1}   window {h.samples}/10\n")
    t.append(f"Loss/move  {_spark(state.loss_window)}   ", style="cyan")
    t.append(" ".join(f"{v:.0f}" for v in state.loss_window[-10:]) or "-", style="dim")
    t.append(f"\n{h.reason}", style="dim")
    for alert in h.alerts:
        t.append(f"\n!! {alert}", style="bold red")
    border = "red" if h.cheat_suspected else "yellow"
    return Panel(t, title="The Hook - opponent profiler", width=RIGHT_WIDTH, border_style=border)


def tackle_panel(state: UIState) -> Panel:
    tb = state.tackle
    t = Text()
    if tb is None or tb.style.games == 0:
        t.append("No player games loaded - playing without book knowledge.\n", style="dim")
        t.append("Use --player NAME_OR_LICHESS_USER or --pgn FILE.", style="dim")
        return Panel(t, title="The Tackle Box - player knowledge", width=RIGHT_WIDTH, border_style="blue")

    s = tb.style
    t.append(f"{tb.player or 'all players'}", style="bold")
    t.append(f"  [{tb.source}]\n", style="dim")
    t.append(f"{s.games} games - {tb.positions} positions - score {s.score_rate:.0%} - avg {s.avg_game_length:.0f} moves\n")
    t.append(
        f"Style: {s.tagline()} | aggression {s.aggression:.0f}/100 | trades {s.trade_frequency:.1%} "
        f"| queen trades/game {s.queen_trades_per_game:.1f}\n"
    )
    hits = tb.lookup(state.board, limit=3)
    if hits:
        t.append("Book (this position): ", style="bold green")
        t.append("  ".join(f"{h.san} x{h.count} ({h.share:.0%}, score {h.win_rate:.0%})" for h in hits) + "\n")
    d = state.decision
    shown = 0
    if d is not None:
        for c in d.candidates:
            if c.book_hits:
                t.append(f"After {c.san}: ", style="bold")
                t.append(f"they usually play {c.book_top} (n={c.book_hits})\n")
                shown += 1
    if not hits and not shown:
        t.append("No book hits - the opponent is out of the Tackle Box.", style="dim")
    return Panel(t, title="The Tackle Box - player knowledge", width=RIGHT_WIDTH, border_style="blue")


def bait_panel(state: UIState) -> Panel:
    d = state.decision
    if d is None:
        return Panel(Text("Waiting for our turn...", style="dim"), title="The Bait - candidate moves", width=RIGHT_WIDTH, border_style="magenta")

    table = Table(box=box.SIMPLE_HEAD, expand=True, pad_edge=False)
    table.add_column("", width=1)
    table.add_column("Move", style="bold")
    table.add_column("Eval", justify="right")
    table.add_column("Trap", justify="right")
    table.add_column("EV", justify="right", style="bold")
    table.add_column("P(err)", justify="right")
    table.add_column("Notes", overflow="fold")
    for i, c in enumerate(d.candidates):
        mark = ">" if c.move == d.move else ""
        notes = ", ".join(c.notes)
        if c.best_reply:
            notes = f"best reply {c.best_reply} ({c.p_best_reply:.0%}) " + notes
        table.add_row(
            mark,
            c.san,
            f"{c.objective_cp:+.0f}",
            f"{c.trap_cp:+.0f}",
            f"{c.ev:+.0f}",
            f"{c.p_error:.0%}" if c.replies else "-",
            notes.strip(),
            style="green" if c.move == d.move else None,
        )
    head = Text()
    head.append(f"OpponentMode={d.mode}  MultiPV={d.multipv}  thought {d.elapsed:.1f}s\n", style="dim")
    foot = Text(f"-> {d.san}: {d.reason}", style="bold green")
    return Panel(Group(head, table, foot), title="The Bait - candidate moves (cp, our view)", width=RIGHT_WIDTH, border_style="magenta")


def history_panel(state: UIState) -> Panel:
    root = state.board.root()
    number = root.fullmove_number
    white = root.turn == chess.WHITE
    parts: list[str] = []
    for i, san in enumerate(state.sans):
        if white:
            parts.append(f"{number}. {san}")
        elif i == 0:
            parts.append(f"{number}... {san}")
        else:
            parts.append(san)
        if not white:
            number += 1
        white = not white
    shown = parts[-30:]
    prefix = "... " if len(parts) > len(shown) else ""
    text = Text(prefix + " ".join(shown) if shown else "(no moves yet)")
    return Panel(text, title="Move history", width=BOARD_WIDTH, border_style="white")


def header(state: UIState) -> Panel:
    t = Text(justify="center")
    t.append("THE FISCHER MAN", style="bold bright_white")
    t.append("  -  bait the hook, work the tackle box\n", style="italic")
    t.append(f"engine: {state.engine_label}", style="dim")
    t.append("  |  ", style="dim")
    t.append("Fischer bias: NATIVE" if state.native else "Fischer bias: off (plain engine - build the fork)", style="green" if state.native else "yellow")
    t.append("  |  ", style="dim")
    t.append(state.human_label, style="dim")
    if state.sim:
        t.append(f"  |  SIM opponent: {state.sim.upper()}", style="bold magenta")
    return Panel(t, border_style="bright_white")


def render(state: UIState, width: int = 120) -> RenderableType:
    left = Group(board_panel(state), history_panel(state))
    right = Group(hook_panel(state), tackle_panel(state), bait_panel(state))
    if width >= BOARD_WIDTH + RIGHT_WIDTH + 3:
        grid = Table.grid(padding=(0, 1))
        grid.add_column()
        grid.add_column()
        grid.add_row(left, right)
        body: RenderableType = grid
    else:  # narrow terminal: stack the panels
        body = Group(left, right)
    status = Text(state.status, style="bold") if state.status else Text("")
    return Group(header(state), body, status)
